from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import ConfigError, parse_ui_hidden_views
from app.main import create_app
from conftest import build_settings


def test_ui_hidden_views_defaults_and_parsing(tmp_path: Path) -> None:
    assert parse_ui_hidden_views(None) == ("gb", "nvr", "activity")
    assert parse_ui_hidden_views("") == ()
    assert parse_ui_hidden_views(" gb, activity ; nvr ") == ("gb", "activity", "nvr")
    try:
        parse_ui_hidden_views("gb,overview")
    except ConfigError as exc:
        assert "overview" in str(exc) or "不支持的模块" in str(exc)
    else:
        raise AssertionError("隐藏 overview 应被拒绝")
    try:
        parse_ui_hidden_views("unknown")
    except ConfigError as exc:
        assert "UI_HIDDEN_VIEWS" in str(exc)
    else:
        raise AssertionError("未知模块应被拒绝")

    defaults = build_settings(tmp_path, MIBEENVR_TUNNEL_ENABLED="auto")
    assert defaults.ui_hidden_views == ("gb", "nvr", "activity")
    assert defaults.mibeenvr_tunnel_enabled is False

    restored = build_settings(
        tmp_path, UI_HIDDEN_VIEWS="", MIBEENVR_TUNNEL_ENABLED="auto"
    )
    assert restored.ui_hidden_views == ()
    assert restored.mibeenvr_tunnel_enabled is True

    forced_on = build_settings(tmp_path, MIBEENVR_TUNNEL_ENABLED=True)
    assert forced_on.mibeenvr_tunnel_enabled is True
    forced_off = build_settings(
        tmp_path, UI_HIDDEN_VIEWS="", MIBEENVR_TUNNEL_ENABLED=False
    )
    assert forced_off.mibeenvr_tunnel_enabled is False


def test_ui_convergence_api_and_index_injection(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, MIBEENVR_TUNNEL_ENABLED="auto")
    app = create_app(settings)
    client = TestClient(app)
    html = client.get("/").text
    assert 'window.__UI_HIDDEN_VIEWS__ = ["gb", "nvr", "activity"];' in html
    cfg = client.get("/api/config").json()
    assert cfg["ui"]["hidden_views"] == ["gb", "nvr", "activity"]
    assert app.state.tunnel is None

    restored = build_settings(
        tmp_path, UI_HIDDEN_VIEWS="", MIBEENVR_TUNNEL_ENABLED="auto"
    )
    app2 = create_app(restored)
    html2 = TestClient(app2).get("/").text
    assert "window.__UI_HIDDEN_VIEWS__ = [];" in html2
    assert TestClient(app2).get("/api/config").json()["ui"]["hidden_views"] == []
    assert app2.state.tunnel is not None
