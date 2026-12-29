from __future__ import annotations

from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient

from app.config import Settings
from app.dahua_netsdk import DahuaNetSdkPool
from app.main import create_app
from conftest import FakeDahuaSdk, build_settings


def _app_with_env(tmp_path: Path):
    settings = build_settings(
        tmp_path,
        DAHUA_NVR_HOST="192.168.1.50",
        DAHUA_NVR_PORT=37777,
        DAHUA_NVR_USERNAME="admin",
        DAHUA_NVR_PASSWORD="legacy-secret",
        DAHUA_NVR_CHANNEL_MAP="gb-a=0",
    )
    env_path = settings.env_file
    env_path.write_text(
        "# 用户注释保留\nAPP_PORT=8000\nDAHUA_NVR_HOST=old-host\nCUSTOM_KEEP=hello\n",
        encoding="utf-8",
    )
    fake = FakeDahuaSdk()
    pool = DahuaNetSdkPool(settings, sdk=fake)
    app = create_app(settings, dahua_client=pool)
    return app, settings, env_path, fake


def test_dahua_config_get_and_save_writes_env_and_hot_reloads(tmp_path: Path):
    app, settings, env_path, fake = _app_with_env(tmp_path)
    with TestClient(app) as test_client:
        got = test_client.get("/api/dahua/config")
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["env_file"] == "missing.env"
        assert len(body["nvrs"]) == 1
        entry = body["nvrs"][0]
        assert entry["nvr_id"] == "default"
        assert entry["legacy"] is True
        assert entry["password_set"] is True
        assert entry["configured"] is True and entry["ready"] is True
        assert "legacy-secret" not in got.text

        payload = {
            "nvrs": [
                {
                    "nvr_id": "default",
                    "name": "主录像机",
                    "host": "192.168.1.60",
                    "port": 37800,
                    "username": "admin2",
                    "password": "",
                    "channel_map": "gb-a=0,gb-b=1",
                    "tz_offset": "+08:00",
                    "stream_type": "sub",
                },
                {
                    "nvr_id": "NVR2",
                    "name": "二号录像机",
                    "host": "192.168.1.51",
                    "port": 37778,
                    "username": "admin2",
                    "password": "new-password-2",
                    "channel_map": "gb-c=2",
                    "tz_offset": "+09:00",
                    "stream_type": "sub",
                },
            ]
        }
        saved = test_client.put("/api/dahua/config", json=payload)
        assert saved.status_code == 200, saved.text
        result = saved.json()
        assert result["saved"] is True
        assert result["env_file"] == "missing.env"
        assert [n["nvr_id"] for n in result["nvrs"]] == ["default", "nvr2"]
        assert [n["name"] for n in result["nvrs"]] == ["主录像机", "二号录像机"]
        assert result["nvrs"][0]["password_set"] is True
        assert result["nvrs"][1]["password_set"] is True
        assert "legacy-secret" not in saved.text
        assert "new-password-2" not in saved.text

        # .env 保留无关配置/注释，更新旧键，追加索引键，密码原样解析
        text = env_path.read_text(encoding="utf-8")
        assert "# 用户注释保留" in text
        assert "CUSTOM_KEEP=hello" in text
        assert "APP_PORT=8000" in text
        parsed = dotenv_values(env_path)
        assert parsed["DAHUA_NVR_HOST"] == "192.168.1.60"
        assert parsed["DAHUA_NVR_PORT"] == "37800"
        assert parsed["DAHUA_NVR_USERNAME"] == "admin2"
        assert parsed["DAHUA_NVR_PASSWORD"] == "legacy-secret"
        assert parsed["DAHUA_NVR_NAME"] == "主录像机"
        assert parsed["DAHUA_NVR_CHANNEL_MAP"] == "gb-a=0,gb-b=1"
        assert parsed["DAHUA_NVR_STREAM_TYPE"] == "sub"
        assert parsed["DAHUA_NVR_NVR2_HOST"] == "192.168.1.51"
        assert parsed["DAHUA_NVR_NVR2_PORT"] == "37778"
        assert parsed["DAHUA_NVR_NVR2_USERNAME"] == "admin2"
        assert parsed["DAHUA_NVR_NVR2_PASSWORD"] == "new-password-2"
        assert parsed["DAHUA_NVR_NVR2_NAME"] == "二号录像机"
        assert parsed["DAHUA_NVR_NVR2_CHANNEL_MAP"] == "gb-c=2"
        assert parsed["DAHUA_NVR_NVR2_TZ_OFFSET"] == "+09:00"
        assert parsed["DAHUA_NVR_NVR2_STREAM_TYPE"] == "sub"
        assert parsed["CUSTOM_KEEP"] == "hello"

        # 保存后立即热加载：无需重启即可使用新配置访问新 NVR
        status = test_client.get("/api/dahua/status").json()
        assert [n["nvr_id"] for n in status["nvrs"]] == ["default", "nvr2"]
        assert [n["nvr_name"] for n in status["nvrs"]] == ["主录像机", "二号录像机"]
        ch = test_client.get("/api/dahua/channels", params={"nvr_id": "nvr2"})
        assert ch.status_code == 200, ch.text
        assert ch.json()["nvr_id"] == "nvr2"
        assert fake.login_calls[-1][0:3] == (
            b"192.168.1.51",
            37778,
            b"admin2",
        )
        assert fake.login_calls[-1][3] == b"new-password-2"
        assert "new-password-2" not in test_client.get("/api/dahua/status").text
        # /api/config 也返回新状态
        cfg = test_client.get("/api/config").json()
        assert len(cfg["dahua"]["nvrs"]) == 2

        # 重新解析 .env（模拟重启）应得到相同多台配置
        reloaded = Settings.from_env(
            project_root=tmp_path,
            env_file=env_path,
            overrides={
                "DATA_DIR": str(tmp_path / "reload_data"),
                "IMPORT_ALLOWED_ROOTS": [str(tmp_path / "reload_data" / "imports")],
                "MODEL_DIR": str(tmp_path / "models"),
                "MODEL_SHA256": "",
                "AUTO_DOWNLOAD_MODEL": False,
                "MIBEENVR_TUNNEL_ENABLED": False,
            },
        )
        assert [n.id for n in reloaded.dahua_nvr_list] == ["default", "nvr2"]
        assert reloaded.dahua_nvr_list[0].name == "主录像机"
        assert reloaded.dahua_nvr_list[0].password == "legacy-secret"
        assert reloaded.dahua_nvr_list[1].host == "192.168.1.51"
        assert reloaded.dahua_nvr_list[1].password == "new-password-2"
        assert reloaded.dahua_nvr_list[1].tz_offset == "+09:00"


def test_dahua_config_preserves_password_on_edit_and_delete_removes_env_keys(tmp_path: Path):
    app, settings, env_path, fake = _app_with_env(tmp_path)
    with TestClient(app) as test_client:
        first = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "default",
                        "name": "主录像机",
                        "host": "192.168.1.60",
                        "port": 37777,
                        "username": "admin",
                        "password": "",
                        "channel_map": "",
                        "tz_offset": "+08:00",
                        "stream_type": "main",
                    },
                    {
                        "nvr_id": "nvr2",
                        "name": "二号录像机",
                        "host": "192.168.1.51",
                        "port": 37778,
                        "username": "admin2",
                        "password": 'p@ss #1 "x" ${HOME}',
                        "channel_map": "gb-c=2",
                        "tz_offset": "+08:00",
                        "stream_type": "main",
                    },
                ]
            },
        )
        assert first.status_code == 200, first.text
        parsed = dotenv_values(env_path, interpolate=False)
        assert parsed["DAHUA_NVR_NVR2_PASSWORD"] == 'p@ss #1 "x" ${HOME}'

        # 再次编辑 nvr2 时密码留空：保持原密码（含特殊字符引号转义）
        second = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "default",
                        "name": "主录像机",
                        "host": "192.168.1.60",
                        "port": 37777,
                        "username": "admin",
                        "password": "",
                        "channel_map": "",
                        "tz_offset": "+08:00",
                        "stream_type": "main",
                    },
                    {
                        "nvr_id": "nvr2",
                        "name": "二号改名",
                        "host": "192.168.1.52",
                        "port": 37779,
                        "username": "admin3",
                        "password": "",
                        "channel_map": "gb-c=2",
                        "tz_offset": "+08:00",
                        "stream_type": "main",
                    },
                ]
            },
        )
        assert second.status_code == 200, second.text
        parsed = dotenv_values(env_path, interpolate=False)
        assert parsed["DAHUA_NVR_NVR2_PASSWORD"] == 'p@ss #1 "x" ${HOME}'
        assert parsed["DAHUA_NVR_NVR2_NAME"] == "二号改名"
        assert parsed["DAHUA_NVR_NVR2_HOST"] == "192.168.1.52"

        # 移除旧单台 default，仅保留 nvr2；旧 legacy 键从 .env 删除
        third = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "nvr2",
                        "name": "二号改名",
                        "host": "192.168.1.52",
                        "port": 37779,
                        "username": "admin3",
                        "password": "",
                        "channel_map": "gb-c=2",
                        "tz_offset": "+08:00",
                        "stream_type": "main",
                    }
                ]
            },
        )
        assert third.status_code == 200, third.text
        body = third.json()
        assert [n["nvr_id"] for n in body["nvrs"]] == ["nvr2"]
        parsed = dotenv_values(env_path, interpolate=False)
        for key in (
            "DAHUA_NVR_HOST",
            "DAHUA_NVR_PORT",
            "DAHUA_NVR_USERNAME",
            "DAHUA_NVR_PASSWORD",
            "DAHUA_NVR_NAME",
            "DAHUA_NVR_CHANNEL_MAP",
        ):
            assert key not in parsed, key
        assert parsed["DAHUA_NVR_NVR2_HOST"] == "192.168.1.52"
        assert parsed["DAHUA_NVR_NVR2_PASSWORD"] == 'p@ss #1 "x" ${HOME}'
        assert "# 用户注释保留" in env_path.read_text(encoding="utf-8")
        assert "CUSTOM_KEEP=hello" in env_path.read_text(encoding="utf-8")
        # 单台剩余 nvr2 时省略 nvr_id 仍可调用
        no_id = test_client.get("/api/dahua/channels")
        assert no_id.status_code == 200, no_id.text
        assert no_id.json()["nvr_id"] == "nvr2"
        assert fake.login_calls[-1][0] == b"192.168.1.52"


def test_dahua_config_validation_and_write_failure_keep_env_intact(tmp_path: Path):
    app, settings, env_path, fake = _app_with_env(tmp_path)
    before = env_path.read_text(encoding="utf-8")
    with TestClient(app) as test_client:
        # 新增录像机必须填写密码
        resp = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "nvr3",
                        "name": "三号",
                        "host": "192.168.1.53",
                        "port": 37777,
                        "username": "admin",
                        "password": "",
                        "channel_map": "",
                        "tz_offset": "+08:00",
                        "stream_type": "main",
                    }
                ]
            },
        )
        assert resp.status_code == 400
        assert "缺少密码" in resp.json()["detail"]
        assert env_path.read_text(encoding="utf-8") == before

        duplicate = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "nvr1",
                        "host": "192.168.1.60",
                        "username": "admin",
                        "password": "p1",
                    },
                    {
                        "nvr_id": "NVR1",
                        "host": "192.168.1.61",
                        "username": "admin",
                        "password": "p2",
                    },
                ]
            },
        )
        assert duplicate.status_code == 400
        assert "重复" in duplicate.json()["detail"]

        bad_host = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "nvr1",
                        "host": "rtsp://192.168.1.60",
                        "username": "admin",
                        "password": "p1",
                    }
                ]
            },
        )
        assert bad_host.status_code == 400
        assert "主机" in bad_host.json()["detail"]

        bad_map = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "nvr1",
                        "host": "192.168.1.60",
                        "username": "admin",
                        "password": "p1",
                        "channel_map": "bad-token",
                    }
                ]
            },
        )
        assert bad_map.status_code == 400
        assert "DAHUA_NVR_NVR1_CHANNEL_MAP" in bad_map.json()["detail"]

        bad_port = test_client.put(
            "/api/dahua/config",
            json={
                "nvrs": [
                    {
                        "nvr_id": "nvr1",
                        "host": "192.168.1.60",
                        "port": 0,
                        "username": "admin",
                        "password": "p1",
                    }
                ]
            },
        )
        assert bad_port.status_code == 400
        assert "端口" in bad_port.json()["detail"]
        assert env_path.read_text(encoding="utf-8") == before
        assert "p1" not in test_client.get("/api/dahua/config").text
