from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "browser_smoke.mjs"
BASE_URL = os.environ.get("FRONTEND_E2E_URL", "http://127.0.0.1:8000").rstrip("/")

_CHROME_CANDIDATES = (
    os.environ.get("CHROME_PATH"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


def _chrome_path() -> str | None:
    for candidate in _CHROME_CANDIDATES:
        if candidate and Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _service_locked_without_session() -> tuple[bool, str]:
    """读取公开认证状态，判断服务是否要求登录而当前无会话（不涉及任何密码）。"""
    try:
        resp = httpx.get(f"{BASE_URL}/api/auth/status", timeout=2.0)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return False, ""
    if not isinstance(data, dict):
        return False, ""
    granted = bool(data.get("authenticated") or data.get("access_granted"))
    return (not granted), str(data.get("locked_reason") or "")


def test_frontend_browser_smoke(tmp_path: Path) -> None:
    """真实 headless Chrome：验证默认收敛 8 模块（含通道预览，隐藏国标录制/NVR 录像/活动回放）、视频库重命名/删除真实接口与 409/500/网络/404 错误提示、刷新后列表与存储一致、大华直连页面流程、结果筛选分页抽屉、菜单视口、移动端无溢出、无外部请求与无未预期的 JS/资源错误。服务启用管理员密码时，设置环境变量 MONITOR_ADMIN_PASSWORD 后 Node/Chrome 会自动登录；未设置且服务要求登录时明确 skip。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("未安装 Node.js，无法运行浏览器回归脚本")
    if not _chrome_path():
        pytest.skip("未找到 Chrome/Edge，可设置 CHROME_PATH 后重跑")

    try:
        health = httpx.get(f"{BASE_URL}/api/health", timeout=2.0)
        health.raise_for_status()
    except httpx.HTTPError as exc:
        pytest.skip(f"本地服务未运行：{BASE_URL}（先执行 python -m app）：{exc}")

    locked, reason = _service_locked_without_session()
    if locked and not os.environ.get("MONITOR_ADMIN_PASSWORD"):
        pytest.skip(
            f"服务 {BASE_URL} 需要管理员登录/授权（locked_reason={reason or 'login_required'}），"
            "未设置 MONITOR_ADMIN_PASSWORD，跳过真实浏览器回归；设置该环境变量后重跑 "
            "`pytest -q tests/test_frontend_browser.py`，或使用隔离无密码服务并设置 FRONTEND_E2E_URL"
        )

    screenshot = Path(os.environ.get("PAGE_SCREENSHOT", str(tmp_path / "page-after.png")))
    proc = subprocess.run(
        [node, str(SCRIPT), BASE_URL, str(screenshot)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    assert proc.returncode == 0, f"browser_smoke 失败：\n{proc.stdout}\n{proc.stderr}"
    report = json.loads(proc.stdout)
    assert report["ok"] is True, report.get("failures")
    assert report["consoleErrors"] == []
    assert report["pageErrors"] == []
    # 错误场景回归会故意触发 Mock 的 409/500/502/404/断网；仅允许这些预期失败 URL 的资源日志
    assert report["unexpectedLogErrors"] == [], report["unexpectedLogErrors"]
    assert report["nvrFlow"]["mode"] in {"mock", "hidden"}, report.get("nvrFlow")
    if report["nvrFlow"]["mode"] == "mock":
        assert "SSH 隧道" in report["nvrFlow"]["queryErrorText"]
        assert "NVR 历史录像回放完成" in report["nvrFlow"]["doneText"]
        assert report["nvrFlow"]["payload"]["mode"] == "playback"
        assert report["nvrFlow"]["payload"]["auto_analyze"] is False
    else:
        assert set(report["nvrFlow"]["hiddenViews"]) >= {"gb", "nvr", "activity"}
    assert Path(report["screenshot"]).is_file()
