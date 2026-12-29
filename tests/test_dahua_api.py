from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.dahua_netsdk import DahuaNetSdkClient
from app.main import create_app
from conftest import FakeDahuaSdk, build_settings


class FakePersonDetector:
    model_name = "FakePersonDetector"

    def __init__(self) -> None:
        self.calls = 0

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
        self.calls += 1
        return (
            [
                {
                    "class_id": 0,
                    "class_name": "person",
                    "confidence": 0.9,
                    "x1": 1.0,
                    "y1": 2.0,
                    "x2": 30.0,
                    "y2": 40.0,
                }
            ],
            3.2,
        )


def _configured_settings(tmp_path: Path, **extra: Any):
    return build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_PORT=37777,
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="dahua-secret-password",
        DAHUA_NVR_CHANNEL_MAP="gb-ch1=0,gb-ch2=1",
        **extra,
    )


def test_dahua_unconfigured_api_is_safe_and_readable(tmp_path: Path):
    settings = build_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        status = client.get("/api/dahua/status")
        assert status.status_code == 200
        body = status.json()
        assert body["configured"] is False
        assert body["ready"] is False
        assert body["missing"] == [
            "DAHUA_NVR_HOST",
            "DAHUA_NVR_USERNAME",
            "DAHUA_NVR_PASSWORD",
        ]
        assert "未配置大华 NVR 直连" in body["message"]

        health = client.get("/api/health").json()
        assert health["dahua"]["configured"] is False
        assert "未配置大华 NVR 直连" in health["dahua"]["message"]
        config = client.get("/api/config").json()
        assert config["dahua"]["configured"] is False

        for path in ("/api/dahua/channels",):
            resp = client.get(path)
            assert resp.status_code == 503
            assert "未配置大华 NVR 直连" in resp.json()["detail"]
        resp = client.get(
            "/api/dahua/records",
            params={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:10:00Z",
            },
        )
        assert resp.status_code == 503
        assert "未配置大华 NVR 直连" in resp.json()["detail"]
        resp = client.post(
            "/api/dahua/download",
            json={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
            },
        )
        assert resp.status_code == 503
        assert "未配置大华 NVR 直连" in resp.json()["detail"]


def test_dahua_sdk_missing_returns_503(tmp_path: Path):
    settings = _configured_settings(tmp_path, DAHUA_NETSDK_DIR=str(tmp_path / "no_sdk"))
    client = DahuaNetSdkClient(settings)
    app = create_app(settings, dahua_client=client)
    with TestClient(app) as test_client:
        status = test_client.get("/api/dahua/status").json()
        assert status["configured"] is True
        assert status["sdk_available"] is False
        assert "NetSDK" in status["message"]
        assert "dahua-secret-password" not in str(status)

        resp = test_client.get("/api/dahua/channels")
        assert resp.status_code == 503
        assert "NetSDK" in resp.json()["detail"]
        resp = test_client.post(
            "/api/dahua/download",
            json={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
            },
        )
        assert resp.status_code == 503


def test_dahua_channels_records_and_validation(tmp_path: Path):
    settings = _configured_settings(tmp_path)
    fake = FakeDahuaSdk(channel_count=8)
    client = DahuaNetSdkClient(settings, sdk=fake)
    app = create_app(settings, dahua_client=client)
    with TestClient(app) as test_client:
        status = test_client.get("/api/dahua/status").json()
        assert status["configured"] is True
        assert status["ready"] is True
        assert "dahua-secret-password" not in str(status)
        assert status["channel_map"] == {"gb-ch1": 0, "gb-ch2": 1}

        channels = test_client.get("/api/dahua/channels")
        assert channels.status_code == 200, channels.text
        ch_body = channels.json()
        assert ch_body["channel_count"] == 8
        assert [c["channel"] for c in ch_body["channels"]] == list(range(8))
        assert ch_body["channels"][0]["channel_id"] == "gb-ch1"

        records = test_client.get(
            "/api/dahua/records",
            params={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:10:00Z",
            },
        )
        assert records.status_code == 200, records.text
        rec_body = records.json()
        assert rec_body["count"] == 2
        assert rec_body["channel"] == 0
        assert rec_body["stream_type"] == "main"
        assert rec_body["start"] == "2026-12-29T04:00:00Z"
        assert rec_body["end"] == "2026-12-29T04:10:00Z"
        assert rec_body["records"][0]["name"] == "rec-0001"
        assert rec_body["records"][0]["duration_sec"] == 300.0

        by_id = test_client.get(
            "/api/dahua/records",
            params={
                "channel_id": "gb-ch2",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:10:00Z",
            },
        )
        assert by_id.status_code == 200
        assert by_id.json()["channel"] == 1
        assert by_id.json()["channel_id"] == "gb-ch2"

        bad_range = test_client.get(
            "/api/dahua/records",
            params={
                "channel": 0,
                "start": "2026-12-29T04:10:00Z",
                "end": "2026-12-29T04:00:00Z",
            },
        )
        assert bad_range.status_code == 400
        bad_stream = test_client.get(
            "/api/dahua/records",
            params={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:10:00Z",
                "stream_type": "third",
            },
        )
        assert bad_stream.status_code == 400
        unmapped = test_client.get(
            "/api/dahua/records",
            params={
                "channel_id": "not-mapped",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:10:00Z",
            },
        )
        assert unmapped.status_code == 400
        assert "DAHUA_NVR_CHANNEL_MAP" in unmapped.json()["detail"]
        assert test_client.get(
            "/api/dahua/records",
            params={
                "channel": 1024,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:10:00Z",
            },
        ).status_code == 422

        # 登录错误映射为 502 且不泄露密码
        fake.fail_login_code = 0x8000006B
        failed = test_client.get("/api/dahua/channels")
        assert failed.status_code == 502
        assert "连接超时" in failed.json()["detail"]
        assert "dahua-secret-password" not in failed.text


def test_dahua_download_analyze_end_to_end_with_fake_sdk(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = _configured_settings(tmp_path)
    fake = FakeDahuaSdk()
    fake.download_bytes = 4096
    client = DahuaNetSdkClient(settings, sdk=fake)
    detector = FakePersonDetector()

    def fake_remux(source, dest, exe, *, timeout_sec=300):
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample_video, target)
        return target

    monkeypatch.setattr("app.pipeline.remux_dav_to_mp4", fake_remux)
    app = create_app(
        settings,
        dahua_client=client,
        detector_factory=lambda _options: detector,
    )
    with TestClient(app) as test_client:
        resp = test_client.post(
            "/api/dahua/download",
            json={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "stream_type": "main",
                "auto_analyze": True,
                "frame_fps": 1,
                "max_frames": 10,
                "input_size": 320,
                "confidence_threshold": 0.4,
            },
        )
        assert resp.status_code == 202, resp.text
        submitted = resp.json()
        assert submitted["status"] in {"queued", "running"}
        task_id = submitted["task_id"]
        task = wait_task(test_client, task_id)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["channel"] == 0
        assert result["channel_id"] == "gb-ch1"
        assert result["start"] == "2026-12-29T04:00:00Z"
        assert result["end"] == "2026-12-29T04:05:00Z"
        assert result["duration_sec"] == 300.0
        assert result["stream_type"] == "main"
        assert result["download"]["size_bytes"] == 4100
        assert result["download"]["speed_ratio"] and result["download"]["speed_ratio"] > 0
        assert result["remux_elapsed_sec"] >= 0
        assert result["analysis_id"]
        assert result["summary"]["frames_total"] == 3
        assert result["summary"]["frames_with_person"] == 3
        assert result["summary"]["max_persons"] == 1
        assert detector.calls == 3
        assert fake.stop_download_calls == [2002]

        video_id = result["video_id"]
        video = test_client.get(f"/api/videos/{video_id}").json()
        assert video["video"]["source"] == "dahua_netsdk"
        assert video["video"]["source_ref"]["kind"] == "dahua_netsdk"
        assert video["video"]["source_ref"]["channel"] == 0
        assert video["video"]["source_ref"]["download_elapsed_sec"] >= 0
        assert video["latest_analysis"]["status"] == "succeeded"

        results = test_client.get(f"/api/videos/{video_id}/results").json()
        assert results["counts"]["frames"] == 3
        assert results["counts"]["detections"] == 3

        # 导出可用
        csv_resp = test_client.get(f"/api/videos/{video_id}/export?format=csv")
        assert csv_resp.status_code == 200
        assert "person" in csv_resp.content.decode("utf-8-sig")

        # 请求参数校验
        too_long = test_client.post(
            "/api/dahua/download",
            json={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:31:00Z",
            },
        )
        assert too_long.status_code == 400
        assert "1800" in too_long.json()["detail"]
        bad_channel = test_client.post(
            "/api/dahua/download",
            json={
                "channel": 1024,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
            },
        )
        assert bad_channel.status_code == 400
        bad_ids = test_client.post(
            "/api/dahua/download",
            json={
                "channel_id": "not-mapped",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
            },
        )
        assert bad_ids.status_code == 400
        bad_stream = test_client.post(
            "/api/dahua/download",
            json={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "stream_type": "third",
            },
        )
        assert bad_stream.status_code == 400
        assert len(fake.download_calls) == 1


def test_dahua_download_without_auto_analyze_and_failure_paths(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = _configured_settings(tmp_path)
    fake = FakeDahuaSdk()
    client = DahuaNetSdkClient(settings, sdk=fake)

    def fake_remux(source, dest, exe, *, timeout_sec=300):
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample_video, target)
        return target

    monkeypatch.setattr("app.pipeline.remux_dav_to_mp4", fake_remux)
    app = create_app(settings, dahua_client=client)
    with TestClient(app) as test_client:
        resp = test_client.post(
            "/api/dahua/download",
            json={
                "channel_id": "gb-ch2",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "auto_analyze": False,
            },
        )
        assert resp.status_code == 202
        task = wait_task(test_client, resp.json()["task_id"])
        assert task["status"] == "succeeded", task
        assert task["result"]["analysis_id"] is None
        assert task["result"]["auto_analyze"] is False
        video_id = task["result"]["video_id"]
        detail = test_client.get(f"/api/videos/{video_id}").json()
        assert detail["video"]["source"] == "dahua_netsdk"
        assert detail["video"]["status"] == "imported"
        assert detail["latest_analysis"] is None

        # 下载启动失败：任务失败且错误可读（不含密码）
        fake.fail_download_start = 0x80000018
        resp2 = test_client.post(
            "/api/dahua/download",
            json={
                "channel": 0,
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "auto_analyze": False,
            },
        )
        assert resp2.status_code == 202
        failed = wait_task(test_client, resp2.json()["task_id"])
        assert failed["status"] == "failed"
        assert "未找到录像文件" in failed["error"]
        assert "dahua-secret-password" not in failed["error"]
