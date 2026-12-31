from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from fastapi.testclient import TestClient

from app.dahua_config_store import save_dahua_channel_map
from app.dahua_netsdk import (
    DahuaNetSdkPool,
    mapping_view,
    match_channel_mapping,
    normalize_channel_name,
)
from app.main import create_app
from conftest import FakeDahuaSdk, build_settings

GB_DEVICE = "34020000001180000001"


class FakeMiBee:
    def __init__(self, channels: list[dict[str, Any]]) -> None:
        self.devices = [
            {"id": GB_DEVICE, "name": "NVR", "status": "online", "camera_id": f"gb-{GB_DEVICE}"}
        ]
        self._channels = channels

    def list_devices(self) -> list[dict[str, Any]]:
        return list(self.devices)

    def close(self) -> None:
        pass

    def list_channels(self, device_id: str) -> list[dict[str, Any]]:
        rows = [
            {
                "id": GB_DEVICE,
                "name": "",
                "device_id": GB_DEVICE,
                "camera_id": f"gb-{GB_DEVICE}",
                "status": "idle",
            }
        ]
        for item in self._channels:
            rows.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "device_id": device_id,
                    "camera_id": f"gb-{item['id']}",
                    "status": "idle",
                }
            )
        return rows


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
            2.0,
        )


def _gb_channels() -> list[dict[str, Any]]:
    return [
        {"id": "ch-001", "name": "成品仓2"},
        {"id": "ch-002", "name": "3F仓库"},
        {"id": "ch-003", "name": "3F仓库"},
        {"id": "ch-004", "name": "Ϳͷ5F"},
        {"id": "ch-065", "name": "GB_Chn_065"},
    ]


def _nvr_channels() -> list[dict[str, Any]]:
    return [
        {"channel": 0, "name": "成品仓2"},
        {"channel": 1, "name": "3F仓库"},
        {"channel": 2, "name": "3F仓库"},
        {"channel": 3, "name": "IPC"},
        {"channel": 4, "name": "涂头5F"},
    ]


def _nvr_sdk() -> FakeDahuaSdk:
    fake = FakeDahuaSdk(channel_count=5)
    fake.channel_titles = ["成品仓2", "3F仓库", "3F仓库", "IPC", "涂头5F"]
    return fake


def test_normalize_channel_name_and_match_by_name_order() -> None:
    assert normalize_channel_name("  成品 仓2 ") == "成品仓2"
    assert normalize_channel_name("Ϳͷ5F") == "涂头5F"
    assert normalize_channel_name("") == ""

    result = match_channel_mapping(_gb_channels(), _nvr_channels())
    assert result["channel_map"] == {
        "ch-001": 0,
        "ch-002": 1,
        "ch-003": 2,
        "ch-004": 4,
    }
    assert result["channel_map_text"] == "ch-001=0,ch-002=1,ch-003=2,ch-004=4"
    assert result["counts"]["gb_total"] == 5
    assert result["counts"]["gb_mapped"] == 4
    assert result["counts"]["gb_unmapped"] == 1
    assert result["counts"]["added_by_name"] == 4
    assert result["unmatched_gb"] == [{"channel_id": "ch-065", "name": "GB_Chn_065"}]
    dup = {item["name"]: item for item in result["duplicate_names"]}
    assert dup["3F仓库"]["gb_count"] == 2
    assert dup["3F仓库"]["nvr_count"] == 2
    assert dup["3F仓库"]["matched"] == 2
    assert any("GB_Chn_065" in text for text in result["warnings"])
    # 未映射的 GB 通道不会猜测到不同名 NVR 通道
    nvr_rows = {row["channel"]: row for row in result["nvr_channels"]}
    assert nvr_rows[3]["mapped_channel_id"] is None
    assert nvr_rows[0]["mapped_channel_id"] == "ch-001"

    # 保留已有有效映射；其余再按名称顺序补齐
    kept = match_channel_mapping(
        _gb_channels(), _nvr_channels(), existing_map={"ch-002": 2}
    )
    assert kept["counts"]["kept_existing"] == 1
    assert kept["channel_map"]["ch-002"] == 2
    assert kept["channel_map"]["ch-001"] == 0
    # 剩余同名 GB 通道对齐到剩余 NVR 通道（ch-003 -> 通道 1）
    assert kept["channel_map"]["ch-003"] == 1
    assert all(
        item.get("match_source") == "existing"
        for item in kept["gb_channels"]
        if item["channel_id"] == "ch-002"
    )
    assert all(
        item.get("match_source") == "name"
        for item in kept["gb_channels"]
        if item["channel_id"] == "ch-003"
    )

    # 视图仅反映实际映射
    view = mapping_view(_gb_channels(), _nvr_channels(), {"ch-001": 0})
    assert view["counts"]["gb_mapped"] == 1
    assert view["counts"]["gb_unmapped"] == 4
    row = next(item for item in view["gb_channels"] if item["channel_id"] == "ch-001")
    assert row["nvr_channel_name"] == "成品仓2"
    assert row["status"] == "mapped"


def test_save_channel_map_writes_env_and_preserves_other_lines(tmp_path: Path) -> None:
    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="secret-password",
        DAHUA_NVR_CHANNEL_MAP="ch-old=0",
    )
    env_path = settings.env_file
    env_path.write_text(
        "# 用户注释\nAPP_PORT=8000\nDAHUA_NVR_HOST=192.168.1.50\nDAHUA_NVR_CHANNEL_MAP=\"ch-old=0\"\nCUSTOM_KEEP=1\n",
        encoding="utf-8",
    )
    new_settings = save_dahua_channel_map(settings, "default", "ch-001=0,ch-002=1")
    assert new_settings.dahua_nvr_list[0].channel_map == "ch-001=0,ch-002=1"
    assert settings.dahua_nvr_list[0].channel_map == "ch-old=0"
    parsed = dotenv_values(env_path)
    assert parsed["DAHUA_NVR_CHANNEL_MAP"] == "ch-001=0,ch-002=1"
    assert parsed["DAHUA_NVR_HOST"] == "192.168.1.50"
    assert parsed["CUSTOM_KEEP"] == "1"
    assert "# 用户注释" in env_path.read_text(encoding="utf-8")
    assert "secret-password" not in new_settings.dahua_nvr_list[0].__repr__()
    assert "secret-password" not in str(new_settings.dahua_nvr_list[0].missing_environment())


def test_mapping_api_auto_edit_hot_reload_and_scan_uses_mapping(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="dahua-secret-password",
        DAHUA_NVR_CHANNEL_MAP="",
    )
    settings.env_file.write_text(
        "APP_PORT=8000\nDAHUA_NVR_HOST=192.168.1.50\nDAHUA_NVR_CHANNEL_MAP=\n",
        encoding="utf-8",
    )
    fake = _nvr_sdk()
    mibee = FakeMiBee(_gb_channels())
    pool = DahuaNetSdkPool(settings, sdk=fake)

    def fake_remux(source, dest, exe, *, timeout_sec=300):
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sample_video, target)
        return target

    monkeypatch.setattr("app.activity.remux_dav_to_mp4", fake_remux)
    app = create_app(
        settings,
        dahua_client=pool,
        mibee_client=mibee,
        detector_factory=lambda _options: FakePersonDetector(),
    )
    with TestClient(app) as client:
        view = client.get("/api/dahua/mappings", params={"nvr_id": "default"})
        assert view.status_code == 200, view.text
        body = view.json()
        assert body["counts"]["gb_total"] == 5
        assert body["counts"]["gb_mapped"] == 0
        assert body["channel_map_env"] == "DAHUA_NVR_CHANNEL_MAP"
        assert "dahua-secret-password" not in view.text

        auto = client.post("/api/dahua/mappings/auto", json={"nvr_id": "default"})
        assert auto.status_code == 200, auto.text
        auto_body = auto.json()
        assert auto_body["saved"] is True
        assert auto_body["channel_map"] == {
            "ch-001": 0,
            "ch-002": 1,
            "ch-003": 2,
            "ch-004": 4,
        }
        assert auto_body["counts"]["gb_mapped"] == 4
        assert "dahua-secret-password" not in auto.text
        parsed = dotenv_values(settings.env_file)
        assert parsed["DAHUA_NVR_CHANNEL_MAP"] == "ch-001=0,ch-002=1,ch-003=2,ch-004=4"

        # 热加载：无需重启，status 与映射视图立即反映新映射
        status = client.get("/api/dahua/status").json()
        assert status["channel_map"] == {
            "ch-001": 0,
            "ch-002": 1,
            "ch-003": 2,
            "ch-004": 4,
        }
        view2 = client.get("/api/dahua/mappings").json()
        assert view2["counts"]["gb_mapped"] == 4
        mapped_row = next(
            item for item in view2["gb_channels"] if item["channel_id"] == "ch-004"
        )
        assert mapped_row["mapped_channel"] == 4
        assert mapped_row["nvr_channel_name"] == "涂头5F"

        # 手动编辑保存
        edited = client.put(
            "/api/dahua/mappings",
            json={"nvr_id": "default", "channel_map": "ch-001=0,ch-002=1,ch-004=3"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["saved"] is True
        assert edited.json()["channel_map"] == {"ch-001": 0, "ch-002": 1, "ch-004": 3}
        assert dotenv_values(settings.env_file)["DAHUA_NVR_CHANNEL_MAP"] == (
            "ch-001=0,ch-002=1,ch-004=3"
        )
        # 重复映射同一 NVR 通道被拒绝
        dup = client.put(
            "/api/dahua/mappings",
            json={"nvr_id": "default", "channel_map": "ch-001=0,ch-002=0"},
        )
        assert dup.status_code == 400
        assert "重复" in dup.json()["detail"]

        # auto 扫描走直连：使用刚保存的映射（ch-004 -> NVR 通道 3）
        resp = client.post(
            "/api/activity/scans",
            json={
                "channel_id": "ch-004",
                "start": "2026-12-29T04:00:00Z",
                "end": "2026-12-29T04:05:00Z",
                "source": "auto",
            },
        )
        assert resp.status_code == 202, resp.text
        params = resp.json()["params"]
        assert params["source"] == "dahua"
        assert params["dahua_channel"] == 3
        task = wait_task(client, resp.json()["task_id"])
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["source"] == "dahua_netsdk"
        timing = result["chunk_timings"][0]
        for key in ("remux_sec", "extract_sec", "detect_sec", "merge_sec", "post_sec"):
            assert key in timing
        assert fake.query_calls[-1][:2] == (1001, 3)

        # 显式 nvr_id + dahua_channel 可选未映射通道
        fake.query_result = []
        explicit = client.post(
            "/api/activity/scans",
            json={
                "channel_id": "ch-065",
                "nvr_id": "default",
                "dahua_channel": 4,
                "start": "2026-12-29T05:00:00Z",
                "end": "2026-12-29T05:01:00Z",
                "source": "dahua",
            },
        )
        assert explicit.status_code == 202, explicit.text
        explicit_params = explicit.json()["params"]
        assert explicit_params["nvr_id"] == "default"
        assert explicit_params["dahua_channel"] == 4
        explicit_task = wait_task(client, explicit.json()["task_id"])
        assert explicit_task["status"] == "succeeded", explicit_task
        assert fake.query_calls[-1][:2] == (1001, 4)
