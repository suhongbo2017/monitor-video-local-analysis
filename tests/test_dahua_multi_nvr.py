from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.dahua_netsdk import DahuaNetSdkPool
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
                    "confidence": 0.9,
                    "x1": 1.0,
                    "y1": 2.0,
                    "x2": 30.0,
                    "y2": 40.0,
                }
            ],
            3.0,
        )


def _multi_settings(tmp_path: Path, **extra: Any):
    return build_settings(
        tmp_path,
        DAHUA_NVR_NVR1_NAME="一号录像机",
        DAHUA_NVR_NVR1_HOST="192.168.1.50",
        DAHUA_NVR_NVR1_PORT=37777,
        DAHUA_NVR_NVR1_USERNAME="admin1",
        DAHUA_NVR_NVR1_PASSWORD="secret-nvr1-password",
        DAHUA_NVR_NVR1_CHANNEL_MAP="gb-a=0",
        DAHUA_NVR_NVR2_NAME="二号录像机",
        DAHUA_NVR_NVR2_HOST="192.168.1.51",
        DAHUA_NVR_NVR2_PORT=37778,
        DAHUA_NVR_NVR2_USERNAME="admin2",
        DAHUA_NVR_NVR2_PASSWORD="secret-nvr2-password",
        DAHUA_NVR_NVR2_CHANNEL_MAP="gb-b=1",
        **extra,
    )


def _multi_fake() -> FakeDahuaSdk:
    fake = FakeDahuaSdk(channel_count=2)
    fake.nvr_profiles = {
        b"192.168.1.50": {
            "login_id": 1001,
            "channel_count": 2,
            "channel_titles": ["一号门", "二号门"],
        },
        b"192.168.1.51": {
            "login_id": 1002,
            "channel_count": 3,
            "channel_titles": ["成品仓2", "3F仓库", "半成品仓A区"],
        },
    }
    return fake


def test_multi_nvr_config_and_pool_status(tmp_path: Path):
    settings = _multi_settings(tmp_path)
    assert [n.id for n in settings.dahua_nvr_list] == ["nvr1", "nvr2"]
    assert settings.dahua_nvr_list[0].name == "一号录像机"
    assert settings.dahua_nvr_list[1].port == 37778
    assert set(settings.dahua_nvr_secrets) == {
        "secret-nvr1-password",
        "secret-nvr2-password",
    }

    fake = _multi_fake()
    pool = DahuaNetSdkPool(settings, sdk=fake)
    status = pool.status()
    assert status["configured"] is True
    assert status["ready"] is True
    assert status["nvr_count"] == 2
    assert [n["nvr_id"] for n in status["nvrs"]] == ["nvr1", "nvr2"]
    assert [n["nvr_name"] for n in status["nvrs"]] == ["一号录像机", "二号录像机"]
    assert [n["host"] for n in status["nvrs"]] == ["192.168.1.50", "192.168.1.51"]
    assert [n["channel_map"] for n in status["nvrs"]] == [{"gb-a": 0}, {"gb-b": 1}]
    assert pool.status("nvr2")["nvr_name"] == "二号录像机"
    serialized = str(status)
    assert "secret-nvr1-password" not in serialized
    assert "secret-nvr2-password" not in serialized
    with pytest.raises(ValueError, match="nvr_id"):
        pool.select_client()
    with pytest.raises(ValueError, match="nvr9"):
        pool.select_client("nvr9")

    # 只配置部分字段时列出索引项对应的缺失变量名
    partial = build_settings(
        tmp_path / "partial",
        DAHUA_NVR_NVR3_HOST="192.168.1.53",
    )
    nvr3 = [n for n in partial.dahua_nvr_list if n.id == "nvr3"][0]
    assert nvr3.missing_environment() == [
        "DAHUA_NVR_NVR3_USERNAME",
        "DAHUA_NVR_NVR3_PASSWORD",
    ]

    # 旧单台配置可与索引配置共存（legacy id=default）
    mixed = build_settings(
        tmp_path / "mixed",
        DAHUA_NVR_HOST="10.0.0.10",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="legacy-secret",
        DAHUA_NVR_NVR1_HOST="192.168.1.50",
        DAHUA_NVR_NVR1_USERNAME="admin1",
        DAHUA_NVR_NVR1_PASSWORD="secret1",
    )
    assert [n.id for n in mixed.dahua_nvr_list] == ["default", "nvr1"]

    with pytest.raises(ConfigError):
        build_settings(
            tmp_path / "badport",
            DAHUA_NVR_NVR1_HOST="192.168.1.50",
            DAHUA_NVR_NVR1_PORT=0,
        )


def test_multi_nvr_api_routes_requests_and_channel_maps(tmp_path: Path):
    settings = _multi_settings(tmp_path)
    fake = _multi_fake()
    pool = DahuaNetSdkPool(settings, sdk=fake)
    app = create_app(settings, dahua_client=pool)
    with TestClient(app) as test_client:
        status = test_client.get("/api/dahua/status")
        assert status.status_code == 200
        body = status.json()
        assert [n["nvr_id"] for n in body["nvrs"]] == ["nvr1", "nvr2"]
        assert "secret-nvr1-password" not in status.text
        assert "secret-nvr2-password" not in status.text

        # 多台时必须显式传 nvr_id
        no_id = test_client.get("/api/dahua/channels")
        assert no_id.status_code == 400
        assert "nvr_id" in no_id.json()["detail"]
        unknown = test_client.get("/api/dahua/channels", params={"nvr_id": "nvr9"})
        assert unknown.status_code == 400
        assert "nvr9" in unknown.json()["detail"]

        ch1 = test_client.get("/api/dahua/channels", params={"nvr_id": "nvr1"})
        assert ch1.status_code == 200, ch1.text
        ch1_body = ch1.json()
        assert ch1_body["nvr_id"] == "nvr1"
        assert ch1_body["nvr_name"] == "一号录像机"
        assert [c["name"] for c in ch1_body["channels"]] == ["一号门", "二号门"]
        assert ch1_body["channels"][0]["channel_id"] == "gb-a"
        assert fake.login_calls[-1][0] == b"192.168.1.50"

        ch2 = test_client.get("/api/dahua/channels", params={"nvr_id": "nvr2"})
        assert ch2.status_code == 200, ch2.text
        ch2_body = ch2.json()
        assert ch2_body["nvr_id"] == "nvr2"
        assert ch2_body["nvr_name"] == "二号录像机"
        assert [c["name"] for c in ch2_body["channels"]] == [
            "成品仓2",
            "3F仓库",
            "半成品仓A区",
        ]
        assert ch2_body["channels"][1]["channel_id"] == "gb-b"
        assert fake.login_calls[-1][0] == b"192.168.1.51"

        params = {
            "channel_id": "gb-b",
            "nvr_id": "nvr2",
            "start": "2026-12-29T04:00:00Z",
            "end": "2026-12-29T04:10:00Z",
        }
        rec = test_client.get("/api/dahua/records", params=params)
        assert rec.status_code == 200, rec.text
        rec_body = rec.json()
        assert rec_body["nvr_id"] == "nvr2"
        assert rec_body["nvr_name"] == "二号录像机"
        assert rec_body["channel"] == 1
        assert rec_body["channel_id"] == "gb-b"
        assert rec_body["count"] == 2
        assert fake.query_calls[-1][:2] == (1002, 1)

        # 每台 NVR 独立通道映射：gb-b 只在 nvr2 中有效
        wrong_nvr = test_client.get(
            "/api/dahua/records",
            params={**params, "nvr_id": "nvr1"},
        )
        assert wrong_nvr.status_code == 400
        assert "DAHUA_NVR_NVR1_CHANNEL_MAP" in wrong_nvr.json()["detail"]

        no_nvr = test_client.get("/api/dahua/records", params=params | {"nvr_id": ""})
        assert no_nvr.status_code == 400
        assert "nvr_id" in no_nvr.json()["detail"]


def test_multi_nvr_download_routes_to_selected_nvr(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = _multi_settings(tmp_path)
    fake = _multi_fake()
    pool = DahuaNetSdkPool(settings, sdk=fake)

    def fake_remux(source, dest, exe, *, timeout_sec=300):
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample_video, target)
        return target

    monkeypatch.setattr("app.pipeline.remux_dav_to_mp4", fake_remux)
    app = create_app(settings, dahua_client=pool)
    with TestClient(app) as test_client:
        no_nvr = test_client.post(
            "/api/dahua/download",
            json={
                "channel_id": "gb-b",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "auto_analyze": False,
            },
        )
        assert no_nvr.status_code == 400
        assert "nvr_id" in no_nvr.json()["detail"]

        wrong = test_client.post(
            "/api/dahua/download",
            json={
                "nvr_id": "nvr1",
                "channel_id": "gb-b",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "auto_analyze": False,
            },
        )
        assert wrong.status_code == 400
        assert "DAHUA_NVR_NVR1_CHANNEL_MAP" in wrong.json()["detail"]

        resp = test_client.post(
            "/api/dahua/download",
            json={
                "nvr_id": "nvr2",
                "channel_id": "gb-b",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "auto_analyze": False,
            },
        )
        assert resp.status_code == 202, resp.text
        task = wait_task(test_client, resp.json()["task_id"])
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["nvr_id"] == "nvr2"
        assert result["nvr_name"] == "二号录像机"
        assert result["channel"] == 1
        assert result["channel_id"] == "gb-b"
        video = test_client.get(f"/api/videos/{result['video_id']}").json()["video"]
        assert video["source"] == "dahua_netsdk"
        assert video["source_ref"]["nvr_id"] == "nvr2"
        assert video["source_ref"]["nvr_name"] == "二号录像机"
        # 下载使用 nvr2 的登录会话（login_id=1002）与通道 1
        assert fake.download_calls[-1][0] == 1002
        assert fake.download_calls[-1][1] == 1
        assert "secret-nvr2-password" not in str(task)


def test_multi_nvr_activity_scan_uses_nvr_id_and_mapping(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = _multi_settings(tmp_path)
    fake = _multi_fake()

    def fake_remux(source, dest, exe, *, timeout_sec=300):
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample_video, target)
        return target

    monkeypatch.setattr("app.activity.remux_dav_to_mp4", fake_remux)
    app = create_app(
        settings,
        dahua_client=DahuaNetSdkPool(settings, sdk=fake),
        detector_factory=lambda _options: FakePersonDetector(),
    )
    with TestClient(app) as test_client:
        resp = test_client.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-b",
                "nvr_id": "nvr2",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "source": "auto",
            },
        )
        assert resp.status_code == 202, resp.text
        params = resp.json()["params"]
        assert params["source"] == "dahua"
        assert params["nvr_id"] == "nvr2"
        assert params["dahua_channel"] == 1
        task = wait_task(test_client, resp.json()["task_id"])
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["source"] == "dahua_netsdk"
        assert result["nvr_id"] == "nvr2"
        assert result["channel_name"] == "二号录像机 通道 1"
        assert fake.query_calls[-1][:2] == (1002, 1)
        assert fake.download_calls[-1][0] == 1002
        assert fake.download_calls[-1][1] == 1
        assert "secret-nvr2-password" not in str(task)

        # 多台 NVR 下不带 nvr_id 时按映射自动找到 nvr2（source=auto/dahua 均可）
        found = test_client.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-b",
                "start": "2026-12-29T04:05:00Z",
                "end": "2026-12-29T04:10:00Z",
                "source": "dahua",
            },
        )
        assert found.status_code == 202, found.text
        found_params = found.json()["params"]
        assert found_params["source"] == "dahua"
        assert found_params["nvr_id"] == "nvr2"
        assert found_params["dahua_channel"] == 1
        found_task = wait_task(test_client, found.json()["task_id"])
        assert found_task["status"] == "succeeded", found_task

        # 未映射任何 NVR 且显式 source=dahua 返回 400
        unknown = test_client.post(
            "/api/activity/scans",
            json={
                "channel_id": "gb-unknown",
                "start": "2026-12-29T04:10:00Z",
                "end": "2026-12-29T04:15:00Z",
                "source": "dahua",
            },
        )
        assert unknown.status_code == 400
        assert "CHANNEL_MAP" in unknown.json()["detail"]
