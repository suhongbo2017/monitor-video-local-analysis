"""UTC 时间工具。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def format_utc(value: datetime) -> str:
    """把带时区时间格式化为统一 UTC RFC3339（秒精度，Z 结尾）。"""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> str:
    """统一使用 UTC ISO 时间记录服务端事件。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_after(seconds: float, *, base: datetime | None = None) -> str:
    """当前 UTC 时间之后 N 秒的 RFC3339 字符串（用于临时文件过期时间）。"""
    start = base or datetime.now(timezone.utc)
    return format_utc(start + timedelta(seconds=float(seconds)))
