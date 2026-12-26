"""大华 NVR 直连回放：RTSP 回放 URL、时间/跨度校验、ffmpeg 拉取与错误映射。

不调用乐橙 OpenAPI，不产生乐橙云带宽费用。密码只从配置读取，
任何日志、异常、任务结果与接口响应都不得包含密码或完整带凭据 URL。
"""

from __future__ import annotations

import math
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

from .config import Settings
from .redact import redact_text, stderr_tail
from .timeutil import parse_cloud_time_range

DAHUA_RTSP_TIME_FORMAT = "%Y_%m_%d_%H_%M_%S"

_AUTH_RE = re.compile(
    r"(401|403|unauthorized|forbidden|authentication|www-authenticate)", re.IGNORECASE
)
_CONN_REFUSED_RE = re.compile(r"(connection refused|econnrefused)", re.IGNORECASE)
_UNREACHABLE_RE = re.compile(
    r"(network is unreachable|no route to host|host is unreachable|"
    r"name or service not known|temporary failure in name resolution|"
    r"failed to resolve hostname|could not resolve hostname|getaddrinfo)",
    re.IGNORECASE,
)
_TIMEOUT_RE = re.compile(
    r"(timed out|timeout|operation timed out|connection timeout)", re.IGNORECASE
)
_NO_RECORD_RE = re.compile(
    r"(404|not found|no such file|454|455|461|no video|stream not found|"
    r"invalid data found)",
    re.IGNORECASE,
)
_RESET_RE = re.compile(
    r"(connection reset|broken pipe|end of file|\beof\b|server closed|"
    r"connection closed|503 service)",
    re.IGNORECASE,
)


class NvrError(RuntimeError):
    """NVR 直连基础异常。"""


class NvrNotConfiguredError(NvrError):
    def __init__(self, missing: list[str] | None = None):
        self.missing = list(missing or [])
        names = " / ".join(self.missing) if self.missing else "NVR_HOST / NVR_USERNAME / NVR_PASSWORD"
        super().__init__(
            f"未配置 NVR 直连凭据（{names}）：请在项目根目录 .env 中配置 "
            "NVR_HOST（NVR 局域网 IP）、NVR_USERNAME、NVR_PASSWORD，"
            "并确认本机已通过 VPN/局域网可访问 NVR 后重启服务"
        )


class NvrPullError(NvrError):
    """NVR 拉取失败（中文可读且已脱敏）。"""


def format_dahua_time(value: datetime) -> str:
    """大华 RTSP 回放使用本地时间格式 YYYY_MM_DD_HH_MM_SS。"""
    return value.strftime(DAHUA_RTSP_TIME_FORMAT)


def parse_nvr_time_range(
    settings: Settings, begin: str | datetime, end: str | datetime
) -> tuple[datetime, datetime]:
    """校验起止时间与单次最大跨度（NVR_MAX_CLIP_MINUTES）。"""
    begin_dt, end_dt = parse_cloud_time_range(begin, end)
    if end_dt - begin_dt > timedelta(minutes=settings.nvr_max_clip_minutes):
        raise ValueError(
            f"单次拉取时间段不能超过 {settings.nvr_max_clip_minutes} 分钟，请缩短范围"
        )
    return begin_dt, end_dt


def build_dahua_playback_url(
    settings: Settings,
    *,
    channel: int,
    begin: datetime,
    end: datetime,
) -> str:
    """构造大华 NVR 回放 URL（用户名/密码做 URL 编码，通道从 1 开始）。

    返回值包含凭据，只能传给 ffmpeg；不得写入日志、数据库、任务结果或接口响应。
    """
    if not settings.nvr_configured:
        raise NvrNotConfiguredError(settings.missing_nvr_env())
    if isinstance(channel, bool) or not isinstance(channel, int) or channel < 1:
        raise ValueError("NVR 通道号必须是不小于 1 的整数")
    if begin >= end:
        raise ValueError("开始时间必须早于结束时间")

    username = quote(settings.nvr_username, safe="")
    password = quote(settings.nvr_password, safe="")
    host = settings.nvr_host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return (
        f"rtsp://{username}:{password}@{host}:{settings.nvr_rtsp_port}"
        f"/cam/playback?channel={channel}&subtype=0"
        f"&starttime={format_dahua_time(begin)}"
        f"&endtime={format_dahua_time(end)}"
    )


def build_nvr_ffmpeg_command(
    exe: str,
    url: str,
    dest_path: str | Path,
    *,
    timeout_sec: int,
    clip_seconds: float,
) -> list[str]:
    """构造 NVR 回放拉取命令：RTSP over TCP、读写超时、限制时长、MKV 封装。"""
    read_timeout_us = max(1, int(timeout_sec)) * 1_000_000
    duration = max(0.1, float(clip_seconds))
    return [
        exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-rtsp_transport",
        "tcp",
        "-rw_timeout",
        str(read_timeout_us),
        "-i",
        url,
        "-t",
        f"{duration:.3f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c",
        "copy",
        "-f",
        "matroska",
        str(dest_path),
    ]


def _creation_flags() -> int:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return int(flags) if flags else 0


def _scrub(text: object, secrets: Iterable[str], *, limit: int = 400) -> str:
    value = redact_text(text, limit=limit)
    for secret in secrets:
        if secret:
            value = value.replace(str(secret), "<redacted>")
    return value


def _classify_ffmpeg_failure(
    stderr: bytes | str | None,
    *,
    secrets: Iterable[str],
    overall_timeout: int,
) -> NvrPullError:
    raw = (
        stderr.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes)
        else str(stderr or "")
    )
    if _AUTH_RE.search(raw):
        return NvrPullError(
            "NVR 认证失败（用户名或密码错误，或该账号无回放权限）："
            "请核对 .env 中的 NVR_USERNAME / NVR_PASSWORD"
        )
    if _CONN_REFUSED_RE.search(raw):
        return NvrPullError(
            "无法连接 NVR（连接被拒绝）：请确认 VPN/局域网已连通、"
            "NVR_HOST / NVR_RTSP_PORT 正确，且 NVR 已开启 RTSP 服务"
        )
    if _UNREACHABLE_RE.search(raw):
        return NvrPullError(
            "无法访问 NVR（网络不可达或主机名无法解析）：请确认本机已接入现场 VPN/"
            "局域网，且 NVR_HOST 为可访问的 NVR 局域网 IP"
        )
    if _TIMEOUT_RE.search(raw):
        return NvrPullError(
            f"NVR 连接超时（超过 {overall_timeout} 秒未完成拉取）："
            "请检查 VPN/局域网连通性、NVR 是否在线与通道码流"
        )
    if _NO_RECORD_RE.search(raw):
        return NvrPullError(
            "所选时间段无录像或通道不存在（NVR 未找到对应录像）："
            "请核对通道号、时间段（NVR 本地时间）及 NVR 本地硬盘录像"
        )
    if _RESET_RE.search(raw):
        return NvrPullError(
            "NVR 中断了回放连接（未返回有效视频流）：请检查 VPN 稳定性、"
            "通道是否在线以及该时段是否有录像"
        )
    detail = _scrub(stderr_tail(raw, lines=3) or "未知错误", secrets, limit=300)
    return NvrPullError(f"ffmpeg 拉取 NVR 录像失败：{detail}")


def _remove_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _kill_process(proc: subprocess.Popen[bytes]) -> None:
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except Exception:
        pass


def download_nvr_clip(
    url: str,
    dest_path: str | Path,
    exe: str,
    *,
    timeout_sec: int = 30,
    clip_seconds: float,
    overall_timeout_sec: int | None = None,
    secrets: Iterable[str] = (),
) -> Path:
    """用 ffmpeg 从大华 NVR 回放地址拉取录像到 dest_path。

    timeout_sec 为连接/读写空闲超时（透传 -rw_timeout）；进程总超时默认为
    片段时长 + timeout_sec，超时会杀掉 ffmpeg 子进程并清理不完整文件。
    异常消息不包含带凭据 URL，也不回显密码。
    """
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        _remove_file(dest)

    secret_list = [str(s) for s in secrets if s]
    timeout_value = max(1, int(timeout_sec))
    duration = max(0.1, float(clip_seconds))
    overall_timeout = (
        max(1, int(overall_timeout_sec))
        if overall_timeout_sec is not None
        else max(1, int(math.ceil(duration))) + timeout_value
    )
    cmd = build_nvr_ffmpeg_command(
        exe, url, dest, timeout_sec=timeout_value, clip_seconds=duration
    )
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_creation_flags(),
        )
    except FileNotFoundError as exc:
        raise NvrPullError("无法启动 ffmpeg：可执行文件不存在") from exc
    except OSError as exc:
        raise NvrPullError(
            f"无法启动 ffmpeg：{_scrub(exc, secret_list, limit=200)}"
        ) from exc

    try:
        _stdout, stderr = proc.communicate(timeout=overall_timeout)
    except subprocess.TimeoutExpired:
        _kill_process(proc)
        _remove_file(dest)
        raise NvrPullError(
            f"拉取 NVR 录像超时（超过 {overall_timeout} 秒），已终止 ffmpeg 子进程；"
            "请检查 VPN/局域网连通性、NVR 通道与录像时间段"
        ) from None
    except BaseException:
        _kill_process(proc)
        _remove_file(dest)
        raise

    if proc.returncode != 0:
        _remove_file(dest)
        raise _classify_ffmpeg_failure(
            stderr, secrets=secret_list, overall_timeout=overall_timeout
        )
    if not dest.is_file() or dest.stat().st_size <= 0:
        _remove_file(dest)
        raise NvrPullError(
            "NVR 未返回有效录像（ffmpeg 正常退出但没有生成视频文件）："
            "可能该时间段无录像或通道号/回放时间不正确"
        )
    return dest
