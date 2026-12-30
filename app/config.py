"""应用配置：只从环境变量与项目根目录 .env 读取。"""

from __future__ import annotations

import os
import re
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
_SAFE_SSH_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
UI_VIEW_KEYS = (
    "overview",
    "import",
    "library",
    "results",
    "gb",
    "dahua",
    "preview",
    "nvr",
    "activity",
    "config",
    "tasks",
)
DEFAULT_UI_HIDDEN_VIEWS = ("gb", "nvr", "activity")
_GB_DEPENDENT_VIEWS = ("gb", "nvr", "activity")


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


def parse_ui_hidden_views(raw: Any) -> tuple[str, ...]:
    """解析 UI_HIDDEN_VIEWS（逗号/空白分隔；None 使用默认隐藏三项；空字符串表示全部显示）。"""
    if raw is None:
        return DEFAULT_UI_HIDDEN_VIEWS
    text = str(raw).strip()
    if not text:
        return ()
    tokens = [token.strip().lower() for token in re.split(r"[,;\s]+", text) if token.strip()]
    invalid = [
        token
        for token in tokens
        if token not in UI_VIEW_KEYS or token == "overview"
    ]
    if invalid:
        raise ConfigError(
            "环境变量 UI_HIDDEN_VIEWS 包含不支持的模块："
            + ", ".join(invalid)
            + f"（可选：{', '.join(key for key in UI_VIEW_KEYS if key != 'overview')}；概览不可隐藏）"
        )
    return tuple(dict.fromkeys(tokens))


def _env_tunnel_enabled(
    env: Mapping[str, str], hidden_views: tuple[str, ...]
) -> bool:
    raw = env.get("MIBEENVR_TUNNEL_ENABLED")
    if raw is None:
        return any(view not in hidden_views for view in _GB_DEPENDENT_VIEWS)
    text = str(raw).strip().lower()
    if text in {"", "auto"}:
        return any(view not in hidden_views for view in _GB_DEPENDENT_VIEWS)
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n"}:
        return False
    raise ConfigError(
        "环境变量 MIBEENVR_TUNNEL_ENABLED 必须是 true / false / auto"
    )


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


DEFAULT_DAHUA_NVR_ID = "default"
_DAHUA_NVR_INDEXED_RE = re.compile(
    r"^DAHUA_NVR_([A-Z0-9]+)_(HOST|PORT|USERNAME|PASSWORD|NAME|CHANNEL_MAP|TZ_OFFSET|STREAM_TYPE)$"
)
_DAHUA_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_DAHUA_TZ_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class DahuaNvrConfig:
    id: str
    name: str
    host: str = ""
    port: int = 37777
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    channel_map: str = ""
    tz_offset: str = "+08:00"
    stream_type: str = "main"
    env_id: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.host and self.username and self.password)

    @property
    def env_prefix(self) -> str:
        return f"DAHUA_NVR_{self.env_id}_" if self.env_id else "DAHUA_NVR_"

    def missing_environment(self) -> list[str]:
        missing: list[str] = []
        if not self.host:
            missing.append(f"{self.env_prefix}HOST")
        if not self.username:
            missing.append(f"{self.env_prefix}USERNAME")
        if not self.password:
            missing.append(f"{self.env_prefix}PASSWORD")
        return missing

    @property
    def channel_map_env(self) -> str:
        return f"{self.env_prefix}CHANNEL_MAP"


@dataclass(frozen=True)
class Settings:
    project_root: Path
    data_dir: Path
    import_allowed_roots: tuple[Path, ...]
    env_file: Path = PROJECT_ROOT / ".env"

    host: str = "127.0.0.1"
    port: int = 8000
    # 管理员会话有效期（小时）；仅进程内会话，重启/改密后失效
    auth_session_ttl_hours: int = 168

    frame_fps: float = 1.0
    frame_max_width: int = 1280
    max_frames: int = 1800
    confidence_threshold: float = 0.35
    iou_threshold: float = 0.45
    model_input_size: int = 640
    max_upload_bytes: int = 500 * 1024 * 1024
    ffmpeg_extract_timeout_sec: int = 300
    task_workers: int = 2
    # 本地 data/videos/ 源视频总量硬上限（MB）；超过时淘汰最旧的已完成分析视频
    video_storage_max_mb: int = 1024

    model_dir: Path = PROJECT_ROOT / ".cache" / "models"
    model_path: Path = PROJECT_ROOT / ".cache" / "models" / "yolo11n.onnx"
    model_url: str = DEFAULT_MODEL_URL
    model_sha256: str = DEFAULT_MODEL_SHA256
    auto_download_model: bool = True
    ort_intra_op_threads: int = 4
    ffmpeg_binary: str = ""

    mibeenvr_base_url: str = "http://127.0.0.1:19090"
    mibeenvr_username: str = field(default="", repr=False)
    mibeenvr_password: str = field(default="", repr=False)
    mibeenvr_timeout_sec: int = 30
    mibeenvr_download_timeout_sec: int = 300
    mibeenvr_record_seconds: int = 30
    mibeenvr_max_record_seconds: int = 300
    mibeenvr_recording_wait_sec: int = 30
    mibeenvr_poll_interval_sec: float = 1.0
    # NVR 已保存录像（设备侧 RecordInfo + 回放/下载拉取）：等待超时与单次最大拉取时长
    # 0 = 按实际请求窗口动态计算：窗口 + margin，并受 max 上限约束；>0 = 显式固定超时
    mibeenvr_history_timeout_sec: int = 0
    mibeenvr_history_timeout_margin_sec: int = 30
    mibeenvr_history_timeout_max_sec: int = 1800
    mibeenvr_history_max_fetch_sec: int = 120

    # 大华局域网 NetSDK 直连（绕过 VPS/SSH 与 GB28181 实时回放，直接从局域网 NVR 读取回放/下载）
    dahua_nvr_host: str = ""
    dahua_nvr_port: int = 37777
    dahua_nvr_username: str = field(default="", repr=False)
    dahua_nvr_password: str = field(default="", repr=False)
    dahua_nvr_name: str = "大华 NVR"
    dahua_netsdk_dir: Path = PROJECT_ROOT / ".cache" / "dahua_sdk" / "sdk" / "libs"
    dahua_nvr_timeout_sec: int = 15
    dahua_download_timeout_sec: int = 600
    dahua_download_max_sec: int = 1800
    dahua_download_max_mb: int = 1024
    dahua_nvr_tz_offset: str = "+08:00"
    dahua_nvr_stream_type: str = "main"
    dahua_nvr_channel_map: str = ""
    # 多台 NVR：DAHUA_NVR_<ID>_HOST/PORT/USERNAME/PASSWORD/NAME/CHANNEL_MAP/TZ_OFFSET/STREAM_TYPE；
    # 未配置索引项时由旧 DAHUA_NVR_* 合成 id=default 的兼容配置。
    dahua_nvrs: tuple[DahuaNvrConfig, ...] = field(default_factory=tuple, repr=False)

    # 人形活动索引扫描（固定 1fps 采样；分块时长；单次扫描最大窗口≤24 小时）
    activity_chunk_sec: int = 300
    activity_scan_max_hours: int = 24
    # 活动片段浏览器播放（原样 H.265 不转码；超长按时长上限截断并提示；临时文件 TTL 自动清理）
    playback_max_sec: int = 600
    playback_ttl_sec: int = 300
    # 任意时间段 NVR 下载（原样 H.265 不转码；单次最长 10 分钟；大小上限；完成后/超时清理）
    download_max_sec: int = 600
    download_max_mb: int = 200
    download_ttl_sec: int = 600
    # 临时播放/下载文件过期清理线程的运行间隔（秒）
    cleanup_interval_sec: int = 30

    # MiBeeNvr SSH 隧道：默认按 UI 可见性自动决定（auto）；可显式 true/false
    mibeenvr_tunnel_enabled: bool = False
    # 隐藏的前端模块（默认隐藏国标录制 / NVR 录像 / 活动回放；清空可全部恢复）
    ui_hidden_views: tuple[str, ...] = DEFAULT_UI_HIDDEN_VIEWS
    mibeenvr_tunnel_host: str = "47.116.199.150"
    mibeenvr_tunnel_user: str = "root"
    mibeenvr_tunnel_local_port: int = 19090
    mibeenvr_tunnel_remote_port: int = 19090
    mibeenvr_tunnel_ssh_binary: str = "ssh"
    # VPS 上 MiBeeNvr 录像存储根目录（仅允许校验/兜底删除该目录下的录像文件）
    mibeenvr_remote_storage_dir: str = "/var/lib/mibee-nvr"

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
        if not (1 <= self.video_storage_max_mb <= 102400):
            raise ConfigError("VIDEO_STORAGE_MAX_MB 必须在 1 到 102400 之间")
        if self.ort_intra_op_threads < 0:
            raise ConfigError("ORT_INTRA_OP_THREADS 不能为负数")
        if self.mibeenvr_base_url and (
            not self.mibeenvr_base_url.startswith(("http://", "https://"))
            or any(ch.isspace() for ch in self.mibeenvr_base_url)
            or "@" in self.mibeenvr_base_url
        ):
            raise ConfigError(
                "MIBEENVR_BASE_URL 必须是 http:// 或 https:// 地址，且不能包含用户名、密码或空白字符"
            )
        if not (1 <= self.mibeenvr_timeout_sec <= 3600):
            raise ConfigError("MIBEENVR_TIMEOUT_SEC 必须在 1 到 3600 之间")
        if not (1 <= self.mibeenvr_download_timeout_sec <= 3600):
            raise ConfigError("MIBEENVR_DOWNLOAD_TIMEOUT_SEC 必须在 1 到 3600 之间")
        if not (1 <= self.mibeenvr_max_record_seconds <= 600):
            raise ConfigError("MIBEENVR_MAX_RECORD_SECONDS 必须在 1 到 600 之间")
        if not (1 <= self.mibeenvr_record_seconds <= self.mibeenvr_max_record_seconds):
            raise ConfigError(
                "MIBEENVR_RECORD_SECONDS 必须在 1 到 MIBEENVR_MAX_RECORD_SECONDS 之间"
            )
        if not (1 <= self.mibeenvr_recording_wait_sec <= 600):
            raise ConfigError("MIBEENVR_RECORDING_WAIT_SEC 必须在 1 到 600 之间")
        if not (0.05 <= self.mibeenvr_poll_interval_sec <= 10.0):
            raise ConfigError("MIBEENVR_POLL_INTERVAL_SEC 必须在 0.05 到 10 之间")
        if not (0 <= self.mibeenvr_history_timeout_sec <= 3600):
            raise ConfigError(
                "MIBEENVR_HISTORY_TIMEOUT_SEC 必须在 0 到 3600 之间（0=按窗口动态计算）"
            )
        if not (0 <= self.mibeenvr_history_timeout_margin_sec <= 600):
            raise ConfigError(
                "MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC 必须在 0 到 600 之间"
            )
        if not (1 <= self.mibeenvr_history_timeout_max_sec <= 3600):
            raise ConfigError("MIBEENVR_HISTORY_TIMEOUT_MAX_SEC 必须在 1 到 3600 之间")
        if not (1 <= self.mibeenvr_history_max_fetch_sec <= 3600):
            raise ConfigError("MIBEENVR_HISTORY_MAX_FETCH_SEC 必须在 1 到 3600 之间")
        if not (2 <= self.activity_chunk_sec <= 600):
            raise ConfigError("ACTIVITY_CHUNK_SEC 必须在 2 到 600 之间")
        if not (1 <= self.activity_scan_max_hours <= 24):
            raise ConfigError("ACTIVITY_SCAN_MAX_HOURS 必须在 1 到 24 之间（单次扫描最长 24 小时）")
        if not (5 <= self.playback_max_sec <= 600):
            raise ConfigError("PLAYBACK_MAX_SEC 必须在 5 到 600 之间（单次播放最长 10 分钟）")
        if not (1 <= self.playback_ttl_sec <= 86400):
            raise ConfigError("PLAYBACK_TTL_SEC 必须在 1 到 86400 之间")
        if not (5 <= self.download_max_sec <= 600):
            raise ConfigError("DOWNLOAD_MAX_SEC 必须在 5 到 600 之间（单次下载最长 10 分钟）")
        if not (1 <= self.download_max_mb <= 2048):
            raise ConfigError("DOWNLOAD_MAX_MB 必须在 1 到 2048 之间")
        if not (1 <= self.download_ttl_sec <= 86400):
            raise ConfigError("DOWNLOAD_TTL_SEC 必须在 1 到 86400 之间")
        if not (1 <= self.cleanup_interval_sec <= 3600):
            raise ConfigError("CLEANUP_INTERVAL_SEC 必须在 1 到 3600 之间")
        if not _SAFE_SSH_TOKEN_RE.fullmatch(self.mibeenvr_tunnel_host):
            raise ConfigError(
                "MIBEENVR_TUNNEL_HOST 只能包含字母、数字、点、下划线和连字符"
            )
        if not _SAFE_SSH_TOKEN_RE.fullmatch(self.mibeenvr_tunnel_user):
            raise ConfigError(
                "MIBEENVR_TUNNEL_USER 只能包含字母、数字、点、下划线和连字符"
            )
        if not (1 <= self.mibeenvr_tunnel_local_port <= 65535):
            raise ConfigError("MIBEENVR_TUNNEL_LOCAL_PORT 必须在 1 到 65535 之间")
        if not (1 <= self.mibeenvr_tunnel_remote_port <= 65535):
            raise ConfigError("MIBEENVR_TUNNEL_REMOTE_PORT 必须在 1 到 65535 之间")
        if not self.mibeenvr_tunnel_ssh_binary.strip():
            raise ConfigError("MIBEENVR_TUNNEL_SSH_BINARY 不能为空")
        host = self.dahua_nvr_host.strip()
        if host and (
            not _DAHUA_HOST_RE.fullmatch(host) or "://" in host or "@" in host
        ):
            raise ConfigError(
                "DAHUA_NVR_HOST 只能是 IP 或主机名（不能包含协议、用户名、路径或空白）"
            )
        if not (1 <= self.dahua_nvr_port <= 65535):
            raise ConfigError("DAHUA_NVR_PORT 必须在 1 到 65535 之间")
        if not (1 <= self.dahua_nvr_timeout_sec <= 300):
            raise ConfigError("DAHUA_NVR_TIMEOUT_SEC 必须在 1 到 300 之间")
        if not (1 <= self.dahua_download_timeout_sec <= 3600):
            raise ConfigError("DAHUA_DOWNLOAD_TIMEOUT_SEC 必须在 1 到 3600 之间")
        if not (1 <= self.dahua_download_max_sec <= 86400):
            raise ConfigError("DAHUA_DOWNLOAD_MAX_SEC 必须在 1 到 86400 之间")
        if not (1 <= self.dahua_download_max_mb <= 10240):
            raise ConfigError("DAHUA_DOWNLOAD_MAX_MB 必须在 1 到 10240 之间")
        if not re.fullmatch(r"[+-]\d{2}:\d{2}", self.dahua_nvr_tz_offset):
            raise ConfigError("DAHUA_NVR_TZ_OFFSET 格式必须为 +08:00 或 -05:00")
        tz_hours = int(self.dahua_nvr_tz_offset[1:3])
        tz_minutes = int(self.dahua_nvr_tz_offset[4:6])
        if tz_hours > 14 or tz_minutes > 59:
            raise ConfigError("DAHUA_NVR_TZ_OFFSET 超出有效范围（-14:00 ~ +14:00）")
        if self.dahua_nvr_stream_type not in {"main", "sub"}:
            raise ConfigError("DAHUA_NVR_STREAM_TYPE 仅支持 main 或 sub")
        seen_nvr_ids: set[str] = set()
        for nvr in self.dahua_nvrs:
            if not re.fullmatch(r"[a-z0-9]+", nvr.id):
                raise ConfigError("大华 NVR ID 只能包含字母和数字")
            if nvr.id == DEFAULT_DAHUA_NVR_ID and nvr.env_id:
                raise ConfigError("DAHUA_NVR_<ID> 中的 ID 不能使用保留名 DEFAULT")
            if nvr.id in seen_nvr_ids:
                raise ConfigError(f"大华 NVR 配置 ID 重复：{nvr.id}")
            seen_nvr_ids.add(nvr.id)
            nvr_host = nvr.host.strip()
            if nvr_host and (
                not _DAHUA_HOST_RE.fullmatch(nvr_host)
                or "://" in nvr_host
                or "@" in nvr_host
            ):
                raise ConfigError(
                    f"{nvr.env_prefix}HOST 只能是 IP 或主机名（不能包含协议、用户名、路径或空白）"
                )
            if not (1 <= nvr.port <= 65535):
                raise ConfigError(f"{nvr.env_prefix}PORT 必须在 1 到 65535 之间")
            tz_match = _DAHUA_TZ_RE.fullmatch(nvr.tz_offset)
            if not tz_match:
                raise ConfigError(f"{nvr.env_prefix}TZ_OFFSET 格式必须为 +08:00 或 -05:00")
            if int(tz_match.group(2)) > 14 or int(tz_match.group(3)) > 59:
                raise ConfigError(f"{nvr.env_prefix}TZ_OFFSET 超出有效范围（-14:00 ~ +14:00）")
            if nvr.stream_type not in {"main", "sub"}:
                raise ConfigError(f"{nvr.env_prefix}STREAM_TYPE 仅支持 main 或 sub")
        remote_dir = self.mibeenvr_remote_storage_dir.strip().rstrip("/") or "/"
        if (
            not remote_dir.startswith("/")
            or any(ch.isspace() for ch in remote_dir)
            or ".." in remote_dir.split("/")
            or not re.fullmatch(r"/[A-Za-z0-9._/-]*", remote_dir)
        ):
            raise ConfigError(
                "MIBEENVR_REMOTE_STORAGE_DIR 必须是 VPS 上的绝对 POSIX 路径（不含空白或 ..）"
            )
        if not (1 <= self.port <= 65535):
            raise ConfigError("APP_PORT 必须在 1 到 65535 之间")
        if not (1 <= self.auth_session_ttl_hours <= 720):
            raise ConfigError("AUTH_SESSION_TTL_HOURS 必须在 1 到 720 之间")
        if not str(self.host or "").strip():
            raise ConfigError("APP_HOST 不能为空（本机 127.0.0.1 / 局域网 0.0.0.0）")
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
    def playback_dir(self) -> Path:
        return self.data_dir / "playback"

    @property
    def downloads_dir(self) -> Path:
        return self.data_dir / "downloads"

    @property
    def download_max_bytes(self) -> int:
        return int(self.download_max_mb) * 1024 * 1024

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def video_storage_max_bytes(self) -> int:
        return int(self.video_storage_max_mb) * 1024 * 1024

    @property
    def gb28181_configured(self) -> bool:
        return bool(
            self.mibeenvr_base_url
            and self.mibeenvr_username
            and self.mibeenvr_password
        )

    def missing_gb28181_env(self) -> list[str]:
        missing: list[str] = []
        if not self.mibeenvr_base_url:
            missing.append("MIBEENVR_BASE_URL")
        if not self.mibeenvr_username:
            missing.append("MIBEENVR_USERNAME")
        if not self.mibeenvr_password:
            missing.append("MIBEENVR_PASSWORD")
        return missing

    @property
    def dahua_nvr_configured(self) -> bool:
        return bool(
            self.dahua_nvr_host
            and self.dahua_nvr_username
            and self.dahua_nvr_password
        )

    def missing_dahua_env(self) -> list[str]:
        missing: list[str] = []
        if not self.dahua_nvr_host:
            missing.append("DAHUA_NVR_HOST")
        if not self.dahua_nvr_username:
            missing.append("DAHUA_NVR_USERNAME")
        if not self.dahua_nvr_password:
            missing.append("DAHUA_NVR_PASSWORD")
        return missing

    @property
    def dahua_download_max_bytes(self) -> int:
        return int(self.dahua_download_max_mb) * 1024 * 1024

    def legacy_dahua_nvr(self) -> DahuaNvrConfig:
        return DahuaNvrConfig(
            id=DEFAULT_DAHUA_NVR_ID,
            name=self.dahua_nvr_name or "大华 NVR",
            host=self.dahua_nvr_host,
            port=self.dahua_nvr_port,
            username=self.dahua_nvr_username,
            password=self.dahua_nvr_password,
            channel_map=self.dahua_nvr_channel_map,
            tz_offset=self.dahua_nvr_tz_offset,
            stream_type=self.dahua_nvr_stream_type,
            env_id="",
        )

    @property
    def dahua_nvr_list(self) -> tuple[DahuaNvrConfig, ...]:
        if self.dahua_nvrs:
            return self.dahua_nvrs
        return (self.legacy_dahua_nvr(),)

    @property
    def dahua_nvr_secrets(self) -> tuple[str, ...]:
        values: list[str] = []
        for secret in (
            self.dahua_nvr_password,
            *(nvr.password for nvr in self.dahua_nvr_list),
        ):
            if secret and secret not in values:
                values.append(secret)
        return tuple(values)

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.videos_dir,
            self.frames_dir,
            self.annotated_dir,
            self.thumbnails_dir,
            self.tmp_dir,
            self.playback_dir,
            self.downloads_dir,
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
                for k, v in dotenv_values(dotenv_path, interpolate=False).items()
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

        upper_env = {str(key).upper(): str(value) for key, value in merged.items()}
        legacy_port = _env_int(merged, "DAHUA_NVR_PORT", 37777)
        legacy_tz = text("DAHUA_NVR_TZ_OFFSET", "+08:00")
        legacy_stream = text("DAHUA_NVR_STREAM_TYPE", "main").lower()
        legacy_channel_map = text_allow_empty("DAHUA_NVR_CHANNEL_MAP")
        legacy_host = text_allow_empty("DAHUA_NVR_HOST")
        legacy_username = text_allow_empty("DAHUA_NVR_USERNAME")
        legacy_password = text_allow_empty("DAHUA_NVR_PASSWORD")
        legacy_name = text("DAHUA_NVR_NAME", "大华 NVR")
        ui_hidden_views = parse_ui_hidden_views(merged.get("UI_HIDDEN_VIEWS"))
        dahua_nvrs: list[DahuaNvrConfig] = []
        if any((legacy_host, legacy_username, legacy_password, legacy_channel_map)):
            dahua_nvrs.append(
                DahuaNvrConfig(
                    id=DEFAULT_DAHUA_NVR_ID,
                    name=legacy_name,
                    host=legacy_host,
                    port=legacy_port,
                    username=legacy_username,
                    password=legacy_password,
                    channel_map=legacy_channel_map,
                    tz_offset=legacy_tz,
                    stream_type=legacy_stream,
                    env_id="",
                )
            )
        indexed_ids: dict[str, str] = {}
        for upper_key in upper_env:
            match = _DAHUA_NVR_INDEXED_RE.fullmatch(upper_key)
            if not match:
                continue
            raw_id = match.group(1).upper()
            normalized_id = raw_id.lower()
            if normalized_id == DEFAULT_DAHUA_NVR_ID:
                raise ConfigError("DAHUA_NVR_<ID> 中的 ID 不能使用保留名 DEFAULT")
            indexed_ids[normalized_id] = raw_id
        for normalized_id in sorted(indexed_ids):
            raw_id = indexed_ids[normalized_id]
            prefix = f"DAHUA_NVR_{raw_id}_"

            def idx_text(field: str, default: str = "") -> str:
                value = upper_env.get(prefix + field)
                if value is None:
                    return default
                value = str(value).strip()
                return value if value else default

            dahua_nvrs.append(
                DahuaNvrConfig(
                    id=normalized_id,
                    name=idx_text("NAME", f"大华 NVR {raw_id}"),
                    host=idx_text("HOST"),
                    port=_env_int(upper_env, prefix + "PORT", legacy_port),
                    username=idx_text("USERNAME"),
                    password=idx_text("PASSWORD"),
                    channel_map=idx_text("CHANNEL_MAP"),
                    tz_offset=idx_text("TZ_OFFSET", legacy_tz),
                    stream_type=idx_text("STREAM_TYPE", legacy_stream).lower(),
                    env_id=raw_id,
                )
            )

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
            env_file=dotenv_path.resolve(),
            host=text("APP_HOST", "127.0.0.1"),
            port=_env_int(merged, "APP_PORT", 8000),
            auth_session_ttl_hours=_env_int(
                merged, "AUTH_SESSION_TTL_HOURS", 168
            ),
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
            video_storage_max_mb=_env_int(merged, "VIDEO_STORAGE_MAX_MB", 1024),
            model_dir=model_dir,
            model_path=model_path,
            model_url=model_url,
            model_sha256=model_sha256,
            auto_download_model=_env_bool(merged, "AUTO_DOWNLOAD_MODEL", True),
            ort_intra_op_threads=_env_int(merged, "ORT_INTRA_OP_THREADS", 4),
            ffmpeg_binary=text_allow_empty("FFMPEG_BINARY"),
            mibeenvr_base_url=text(
                "MIBEENVR_BASE_URL", "http://127.0.0.1:19090"
            ).rstrip("/"),
            mibeenvr_username=text_allow_empty("MIBEENVR_USERNAME"),
            mibeenvr_password=text_allow_empty("MIBEENVR_PASSWORD"),
            mibeenvr_timeout_sec=_env_int(merged, "MIBEENVR_TIMEOUT_SEC", 30),
            mibeenvr_download_timeout_sec=_env_int(
                merged, "MIBEENVR_DOWNLOAD_TIMEOUT_SEC", 300
            ),
            mibeenvr_record_seconds=_env_int(merged, "MIBEENVR_RECORD_SECONDS", 30),
            mibeenvr_max_record_seconds=_env_int(
                merged, "MIBEENVR_MAX_RECORD_SECONDS", 300
            ),
            mibeenvr_recording_wait_sec=_env_int(
                merged, "MIBEENVR_RECORDING_WAIT_SEC", 30
            ),
            mibeenvr_poll_interval_sec=_env_float(
                merged, "MIBEENVR_POLL_INTERVAL_SEC", 1.0
            ),
            mibeenvr_history_timeout_sec=_env_int(
                merged, "MIBEENVR_HISTORY_TIMEOUT_SEC", 0
            ),
            mibeenvr_history_timeout_margin_sec=_env_int(
                merged, "MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC", 30
            ),
            mibeenvr_history_timeout_max_sec=_env_int(
                merged, "MIBEENVR_HISTORY_TIMEOUT_MAX_SEC", 1800
            ),
            mibeenvr_history_max_fetch_sec=_env_int(
                merged, "MIBEENVR_HISTORY_MAX_FETCH_SEC", 120
            ),
            dahua_nvr_host=text_allow_empty("DAHUA_NVR_HOST"),
            dahua_nvr_port=_env_int(merged, "DAHUA_NVR_PORT", 37777),
            dahua_nvr_username=text_allow_empty("DAHUA_NVR_USERNAME"),
            dahua_nvr_password=text_allow_empty("DAHUA_NVR_PASSWORD"),
            dahua_nvr_name=legacy_name,
            dahua_netsdk_dir=_resolve_path(
                root,
                text_allow_empty("DAHUA_NETSDK_DIR") or ".cache/dahua_sdk/sdk/libs",
            ),
            dahua_nvr_timeout_sec=_env_int(merged, "DAHUA_NVR_TIMEOUT_SEC", 15),
            dahua_download_timeout_sec=_env_int(
                merged, "DAHUA_DOWNLOAD_TIMEOUT_SEC", 600
            ),
            dahua_download_max_sec=_env_int(merged, "DAHUA_DOWNLOAD_MAX_SEC", 1800),
            dahua_download_max_mb=_env_int(merged, "DAHUA_DOWNLOAD_MAX_MB", 1024),
            dahua_nvr_tz_offset=legacy_tz,
            dahua_nvr_stream_type=legacy_stream,
            dahua_nvr_channel_map=legacy_channel_map,
            dahua_nvrs=tuple(dahua_nvrs),
            activity_chunk_sec=_env_int(merged, "ACTIVITY_CHUNK_SEC", 300),
            activity_scan_max_hours=_env_int(merged, "ACTIVITY_SCAN_MAX_HOURS", 24),
            playback_max_sec=_env_int(merged, "PLAYBACK_MAX_SEC", 600),
            playback_ttl_sec=_env_int(merged, "PLAYBACK_TTL_SEC", 300),
            download_max_sec=_env_int(merged, "DOWNLOAD_MAX_SEC", 600),
            download_max_mb=_env_int(merged, "DOWNLOAD_MAX_MB", 200),
            download_ttl_sec=_env_int(merged, "DOWNLOAD_TTL_SEC", 600),
            cleanup_interval_sec=_env_int(merged, "CLEANUP_INTERVAL_SEC", 30),
            mibeenvr_tunnel_enabled=_env_tunnel_enabled(merged, ui_hidden_views),
            ui_hidden_views=ui_hidden_views,
            mibeenvr_tunnel_host=text(
                "MIBEENVR_TUNNEL_HOST", "47.116.199.150"
            ),
            mibeenvr_tunnel_user=text("MIBEENVR_TUNNEL_USER", "root"),
            mibeenvr_tunnel_local_port=_env_int(
                merged, "MIBEENVR_TUNNEL_LOCAL_PORT", 19090
            ),
            mibeenvr_tunnel_remote_port=_env_int(
                merged, "MIBEENVR_TUNNEL_REMOTE_PORT", 19090
            ),
            mibeenvr_tunnel_ssh_binary=text("MIBEENVR_TUNNEL_SSH_BINARY", "ssh"),
            mibeenvr_remote_storage_dir=text(
                "MIBEENVR_REMOTE_STORAGE_DIR", "/var/lib/mibee-nvr"
            ).rstrip("/")
            or "/",
        )
