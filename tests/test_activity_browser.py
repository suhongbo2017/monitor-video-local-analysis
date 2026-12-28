from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "browser_activity.mjs"
BASE_URL = os.environ.get("FRONTEND_E2E_URL", "http://127.0.0.1:8000").rstrip("/")

_CHROME_CANDIDATES = (
    os.environ.get("CHROME_PATH"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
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


@pytest.mark.skipif(
    os.environ.get("ACTIVITY_E2E") != "1",
    reason="真实活动索引/播放/下载浏览器回归需设置 ACTIVITY_E2E=1 及 ACTIVITY_CHANNEL/START/END（会访问 VPS MiBeeNvr）",
)
def test_activity_browser_real_e2e(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("未安装 Node.js，无法运行浏览器回归脚本")
    if not _chrome_path():
        pytest.skip("未找到 Chrome/Edge，可设置 CHROME_PATH 后重跑")
    channel = os.environ.get("ACTIVITY_CHANNEL", "34020000001310000001")
    start = os.environ.get("ACTIVITY_START", "2026-12-28T03:02:59Z")
    end = os.environ.get("ACTIVITY_END", "2026-12-28T03:03:19Z")
    screenshot = Path(
        os.environ.get("ACTIVITY_SCREENSHOT", str(tmp_path / "activity-e2e.png"))
    )
    try:
        health = httpx.get(f"{BASE_URL}/api/health", timeout=5.0)
        health.raise_for_status()
    except httpx.HTTPError as exc:
        pytest.skip(f"本地服务未运行：{BASE_URL}：{exc}")

    proc = subprocess.run(
        [node, str(SCRIPT), BASE_URL, channel, start, end, str(screenshot)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    assert proc.returncode == 0, f"browser_activity 失败：\n{proc.stdout}\n{proc.stderr}"
    report = json.loads(proc.stdout)
    assert report["ok"] is True, report.get("failures")
    assert report["consoleErrors"] == []
    assert report["pageErrors"] == []
    assert report["logErrors"] == []
    assert report["segments"]["rowCount"] >= 1
    assert Path(report["screenshots"][0]).is_file()
    assert report["downloadResult"]["linkVisible"] is True
