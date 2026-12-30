from __future__ import annotations

import ctypes
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.dahua_netsdk import (
    NET_IN_SNAP_PIC_TO_FILE_PARAM,
    NET_OUT_SNAP_PIC_TO_FILE_PARAM,
    NET_SNAP_PARAMS,
    DahuaNetSdkClient,
)
from app.main import create_app
from conftest import FakeDahuaSdk, build_settings


def _configured_settings(tmp_path: Path, **extra):
    return build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_PORT=37777,
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="preview-secret-password",
        **extra,
    )


def _wait_preview_job(client: TestClient, job_id: str, timeout: float = 5.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        resp = client.get(f"/api/dahua/preview/jobs/{job_id}")
        assert resp.status_code == 200, resp.text
        last = resp.json()["job"]
        if last["status"] != "running":
            return last
        time.sleep(0.05)
    raise AssertionError(f"预览任务未在 {timeout}s 内完成：{last}")


def test_snapshot_struct_sizes_match_official_demo() -> None:
    assert ctypes.sizeof(NET_SNAP_PARAMS) == 40
    assert ctypes.sizeof(NET_IN_SNAP_PIC_TO_FILE_PARAM) == 304
    assert ctypes.sizeof(NET_OUT_SNAP_PIC_TO_FILE_PARAM) == 24


def test_fake_sdk_capture_all_channels_with_callback_and_failure(tmp_path: Path):
    settings = _configured_settings(tmp_path)
    fake = FakeDahuaSdk(channel_count=3)
    fake.fail_snapshot_channels = {1}
    client = DahuaNetSdkClient(settings, sdk=fake)
    seen: list[dict] = []
    result = client.capture_channel_snapshots(
        [0, 1, 2],
        stream_type="sub",
        timeout_ms=2500,
        on_result=lambda item: seen.append(item),
    )
    assert result["stream_type"] == "sub"
    assert result["channel_count"] == 3
    assert [item["status"] for item in result["results"]] == ["ok", "error", "ok"]
    assert [item["channel"] for item in result["results"]] == [0, 1, 2]
    assert len(seen) == 3
    assert seen[0]["data"].startswith(b"\xff\xd8")
    assert seen[1]["data"] is None
    assert "抓图失败" in seen[1]["error"]
    assert fake.snapshot_calls == [(1001, 0, 2500), (1001, 1, 2500), (1001, 2, 2500)]
    assert fake.stream_mode_calls == [(1001, 6, 2)]
    assert fake.logout_calls == [1001]
    assert "preview-secret-password" not in str(result)


def test_preview_api_capture_latest_image_and_busy(tmp_path: Path):
    settings = _configured_settings(tmp_path)
    fake = FakeDahuaSdk(channel_count=3)
    fake.fail_snapshot_channels = {1}
    fake.snapshot_delay_sec = 0.08
    client = DahuaNetSdkClient(settings, sdk=fake)
    app = create_app(settings, dahua_client=client)
    with TestClient(app) as test_client:
        latest = test_client.get("/api/dahua/preview/latest", params={"nvr_id": "default"})
        assert latest.status_code == 200, latest.text
        assert latest.json()["status"] == "empty"
        assert latest.json()["channels"] == []

        resp = test_client.post("/api/dahua/preview/capture", json={"nvr_id": "default", "stream_type": "main"})
        assert resp.status_code == 202, resp.text
        submitted = resp.json()
        job_id = submitted["job_id"]
        assert submitted["status"] == "running"
        assert submitted["job"]["total"] == 3

        busy = test_client.post("/api/dahua/preview/capture", json={"nvr_id": "default"})
        assert busy.status_code == 409, busy.text
        assert "正在截取" in busy.json()["detail"]

        job = _wait_preview_job(test_client, job_id)
        assert job["status"] == "completed"
        assert job["total"] == 3
        assert job["succeeded"] == 2
        assert job["failed"] == 1
        by_channel = {item["channel"]: item for item in job["channels"]}
        assert by_channel[0]["status"] == "ok"
        assert by_channel[0]["name"] == "大门入口"
        assert by_channel[0]["image_url"].startswith("/api/dahua/preview/image/default/0?v=")
        assert by_channel[1]["status"] == "error"
        assert by_channel[1]["image_url"] is None
        assert by_channel[2]["status"] == "ok"
        assert "preview-secret-password" not in str(job)

        latest = test_client.get("/api/dahua/preview/latest", params={"nvr_id": "default"}).json()
        assert latest["status"] == "completed"
        assert latest["captured_at"]
        assert latest["succeeded"] == 2
        assert latest["channels"][0]["image_url"]
        image = test_client.get(latest["channels"][0]["image_url"])
        assert image.status_code == 200
        assert image.headers["content-type"].startswith("image/jpeg")
        assert image.content.startswith(b"\xff\xd8")
        assert image.content == fake.snapshot_image(0)
        missing = test_client.get("/api/dahua/preview/image/default/1")
        assert missing.status_code == 404
        bad_nvr = test_client.get("/api/dahua/preview/image/../0")
        assert bad_nvr.status_code in {404, 405, 422}
        unknown_job = test_client.get("/api/dahua/preview/jobs/nope")
        assert unknown_job.status_code == 404

        # 下一轮失败通道恢复后只更新对应图片，并清理旧文件
        fake.fail_snapshot_channels = set()
        fake.snapshot_delay_sec = 0
        second = test_client.post("/api/dahua/preview/capture", json={"nvr_id": "default"})
        assert second.status_code == 202
        job2 = _wait_preview_job(test_client, second.json()["job_id"])
        assert job2["status"] == "completed" and job2["succeeded"] == 3
        assert test_client.get("/api/dahua/preview/image/default/1").status_code == 200


def test_preview_unconfigured_is_safe_503(tmp_path: Path):
    settings = build_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        resp = test_client.post("/api/dahua/preview/capture", json={"nvr_id": "default"})
        assert resp.status_code == 503
        assert "未配置大华 NVR" in resp.json()["detail"]
        latest = test_client.get("/api/dahua/preview/latest")
        assert latest.status_code == 200
        assert latest.json()["status"] == "empty"
