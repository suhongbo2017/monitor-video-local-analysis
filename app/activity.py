"""人形活动索引扫描、活动片段浏览器播放与任意时间段 NVR 下载。

约束（item 58 / item 61）：
- 所有视频流量只经本机 FastAPI 与 VPS MiBeeNvr 国标平台（SSH 隧道），不调用任何乐橙云接口；
- 固定 1 fps 采样做人形检测；相邻检出间隔 ≤30 秒合并为同一活动段；
- 扫描按需触发，单通道单次最多 24 小时，按 60 秒（可配置）分块串行；已完成分块可复用、失败/取消可续扫；
- 播放/下载均原样拉取 MiBeeNvr 原始 MP4（H.265 不转码），单次最长 10 分钟；
- 同一时刻只允许 1 路串行拉流/检测（共用 pipeline.operation_lock）；
- VPS 不留存录像：下载成功后立即删除 MiBeeNvr 上对应录像并复核；本地临时文件用后/TTL 清理。
"""

from __future__ import annotations

import logging
import math
import re
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from PIL import Image

from .config import Settings
from .db import Database
from .detector import MODEL_DISPLAY_NAME
from .media import MediaError, extract_frames, probe_video, probe_video_codec, resolve_ffmpeg
from .mibeenvr import (
    MiBeeNvrNotConfiguredError,
    format_rfc3339,
    parse_rfc3339,
    validate_identifier,
)
from .pipeline import Gb28181Error, OperationCancelled, VideoPipeline
from .timeutil import utc_after, utc_now

logger = logging.getLogger("monitor_video.activity")

# 固定 1 fps 采样；相邻检出（采样时间戳差）≤30 秒合并为同一段。
ACTIVITY_SAMPLE_FPS = 1.0
ACTIVITY_SAMPLE_INTERVAL = 1.0
ACTIVITY_MERGE_GAP_SEC = 30.0
# 段结束时间 = 最后一次检出 + 1 秒；因此数据库按区间合并时容差 = 30 - 1 = 29 秒。
_SEGMENT_MERGE_TOLERANCE_SEC = ACTIVITY_MERGE_GAP_SEC - ACTIVITY_SAMPLE_INTERVAL
MAX_ACTIVITY_QUERY_DAYS = 31
DEFAULT_DISPLAY_TZ = "+08:00"

_TZ_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


class ActivityConflictError(RuntimeError):
    """已有扫描任务进行中。"""


class ResourceNotFoundError(LookupError):
    """活动片段/扫描任务/临时文件不存在或已清理。"""


def _parse_tz_offset(value: Any) -> timezone:
    text = str(value or DEFAULT_DISPLAY_TZ).strip()
    if text.upper() in {"Z", "UTC"}:
        return timezone.utc
    match = _TZ_OFFSET_RE.match(text)
    if not match:
        raise ValueError("tz_offset 格式非法，应为 +08:00 或 -05:00 这类时区偏移")
    sign, hours_text, minutes_text = match.groups()
    hours = int(hours_text)
    minutes = int(minutes_text)
    if hours > 14 or minutes > 59:
        raise ValueError("tz_offset 超出有效范围（-14:00 ~ +14:00）")
    delta = timedelta(hours=hours, minutes=minutes)
    if sign == "-":
        delta = -delta
    return timezone(delta)


def _parse_date(value: Any, label: str) -> date:
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label}格式非法（应为 YYYY-MM-DD）") from exc


def resolve_activity_range(
    *,
    start: Any = None,
    end: Any = None,
    date_value: Any = None,
    start_date: Any = None,
    end_date: Any = None,
    tz_offset: Any = None,
    default_hours: int = 24,
    max_days: int = MAX_ACTIVITY_QUERY_DAYS,
) -> tuple[datetime, datetime]:
    """解析活动时间段查询范围：支持 date / start_date+end_date / start+end（RFC3339）。"""
    tz = _parse_tz_offset(tz_offset)
    has_start = bool(str(start or "").strip())
    has_end = bool(str(end or "").strip())
    has_date = bool(str(date_value or "").strip())
    has_start_date = bool(str(start_date or "").strip())
    has_end_date = bool(str(end_date or "").strip())

    if has_date:
        if has_start or has_end or has_start_date or has_end_date:
            raise ValueError("date 不能与 start/end/start_date/end_date 同时使用")
        day = _parse_date(date_value, "date ")
        range_start = datetime(day.year, day.month, day.day, tzinfo=tz)
        range_end = range_start + timedelta(days=1)
    elif has_start_date or has_end_date:
        if has_start or has_end:
            raise ValueError("start_date/end_date 不能与 start/end 同时使用")
        first_day = _parse_date(start_date or end_date, "start_date " if has_start_date else "end_date ")
        last_day = _parse_date(end_date or start_date, "end_date ")
        if last_day < first_day:
            raise ValueError("end_date 不能早于 start_date")
        range_start = datetime(first_day.year, first_day.month, first_day.day, tzinfo=tz)
        range_end = datetime(last_day.year, last_day.month, last_day.day, tzinfo=tz) + timedelta(days=1)
    elif has_start or has_end:
        if not (has_start and has_end):
            raise ValueError("开始时间和结束时间必须同时提供")
        range_start = parse_rfc3339(start, "开始时间")
        range_end = parse_rfc3339(end, "结束时间")
    else:
        range_end = datetime.now(timezone.utc)
        range_start = range_end - timedelta(hours=default_hours)

    if range_end <= range_start:
        raise ValueError("结束时间必须晚于开始时间")
    if range_end - range_start > timedelta(days=max_days):
        raise ValueError(f"查询时间范围不能超过 {max_days} 天")
    return range_start, range_end


def split_interval(
    start: datetime, end: datetime, chunk_sec: int
) -> list[tuple[datetime, datetime]]:
    if end <= start:
        return []
    step = timedelta(seconds=max(1, int(chunk_sec)))
    chunks: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + step, end)
        chunks.append((cursor, nxt))
        cursor = nxt
    return chunks


def merge_intervals(
    intervals: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    ordered = sorted((s, e) for s, e in intervals if e > s)
    if not ordered:
        return []
    merged: list[tuple[datetime, datetime]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def subtract_intervals(
    start: datetime,
    end: datetime,
    covered: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """返回 [start,end] 中未被 covered 覆盖的区间。"""
    clipped: list[tuple[datetime, datetime]] = []
    for c_start, c_end in covered:
        s = max(c_start, start)
        e = min(c_end, end)
        if e > s:
            clipped.append((s, e))
    merged = merge_intervals(clipped)
    missing: list[tuple[datetime, datetime]] = []
    cursor = start
    for c_start, c_end in merged:
        if c_start > cursor:
            missing.append((cursor, min(c_start, end)))
        cursor = max(cursor, c_end)
        if cursor >= end:
            break
    if cursor < end:
        missing.append((cursor, end))
    return [(s, e) for s, e in missing if e > s]


def normalize_activity_scan(
    settings: Settings, payload: dict[str, Any] | None
) -> dict[str, Any]:
    data = dict(payload or {})
    channel_id = validate_identifier(data.get("channel_id"), "通道 ID")
    start_dt = parse_rfc3339(data.get("start"), "开始时间")
    end_dt = parse_rfc3339(data.get("end"), "结束时间")
    if end_dt <= start_dt:
        raise ValueError("结束时间必须晚于开始时间")
    max_hours = int(settings.activity_scan_max_hours)
    span_hours = (end_dt - start_dt).total_seconds() / 3600.0
    if end_dt - start_dt > timedelta(hours=max_hours):
        raise ValueError(
            f"单次扫描时间范围不能超过 {max_hours} 小时（当前 {span_hours:.1f} 小时），"
            "请缩小时间范围后分多次扫描"
        )
    return {
        "channel_id": channel_id,
        "start": format_rfc3339(start_dt),
        "end": format_rfc3339(end_dt),
        "chunk_sec": int(settings.activity_chunk_sec),
        "sample_fps": ACTIVITY_SAMPLE_FPS,
        "confidence_threshold": settings.confidence_threshold,
        "iou_threshold": settings.iou_threshold,
        "input_size": settings.model_input_size,
    }


def normalize_activity_playback(
    settings: Settings, payload: dict[str, Any] | None
) -> tuple[dict[str, Any], str | None]:
    data = dict(payload or {})
    channel_id = validate_identifier(data.get("channel_id"), "通道 ID")
    start_dt = parse_rfc3339(data.get("start"), "开始时间")
    end_dt = parse_rfc3339(data.get("end"), "结束时间")
    if end_dt <= start_dt:
        raise ValueError("结束时间必须晚于开始时间")
    if end_dt - start_dt > timedelta(days=1):
        raise ValueError("播放请求时间范围不能超过 24 小时")
    max_sec = int(settings.playback_max_sec)
    requested_sec = (end_dt - start_dt).total_seconds()
    clamped = requested_sec > max_sec
    effective_end = min(end_dt, start_dt + timedelta(seconds=max_sec)) if clamped else end_dt
    notice = None
    if clamped:
        notice = (
            f"所选片段时长 {requested_sec:.0f} 秒超过单次播放上限 {max_sec} 秒（10 分钟），"
            f"仅拉取开始起 {max_sec} 秒"
        )
    return (
        {
            "channel_id": channel_id,
            "requested_start": format_rfc3339(start_dt),
            "requested_end": format_rfc3339(end_dt),
            "start": format_rfc3339(start_dt),
            "end": format_rfc3339(effective_end),
            "duration_sec": (effective_end - start_dt).total_seconds(),
            "clamped": clamped,
            "playback_max_sec": max_sec,
            "notice": notice,
        },
        notice,
    )


def normalize_nvr_download(
    settings: Settings, channel_id: str, payload: dict[str, Any] | None
) -> dict[str, Any]:
    channel = validate_identifier(channel_id, "通道 ID")
    data = dict(payload or {})
    start_dt = parse_rfc3339(data.get("start"), "开始时间")
    end_dt = parse_rfc3339(data.get("end"), "结束时间")
    if end_dt <= start_dt:
        raise ValueError("结束时间必须晚于开始时间")
    max_sec = int(settings.download_max_sec)
    duration = (end_dt - start_dt).total_seconds()
    if duration > max_sec:
        raise ValueError(
            f"下载时长 {duration:.0f} 秒超过单次上限 {max_sec} 秒（10 分钟），"
            "请缩短时间段后重试"
        )
    return {
        "channel_id": channel,
        "start": format_rfc3339(start_dt),
        "end": format_rfc3339(end_dt),
        "duration_sec": duration,
        "download_max_sec": max_sec,
        "download_max_mb": int(settings.download_max_mb),
    }


def build_segments_from_positives(
    positives: list[dict[str, Any]],
    window_start: datetime,
    window_end: datetime,
    *,
    merge_gap_sec: float = ACTIVITY_MERGE_GAP_SEC,
    sample_interval: float = ACTIVITY_SAMPLE_INTERVAL,
) -> list[dict[str, Any]]:
    """把 1 fps 正样本合并为活动段：相邻检出时间戳差 ≤30 秒合并。"""
    if not positives:
        return []
    groups: list[dict[str, Any]] = []
    for sample in sorted(positives, key=lambda item: item["timestamp"]):
        ts: datetime = sample["timestamp"]
        person_count = int(sample["person_count"])
        confidence = float(sample["max_confidence"])
        if groups:
            cur = groups[-1]
            if (ts - cur["last_ts"]).total_seconds() <= merge_gap_sec:
                cur["last_ts"] = ts
                cur["samples"] += 1
                cur["sum_persons"] += person_count
                cur["sum_conf"] += confidence
                cur["max_persons"] = max(cur["max_persons"], person_count)
                cur["max_confidence"] = max(cur["max_confidence"], confidence)
                continue
        groups.append(
            {
                "first_ts": ts,
                "last_ts": ts,
                "samples": 1,
                "sum_persons": person_count,
                "sum_conf": confidence,
                "max_persons": person_count,
                "max_confidence": confidence,
            }
        )
    segments: list[dict[str, Any]] = []
    for group in groups:
        start = group["first_ts"]
        end = group["last_ts"] + timedelta(seconds=sample_interval)
        if end > window_end:
            end = window_end
        if end <= start:
            end = start + timedelta(seconds=sample_interval)
        samples = max(1, int(group["samples"]))
        segments.append(
            {
                "start_time": format_rfc3339(start),
                "end_time": format_rfc3339(end),
                "duration_sec": round((end - start).total_seconds(), 3),
                "max_persons": int(group["max_persons"]),
                "avg_persons": round(group["sum_persons"] / samples, 4),
                "max_confidence": round(float(group["max_confidence"]), 4),
                "avg_confidence": round(group["sum_conf"] / samples, 4),
                "samples": samples,
                "sample_fps": float(sample_interval and 1.0 / sample_interval),
            }
        )
    return segments


def _safe_file_part(value: Any, limit: int = 48) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("_.")
    return (text or "x")[:limit]


def _compact_iso(value: str) -> str:
    return (
        str(value or "")
        .replace("-", "")
        .replace(":", "")
        .replace("T", "T")
    )


def _download_filename(channel_id: str, start: str, end: str) -> str:
    return (
        f"nvr_{_safe_file_part(channel_id)}_{_compact_iso(start)}_{_compact_iso(end)}.mp4"
    )


def concat_original_files(
    files: list[Path], dest: Path, exe: str
) -> Path:
    """多个原始录像片段按顺序复制拼接（-c copy，不转码）；单文件直接返回。"""
    if not files:
        raise MediaError("没有可用的录像文件")
    if len(files) == 1:
        return files[0]
    dest.parent.mkdir(parents=True, exist_ok=True)
    list_file = dest.with_suffix(".concat.txt")
    lines = []
    for path in files:
        resolved = path.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{resolved}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        import subprocess

        cmd = [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(dest),
        ]
        flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        proc = subprocess.run(cmd, capture_output=True, timeout=120, creationflags=flags)
        if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size <= 0:
            detail = (proc.stderr or b"").decode("utf-8", errors="replace")[-300:]
            dest.unlink(missing_ok=True)
            raise MediaError(f"合并多个原始录像片段失败（不转码）：{detail or '未知错误'}")
        return dest
    except MediaError:
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise MediaError(f"合并多个原始录像片段失败（不转码）：{type(exc).__name__}") from exc
    finally:
        list_file.unlink(missing_ok=True)


class ActivityService:
    def __init__(self, pipeline: VideoPipeline):
        self.pipeline = pipeline
        self.settings: Settings = pipeline.settings
        self.db: Database = pipeline.db
        self.mibee = pipeline.mibee
        self.tasks = pipeline.tasks
        self._cancel_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._submit_lock = threading.Lock()
        self._cleanup_stop = threading.Event()
        self._cleanup_thread: threading.Thread | None = None

    # ---------------- 通用 / 配置 ----------------

    def limits(self) -> dict[str, Any]:
        return {
            "activity": {
                "sample_fps": ACTIVITY_SAMPLE_FPS,
                "merge_gap_sec": ACTIVITY_MERGE_GAP_SEC,
                "chunk_sec": int(self.settings.activity_chunk_sec),
                "scan_max_hours": int(self.settings.activity_scan_max_hours),
                "scan_max_sec": int(self.settings.activity_scan_max_hours) * 3600,
                "playback_max_sec": int(self.settings.playback_max_sec),
                "playback_ttl_sec": int(self.settings.playback_ttl_sec),
                "download_max_sec": int(self.settings.download_max_sec),
                "download_max_mb": int(self.settings.download_max_mb),
                "download_max_bytes": int(self.settings.download_max_bytes),
                "download_ttl_sec": int(self.settings.download_ttl_sec),
                "transcode": False,
                "traffic": "MiBeeNvr GB28181 (VPS 47.116.199.150, 本机隧道 127.0.0.1:19090)；不调用乐橙云",
            }
        }

    @contextmanager
    def _operation(
        self, cancel_event: threading.Event | None = None
    ) -> Iterator[None]:
        lock = self.pipeline.operation_lock
        while not lock.acquire(timeout=0.2):
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelled("用户取消")
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelled("用户取消")
            yield
        finally:
            lock.release()

    def _require_configured(self) -> None:
        if not self.mibee.configured:
            raise MiBeeNvrNotConfiguredError(self.mibee.missing_environment())

    def _safe_data_path(self, rel_path: str) -> Path | None:
        try:
            root = self.settings.data_dir.resolve()
            target = (self.settings.data_dir / str(rel_path)).resolve()
            target.relative_to(root)
            return target
        except (ValueError, OSError):
            return None

    def _remove_media_file(self, row: dict[str, Any]) -> bool:
        target = self._safe_data_path(str(row.get("file_path") or ""))
        if target is None:
            return False
        if target.is_file():
            try:
                target.unlink()
                return True
            except OSError as exc:
                logger.error("删除临时媒体文件失败 %s：%s", row.get("id"), type(exc).__name__)
                return False
        return False

    # ---------------- 活动时间段查询 ----------------

    def coverage(
        self, channel_id: str, start: str, end: str
    ) -> dict[str, Any]:
        start_dt = parse_rfc3339(start, "开始时间")
        end_dt = parse_rfc3339(end, "结束时间")
        rows = self.db.list_activity_scan_chunks(
            channel_id=channel_id,
            status="succeeded",
            start=format_rfc3339(start_dt),
            end=format_rfc3339(end_dt),
        )
        intervals: list[tuple[datetime, datetime]] = []
        for row in rows:
            try:
                c_start = max(parse_rfc3339(row["window_start"]), start_dt)
                c_end = min(parse_rfc3339(row["window_end"]), end_dt)
            except ValueError:
                continue
            if c_end > c_start:
                intervals.append((c_start, c_end))
        merged = merge_intervals(intervals)
        covered = sum((e - s).total_seconds() for s, e in merged)
        total = max(0.0, (end_dt - start_dt).total_seconds())
        return {
            "covered_seconds": round(covered, 3),
            "total_seconds": round(total, 3),
            "covered_percent": round(100.0 * covered / total, 2) if total > 0 else 0.0,
            "intervals": [
                {"start": format_rfc3339(s), "end": format_rfc3339(e)}
                for s, e in merged
            ],
        }

    def query_segments(
        self,
        *,
        channel_id: Any,
        start: Any = None,
        end: Any = None,
        date_value: Any = None,
        start_date: Any = None,
        end_date: Any = None,
        tz_offset: Any = None,
    ) -> dict[str, Any]:
        channel = validate_identifier(channel_id, "通道 ID")
        start_dt, end_dt = resolve_activity_range(
            start=start,
            end=end,
            date_value=date_value,
            start_date=start_date,
            end_date=end_date,
            tz_offset=tz_offset,
        )
        start_iso = format_rfc3339(start_dt)
        end_iso = format_rfc3339(end_dt)
        segments = self.db.list_activity_segments(channel, start_iso, end_iso)
        return {
            "channel_id": channel,
            "start": start_iso,
            "end": end_iso,
            "count": len(segments),
            "segments": segments,
            "coverage": self.coverage(channel, start_iso, end_iso),
        }

    # ---------------- 扫描任务 ----------------

    def _active_scan_task(self) -> dict[str, Any] | None:
        for task in self.db.list_tasks(limit=50, task_type="activity_scan"):
            if task.get("status") in {"queued", "running"}:
                return task
        return None

    def submit_scan(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        self._require_configured()
        opts = normalize_activity_scan(self.settings, payload)
        with self._submit_lock:
            active = self._active_scan_task()
            if active is not None:
                raise ActivityConflictError(
                    f"已有扫描任务正在进行（{active.get('id')}），请等待完成或取消后再提交"
                )
            task_id = uuid4().hex
            self.db.create_task(
                task_id=task_id,
                task_type="activity_scan",
                params=opts,
                message="排队中",
            )
            cancel_event = threading.Event()
            with self._cancel_lock:
                self._cancel_events[task_id] = cancel_event
            self.tasks.submit(
                task_id, lambda: self.run_scan_task(task_id, cancel_event)
            )
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def cancel_scan(self, task_id: str) -> dict[str, Any]:
        task = self.db.get_task(str(task_id))
        if task is None or task.get("type") != "activity_scan":
            raise ResourceNotFoundError("扫描任务不存在")
        status = str(task.get("status") or "")
        if status not in {"queued", "running"}:
            return {
                "task_id": str(task_id),
                "status": status,
                "cancel_requested": False,
                "message": "任务已结束，无需取消",
            }
        with self._cancel_lock:
            event = self._cancel_events.get(str(task_id))
            if event is not None:
                event.set()
        return {
            "task_id": str(task_id),
            "status": status,
            "cancel_requested": event is not None,
            "message": "已请求取消，将在当前分块/拉取安全停止后结束" if event is not None else "任务即将结束",
        }

    def list_scans(self, limit: int = 20) -> list[dict[str, Any]]:
        count = max(1, min(int(limit), 100))
        return self.db.list_tasks(limit=count, task_type="activity_scan")

    def get_scan_status(self, task_id: str) -> dict[str, Any]:
        task = self.db.get_task(str(task_id))
        if task is None or task.get("type") != "activity_scan":
            raise ResourceNotFoundError("扫描任务不存在")
        params = task.get("params") or {}
        chunks = self.db.list_activity_scan_chunks(task_id=str(task_id))
        coverage = None
        if params.get("channel_id") and params.get("start") and params.get("end"):
            coverage = self.coverage(
                str(params["channel_id"]), str(params["start"]), str(params["end"])
            )
        return {"task": task, "chunks": chunks, "coverage": coverage}

    def run_scan_task(self, task_id: str, cancel_event: threading.Event) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始扫描人形活动时间段...",
        )
        try:
            result = self._execute_scan(
                task_id,
                params,
                cancel_event,
                progress_cb=lambda p, m: self.db.update_task(
                    task_id, progress=max(1, min(99, int(p))), message=m
                ),
            )
            if result.get("cancelled"):
                self.db.update_task(
                    task_id,
                    status="cancelled",
                    progress=max(1, min(99, int(result.get("progress") or 1))),
                    message=str(result.get("message") or "扫描已取消"),
                    result=result,
                    error="用户取消扫描",
                    finished_at=utc_now(),
                )
                return
            self.db.update_task(
                task_id,
                status="succeeded",
                progress=100,
                message=str(result.get("message") or "扫描完成"),
                result=result,
                error=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            message = self.pipeline.error_text(exc)
            logger.error("activity scan task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )
        finally:
            with self._cancel_lock:
                self._cancel_events.pop(task_id, None)

    def _segment_from_detections(
        self,
        *,
        task_id: str,
        channel_id: str,
        chunk_start: datetime,
        chunk_end: datetime,
        combined_video: Path,
        model_name: str,
        detector: Any,
    ) -> tuple[list[dict[str, Any]], int, int]:
        """抽帧（1fps）+ 人形检测；返回 (分块内合并后的片段, 采样帧数, 检出帧数)。"""
        exe = resolve_ffmpeg(self.settings)
        info = probe_video(combined_video, exe)
        duration_sec = max(0.0, (chunk_end - chunk_start).total_seconds())
        max_frames = max(1, int(math.ceil(duration_sec * ACTIVITY_SAMPLE_FPS)) + 1)
        work_dir = combined_video.parent / "frames"
        extracted = extract_frames(
            combined_video,
            work_dir,
            exe,
            fps=ACTIVITY_SAMPLE_FPS,
            max_frames=max_frames,
            max_width=self.settings.frame_max_width,
            source_width=int(info.width or 0) or None,
            timeout_sec=self.settings.ffmpeg_extract_timeout_sec,
        )
        positives: list[dict[str, Any]] = []
        samples_total = 0
        for frame in extracted:
            if frame.timestamp_sec >= duration_sec - 1e-9:
                continue
            try:
                with Image.open(frame.path) as image_file:
                    image = image_file.convert("RGB")
            except Exception as exc:
                raise MediaError(
                    f"读取抽帧图像失败（第 {frame.frame_index} 帧）：{type(exc).__name__}"
                ) from exc
            raw, _inference_ms = detector.detect(
                image,
                confidence_threshold=self.settings.confidence_threshold,
                iou_threshold=self.settings.iou_threshold,
            )
            detections = self.pipeline._normalize_detections(raw)
            persons = [
                det
                for det in detections
                if str(det.get("class_name") or "person") == "person"
            ]
            samples_total += 1
            if persons:
                max_conf = max(float(det.get("confidence") or 0.0) for det in persons)
                positives.append(
                    {
                        "timestamp": chunk_start
                        + timedelta(seconds=float(frame.timestamp_sec)),
                        "person_count": len(persons),
                        "max_confidence": max_conf,
                    }
                )
        segments = build_segments_from_positives(
            positives, chunk_start, chunk_end
        )
        for segment in segments:
            self.db.merge_activity_segment(
                channel_id=channel_id,
                start_time=segment["start_time"],
                end_time=segment["end_time"],
                max_persons=segment["max_persons"],
                avg_persons=segment["avg_persons"],
                max_confidence=segment["max_confidence"],
                avg_confidence=segment["avg_confidence"],
                samples=segment["samples"],
                sample_fps=ACTIVITY_SAMPLE_FPS,
                model_name=model_name,
                source_task_id=task_id,
                reused=False,
                tolerance_sec=_SEGMENT_MERGE_TOLERANCE_SEC,
            )
        return segments, samples_total, len(positives)

    def _build_scan_result(
        self,
        *,
        params: dict[str, Any],
        channel: dict[str, Any] | None,
        chunks: list[dict[str, Any]],
        reused_chunks: int,
        scanned_chunks: int,
        recordings_total: int,
        frames_total: int,
        frames_with_person: int,
        cancelled: bool = False,
        progress: int = 0,
    ) -> dict[str, Any]:
        channel_id = str(params["channel_id"])
        start = str(params["start"])
        end = str(params["end"])
        segments = self.db.list_activity_segments(channel_id, start, end)
        coverage = self.coverage(channel_id, start, end)
        if cancelled:
            message = (
                f"扫描已取消：已完成 {scanned_chunks} 个新分块、复用 {reused_chunks} 个分块；"
                f"已发现 {len(segments)} 个活动片段（再次扫描同一范围会自动从已完成分块续扫）"
            )
        elif scanned_chunks == 0:
            message = (
                f"扫描完成：全部 {reused_chunks} 个分块命中已有扫描覆盖（复用缓存，未重新拉流），"
                f"共 {len(segments)} 个活动片段"
            )
        else:
            message = (
                f"扫描完成：新扫描 {scanned_chunks} 块、复用 {reused_chunks} 块，"
                f"发现 {len(segments)} 个活动片段"
            )
        return {
            "channel_id": channel_id,
            "channel_name": str((channel or {}).get("name") or ""),
            "camera_id": str(
                (channel or {}).get("camera_id") or f"gb-{channel_id}"
            ),
            "start": start,
            "end": end,
            "sample_fps": ACTIVITY_SAMPLE_FPS,
            "merge_gap_sec": ACTIVITY_MERGE_GAP_SEC,
            "confidence_threshold": params.get("confidence_threshold"),
            "chunk_sec": params.get("chunk_sec"),
            "chunks_total": len(chunks),
            "chunks_reused": reused_chunks,
            "chunks_scanned": scanned_chunks,
            "reused": scanned_chunks == 0 and reused_chunks > 0,
            "recordings_total": recordings_total,
            "frames_total": frames_total,
            "frames_with_person": frames_with_person,
            "segments_found": len(segments),
            "segments": segments,
            "coverage": coverage,
            "cancelled": cancelled,
            "progress": progress,
            "message": message,
        }

    def _execute_scan(
        self,
        task_id: str,
        params: dict[str, Any],
        cancel_event: threading.Event,
        *,
        progress_cb: Any = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(1, min(99, int(percent))), message)

        channel_id = validate_identifier(params.get("channel_id"), "通道 ID")
        start_dt = parse_rfc3339(params.get("start"), "开始时间")
        end_dt = parse_rfc3339(params.get("end"), "结束时间")
        if end_dt <= start_dt:
            raise Gb28181Error("结束时间必须晚于开始时间")
        start_iso = format_rfc3339(start_dt)
        end_iso = format_rfc3339(end_dt)
        chunk_sec = int(params.get("chunk_sec") or self.settings.activity_chunk_sec)

        # 1) 覆盖复用：找出已成功扫描覆盖的区间；未覆盖区间按 chunk_sec 分块。
        covered_rows = self.db.list_activity_scan_chunks(
            channel_id=channel_id,
            status="succeeded",
            start=start_iso,
            end=end_iso,
        )
        covered_intervals: list[tuple[datetime, datetime]] = []
        for row in covered_rows:
            try:
                s = max(parse_rfc3339(row["window_start"]), start_dt)
                e = min(parse_rfc3339(row["window_end"]), end_dt)
            except ValueError:
                continue
            if e > s:
                covered_intervals.append((s, e))
        covered_merged = merge_intervals(covered_intervals)
        plan_rows: list[dict[str, Any]] = []
        for c_start, c_end in covered_merged:
            for s, e in split_interval(c_start, c_end, chunk_sec):
                plan_rows.append(
                    {
                        "window_start": format_rfc3339(s),
                        "window_end": format_rfc3339(e),
                        "status": "succeeded",
                        "reused": True,
                        "sample_fps": ACTIVITY_SAMPLE_FPS,
                    }
                )
        uncovered = subtract_intervals(start_dt, end_dt, covered_merged)
        for u_start, u_end in uncovered:
            for s, e in split_interval(u_start, u_end, chunk_sec):
                plan_rows.append(
                    {
                        "window_start": format_rfc3339(s),
                        "window_end": format_rfc3339(e),
                        "status": "pending",
                        "reused": False,
                        "sample_fps": ACTIVITY_SAMPLE_FPS,
                    }
                )
        plan_rows.sort(key=lambda item: item["window_start"])
        chunks = self.db.create_activity_scan_chunks(task_id, channel_id, plan_rows)
        total_chunks = len(chunks)
        reused_chunks = sum(1 for c in chunks if c.get("reused"))
        done_chunks = reused_chunks
        scanned_chunks = 0
        recordings_total = 0
        frames_total_total = 0
        frames_with_person_total = 0
        channel: dict[str, Any] | None = None

        # 复用分块：标记已有活动片段为复用缓存。
        for chunk in chunks:
            if chunk.get("reused"):
                self.db.mark_activity_segments_reused(
                    channel_id,
                    str(chunk["window_start"]),
                    str(chunk["window_end"]),
                )

        pending = [c for c in chunks if not c.get("reused")]
        if not pending:
            progress = 99
            result = self._build_scan_result(
                params=params,
                channel=None,
                chunks=chunks,
                reused_chunks=reused_chunks,
                scanned_chunks=0,
                recordings_total=0,
                frames_total=0,
                frames_with_person=0,
                progress=progress,
            )
            report(99, result["message"])
            return result

        def compute_progress(fraction: float = 0.0) -> int:
            if total_chunks <= 0:
                return 50
            return max(2, min(98, 2 + int(96 * (done_chunks + fraction) / total_chunks)))

        report(
            compute_progress(),
            f"扫描计划：共 {total_chunks} 块（复用 {reused_chunks} 块，待扫描 {len(pending)} 块，每块≤{chunk_sec} 秒）",
        )

        # 首次需要拉流时才读取通道信息（全命中缓存不访问 VPS）。
        try:
            with self._operation(cancel_event):
                channel = self.pipeline.resolve_gb_channel(channel_id)
        except OperationCancelled:
            # 尚未开始分块：标记全部待扫描分块为已取消并返回
            for chunk in pending:
                self.db.update_activity_scan_chunk(chunk["id"], status="cancelled", error="用户取消")
            result = self._build_scan_result(
                params=params,
                channel=None,
                chunks=self.db.list_activity_scan_chunks(task_id=task_id),
                reused_chunks=reused_chunks,
                scanned_chunks=0,
                recordings_total=0,
                frames_total=0,
                frames_with_person=0,
                cancelled=True,
                progress=compute_progress(),
            )
            return result
        except Exception as exc:
            message = self.pipeline.error_text(exc)
            for chunk in pending:
                self.db.update_activity_scan_chunk(
                    chunk["id"], status="failed", error=message
                )
            raise Gb28181Error(f"读取通道信息失败：{message}") from exc

        detector = None
        model_name = MODEL_DISPLAY_NAME
        try:
            options = {
                "input_size": self.settings.model_input_size,
                "confidence_threshold": self.settings.confidence_threshold,
                "iou_threshold": self.settings.iou_threshold,
                "frame_fps": ACTIVITY_SAMPLE_FPS,
            }
            detector = self.pipeline._get_detector(options)
            model_name = str(getattr(detector, "model_name", MODEL_DISPLAY_NAME))
        except Exception as exc:
            message = self.pipeline.error_text(exc)
            for chunk in pending:
                self.db.update_activity_scan_chunk(
                    chunk["id"], status="failed", error=f"加载人形检测模型失败：{message}"
                )
            raise Gb28181Error(f"加载人形检测模型失败：{message}") from exc

        total_pending = len(pending)
        for index, chunk in enumerate(pending):
            chunk_id = int(chunk["id"])
            window_start = str(chunk["window_start"])
            window_end = str(chunk["window_end"])
            label = f"分块 {index + 1}/{total_pending}（{window_start} ~ {window_end}）"

            if cancel_event.is_set():
                for rest in pending[index:]:
                    self.db.update_activity_scan_chunk(
                        rest["id"], status="cancelled", error="用户取消"
                    )
                result = self._build_scan_result(
                    params=params,
                    channel=channel,
                    chunks=self.db.list_activity_scan_chunks(task_id=task_id),
                    reused_chunks=reused_chunks,
                    scanned_chunks=scanned_chunks,
                    recordings_total=recordings_total,
                    frames_total=frames_total_total,
                    frames_with_person=frames_with_person_total,
                    cancelled=True,
                    progress=compute_progress(),
                )
                return result

            self.db.update_activity_scan_chunk(chunk_id, status="running", error=None)
            report(compute_progress(), f"扫描{label}：查询 NVR 已保存录像...")
            temp_dir = self.settings.tmp_dir / f"activity_{task_id[:8]}_{chunk_id}"
            shutil.rmtree(temp_dir, ignore_errors=True)
            try:
                chunk_start_dt = parse_rfc3339(window_start, "分块开始时间")
                chunk_end_dt = parse_rfc3339(window_end, "分块结束时间")
                with self._operation(cancel_event):
                    if cancel_event.is_set():
                        raise OperationCancelled("用户取消")
                    try:
                        records = self.mibee.list_channel_records(
                            channel_id, window_start, window_end
                        )
                    except Exception as exc:
                        raise Gb28181Error(
                            f"查询 NVR 录像索引失败：{self.pipeline.error_text(exc)}"
                        ) from exc
                    recordings_found = len(records)
                    new_segments = []
                    if recordings_found == 0:
                        self.db.update_activity_scan_chunk(
                            chunk_id,
                            status="succeeded",
                            recordings_total=0,
                            frames_total=0,
                            frames_with_person=0,
                            segments_count=0,
                            error=None,
                        )
                    else:
                        def chunk_progress(percent: int, message: str) -> None:
                            fraction = max(0.0, min(1.0, float(percent) / 100.0))
                            report(
                                compute_progress(fraction),
                                f"{label}：{message}",
                            )

                        pull = self.pipeline.fetch_nvr_window(
                            channel_id,
                            window_start,
                            window_end,
                            mode="playback",
                            channel=channel,
                            dest_dir=temp_dir,
                            progress_cb=chunk_progress,
                            cancel_event=cancel_event,
                            max_bytes=self.settings.download_max_bytes,
                        )
                        files: list[Path] = list(pull.get("files") or [])
                        if not files:
                            raise Gb28181Error("拉取完成但未获得任何录像文件")
                        exe = resolve_ffmpeg(self.settings)
                        combined = concat_original_files(
                            files, temp_dir / "combined.mp4", exe
                        )
                        if cancel_event.is_set():
                            raise OperationCancelled("用户取消")
                        report(
                            compute_progress(0.9),
                            f"{label}：1 fps 抽帧并人形检测...",
                        )
                        (
                            new_segments,
                            chunk_frames,
                            chunk_with_person,
                        ) = self._segment_from_detections(
                            task_id=task_id,
                            channel_id=channel_id,
                            chunk_start=chunk_start_dt,
                            chunk_end=chunk_end_dt,
                            combined_video=combined,
                            model_name=model_name,
                            detector=detector,
                        )
                        self.db.update_activity_scan_chunk(
                            chunk_id,
                            status="succeeded",
                            recordings_total=recordings_found,
                            frames_total=chunk_frames,
                            frames_with_person=chunk_with_person,
                            segments_count=len(new_segments),
                            error=None,
                        )
                        recordings_total += recordings_found
                        frames_total_total += chunk_frames
                        frames_with_person_total += chunk_with_person
                scanned_chunks += 1
                done_chunks += 1
                report(
                    compute_progress(),
                    f"{label}：完成"
                    + (
                        f"，{len(new_segments)} 个活动片段"
                        if recordings_found > 0 and new_segments
                        else "，未发现人形活动"
                        if recordings_found > 0
                        else "，该时间段无 NVR 录像"
                    ),
                )
            except OperationCancelled:
                self.db.update_activity_scan_chunk(
                    chunk_id, status="cancelled", error="用户取消"
                )
                for rest in pending[index + 1:]:
                    self.db.update_activity_scan_chunk(
                        rest["id"], status="cancelled", error="用户取消"
                    )
                result = self._build_scan_result(
                    params=params,
                    channel=channel,
                    chunks=self.db.list_activity_scan_chunks(task_id=task_id),
                    reused_chunks=reused_chunks,
                    scanned_chunks=scanned_chunks,
                    recordings_total=recordings_total,
                    frames_total=frames_total_total,
                    frames_with_person=frames_with_person_total,
                    cancelled=True,
                    progress=compute_progress(),
                )
                return result
            except Exception as exc:
                message = self.pipeline.error_text(exc)
                logger.error(
                    "activity scan chunk failed task=%s chunk=%s: %s",
                    task_id,
                    chunk_id,
                    message,
                )
                self.db.update_activity_scan_chunk(
                    chunk_id, status="failed", error=message
                )
                for rest in pending[index + 1:]:
                    self.db.update_activity_scan_chunk(
                        rest["id"],
                        status="cancelled",
                        error="前序分块失败，扫描中止",
                    )
                raise Gb28181Error(f"{label} 扫描失败：{message}") from exc
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)

        result = self._build_scan_result(
            params=params,
            channel=channel,
            chunks=self.db.list_activity_scan_chunks(task_id=task_id),
            reused_chunks=reused_chunks,
            scanned_chunks=scanned_chunks,
            recordings_total=recordings_total,
            frames_total=frames_total_total,
            frames_with_person=frames_with_person_total,
            progress=99,
            cancelled=False,
        )
        report(99, result["message"])
        return result

    # ---------------- 活动片段浏览器播放（原样 H.265，不转码） ----------------

    def submit_playback(
        self, payload: dict[str, Any] | None
    ) -> tuple[dict[str, Any], str | None]:
        self._require_configured()
        params, notice = normalize_activity_playback(self.settings, payload)
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="activity_playback",
            params=params,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_playback_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task, notice

    def run_playback_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="准备拉取活动片段（原始 MP4，不转码）...",
        )
        temp_dir = self.settings.tmp_dir / f"play_{task_id[:12]}"
        dest_path: Path | None = None
        media_id: str | None = None

        def report(percent: int, message: str) -> None:
            self.db.update_task(
                task_id, progress=max(1, min(99, int(percent))), message=message
            )

        try:
            channel_id = validate_identifier(params.get("channel_id"), "通道 ID")
            start = str(params.get("start") or "")
            end = str(params.get("end") or "")
            channel_name = ""
            with self._operation():
                report(3, "读取通道信息并等待串行通道空闲...")
                channel = self.pipeline.resolve_gb_channel(channel_id)
                channel_name = str(channel.get("name") or channel_id)
                shutil.rmtree(temp_dir, ignore_errors=True)
                temp_dir.mkdir(parents=True, exist_ok=True)

                def pull_progress(percent: int, message: str) -> None:
                    report(5 + int(60 * max(0, min(100, percent)) / 100.0), message)

                pull = self.pipeline.fetch_nvr_window(
                    channel_id,
                    start,
                    end,
                    mode="playback",
                    channel=channel,
                    dest_dir=temp_dir,
                    progress_cb=pull_progress,
                    max_bytes=self.settings.download_max_bytes,
                )
                files: list[Path] = list(pull.get("files") or [])
                if not files:
                    raise Gb28181Error("拉取完成但未获得任何录像文件")
                report(68, "合并原始录制片段（不转码）...")
                exe = resolve_ffmpeg(self.settings)
                combined = concat_original_files(files, temp_dir / "combined.mp4", exe)
                report(72, "读取原始视频元数据（不转码）...")
                info = probe_video(combined, exe)
                source_codec = probe_video_codec(combined, exe)
                source_size = combined.stat().st_size
                if source_size > self.settings.download_max_bytes:
                    limit_mb = int(self.settings.download_max_mb)
                    raise Gb28181Error(
                        f"活动片段原始文件大小 {source_size} 字节超过上限（{limit_mb} MB）"
                    )
                media_id = uuid4().hex
                dest_path = self.settings.playback_dir / f"{media_id}.mp4"
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                if dest_path.exists():
                    dest_path.unlink()
                shutil.move(str(combined), str(dest_path))
                filename = _download_filename(channel_id, start, end)
                rel_path = dest_path.relative_to(self.settings.data_dir).as_posix()
                expires_at = utc_after(self.settings.playback_ttl_sec)
                row = self.db.create_temp_media(
                    media_id=media_id,
                    kind="playback",
                    task_id=task_id,
                    channel_id=channel_id,
                    start_time=start,
                    end_time=end,
                    file_path=rel_path,
                    filename=filename,
                    size_bytes=source_size,
                    duration_sec=float(info.duration_sec),
                    source_codec=source_codec,
                    expires_at=expires_at,
                )
                report(95, "原始片段已就绪，浏览器可直接播放或下载原文件...")
                result: dict[str, Any] = {
                    "playback_id": media_id,
                    "channel_id": channel_id,
                    "channel_name": channel_name,
                    "camera_id": str(channel.get("camera_id") or f"gb-{channel_id}"),
                    "requested_start": params.get("requested_start"),
                    "requested_end": params.get("requested_end"),
                    "start": start,
                    "end": end,
                    "duration_sec": float(info.duration_sec),
                    "width": int(info.width),
                    "height": int(info.height),
                    "video_codec": source_codec,
                    "size_bytes": source_size,
                    "filename": row["filename"],
                    "clamped": bool(params.get("clamped")),
                    "notice": params.get("notice"),
                    "transcoded": False,
                    "file_url": f"/api/activity/play/{media_id}/file",
                    "download_url": f"/api/activity/play/{media_id}/download",
                    "delete_url": f"/api/activity/play/{media_id}",
                    "expires_at": expires_at,
                    "ttl_sec": int(self.settings.playback_ttl_sec),
                    "frames_seen": pull.get("frames_seen"),
                    "recordings_found": pull.get("recordings_found"),
                    "recordings": [
                        {
                            "recording_id": rec.get("recording_id"),
                            "vps_deleted": rec.get("vps_deleted"),
                        }
                        for rec in pull.get("recordings") or []
                    ],
                    "vps_deleted": all(
                        bool(rec.get("vps_deleted"))
                        for rec in pull.get("recordings") or []
                    ),
                    "warnings": pull.get("warnings") or [],
                }
                message = (
                    f"活动片段已就绪（原始 {source_codec or 'MP4'}，未转码，"
                    f"{source_size} 字节）"
                    + ("；已按时长上限截断" if params.get("clamped") else "")
                )
                self.db.update_task(
                    task_id,
                    status="succeeded",
                    progress=100,
                    message=message,
                    result=result,
                    error=None,
                    finished_at=utc_now(),
                )
        except Exception as exc:
            message = self.pipeline.error_text(exc)
            logger.error("activity playback task %s failed: %s", task_id, message)
            if media_id:
                self.db.mark_temp_media_deleted(media_id, "task_failed")
            if dest_path is not None:
                try:
                    dest_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    # ---------------- 任意时间段 NVR 下载（原样 H.265，不转码） ----------------

    def submit_download(
        self, channel_id: str, payload: dict[str, Any] | None
    ) -> dict[str, Any]:
        self._require_configured()
        params = normalize_nvr_download(self.settings, channel_id, payload)
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="nvr_download",
            params=params,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_download_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def run_download_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="准备下载原始录像（不转码）...",
        )
        temp_dir = self.settings.tmp_dir / f"down_{task_id[:12]}"
        dest_path: Path | None = None
        media_id: str | None = None

        def report(percent: int, message: str) -> None:
            self.db.update_task(
                task_id, progress=max(1, min(99, int(percent))), message=message
            )

        try:
            channel_id = validate_identifier(params.get("channel_id"), "通道 ID")
            start = str(params.get("start") or "")
            end = str(params.get("end") or "")
            with self._operation():
                report(3, "读取通道信息并校验 NVR 录像范围...")
                channel = self.pipeline.resolve_gb_channel(channel_id)
                channel_name = str(channel.get("name") or channel_id)
                try:
                    records = self.mibee.list_channel_records(channel_id, start, end)
                except Exception as exc:
                    raise Gb28181Error(
                        f"查询 NVR 录像范围失败：{self.pipeline.error_text(exc)}"
                    ) from exc
                if not records:
                    raise Gb28181Error(
                        "所选时间段内 NVR 没有已保存录像（请确认通道与起止时间，"
                        "或先使用“查询 NVR 录像”查看可用录像范围）"
                    )
                report(8, f"NVR 录像范围校验通过（{len(records)} 段），开始拉取原始录像...")
                shutil.rmtree(temp_dir, ignore_errors=True)
                temp_dir.mkdir(parents=True, exist_ok=True)

                def pull_progress(percent: int, message: str) -> None:
                    report(10 + int(62 * max(0, min(100, percent)) / 100.0), message)

                pull = self.pipeline.fetch_nvr_window(
                    channel_id,
                    start,
                    end,
                    mode="playback",
                    channel=channel,
                    dest_dir=temp_dir,
                    progress_cb=pull_progress,
                    max_bytes=self.settings.download_max_bytes,
                )
                files: list[Path] = list(pull.get("files") or [])
                if not files:
                    raise Gb28181Error("拉取完成但未获得任何录像文件")
                report(74, "合并原始录制片段（不转码）...")
                exe = resolve_ffmpeg(self.settings)
                combined = concat_original_files(files, temp_dir / "combined.mp4", exe)
                report(78, "读取原始视频元数据（不转码）...")
                info = probe_video(combined, exe)
                source_codec = probe_video_codec(combined, exe)
                source_size = combined.stat().st_size
                if source_size > self.settings.download_max_bytes:
                    limit_mb = int(self.settings.download_max_mb)
                    raise Gb28181Error(
                        f"原始录像文件大小 {source_size} 字节超过上限（{limit_mb} MB）"
                    )
                media_id = uuid4().hex
                dest_path = self.settings.downloads_dir / f"{media_id}.mp4"
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                if dest_path.exists():
                    dest_path.unlink()
                shutil.move(str(combined), str(dest_path))
                filename = _download_filename(channel_id, start, end)
                rel_path = dest_path.relative_to(self.settings.data_dir).as_posix()
                expires_at = utc_after(self.settings.download_ttl_sec)
                row = self.db.create_temp_media(
                    media_id=media_id,
                    kind="download",
                    task_id=task_id,
                    channel_id=channel_id,
                    start_time=start,
                    end_time=end,
                    file_path=rel_path,
                    filename=filename,
                    size_bytes=source_size,
                    duration_sec=float(info.duration_sec),
                    source_codec=source_codec,
                    expires_at=expires_at,
                )
                report(95, "原始录像文件已就绪，可保存到本机电脑...")
                result: dict[str, Any] = {
                    "download_id": media_id,
                    "channel_id": channel_id,
                    "channel_name": channel_name,
                    "camera_id": str(channel.get("camera_id") or f"gb-{channel_id}"),
                    "start": start,
                    "end": end,
                    "requested_duration_sec": params.get("duration_sec"),
                    "duration_sec": float(info.duration_sec),
                    "width": int(info.width),
                    "height": int(info.height),
                    "video_codec": source_codec,
                    "size_bytes": source_size,
                    "filename": row["filename"],
                    "nvr_records": len(records),
                    "transcoded": False,
                    "download_url": f"/api/gb28181/downloads/{media_id}/file",
                    "delete_url": f"/api/gb28181/downloads/{media_id}",
                    "expires_at": expires_at,
                    "ttl_sec": int(self.settings.download_ttl_sec),
                    "frames_seen": pull.get("frames_seen"),
                    "recordings_found": pull.get("recordings_found"),
                    "recordings": [
                        {
                            "recording_id": rec.get("recording_id"),
                            "vps_deleted": rec.get("vps_deleted"),
                        }
                        for rec in pull.get("recordings") or []
                    ],
                    "vps_deleted": all(
                        bool(rec.get("vps_deleted"))
                        for rec in pull.get("recordings") or []
                    ),
                    "warnings": pull.get("warnings") or [],
                }
                message = (
                    f"录像下载文件已就绪（原始 {source_codec or 'MP4'}，未转码，"
                    f"{source_size} 字节，{float(info.duration_sec):.1f} 秒）；"
                    "服务端临时文件会在下载完成/过期后清理"
                )
                self.db.update_task(
                    task_id,
                    status="succeeded",
                    progress=100,
                    message=message,
                    result=result,
                    error=None,
                    finished_at=utc_now(),
                )
        except Exception as exc:
            message = self.pipeline.error_text(exc)
            logger.error("nvr download task %s failed: %s", task_id, message)
            if media_id:
                self.db.mark_temp_media_deleted(media_id, "task_failed")
            if dest_path is not None:
                try:
                    dest_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    # ---------------- 临时媒体文件查询 / 删除 / TTL 清理 ----------------

    def resolve_media(
        self, media_id: str, kind: str
    ) -> tuple[dict[str, Any], Path]:
        row = self.db.get_temp_media(str(media_id))
        if row is None or row.get("kind") != kind:
            label = "播放文件" if kind == "playback" else "下载文件"
            raise ResourceNotFoundError(f"{label}不存在")
        if row.get("deleted_at"):
            label = "播放文件" if kind == "playback" else "下载文件"
            raise ResourceNotFoundError(f"{label}已清理（{row.get('delete_reason') or '已删除'}）")
        if str(row.get("expires_at") or "") <= utc_now():
            self._remove_media_file(row)
            self.db.mark_temp_media_deleted(str(media_id), "expired")
            raise ResourceNotFoundError("文件已过期并自动清理，请重新拉取")
        target = self._safe_data_path(str(row.get("file_path") or ""))
        if target is None or not target.is_file():
            self.db.mark_temp_media_deleted(str(media_id), "missing")
            raise ResourceNotFoundError("文件不存在或已清理，请重新拉取")
        return row, target

    def delete_media(self, media_id: str, kind: str, reason: str = "deleted") -> dict[str, Any]:
        row = self.db.get_temp_media(str(media_id))
        if row is None or row.get("kind") != kind:
            label = "播放文件" if kind == "playback" else "下载文件"
            raise ResourceNotFoundError(f"{label}不存在")
        already_deleted = bool(row.get("deleted_at"))
        removed_file = self._remove_media_file(row)
        updated = self.db.mark_temp_media_deleted(
            str(media_id), reason if not already_deleted else str(row.get("delete_reason") or reason)
        )
        return {
            "id": str(media_id),
            "kind": kind,
            "deleted": not already_deleted,
            "file_removed": removed_file,
            "already_deleted": already_deleted,
            "delete_reason": updated.get("delete_reason") if updated else reason,
            "deleted_at": updated.get("deleted_at") if updated else None,
        }

    def cleanup_expired(self, now: str | None = None) -> dict[str, Any]:
        current = str(now or utc_now())
        removed: list[str] = []
        for row in self.db.list_expired_temp_media(current):
            self._remove_media_file(row)
            self.db.mark_temp_media_deleted(str(row["id"]), "expired")
            removed.append(str(row["id"]))
        stale_dirs = self._cleanup_stale_tmp(current)
        return {"removed": len(removed), "ids": removed, "stale_tmp_removed": stale_dirs}

    def _cleanup_stale_tmp(self, now_iso: str) -> int:
        """清理异常中断遗留的临时拉取目录/文件（仅 data/tmp 内本次功能前缀）。"""
        try:
            now_ts = parse_rfc3339(now_iso, "now").timestamp()
        except ValueError:
            now_ts = time.time()
        max_age = max(
            float(self.settings.playback_ttl_sec),
            float(self.settings.download_ttl_sec),
            3600.0,
        )
        removed = 0
        names = ("activity_", "play_", "down_", "nvr_")
        tmp_dir = self.settings.tmp_dir
        if not tmp_dir.is_dir():
            return 0
        try:
            entries = list(tmp_dir.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if not entry.name.startswith(names):
                continue
            try:
                age = now_ts - entry.stat().st_mtime
            except OSError:
                continue
            if age < max_age:
                continue
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed

    def start_cleanup_thread(self) -> None:
        if self._cleanup_thread is not None and self._cleanup_thread.is_alive():
            return
        self._cleanup_stop.clear()

        def loop() -> None:
            while not self._cleanup_stop.wait(float(self.settings.cleanup_interval_sec)):
                try:
                    result = self.cleanup_expired()
                    if result["removed"]:
                        logger.info(
                            "已清理 %s 个过期临时播放/下载文件：%s",
                            result["removed"],
                            result["ids"],
                        )
                except Exception as exc:  # 清理线程不能因单次异常退出
                    logger.error("清理临时文件失败：%s", type(exc).__name__)

        self._cleanup_thread = threading.Thread(
            target=loop, name="monitor-temp-cleanup", daemon=True
        )
        self._cleanup_thread.start()

    def stop_cleanup_thread(self) -> None:
        self._cleanup_stop.set()
        thread = self._cleanup_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._cleanup_thread = None
