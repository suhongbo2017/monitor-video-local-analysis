from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from app.auth import AuthManager, PBKDF2_ITERATIONS
from app.config import Settings
from app.main import create_app
from app.network import access_config_payload, is_lan_bind, is_loopback_host, save_access_mode, server_urls
from conftest import build_settings


def _remote_client(app):
    return TestClient(app, client=("192.168.110.88", 50123))


def _local_client(app):
    return TestClient(app, client=("127.0.0.1", 50123))


def test_network_helpers_and_settings(tmp_path: Path) -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("::1")
    assert is_loopback_host("localhost")
    assert not is_loopback_host("192.168.1.50")
    assert is_lan_bind("0.0.0.0")
    assert is_lan_bind("192.168.1.50")
    assert not is_lan_bind("127.0.0.1")
    assert not is_lan_bind("localhost")
    urls = server_urls("127.0.0.1", 8000)
    assert urls["mode"] == "local"
    assert urls["urls"] == ["http://127.0.0.1:8000/"]
    lan_urls = server_urls("0.0.0.0", 8123)
    assert lan_urls["mode"] == "lan"
    assert lan_urls["local_url"] == "http://127.0.0.1:8123/"
    assert all(url.endswith(":8123/") for url in lan_urls["lan_urls"])

    settings = build_settings(tmp_path, APP_HOST="0.0.0.0", AUTH_SESSION_TTL_HOURS=24)
    assert settings.auth_session_ttl_hours == 24
    assert is_lan_bind(settings.host)
    payload = access_config_payload(settings)
    assert payload["active_mode"] == "lan"
    assert payload["configured_mode"] == "local"

    try:
        build_settings(tmp_path, AUTH_SESSION_TTL_HOURS=0)
    except Exception as exc:
        assert "AUTH_SESSION_TTL_HOURS" in str(exc)
    else:
        raise AssertionError("AUTH_SESSION_TTL_HOURS=0 应被拒绝")


def test_lan_uninitialized_locks_remote_and_allows_local_setup(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, APP_HOST="0.0.0.0")
    app = create_app(settings)

    with _remote_client(app) as remote:
        status = remote.get("/api/auth/status")
        assert status.status_code == 200
        body = status.json()
        assert body["initialized"] is False
        assert body["lan_mode"] is True
        assert body["loopback"] is False
        assert body["access_granted"] is False
        assert body["locked_reason"] == "setup_on_host_required"
        assert body["can_setup"] is False
        assert remote.get("/api/config").status_code == 403
        assert remote.get("/api/videos?limit=5").status_code == 403
        assert remote.get("/docs").status_code == 403
        assert remote.post("/api/auth/setup", json={"password": "12345678"}).status_code == 403
        login = remote.post("/api/auth/login", json={"password": "12345678"})
        assert login.status_code == 409

    with _local_client(app) as local:
        body = local.get("/api/auth/status").json()
        assert body["access_granted"] is True
        assert body["can_setup"] is True
        assert body["setup_required"] is True
        assert body["local_url"] == "http://127.0.0.1:8000/"
        # 本地还未设置密码时保持可访问，便于首次初始化
        assert local.get("/api/config").status_code == 200
        assert local.get("/").status_code == 200

        short = local.post("/api/auth/setup", json={"password": "short"})
        assert short.status_code == 400
        assert "至少" in short.json()["detail"]
        assert not (settings.data_dir / "auth.json").exists()

        setup = local.post("/api/auth/setup", json={"password": "Admin-pass-2026!"})
        assert setup.status_code == 200
        cookie = setup.headers.get("set-cookie", "")
        assert "monitor_session=" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie.lower() or "samesite=lax" in cookie.lower()
        assert local.get("/api/config").status_code == 200
        again = local.post("/api/auth/setup", json={"password": "Another-pass-1"})
        assert again.status_code == 409

    auth_file = settings.data_dir / "auth.json"
    record = json.loads(auth_file.read_text(encoding="utf-8"))
    assert record["iterations"] == PBKDF2_ITERATIONS
    assert record["version_id"]
    raw = auth_file.read_text(encoding="utf-8")
    assert "Admin-pass-2026!" not in raw
    assert record["salt"] and record["hash"] and record["salt"] != record["hash"]

    # 初始化后，本机未登录同样需要登录；远程可用密码登录
    with _local_client(app) as local_anon:
        assert local_anon.get("/api/config").status_code == 401
        # 健康检查允许本机（供 start.ps1 / 诊断使用）
        assert local_anon.get("/api/health").status_code == 200
        assert local_anon.get("/media/frames/x.jpg").status_code == 401

    with _remote_client(app) as remote:
        assert remote.get("/api/config").status_code == 401
        assert remote.get("/api/health").status_code == 401
        bad = remote.post("/api/auth/login", json={"password": "wrong-password"})
        assert bad.status_code == 401
        ok = remote.post("/api/auth/login", json={"password": "Admin-pass-2026!"})
        assert ok.status_code == 200
        assert remote.get("/api/config").status_code == 200
        assert remote.get("/api/health").status_code == 200


def test_login_rate_limit_logout_and_password_change_invalidate_sessions(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, APP_HOST="0.0.0.0")
    manager = AuthManager(settings)
    manager.set_password("Admin-pass-2026!")
    app = create_app(settings)

    with _remote_client(app) as remote:
        for _ in range(5):
            assert remote.post("/api/auth/login", json={"password": "bad-password"}).status_code == 401
        limited = remote.post("/api/auth/login", json={"password": "Admin-pass-2026!"})
        assert limited.status_code == 429
        assert int(limited.headers.get("Retry-After", "0")) >= 1
        assert "登录失败次数过多" in limited.json()["detail"]

    with TestClient(app, client=("192.168.110.89", 50123)) as other:
        ok = other.post("/api/auth/login", json={"password": "Admin-pass-2026!"})
        assert ok.status_code == 200
        old_cookie = other.cookies.get("monitor_session")
        assert old_cookie
        # 跨站 Origin 被拒绝
        csrf = other.put(
            "/api/network/config",
            json={"mode": "local"},
            headers={"Origin": "http://evil.example"},
        )
        assert csrf.status_code == 403
        assert "跨站" in csrf.json()["detail"]
        # 同源 Origin 允许
        same = other.put(
            "/api/network/config",
            json={"mode": "lan"},
            headers={"Origin": "http://testserver"},
        )
        assert same.status_code == 200

        # 修改密码需要当前密码，且旧会话立即失效
        wrong = other.post(
            "/api/auth/change-password",
            json={"current_password": "bad", "new_password": "New-pass-2026!"},
        )
        assert wrong.status_code == 400
        short = other.post(
            "/api/auth/change-password",
            json={"current_password": "Admin-pass-2026!", "new_password": "123"},
        )
        assert short.status_code == 400
        changed = other.post(
            "/api/auth/change-password",
            json={
                "current_password": "Admin-pass-2026!",
                "new_password": "New-pass-2026!",
            },
        )
        assert changed.status_code == 200
        new_cookie = other.cookies.get("monitor_session")
        assert new_cookie and new_cookie != old_cookie
        assert other.get("/api/config").status_code == 200

        # 旧 Cookie 已因 version_id 变化失效
        stale = _remote_client(app)
        try:
            stale.cookies.set("monitor_session", old_cookie)
            assert stale.get("/api/config").status_code == 401
            assert stale.post("/api/auth/login", json={"password": "Admin-pass-2026!"}).status_code == 401
            assert stale.post("/api/auth/login", json={"password": "New-pass-2026!"}).status_code == 200
        finally:
            stale.close()

        logout = other.post("/api/auth/logout")
        assert logout.status_code == 200
        assert other.get("/api/config").status_code == 401


def test_local_mode_without_password_stays_open_and_reset_script(tmp_path: Path) -> None:
    settings = build_settings(tmp_path)
    app = create_app(settings)
    with _local_client(app) as local:
        body = local.get("/api/auth/status").json()
        assert body["access_granted"] is True
        assert body["lan_mode"] is False
        assert body["can_setup"] is True
        assert local.get("/api/config").status_code == 200

    env_path = tmp_path / "env-does-not-matter.env"
    settings_with_env = build_settings(
        tmp_path,
        APP_HOST="127.0.0.1",
        DATA_DIR=str(tmp_path / "reset-data"),
    )
    # 通过脚本重置密码（stdin 两行），验证只输出状态不泄露密码
    proc = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "scripts" / "reset_admin_password.py"),
            "--data-dir",
            str(settings_with_env.data_dir),
            "--password-stdin",
        ],
        input="Reset-pass-2026!\nReset-pass-2026!\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Reset-pass-2026!" not in proc.stdout
    assert "Reset-pass-2026!" not in proc.stderr
    assert (settings_with_env.data_dir / "auth.json").is_file()
    assert env_path.exists() is False

    app2 = create_app(settings_with_env)
    with _local_client(app2) as local:
        assert local.get("/api/config").status_code == 401
        assert local.post("/api/auth/login", json={"password": "Reset-pass-2026!"}).status_code == 200


def test_network_config_writes_env_atomically_and_preserves_other_keys(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# 用户注释保留\r\n"
        "APP_HOST=127.0.0.1\r\n"
        "APP_PORT=8000\r\n"
        "DAHUA_NVR_HOST=10.0.0.5\r\n"
        "DAHUA_NVR_PASSWORD=\"keep me\"\r\n",
        encoding="utf-8",
    )
    settings = dataclasses.replace(
        build_settings(tmp_path, APP_HOST="127.0.0.1"), env_file=env_file
    )
    manager = AuthManager(settings)
    manager.set_password("Admin-pass-2026!")
    app = create_app(settings)
    with _local_client(app) as client:
        assert client.post("/api/auth/login", json={"password": "Admin-pass-2026!"}).status_code == 200
        invalid = client.put("/api/network/config", json={"mode": "internet"})
        assert invalid.status_code == 400
        saved = client.put("/api/network/config", json={"mode": "lan"})
        assert saved.status_code == 200
        data = saved.json()
        assert data["saved"] is True
        assert data["configured_host"] == "0.0.0.0"
        assert data["configured_mode"] == "lan"
        assert data["active_host"] == "127.0.0.1"
        assert data["restart_required"] is True
        assert data["env_file"] == ".env"

    with env_file.open("r", encoding="utf-8", newline="") as handle:
        content = handle.read()
    assert "# 用户注释保留" in content
    assert "APP_HOST=0.0.0.0" in content
    assert "APP_PORT=8000" in content
    assert "DAHUA_NVR_HOST=10.0.0.5" in content
    assert 'DAHUA_NVR_PASSWORD="keep me"' in content
    assert "\r\n" in content
    reloaded = Settings.from_env(
        project_root=tmp_path,
        env_file=env_file,
        overrides={"AUTO_DOWNLOAD_MODEL": False, "MIBEENVR_TUNNEL_ENABLED": False},
    )
    assert reloaded.host == "0.0.0.0"
    # 直接调用保存 local 模式也会写回 127.0.0.1
    payload = save_access_mode(reloaded, "local")
    assert payload["saved_host"] == "127.0.0.1"
    assert "APP_HOST=127.0.0.1" in env_file.read_text(encoding="utf-8")


def test_two_clients_share_data_and_have_independent_sessions(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, APP_HOST="0.0.0.0")
    app = create_app(settings)
    with _local_client(app) as local:
        assert local.post("/api/auth/setup", json={"password": "Admin-pass-2026!"}).status_code == 200
    c1 = TestClient(app, client=("192.168.110.90", 50001))
    c2 = TestClient(app, client=("192.168.110.91", 50002))
    try:
        assert c1.post("/api/auth/login", json={"password": "Admin-pass-2026!"}).status_code == 200
        assert c2.post("/api/auth/login", json={"password": "Admin-pass-2026!"}).status_code == 200
        token1 = c1.cookies.get("monitor_session")
        token2 = c2.cookies.get("monitor_session")
        assert token1 and token2 and token1 != token2
        # 共享同一套配置/视频库（所有登录用户看到相同服务端数据）
        assert c1.get("/api/config").status_code == 200
        assert c2.get("/api/config").status_code == 200
        assert c1.get("/api/videos?limit=5").json() == c2.get("/api/videos?limit=5").json()
        # 退出一个客户端不影响其它登录会话
        assert c1.post("/api/auth/logout").status_code == 200
        assert c1.get("/api/config").status_code == 401
        assert c2.get("/api/config").status_code == 200
        # WAL 模式用于减少多客户端并发读写锁等待（每个连接都设置 busy_timeout）
        from app.db import Database

        with Database(settings.db_path).connection() as conn:
            assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
            assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) == 30000
    finally:
        c1.close()
        c2.close()


def test_session_scoped_to_app_instance_after_restart(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, APP_HOST="0.0.0.0")
    app1 = create_app(settings)
    with _local_client(app1) as local:
        assert local.post("/api/auth/setup", json={"password": "Admin-pass-2026!"}).status_code == 200
        cookie = local.cookies.get("monitor_session")
        assert cookie
    app2 = create_app(settings)
    with _local_client(app2) as local:
        local.cookies.set("monitor_session", cookie)
        assert local.get("/api/config").status_code == 401
