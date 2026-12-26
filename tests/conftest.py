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
    "MODEL_DIR",
    "MODEL_PATH",
    "MODEL_URL",
    "MODEL_SHA256",
    "AUTO_DOWNLOAD_MODEL",
    "ORT_INTRA_OP_THREADS",
    "FFMPEG_BINARY",
    "IMOU_APP_ID",
    "IMOU_APP_SECRET",
    "IMOU_API_BASE",
    "IMOU_HTTP_TIMEOUT_SEC",
    "IMOU_TOKEN_REFRESH_MARGIN_SEC",
    "CLOUD_QUERY_PAGE_SIZE",
    "CLOUD_QUERY_MAX_PAGES",
    "CLOUD_MAX_QUERY_DAYS",
    "CLOUD_PULL_MAX_RECORDS",
    "CLOUD_DOWNLOAD_TIMEOUT_SEC",
    "NVR_HOST",
    "NVR_USERNAME",
    "NVR_PASSWORD",
    "NVR_HTTP_PORT",
    "NVR_RTSP_PORT",
    "NVR_DEFAULT_CHANNEL",
    "NVR_TIMEOUT_SEC",
    "NVR_MAX_CLIP_MINUTES",
)


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def build_settings(tmp_path: Path, **extra: Any) -> Settings:
    """测试用隔离配置：临时数据目录、不联网下载模型、默认不配置乐橙凭据。"""
    data_dir = Path(extra.pop("DATA_DIR", tmp_path / "data"))
    overrides: dict[str, Any] = {
        "DATA_DIR": str(data_dir),
        "IMPORT_ALLOWED_ROOTS": [str(data_dir / "imports")],
        "MODEL_DIR": str(tmp_path / "models"),
        "MODEL_SHA256": "",
        "AUTO_DOWNLOAD_MODEL": False,
        "IMOU_APP_ID": "",
        "IMOU_APP_SECRET": "",
        "IMOU_API_BASE": "https://openapi.lechange.cn/openapi",
        "IMOU_HTTP_TIMEOUT_SEC": 10,
        "IMOU_TOKEN_REFRESH_MARGIN_SEC": 300,
        "TASK_WORKERS": 1,
        "MAX_UPLOAD_MB": 20,
        "CLOUD_QUERY_PAGE_SIZE": 50,
        "CLOUD_QUERY_MAX_PAGES": 100,
        "CLOUD_MAX_QUERY_DAYS": 31,
        "CLOUD_PULL_MAX_RECORDS": 3,
        "CLOUD_DOWNLOAD_TIMEOUT_SEC": 30,
        "NVR_HOST": "",
        "NVR_USERNAME": "",
        "NVR_PASSWORD": "",
        "NVR_HTTP_PORT": 80,
        "NVR_RTSP_PORT": 554,
        "NVR_DEFAULT_CHANNEL": 1,
        "NVR_TIMEOUT_SEC": 30,
        "NVR_MAX_CLIP_MINUTES": 30,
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


@pytest.fixture
def wait_task() -> Callable[..., dict[str, Any]]:
    def _wait(client, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: dict[str, Any] | None = None
        while time.time() < deadline:
            resp = client.get(f"/api/tasks/{task_id}")
            assert resp.status_code == 200, resp.text
            last = resp.json()
            if last["status"] in {"succeeded", "failed"}:
                return last
            time.sleep(0.05)
        raise AssertionError(f"任务超时未结束：{task_id}，最后状态：{last}")

    return _wait
