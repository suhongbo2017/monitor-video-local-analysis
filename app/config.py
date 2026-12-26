"""应用配置：只从环境变量与项目根目录 .env 读取。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL_URL = (
    "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
)
DEFAULT_MODEL_SHA256 = (
    "634279b40c07c6391472c51ad45b81ebc48706a9a1fe72dd3396322acd0c053b"
)
ALLOWED_MODEL_INPUT_SIZES = frozenset({320, 416, 512, 640})


class ConfigError(ValueError):
    """环境变量配置错误。"""


def _env_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise ConfigError(f"环境变量 {key} 必须是整数，当前值无法解析") from exc


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(str(raw).strip())
    except ValueError as exc:
        raise ConfigError(f"环境变量 {key} 必须是数字，当前值无法解析") from exc


def _env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    value = str(raw).strip().lower()
    if value in {"1", "true", "yes", "on", "y"}:
        return True
    if value in {"0", "false", "no", "off", "n"}:
        return False
    raise ConfigError(f"环境变量 {key} 必须是 true/false")


def _resolve_path(root: Path, value: str | Path) -> Path:
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


@dataclass(frozen=True)
class Settings:
    project_root: Path
    data_dir: Path
    import_allowed_roots: tuple[Path, ...]

    host: str = "127.0.0.1"
    port: int = 8000

    frame_fps: float = 1.0
    frame_max_width: int = 1280
    max_frames: int = 1800
    confidence_threshold: float = 0.35
    iou_threshold: float = 0.45
    model_input_size: int = 640
    max_upload_bytes: int = 500 * 1024 * 1024
    ffmpeg_extract_timeout_sec: int = 300
    task_workers: int = 2

    model_dir: Path = PROJECT_ROOT / ".cache" / "models"
    model_path: Path = PROJECT_ROOT / ".cache" / "models" / "yolo11n.onnx"
    model_url: str = DEFAULT_MODEL_URL
    model_sha256: str = DEFAULT_MODEL_SHA256
    auto_download_model: bool = True
    ort_intra_op_threads: int = 4
    ffmpeg_binary: str = ""

    imou_app_id: str = ""
    imou_app_secret: str = ""
    imou_api_base: str = "https://openapi.lechange.cn/openapi"
    imou_http_timeout_sec: int = 30
    imou_token_refresh_margin_sec: int = 300
    cloud_query_page_size: int = 50
    cloud_query_max_pages: int = 100
    cloud_max_query_days: int = 31
    cloud_pull_max_records: int = 3
    cloud_download_timeout_sec: int = 600

    nvr_host: str = ""
    nvr_username: str = ""
    nvr_password: str = field(default="", repr=False)
    nvr_http_port: int = 80
    nvr_rtsp_port: int = 554
    nvr_default_channel: int = 1
    nvr_timeout_sec: int = 30
    nvr_max_clip_minutes: int = 30

    def __post_init__(self) -> None:
        if not (0.05 <= self.frame_fps <= 10.0):
            raise ConfigError("FRAME_FPS 必须在 0.05 到 10 之间")
        if self.frame_max_width < 160:
            raise ConfigError("FRAME_MAX_WIDTH 必须不小于 160")
        if not (1 <= self.max_frames <= 10000):
            raise ConfigError("MAX_FRAMES 必须在 1 到 10000 之间")
        if not (0.0 < self.confidence_threshold <= 1.0):
            raise ConfigError("CONFIDENCE_THRESHOLD 必须在 (0, 1] 之间")
        if not (0.0 < self.iou_threshold <= 1.0):
            raise ConfigError("IOU_THRESHOLD 必须在 (0, 1] 之间")
        if self.model_input_size not in ALLOWED_MODEL_INPUT_SIZES:
            raise ConfigError(
                "MODEL_INPUT_SIZE 仅支持 320 / 416 / 512 / 640"
            )
        if self.max_upload_bytes < 1:
            raise ConfigError("MAX_UPLOAD_MB 必须大于 0")
        if self.task_workers < 1 or self.task_workers > 16:
            raise ConfigError("TASK_WORKERS 必须在 1 到 16 之间")
        if self.ort_intra_op_threads < 0:
            raise ConfigError("ORT_INTRA_OP_THREADS 不能为负数")
        if not (1 <= self.cloud_query_page_size <= 100):
            raise ConfigError("CLOUD_QUERY_PAGE_SIZE 必须在 1 到 100 之间")
        if not (1 <= self.cloud_pull_max_records <= 20):
            raise ConfigError("CLOUD_PULL_MAX_RECORDS 必须在 1 到 20 之间")
        if not (1 <= self.cloud_max_query_days <= 366):
            raise ConfigError("CLOUD_MAX_QUERY_DAYS 必须在 1 到 366 之间")
        if self.nvr_host and (
            "://" in self.nvr_host
            or "/" in self.nvr_host
            or "\\" in self.nvr_host
            or any(ch.isspace() for ch in self.nvr_host)
        ):
            raise ConfigError(
                "NVR_HOST 只填写 NVR 的局域网 IP 或主机名（不要包含 rtsp://、用户名密码或路径）"
            )
        if not (1 <= self.nvr_http_port <= 65535):
            raise ConfigError("NVR_HTTP_PORT 必须在 1 到 65535 之间")
        if not (1 <= self.nvr_rtsp_port <= 65535):
            raise ConfigError("NVR_RTSP_PORT 必须在 1 到 65535 之间")
        if not (1 <= self.nvr_default_channel <= 256):
            raise ConfigError("NVR_DEFAULT_CHANNEL 必须在 1 到 256 之间")
        if not (1 <= self.nvr_timeout_sec <= 3600):
            raise ConfigError("NVR_TIMEOUT_SEC 必须在 1 到 3600 之间")
        if not (1 <= self.nvr_max_clip_minutes <= 1440):
            raise ConfigError("NVR_MAX_CLIP_MINUTES 必须在 1 到 1440 之间")
        if not (1 <= self.port <= 65535):
            raise ConfigError("APP_PORT 必须在 1 到 65535 之间")
        if not self.import_allowed_roots:
            raise ConfigError("IMPORT_ALLOWED_ROOTS 至少需要配置一个目录")

    @property
    def videos_dir(self) -> Path:
        return self.data_dir / "videos"

    @property
    def frames_dir(self) -> Path:
        return self.data_dir / "frames"

    @property
    def annotated_dir(self) -> Path:
        return self.data_dir / "annotated"

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    @property
    def imports_dir(self) -> Path:
        return self.data_dir / "imports"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def imou_configured(self) -> bool:
        return bool(self.imou_app_id and self.imou_app_secret)

    def missing_imou_env(self) -> list[str]:
        missing: list[str] = []
        if not self.imou_app_id:
            missing.append("IMOU_APP_ID")
        if not self.imou_app_secret:
            missing.append("IMOU_APP_SECRET")
        return missing

    @property
    def nvr_configured(self) -> bool:
        return bool(self.nvr_host and self.nvr_username and self.nvr_password)

    def missing_nvr_env(self) -> list[str]:
        missing: list[str] = []
        if not self.nvr_host:
            missing.append("NVR_HOST")
        if not self.nvr_username:
            missing.append("NVR_USERNAME")
        if not self.nvr_password:
            missing.append("NVR_PASSWORD")
        return missing

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.videos_dir,
            self.frames_dir,
            self.annotated_dir,
            self.thumbnails_dir,
            self.tmp_dir,
            self.model_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(
        cls,
        project_root: str | Path | None = None,
        *,
        overrides: Mapping[str, Any] | None = None,
        env_file: str | Path | None = None,
    ) -> "Settings":
        """从 .env + 当前进程环境变量 + overrides 构建配置。

        真实环境变量优先于 .env；overrides 优先级最高，主要用于测试。
        """
        root = Path(project_root).resolve() if project_root else PROJECT_ROOT
        dotenv_path = Path(env_file) if env_file else root / ".env"
        file_values: dict[str, str] = {}
        if dotenv_path.is_file():
            file_values = {
                str(k): str(v)
                for k, v in dotenv_values(dotenv_path).items()
                if v is not None
            }
        env: dict[str, str] = {**file_values, **os.environ}
        overrides = dict(overrides or {})

        def raw(key: str, default: Any) -> Any:
            if key in overrides:
                return overrides[key]
            return env.get(key, default)

        def text(key: str, default: str) -> str:
            value = raw(key, default)
            if value is None:
                return default
            value = str(value).strip()
            return value if value else default

        def text_allow_empty(key: str, default: str = "") -> str:
            value = raw(key, default)
            return "" if value is None else str(value).strip()

        def merged_env() -> dict[str, str]:
            merged = dict(env)
            for key, value in overrides.items():
                if value is None:
                    merged[key] = ""
                elif isinstance(value, bool):
                    merged[key] = "true" if value else "false"
                else:
                    merged[key] = str(value)
            return merged

        merged = merged_env()
        data_dir = _resolve_path(root, text("DATA_DIR", "data"))

        roots_raw = raw("IMPORT_ALLOWED_ROOTS", None)
        if roots_raw is None or (
            isinstance(roots_raw, str) and not roots_raw.strip()
        ):
            import_roots = [data_dir / "imports"]
        elif isinstance(roots_raw, (list, tuple)):
            import_roots = [_resolve_path(root, item) for item in roots_raw]
        else:
            import_roots = [
                _resolve_path(root, item.strip())
                for item in str(roots_raw).split(os.pathsep)
                if item.strip()
            ]

        model_dir = _resolve_path(root, text("MODEL_DIR", ".cache/models"))
        model_path_raw = raw("MODEL_PATH", None)
        if model_path_raw is None or (
            isinstance(model_path_raw, str) and not model_path_raw.strip()
        ):
            model_path = model_dir / "yolo11n.onnx"
        else:
            model_path = _resolve_path(root, str(model_path_raw))

        model_url = text("MODEL_URL", DEFAULT_MODEL_URL)
        if "MODEL_SHA256" in overrides:
            model_sha256 = str(overrides["MODEL_SHA256"] or "").strip().lower()
        elif "MODEL_SHA256" in env and str(env["MODEL_SHA256"]).strip() != "":
            model_sha256 = str(env["MODEL_SHA256"]).strip().lower()
        else:
            model_sha256 = (
                DEFAULT_MODEL_SHA256 if model_url == DEFAULT_MODEL_URL else ""
            )

        return cls(
            project_root=root,
            data_dir=data_dir,
            import_allowed_roots=tuple(import_roots),
            host=text("APP_HOST", "127.0.0.1"),
            port=_env_int(merged, "APP_PORT", 8000),
            frame_fps=_env_float(merged, "FRAME_FPS", 1.0),
            frame_max_width=_env_int(merged, "FRAME_MAX_WIDTH", 1280),
            max_frames=_env_int(merged, "MAX_FRAMES", 1800),
            confidence_threshold=_env_float(merged, "CONFIDENCE_THRESHOLD", 0.35),
            iou_threshold=_env_float(merged, "IOU_THRESHOLD", 0.45),
            model_input_size=_env_int(merged, "MODEL_INPUT_SIZE", 640),
            max_upload_bytes=_env_int(merged, "MAX_UPLOAD_MB", 500) * 1024 * 1024,
            ffmpeg_extract_timeout_sec=_env_int(
                merged, "FFMPEG_EXTRACT_TIMEOUT_SEC", 300
            ),
            task_workers=_env_int(merged, "TASK_WORKERS", 2),
            model_dir=model_dir,
            model_path=model_path,
            model_url=model_url,
            model_sha256=model_sha256,
            auto_download_model=_env_bool(merged, "AUTO_DOWNLOAD_MODEL", True),
            ort_intra_op_threads=_env_int(merged, "ORT_INTRA_OP_THREADS", 4),
            ffmpeg_binary=text_allow_empty("FFMPEG_BINARY"),
            imou_app_id=text_allow_empty("IMOU_APP_ID"),
            imou_app_secret=text_allow_empty("IMOU_APP_SECRET"),
            imou_api_base=text(
                "IMOU_API_BASE", "https://openapi.lechange.cn/openapi"
            ).rstrip("/"),
            imou_http_timeout_sec=_env_int(merged, "IMOU_HTTP_TIMEOUT_SEC", 30),
            imou_token_refresh_margin_sec=_env_int(
                merged, "IMOU_TOKEN_REFRESH_MARGIN_SEC", 300
            ),
            cloud_query_page_size=_env_int(merged, "CLOUD_QUERY_PAGE_SIZE", 50),
            cloud_query_max_pages=_env_int(merged, "CLOUD_QUERY_MAX_PAGES", 100),
            cloud_max_query_days=_env_int(merged, "CLOUD_MAX_QUERY_DAYS", 31),
            cloud_pull_max_records=_env_int(merged, "CLOUD_PULL_MAX_RECORDS", 3),
            cloud_download_timeout_sec=_env_int(
                merged, "CLOUD_DOWNLOAD_TIMEOUT_SEC", 600
            ),
            nvr_host=text_allow_empty("NVR_HOST"),
            nvr_username=text_allow_empty("NVR_USERNAME"),
            nvr_password=text_allow_empty("NVR_PASSWORD"),
            nvr_http_port=_env_int(merged, "NVR_HTTP_PORT", 80),
            nvr_rtsp_port=_env_int(merged, "NVR_RTSP_PORT", 554),
            nvr_default_channel=_env_int(merged, "NVR_DEFAULT_CHANNEL", 1),
            nvr_timeout_sec=_env_int(merged, "NVR_TIMEOUT_SEC", 30),
            nvr_max_clip_minutes=_env_int(merged, "NVR_MAX_CLIP_MINUTES", 30),
        )
