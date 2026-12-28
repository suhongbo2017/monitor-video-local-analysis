"""UTC 时间工具。"""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> str:
    """统一使用 UTC ISO 时间记录服务端事件。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
