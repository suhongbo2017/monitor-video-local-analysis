"""时间解析与分段工具（云录像时间按设备本地时间、无时区处理）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

CLOUD_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def utc_now() -> str:
    """统一使用 UTC ISO 时间记录服务端事件。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_cloud_time(value: str | datetime) -> datetime:
    """解析乐橙接口使用的时间：naive 本地时间，格式 yyyy-MM-dd HH:mm:ss。

    兼容 ISO 风格的 T 分隔与省略秒，但拒绝带时区的输入，避免混用时区。
    """
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value or "").strip()
        if not raw:
            raise ValueError("时间不能为空，格式应为 YYYY-MM-DD HH:MM:SS")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(
                f"时间格式无效：{raw!r}，应为 YYYY-MM-DD HH:MM:SS"
            ) from exc
    if parsed.tzinfo is not None:
        raise ValueError("时间不能携带时区，请使用设备本地时间（YYYY-MM-DD HH:MM:SS）")
    return parsed.replace(microsecond=0)


def format_cloud_time(value: datetime) -> str:
    return value.strftime(CLOUD_TIME_FORMAT)


def parse_cloud_time_range(
    begin: str | datetime, end: str | datetime
) -> tuple[datetime, datetime]:
    begin_dt = parse_cloud_time(begin)
    end_dt = parse_cloud_time(end)
    if begin_dt >= end_dt:
        raise ValueError("开始时间必须早于结束时间")
    return begin_dt, end_dt


def is_same_calendar_day(a: datetime, b: datetime) -> bool:
    return a.date() == b.date()


def split_time_range(
    begin: datetime,
    end: datetime,
    max_span: timedelta = timedelta(hours=24),
) -> list[tuple[datetime, datetime]]:
    """把 [begin, end) 拆成连续且每段不超过 max_span 的区间。"""
    if max_span <= timedelta(0):
        raise ValueError("max_span 必须大于 0")
    if begin >= end:
        raise ValueError("开始时间必须早于结束时间")
    segments: list[tuple[datetime, datetime]] = []
    cursor = begin
    while cursor < end:
        next_cursor = min(cursor + max_span, end)
        segments.append((cursor, next_cursor))
        cursor = next_cursor
    return segments


def split_time_range_24h(
    begin: datetime, end: datetime
) -> list[tuple[datetime, datetime]]:
    """乐橙 createDeviceFlvLive 回放最大跨度 24 小时，可跨自然日。"""
    return split_time_range(begin, end, timedelta(hours=24))
