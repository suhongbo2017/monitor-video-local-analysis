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

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
        return (
            [
                {
                    "class_id": 0,
                    "class_name": "person",
                    "confidence": 0.88,
                    "x1": 2.0,
                    "y1": 3.0,
                    "x2": 40.0,
                    "y2": 50.0,
                }
            ],
            4.5,
        )


def _settings(tmp_path: Path, **extra: Any):
    overrides: dict[str, Any] = {
        "DAHUA_NVR_HOST": "192.168.1.50",
        "DAHUA_NVR_USERNAME": "admin",
        "DAHUA_NVR_PASSWORD": "dahua-secret-password",
        "DAHUA_NVR_CHANNEL_MAP": "gb-ch1=0,gb-ch2=1",
    }
    overrides.update(extra)
    return build_settings(tmp_path, **overrides)


def test_activity_scan_auto_prefers_dahua_lan_sdk(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = _settings(tmp_path)
    fake = FakeDahuaSdk()
    client = DahuaNetSdkClient(settings, sdk=fake)
    detector = FakePersonDetector()

    def fake_remux(source, dest, exe, *, timeout_sec=300):
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample_video, target)
        return target

    monkeypatch.setattr("app.activity.remux_dav_to_mp4", fake_remux)
    app = create_app(
        settings,
        dahua_client=client,
        detector_factory=lambda _options: detector,
    )
    with TestClient(app) as test_client:
        resp = test_client.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-ch1",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "source": "auto",
            },
        )
        assert resp.status_code == 202, resp.text
        task_id = resp.json()["task_id"]
        params = resp.json()["params"]
        assert params["source"] == "dahua"
        assert params["dahua_channel"] == 0
        task = wait_task(test_client, task_id)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["source"] == "dahua_netsdk"
        assert result["channel_name"] == "大华 NVR 通道 0"
        assert result["chunks_scanned"] == 1
        assert result["recordings_total"] > 0
        assert result["frames_total"] == 3
        assert result["frames_with_person"] == 3
        assert result["segments_found"] == 1
        assert fake.query_calls and fake.download_calls
        assert len(fake.stop_download_calls) == 1
        assert "dahua-secret-password" not in str(task)
        # 覆盖/分段写入数据库并可查询
        scan = test_client.get(f"/api/activity/scans/{task_id}").json()
        assert scan["task"]["status"] == "succeeded"
        assert scan["chunks"][0]["status"] == "succeeded"
        segs = test_client.get(
            "/api/activity/segments",
            params={
                "channel_id": "gb-ch1",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
            },
        ).json()
        assert segs["count"] == 1
        # 再次扫描同范围：缓存复用，不再访问 NVR
        calls_before = len(fake.download_calls)
        resp2 = test_client.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-ch1",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "source": "auto",
            },
        )
        assert resp2.status_code == 202
        task2 = wait_task(test_client, resp2.json()["task_id"])
        assert task2["status"] == "succeeded", task2
        assert task2["result"]["reused"] is True
        assert task2["result"]["chunks_scanned"] == 0
        assert len(fake.download_calls) == calls_before


def test_activity_scan_dahua_no_records_and_unconfigured(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = _settings(tmp_path)
    fake = FakeDahuaSdk()
    fake.query_result = []
    client = DahuaNetSdkClient(settings, sdk=fake)
    app = create_app(
        settings,
        dahua_client=client,
        detector_factory=lambda _options: FakePersonDetector(),
    )
    with TestClient(app) as test_client:
        resp = test_client.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-ch2",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:01:00Z",
                "source": "dahua",
            },
        )
        assert resp.status_code == 202, resp.text
        task = wait_task(test_client, resp.json()["task_id"])
        assert task["status"] == "succeeded", task
        assert task["result"]["recordings_total"] == 0
        assert task["result"]["frames_total"] == 0
        assert task["result"]["segments_found"] == 0
        assert not fake.download_calls

    # 未配置大华直连时显式 source=dahua 返回 503
    plain = build_settings(tmp_path / "plain")
    app2 = create_app(plain)
    with TestClient(app2) as test_client2:
        resp = test_client2.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-ch1",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:01:00Z",
                "source": "dahua",
            },
        )
        assert resp.status_code == 503
        assert "未配置大华 NVR 直连" in resp.json()["detail"]

    # 无映射且显式 source=dahua 返回 400
    no_map = _settings(tmp_path / "nomap", DAHUA_NVR_CHANNEL_MAP="")
    app3 = create_app(
        no_map,
        dahua_client=DahuaNetSdkClient(no_map, sdk=FakeDahuaSdk()),
        detector_factory=lambda _options: FakePersonDetector(),
    )
    with TestClient(app3) as test_client3:
        resp = test_client3.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-ch1",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:01:00Z",
                "source": "dahua",
            },
        )
        assert resp.status_code == 400
        assert "DAHUA_NVR_CHANNEL_MAP" in resp.json()["detail"]
