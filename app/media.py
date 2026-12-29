"""ffmpeg 定位、视频探测、缩略图与抽帧。"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .config import Settings
from .redact import redact_text, stderr_tail

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_RESOLUTION_RE = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")
_ROTATION_RE = re.compile(r"rotation of\s+(-?\d+(?:\.\d+)?)\s+degrees")
_FRAME_NAME_RE = re.compile(r"^frame_(\d+)\.jpg$")


class MediaError(RuntimeError):
    """视频/ffmpeg 处理失败，消息为可读中文且已脱敏。"""


@dataclass(frozen=True)
class VideoInfo:
    duration_sec: float
    width: int
    height: int
    has_audio: bool


@dataclass(frozen=True)
class ExtractedFrame:
    frame_index: int
    timestamp_sec: float
    path: Path


class FFmpegNotFound(MediaError):
    pass


def _creation_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


@lru_cache(maxsize=8)
def resolve_ffmpeg(settings: Settings) -> str:
    """定位 ffmpeg：FFMPEG_BINARY > imageio-ffmpeg 自带二进制 > PATH。"""
    if settings.ffmpeg_binary:
        configured = Path(settings.ffmpeg_binary).expanduser()
        if configured.is_file():
            return str(configured)
        # 也可能是 PATH 中的命令名
        import shutil

        found = shutil.which(settings.ffmpeg_binary)
        if found:
            return found
        raise FFmpegNotFound(
            f"FFMPEG_BINARY 指向的文件不存在或不可执行：{settings.ffmpeg_binary}"
        )

    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(exe)
    except Exception:
        pass

    import shutil

    system_exe = shutil.which("ffmpeg")
    if system_exe:
        return system_exe
    raise FFmpegNotFound(
        "未找到 ffmpeg：请安装 requirements.txt 中的 imageio-ffmpeg（自带二进制），"
        "或安装系统 ffmpeg 并通过 FFMPEG_BINARY 指定路径"
    )


@lru_cache(maxsize=8)
def ffmpeg_version(exe: str) -> str:
    try:
        proc = subprocess.run(
            [exe, "-version"],
            capture_output=True,
            timeout=15,
            creationflags=_creation_flags(),
        )
    except Exception as exc:
        raise MediaError(f"无法执行 ffmpeg：{redact_text(exc)}") from exc
    text = (proc.stdout or proc.stderr or b"").decode("utf-8", errors="replace")
    first = text.splitlines()[0].strip() if text.splitlines() else ""
    return first or "ffmpeg"


def _run_ffmpeg(
    cmd: list[str], *, timeout: int, label: str
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            timeout=max(1, int(timeout)),
            creationflags=_creation_flags(),
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"{label}超时（超过 {int(timeout)} 秒）") from exc
    except FileNotFoundError as exc:
        raise FFmpegNotFound(f"无法启动 ffmpeg（{label}）：可执行文件不存在") from exc
    except OSError as exc:
        raise MediaError(f"{label}失败：{redact_text(exc)}") from exc


def _error_detail(stderr: bytes | str | None) -> str:
    tail = stderr_tail(stderr, lines=3)
    return redact_text(tail, limit=400) if tail else "未知错误"


def probe_video(video_path: str | Path, exe: str) -> VideoInfo:
    """用 ffmpeg -i 解析视频时长、分辨率与视频流信息。"""
    path = Path(video_path)
    if not path.is_file():
        raise MediaError("视频文件不存在")
    if path.stat().st_size <= 0:
        raise MediaError("视频文件为空")

    proc = _run_ffmpeg(
        [exe, "-hide_banner", "-nostdin", "-i", str(path)],
        timeout=30,
        label="读取视频信息",
    )
    text = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")

    lines = text.splitlines()
    video_line = next((line for line in lines if "Video:" in line), None)
    if video_line is None:
        lower = text.lower()
        if "invalid data found" in lower or "moov atom not found" in lower:
            raise MediaError("无法解析视频：文件损坏或不是受支持的视频格式")
        detail = _error_detail(proc.stderr)
        raise MediaError(f"文件中没有可用的视频流（{detail}）")

    resolution: tuple[int, int] | None = None
    for match in _RESOLUTION_RE.finditer(video_line):
        width, height = int(match.group(1)), int(match.group(2))
        if width >= 16 and height >= 16:
            resolution = (width, height)
            break
    if resolution is None:
        raise MediaError("无法读取视频分辨率（文件可能已损坏或编码不受支持）")

    width, height = resolution
    rotation_match = _ROTATION_RE.search(text)
    if rotation_match:
        rotation = abs(int(float(rotation_match.group(1)))) % 180
        if rotation == 90:
            width, height = height, width

    duration_match = _DURATION_RE.search(text)
    if not duration_match:
        raise MediaError("无法读取视频时长（文件可能已损坏或格式不受支持）")
    hours, minutes, seconds = duration_match.groups()
    duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    if duration <= 0:
        raise MediaError("视频时长为 0，无法分析")

    has_audio = any("Audio:" in line for line in lines)
    return VideoInfo(
        duration_sec=round(duration, 3),
        width=width,
        height=height,
        has_audio=has_audio,
    )


def _even(value: int) -> int:
    value = max(2, int(value))
    return value - (value % 2)


def generate_thumbnail(
    video_path: str | Path,
    dest_path: str | Path,
    exe: str,
    *,
    source_width: int | None = None,
    max_width: int = 480,
    duration_sec: float | None = None,
) -> Path:
    """抽取首帧生成缩略图（宽度不超过 max_width 的 JPEG）。"""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    target_width = min(max_width, source_width or max_width)
    scale = f"scale={_even(target_width)}:-2"

    attempts: list[list[str]] = [
        [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            scale,
            "-q:v",
            "4",
            str(dest),
        ]
    ]
    if duration_sec and duration_sec > 0.5:
        attempts.append(
            [
                exe,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-ss",
                "0.5",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-vf",
                scale,
                "-q:v",
                "4",
                str(dest),
            ]
        )

    last_detail = "未知错误"
    for cmd in attempts:
        proc = _run_ffmpeg(cmd, timeout=60, label="生成视频缩略图")
        if proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
            return dest
        last_detail = _error_detail(proc.stderr)
        if dest.exists():
            dest.unlink()
    raise MediaError(f"生成视频缩略图失败：{last_detail}")


def probe_video_codec(video_path: str | Path, exe: str) -> str:
    """返回视频流编码名（如 h264 / hevc）；无法识别时返回空串。不做任何转码。"""
    path = Path(video_path)
    if not path.is_file():
        raise MediaError("视频文件不存在")
    proc = _run_ffmpeg(
        [exe, "-hide_banner", "-nostdin", "-i", str(path)],
        timeout=30,
        label="读取视频编码",
    )
    text = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")
    video_line = next((line for line in text.splitlines() if "Video:" in line), "")
    match = re.search(r"Video:\s*([A-Za-z0-9_]+)", video_line)
    return match.group(1).lower() if match else ""


def extract_frames(
    video_path: str | Path,
    out_dir: str | Path,
    exe: str,
    *,
    fps: float,
    max_frames: int,
    max_width: int | None = None,
    source_width: int | None = None,
    timeout_sec: int = 300,
) -> list[ExtractedFrame]:
    """按 fps 抽帧为 JPEG，返回带下标与相对时间戳的帧列表。"""
    if fps <= 0:
        raise MediaError("抽帧帧率必须大于 0")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("frame_*.jpg"):
        try:
            old.unlink()
        except OSError:
            pass

    filters = [f"fps={fps:g}"]
    if max_width and source_width and source_width > max_width:
        filters.append(f"scale={_even(max_width)}:-2")

    pattern = str(out / "frame_%06d.jpg")
    cmd = [
        exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(video_path),
        "-vf",
        ",".join(filters),
        "-frames:v",
        str(max(1, int(max_frames))),
        "-q:v",
        "2",
        "-start_number",
        "0",
        pattern,
    ]
    proc = _run_ffmpeg(cmd, timeout=max(1, int(timeout_sec)), label="视频抽帧")
    files = sorted(
        (p for p in out.glob("frame_*.jpg") if p.is_file()),
        key=lambda p: int(_FRAME_NAME_RE.match(p.name).group(1))
        if _FRAME_NAME_RE.match(p.name)
        else 10**9,
    )
    if proc.returncode != 0:
        detail = _error_detail(proc.stderr)
        raise MediaError(f"视频抽帧失败：{detail}")
    if not files:
        raise MediaError("视频抽帧失败：未生成任何帧（视频过短或无法解码）")

    frames: list[ExtractedFrame] = []
    for path in files:
        match = _FRAME_NAME_RE.match(path.name)
        if not match:
            continue
        index = int(match.group(1))
        frames.append(
            ExtractedFrame(
                frame_index=index,
                timestamp_sec=round(index / fps, 3),
                path=path,
            )
        )
    if not frames:
        raise MediaError("视频抽帧失败：生成的帧文件名异常")
    return frames


def _looks_like_raw_video(path: Path) -> str:
    """粗略判断非 DHAV 容器的裸流编码（h264 / hevc），用于回退重封装。"""
    try:
        head = path.read_bytes()[:4096]
    except OSError:
        return ""
    if head.startswith(b"DHAV"):
        return ""
    # Annex-B NAL: 00 00 00 01 <nal_header> 或 00 00 01 <nal_header>
    for marker in (b"\x00\x00\x00\x01", b"\x00\x00\x01"):
        pos = head.find(marker)
        if pos < 0:
            continue
        offset = pos + len(marker)
        if offset >= len(head):
            continue
        nal_type = (head[offset] >> 1) & 0x3F  # HEVC nal_unit_type
        hevc_types = {32, 33, 34, 19, 20, 21, 39}
        if nal_type in hevc_types:
            return "hevc"
        h264_nal = head[offset] & 0x1F
        if h264_nal in {5, 7, 8, 6, 1}:
            return "h264"
    return ""


def remux_dav_to_mp4(
    source_dav: str | Path,
    dest_mp4: str | Path,
    exe: str,
    *,
    timeout_sec: int = 300,
) -> Path:
    """把大华 NetSDK 下载的 .dav 无损重封装为 MP4（-c:v copy，不转码）。

    ffmpeg 9.x 的 dhav 解复用器支持 `.dav`；若下载内容实际是裸 H.264/H.265 流，
    自动回退 `-f h264` / `-f hevc`。输出仅保留第一条视频流、移除音频，便于浏览器/分析。
    """
    source = Path(source_dav)
    dest = Path(dest_mp4)
    if not source.is_file():
        raise MediaError("大华 DAV 文件不存在")
    if source.stat().st_size <= 0:
        raise MediaError("大华 DAV 文件为空")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    detail = "未知错误"
    attempts: list[list[str]] = [[]]
    raw_codec = _looks_like_raw_video(source)
    if raw_codec:
        attempts.append(["-f", raw_codec])
    for extra_input in attempts:
        cmd = [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            *extra_input,
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-an",
            "-sn",
            "-dn",
            "-movflags",
            "+faststart",
            str(dest),
        ]
        proc = _run_ffmpeg(cmd, timeout=timeout_sec, label="DAV 转封装 MP4")
        if proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
            return dest
        detail = _error_detail(proc.stderr)
        if dest.exists():
            try:
                dest.unlink()
            except OSError:
                pass
    raise MediaError(f"DAV 转封装 MP4 失败：{detail}")
