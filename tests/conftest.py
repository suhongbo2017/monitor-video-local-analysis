from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402

_ENV_KEYS = (
    "APP_HOST",
    "APP_PORT",
    "DATA_DIR",
    "IMPORT_ALLOWED_ROOTS",
    "FRAME_FPS",
    "FRAME_MAX_WIDTH",
    "MAX_FRAMES",
    "CONFIDENCE_THRESHOLD",
    "IOU_THRESHOLD",
    "MODEL_INPUT_SIZE",
    "MAX_UPLOAD_MB",
    "FFMPEG_EXTRACT_TIMEOUT_SEC",
    "TASK_WORKERS",
    "VIDEO_STORAGE_MAX_MB",
    "MODEL_DIR",
    "MODEL_PATH",
    "MODEL_URL",
    "MODEL_SHA256",
    "AUTO_DOWNLOAD_MODEL",
    "ORT_INTRA_OP_THREADS",
    "FFMPEG_BINARY",
    "MIBEENVR_BASE_URL",
    "MIBEENVR_USERNAME",
    "MIBEENVR_PASSWORD",
    "MIBEENVR_TIMEOUT_SEC",
    "MIBEENVR_DOWNLOAD_TIMEOUT_SEC",
    "MIBEENVR_RECORD_SECONDS",
    "MIBEENVR_MAX_RECORD_SECONDS",
    "MIBEENVR_RECORDING_WAIT_SEC",
    "MIBEENVR_POLL_INTERVAL_SEC",
    "MIBEENVR_HISTORY_TIMEOUT_SEC",
    "MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC",
    "MIBEENVR_HISTORY_TIMEOUT_MAX_SEC",
    "MIBEENVR_HISTORY_MAX_FETCH_SEC",
    "ACTIVITY_CHUNK_SEC",
    "MIBEENVR_TUNNEL_ENABLED",
    "MIBEENVR_TUNNEL_HOST",
    "MIBEENVR_TUNNEL_USER",
    "MIBEENVR_TUNNEL_LOCAL_PORT",
    "MIBEENVR_TUNNEL_REMOTE_PORT",
    "MIBEENVR_TUNNEL_SSH_BINARY",
    "MIBEENVR_REMOTE_STORAGE_DIR",
)


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def build_settings(tmp_path: Path, **extra: Any) -> Settings:
    """测试用隔离配置：临时数据目录、不联网下载模型、默认不配置 MiBeeNvr 凭据。"""
    data_dir = Path(extra.pop("DATA_DIR", tmp_path / "data"))
    overrides: dict[str, Any] = {
        "DATA_DIR": str(data_dir),
        "IMPORT_ALLOWED_ROOTS": [str(data_dir / "imports")],
        "MODEL_DIR": str(tmp_path / "models"),
        "MODEL_SHA256": "",
        "AUTO_DOWNLOAD_MODEL": False,
        "MIBEENVR_BASE_URL": "http://127.0.0.1:19090",
        "MIBEENVR_USERNAME": "",
        "MIBEENVR_PASSWORD": "",
        "MIBEENVR_TIMEOUT_SEC": 10,
        "MIBEENVR_DOWNLOAD_TIMEOUT_SEC": 30,
        "MIBEENVR_RECORD_SECONDS": 30,
        "MIBEENVR_MAX_RECORD_SECONDS": 300,
        "MIBEENVR_RECORDING_WAIT_SEC": 5,
        "MIBEENVR_POLL_INTERVAL_SEC": 1.0,
        "MIBEENVR_HISTORY_TIMEOUT_SEC": 0,
        "MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC": 30,
        "MIBEENVR_HISTORY_TIMEOUT_MAX_SEC": 1800,
        "MIBEENVR_HISTORY_MAX_FETCH_SEC": 120,
        "ACTIVITY_CHUNK_SEC": 300,
        "MIBEENVR_TUNNEL_ENABLED": False,
        "MIBEENVR_REMOTE_STORAGE_DIR": "/var/lib/mibee-nvr",
        "TASK_WORKERS": 1,
        "VIDEO_STORAGE_MAX_MB": 1024,
        "MAX_UPLOAD_MB": 20,
        "FRAME_FPS": 1.0,
        "MAX_FRAMES": 100,
        "CONFIDENCE_THRESHOLD": 0.35,
        "IOU_THRESHOLD": 0.45,
        "MODEL_INPUT_SIZE": 640,
        "ORT_INTRA_OP_THREADS": 1,
    }
    for key, value in extra.items():
        overrides[key] = value
    return Settings.from_env(
        project_root=tmp_path,
        env_file=tmp_path / "missing.env",
        overrides=overrides,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return build_settings(tmp_path)


def _get_ffmpeg_exe() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """用 ffmpeg lavfi 生成 3 秒 320x240@10fps 的测试 MP4（不含真实人物，用于逻辑测试）。"""
    exe = _get_ffmpeg_exe()
    out_dir = tmp_path_factory.mktemp("sample_media")
    out = out_dir / "sample.mp4"
    sources = [
        "testsrc2=size=320x240:rate=10",
        "color=c=steelblue:size=320x240:rate=10",
    ]
    last_error = ""
    for source in sources:
        cmd = [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            source,
            "-t",
            "3",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-movflags",
            "+faststart",
            str(out),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=60)
        if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return out
        last_error = proc.stderr.decode("utf-8", errors="replace")[-300:]
    pytest.fail(f"无法生成测试视频：{last_error}")


def copy_sample(sample_video: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sample_video, dest)
    return dest


class FakeRemoteFiles:
    """测试用 VPS 远端文件表：模拟 SSH 文件存在性校验与兜底删除。"""

    def __init__(self, paths: list[str] | None = None):
        self.paths = set(paths or [])
        self.remove_calls: list[str] = []
        self.exists_calls: list[str] = []
        self.remove_errors: list[str] = []

    def exists(self, path: str) -> bool:
        self.exists_calls.append(path)
        return path in self.paths

    def remove(self, path: str) -> None:
        self.remove_calls.append(path)
        if self.remove_errors:
            raise RuntimeError(self.remove_errors.pop(0))
        self.paths.discard(path)

    def existing_many(self, paths: list[str]) -> list[str]:
        return [path for path in paths if path in self.paths]

    def remove_many(self, paths: list[str]) -> None:
        for path in paths:
            self.remove(path)


@pytest.fixture
def wait_task() -> Callable[..., dict[str, Any]]:
    def _wait(client, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: dict[str, Any] | None = None
        while time.time() < deadline:
            resp = client.get(f"/api/tasks/{task_id}")
            assert resp.status_code == 200, resp.text
            last = resp.json()
            if last["status"] in {"succeeded", "failed", "cancelled"}:
                return last
            time.sleep(0.05)
        raise AssertionError(f"任务超时未结束：{task_id}，最后状态：{last}")

    return _wait
