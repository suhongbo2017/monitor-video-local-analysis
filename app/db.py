"""SQLite 数据层：每个操作使用独立连接，兼容后台线程并发访问。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from .timeutil import utc_now

_UNSET = object()

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    original_name TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT,
    size_bytes INTEGER NOT NULL,
    duration_sec REAL NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    thumbnail_path TEXT,
    status TEXT NOT NULL DEFAULT 'imported',
    imported_at TEXT NOT NULL,
    file_deleted_at TEXT,
    file_deleted_reason TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    video_id INTEGER,
    params_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(video_id) REFERENCES videos(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_type_created ON tasks(type, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_video ON tasks(video_id);

CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id INTEGER NOT NULL,
    task_id TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    frame_fps REAL NOT NULL,
    confidence_threshold REAL NOT NULL,
    iou_threshold REAL NOT NULL,
    input_size INTEGER NOT NULL,
    max_frames INTEGER NOT NULL,
    model_name TEXT NOT NULL DEFAULT '',
    frames_total INTEGER NOT NULL DEFAULT 0,
    frames_with_person INTEGER NOT NULL DEFAULT 0,
    total_detections INTEGER NOT NULL DEFAULT 0,
    max_persons INTEGER NOT NULL DEFAULT 0,
    first_seen_sec REAL,
    last_seen_sec REAL,
    max_persons_sec REAL,
    avg_inference_ms REAL,
    total_elapsed_ms REAL,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(video_id) REFERENCES videos(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_analyses_video ON analyses(video_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_analyses_task ON analyses(task_id);

CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    analysis_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    frame_index INTEGER NOT NULL,
    timestamp_sec REAL NOT NULL,
    image_path TEXT NOT NULL,
    annotated_path TEXT,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    person_count INTEGER NOT NULL DEFAULT 0,
    inference_ms REAL NOT NULL,
    FOREIGN KEY(analysis_id) REFERENCES analyses(id) ON DELETE CASCADE,
    FOREIGN KEY(video_id) REFERENCES videos(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_frames_analysis ON frames(analysis_id, frame_index);
CREATE INDEX IF NOT EXISTS idx_frames_video ON frames(video_id);

CREATE TABLE IF NOT EXISTS detections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    frame_id INTEGER NOT NULL,
    analysis_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    class_id INTEGER NOT NULL,
    class_name TEXT NOT NULL,
    confidence REAL NOT NULL,
    x1 REAL NOT NULL,
    y1 REAL NOT NULL,
    x2 REAL NOT NULL,
    y2 REAL NOT NULL,
    timestamp_sec REAL NOT NULL,
    FOREIGN KEY(frame_id) REFERENCES frames(id) ON DELETE CASCADE,
    FOREIGN KEY(analysis_id) REFERENCES analyses(id) ON DELETE CASCADE,
    FOREIGN KEY(video_id) REFERENCES videos(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_detections_analysis ON detections(analysis_id, frame_id);
CREATE INDEX IF NOT EXISTS idx_detections_frame ON detections(frame_id);
CREATE INDEX IF NOT EXISTS idx_detections_video ON detections(video_id);

CREATE TABLE IF NOT EXISTS activity_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    max_persons INTEGER NOT NULL DEFAULT 0,
    avg_persons REAL NOT NULL DEFAULT 0,
    max_confidence REAL NOT NULL DEFAULT 0,
    avg_confidence REAL NOT NULL DEFAULT 0,
    samples INTEGER NOT NULL DEFAULT 0,
    sample_fps REAL NOT NULL DEFAULT 1.0,
    model_name TEXT NOT NULL DEFAULT '',
    source_task_id TEXT,
    reused INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_segments_channel_time
    ON activity_segments(channel_id, start_time, end_time);

CREATE TABLE IF NOT EXISTS activity_scan_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    channel_id TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reused INTEGER NOT NULL DEFAULT 0,
    recordings_total INTEGER NOT NULL DEFAULT 0,
    frames_total INTEGER NOT NULL DEFAULT 0,
    frames_with_person INTEGER NOT NULL DEFAULT 0,
    segments_count INTEGER NOT NULL DEFAULT 0,
    sample_fps REAL NOT NULL DEFAULT 1.0,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_chunks_task ON activity_scan_chunks(task_id);
CREATE INDEX IF NOT EXISTS idx_activity_chunks_channel_time
    ON activity_scan_chunks(channel_id, status, window_start, window_end);

CREATE TABLE IF NOT EXISTS temp_media (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    task_id TEXT,
    channel_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    file_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    duration_sec REAL NOT NULL DEFAULT 0,
    source_codec TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    deleted_at TEXT,
    delete_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_temp_media_expires
    ON temp_media(deleted_at, expires_at);

"""


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_loads(value: str | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _parse_iso_utc(value: str) -> datetime:
    text = str(value or "").strip()
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            columns = {
                str(row[1])
                for row in conn.execute("PRAGMA table_info(videos)").fetchall()
            }
            if "file_deleted_at" not in columns:
                conn.execute("ALTER TABLE videos ADD COLUMN file_deleted_at TEXT")
            if "file_deleted_reason" not in columns:
                conn.execute("ALTER TABLE videos ADD COLUMN file_deleted_reason TEXT")

    # ---------------- videos ----------------

    def create_video(
        self,
        *,
        original_name: str,
        stored_path: str,
        source: str,
        source_ref: dict[str, Any] | None,
        size_bytes: int,
        duration_sec: float,
        width: int,
        height: int,
        thumbnail_path: str | None,
        status: str = "imported",
    ) -> int:
        imported_at = utc_now()
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO videos (
                    original_name, stored_path, source, source_ref, size_bytes,
                    duration_sec, width, height, thumbnail_path, status, imported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    original_name,
                    stored_path,
                    source,
                    _json_dumps(source_ref) if source_ref is not None else None,
                    int(size_bytes),
                    float(duration_sec),
                    int(width),
                    int(height),
                    thumbnail_path,
                    status,
                    imported_at,
                ),
            )
            return int(cur.lastrowid)

    @staticmethod
    def _video_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["source_ref"] = _json_loads(item.get("source_ref"), None)
        return item

    def get_video(self, video_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM videos WHERE id = ?", (int(video_id),)
            ).fetchone()
            return self._video_row(row)

    def list_videos(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    v.*,
                    a.id AS analysis_id,
                    a.status AS analysis_status,
                    a.frames_total AS analysis_frames_total,
                    a.frames_with_person AS analysis_frames_with_person,
                    a.total_detections AS analysis_total_detections,
                    a.max_persons AS analysis_max_persons,
                    a.first_seen_sec AS analysis_first_seen_sec,
                    a.last_seen_sec AS analysis_last_seen_sec,
                    a.avg_inference_ms AS analysis_avg_inference_ms,
                    a.total_elapsed_ms AS analysis_total_elapsed_ms,
                    a.error AS analysis_error
                FROM videos v
                LEFT JOIN analyses a ON a.id = (
                    SELECT id FROM analyses WHERE video_id = v.id ORDER BY id DESC LIMIT 1
                )
                ORDER BY v.id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["source_ref"] = _json_loads(item.get("source_ref"), None)
            items.append(item)
        return items

    def count_videos(self) -> int:
        with self.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0])

    def update_video_status(self, video_id: int, status: str) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE videos SET status = ? WHERE id = ?", (status, int(video_id))
            )

    def mark_video_file_deleted(self, video_id: int, reason: str) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE videos
                SET file_deleted_at = ?, file_deleted_reason = ?
                WHERE id = ? AND file_deleted_at IS NULL
                """,
                (utc_now(), str(reason or ""), int(video_id)),
            )

    def delete_video(self, video_id: int) -> None:
        """删除视频记录及其分析/帧/检测（CASCADE），任务引用置空。"""
        with self.connection() as conn:
            conn.execute("DELETE FROM videos WHERE id = ?", (int(video_id),))

    def rename_video(self, video_id: int, original_name: str) -> dict[str, Any] | None:
        """仅更新展示名称 original_name，不触碰磁盘文件、路径、哈希或分析结果。"""
        with self.connection() as conn:
            conn.execute(
                "UPDATE videos SET original_name = ? WHERE id = ?",
                (str(original_name), int(video_id)),
            )
        return self.get_video(video_id)

    def list_active_video_tasks(self, video_id: int) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tasks
                WHERE video_id = ? AND status IN ('queued', 'running')
                ORDER BY rowid ASC
                """,
                (int(video_id),),
            ).fetchall()
        return [self._task_row(row) for row in rows if row is not None]  # type: ignore[misc]

    def has_running_analysis(self, video_id: int) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM analyses WHERE video_id = ? AND status = 'running' LIMIT 1",
                (int(video_id),),
            ).fetchone()
        return row is not None

    def list_video_frame_media(self, video_id: int) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT image_path, annotated_path FROM frames WHERE video_id = ?",
                (int(video_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def is_media_path_referenced_by_other_video(
        self, video_id: int, rel_path: str
    ) -> bool:
        """路径是否仍被其它视频的 stored_path/thumbnail_path 或帧记录引用。"""
        rel = str(rel_path or "")
        if not rel:
            return False
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM videos
                WHERE id != ? AND (stored_path = ? OR thumbnail_path = ?)
                LIMIT 1
                """,
                (int(video_id), rel, rel),
            ).fetchone()
            if row is not None:
                return True
            row = conn.execute(
                """
                SELECT 1 FROM frames
                WHERE video_id != ? AND (image_path = ? OR annotated_path = ?)
                LIMIT 1
                """,
                (int(video_id), rel, rel),
            ).fetchone()
        return row is not None

    def delete_video_records(self, video_id: int) -> dict[str, int]:
        """单事务删除该视频关联的任务、分析、帧、检测与视频记录。"""
        with self.connection() as conn:
            tasks_deleted = int(
                conn.execute(
                    "DELETE FROM tasks WHERE video_id = ?", (int(video_id),)
                ).rowcount
            )
            detections_deleted = int(
                conn.execute(
                    "DELETE FROM detections WHERE video_id = ?", (int(video_id),)
                ).rowcount
            )
            frames_deleted = int(
                conn.execute(
                    "DELETE FROM frames WHERE video_id = ?", (int(video_id),)
                ).rowcount
            )
            analyses_deleted = int(
                conn.execute(
                    "DELETE FROM analyses WHERE video_id = ?", (int(video_id),)
                ).rowcount
            )
            video_deleted = int(
                conn.execute(
                    "DELETE FROM videos WHERE id = ?", (int(video_id),)
                ).rowcount
            )
        return {
            "videos": video_deleted,
            "analyses": analyses_deleted,
            "frames": frames_deleted,
            "detections": detections_deleted,
            "tasks": tasks_deleted,
        }

    def list_storage_eviction_candidates(self) -> list[dict[str, Any]]:
        """可被存储上限淘汰的视频：已完成分析、源文件未删、无排队/运行中任务（最旧优先）。"""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT v.*
                FROM videos v
                WHERE v.status = 'analyzed'
                  AND v.file_deleted_at IS NULL
                  AND TRIM(COALESCE(v.stored_path, '')) != ''
                  AND EXISTS (
                      SELECT 1 FROM analyses a
                      WHERE a.video_id = v.id AND a.status = 'succeeded'
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM tasks t
                      WHERE t.video_id = v.id AND t.status IN ('queued', 'running')
                  )
                ORDER BY v.imported_at ASC, v.id ASC
                """
            ).fetchall()
        return [self._video_row(row) for row in rows if row is not None]  # type: ignore[misc]

    # ---------------- tasks ----------------

    def create_task(
        self,
        *,
        task_id: str,
        task_type: str,
        params: dict[str, Any],
        video_id: int | None = None,
        status: str = "queued",
        message: str = "排队中",
    ) -> dict[str, Any]:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, type, status, progress, message, video_id,
                    params_json, created_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    task_type,
                    status,
                    message,
                    video_id,
                    _json_dumps(params),
                    utc_now(),
                ),
            )
        task = self.get_task(task_id)
        assert task is not None
        return task

    def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        progress: int | None = None,
        message: str | None = None,
        video_id: int | None = _UNSET,  # type: ignore[assignment]
        result: Any = _UNSET,
        error: str | None = _UNSET,  # type: ignore[assignment]
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if progress is not None:
            fields.append("progress = ?")
            values.append(max(0, min(100, int(progress))))
        if message is not None:
            fields.append("message = ?")
            values.append(message)
        if video_id is not _UNSET:
            fields.append("video_id = ?")
            values.append(video_id)
        if result is not _UNSET:
            fields.append("result_json = ?")
            values.append(_json_dumps(result) if result is not None else None)
        if error is not _UNSET:
            fields.append("error = ?")
            values.append(error)
        if started_at is not None:
            fields.append("started_at = ?")
            values.append(started_at)
        if finished_at is not None:
            fields.append("finished_at = ?")
            values.append(finished_at)
        if not fields:
            return
        values.append(task_id)
        with self.connection() as conn:
            conn.execute(
                f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?", values
            )

    @staticmethod
    def _task_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["params"] = _json_loads(item.pop("params_json", None), {})
        item["result"] = _json_loads(item.pop("result_json", None), None)
        return item

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (str(task_id),)
            ).fetchone()
            return self._task_row(row)

    def list_tasks(
        self, limit: int = 50, task_type: str | None = None
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self.connection() as conn:
            if task_type:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE type = ? ORDER BY rowid DESC LIMIT ?",
                    (task_type, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY rowid DESC LIMIT ?", (limit,)
                ).fetchall()
        return [self._task_row(row) for row in rows if row is not None]  # type: ignore[misc]

    def recover_interrupted_tasks(self) -> dict[str, int]:
        """服务重启时，上一个进程遗留的 queued/running 任务不可能继续，标为失败。"""
        now = utc_now()
        message = "服务重启，任务中断，请重新提交"
        with self.connection() as conn:
            tasks = conn.execute(
                """
                UPDATE tasks
                SET status = 'failed', error = ?, message = ?, finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (message, message, now),
            ).rowcount
            analyses = conn.execute(
                """
                UPDATE analyses
                SET status = 'failed', error = ?, finished_at = ?
                WHERE status = 'running'
                """,
                (message, now),
            ).rowcount
            videos = conn.execute(
                "UPDATE videos SET status = 'failed' WHERE status = 'analyzing'"
            ).rowcount
            chunks = conn.execute(
                """
                UPDATE activity_scan_chunks
                SET status = 'failed', error = ?, updated_at = ?
                WHERE status = 'running'
                """,
                ("服务重启，扫描分块中断", now),
            ).rowcount
            pending_chunks = conn.execute(
                """
                UPDATE activity_scan_chunks
                SET status = 'cancelled', error = ?, updated_at = ?
                WHERE status = 'pending'
                """,
                ("服务重启，扫描任务未完成", now),
            ).rowcount
        return {
            "tasks": tasks,
            "analyses": analyses,
            "videos": videos,
            "activity_chunks": int(chunks) + int(pending_chunks),
        }

    # ---------------- analyses / frames / detections ----------------

    def create_analysis(
        self,
        *,
        video_id: int,
        task_id: str | None,
        frame_fps: float,
        confidence_threshold: float,
        iou_threshold: float,
        input_size: int,
        max_frames: int,
        model_name: str,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO analyses (
                    video_id, task_id, status, frame_fps, confidence_threshold,
                    iou_threshold, input_size, max_frames, model_name,
                    created_at, started_at
                ) VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(video_id),
                    task_id,
                    float(frame_fps),
                    float(confidence_threshold),
                    float(iou_threshold),
                    int(input_size),
                    int(max_frames),
                    model_name,
                    now,
                    now,
                ),
            )
            analysis_id = int(cur.lastrowid)
        analysis = self.get_analysis(analysis_id)
        assert analysis is not None
        return analysis

    def get_analysis(self, analysis_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM analyses WHERE id = ?", (int(analysis_id),)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_latest_analysis(self, video_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM analyses WHERE video_id = ? ORDER BY id DESC LIMIT 1",
                (int(video_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def fail_analysis(self, analysis_id: int, error: str) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE analyses
                SET status = 'failed', error = ?, finished_at = ?
                WHERE id = ?
                """,
                (str(error), utc_now(), int(analysis_id)),
            )

    def save_analysis_result(
        self,
        analysis_id: int,
        frames: Sequence[dict[str, Any]],
        summary: dict[str, Any],
    ) -> None:
        """单事务写入帧、检测框并更新分析汇总。"""
        now = utc_now()
        with self.connection() as conn:
            for frame in frames:
                cur = conn.execute(
                    """
                    INSERT INTO frames (
                        analysis_id, video_id, frame_index, timestamp_sec,
                        image_path, annotated_path, width, height,
                        person_count, inference_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(analysis_id),
                        int(frame["video_id"]),
                        int(frame["frame_index"]),
                        float(frame["timestamp_sec"]),
                        frame["image_path"],
                        frame.get("annotated_path"),
                        int(frame["width"]),
                        int(frame["height"]),
                        int(frame["person_count"]),
                        float(frame["inference_ms"]),
                    ),
                )
                frame_id = int(cur.lastrowid)
                detections = frame.get("detections") or []
                if detections:
                    conn.executemany(
                        """
                        INSERT INTO detections (
                            frame_id, analysis_id, video_id, class_id, class_name,
                            confidence, x1, y1, x2, y2, timestamp_sec
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                frame_id,
                                int(analysis_id),
                                int(frame["video_id"]),
                                int(det["class_id"]),
                                det["class_name"],
                                float(det["confidence"]),
                                float(det["x1"]),
                                float(det["y1"]),
                                float(det["x2"]),
                                float(det["y2"]),
                                float(frame["timestamp_sec"]),
                            )
                            for det in detections
                        ],
                    )
            conn.execute(
                """
                UPDATE analyses
                SET status = 'succeeded',
                    frames_total = ?,
                    frames_with_person = ?,
                    total_detections = ?,
                    max_persons = ?,
                    first_seen_sec = ?,
                    last_seen_sec = ?,
                    max_persons_sec = ?,
                    avg_inference_ms = ?,
                    total_elapsed_ms = ?,
                    error = NULL,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    int(summary["frames_total"]),
                    int(summary["frames_with_person"]),
                    int(summary["total_detections"]),
                    int(summary["max_persons"]),
                    summary.get("first_seen_sec"),
                    summary.get("last_seen_sec"),
                    summary.get("max_persons_sec"),
                    summary.get("avg_inference_ms"),
                    summary.get("total_elapsed_ms"),
                    now,
                    int(analysis_id),
                ),
            )

    def list_analysis_frames(
        self, analysis_id: int, only_with_person: bool = False
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM frames WHERE analysis_id = ?"
        params: list[Any] = [int(analysis_id)]
        if only_with_person:
            sql += " AND person_count > 0"
        sql += " ORDER BY frame_index ASC"
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def list_analysis_detections(self, analysis_id: int) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM detections
                WHERE analysis_id = ?
                ORDER BY frame_id ASC, confidence DESC, id ASC
                """,
                (int(analysis_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------------- 人形活动索引 ----------------

    @staticmethod
    def _chunk_public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["reused"] = bool(item.get("reused"))
        return item

    def create_activity_scan_chunks(
        self, task_id: str, channel_id: str, chunks: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """批量写入扫描分块计划（pending 待扫描 / reused 已命中覆盖复用）。"""
        now = utc_now()
        with self.connection() as conn:
            for chunk in chunks:
                conn.execute(
                    """
                    INSERT INTO activity_scan_chunks (
                        task_id, channel_id, window_start, window_end, status,
                        reused, sample_fps, error, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(task_id),
                        str(channel_id),
                        str(chunk["window_start"]),
                        str(chunk["window_end"]),
                        str(chunk.get("status") or "pending"),
                        1 if chunk.get("reused") else 0,
                        float(chunk.get("sample_fps") or 1.0),
                        chunk.get("error"),
                        now,
                        now,
                    ),
                )
        return self.list_activity_scan_chunks(task_id=task_id)

    def list_activity_scan_chunks(
        self,
        *,
        task_id: str | None = None,
        channel_id: str | None = None,
        status: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM activity_scan_chunks WHERE 1 = 1"
        params: list[Any] = []
        if task_id is not None:
            sql += " AND task_id = ?"
            params.append(str(task_id))
        if channel_id is not None:
            sql += " AND channel_id = ?"
            params.append(str(channel_id))
        if status is not None:
            sql += " AND status = ?"
            params.append(str(status))
        if start is not None:
            sql += " AND window_end > ?"
            params.append(str(start))
        if end is not None:
            sql += " AND window_start < ?"
            params.append(str(end))
        sql += " ORDER BY window_start ASC, id ASC"
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._chunk_public(row) for row in rows]

    def update_activity_scan_chunk(
        self,
        chunk_id: int,
        *,
        status: str | None = None,
        reused: bool | None = None,
        recordings_total: int | None = None,
        frames_total: int | None = None,
        frames_with_person: int | None = None,
        segments_count: int | None = None,
        sample_fps: float | None = None,
        error: str | None | object = _UNSET,
    ) -> None:
        fields: list[str] = ["updated_at = ?"]
        values: list[Any] = [utc_now()]
        if status is not None:
            fields.append("status = ?")
            values.append(str(status))
        if reused is not None:
            fields.append("reused = ?")
            values.append(1 if reused else 0)
        if recordings_total is not None:
            fields.append("recordings_total = ?")
            values.append(int(recordings_total))
        if frames_total is not None:
            fields.append("frames_total = ?")
            values.append(int(frames_total))
        if frames_with_person is not None:
            fields.append("frames_with_person = ?")
            values.append(int(frames_with_person))
        if segments_count is not None:
            fields.append("segments_count = ?")
            values.append(int(segments_count))
        if sample_fps is not None:
            fields.append("sample_fps = ?")
            values.append(float(sample_fps))
        if error is not _UNSET:
            fields.append("error = ?")
            values.append(None if error is None else str(error))
        values.append(int(chunk_id))
        with self.connection() as conn:
            conn.execute(
                f"UPDATE activity_scan_chunks SET {', '.join(fields)} WHERE id = ?",
                values,
            )

    @staticmethod
    def _segment_public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["reused"] = bool(item.get("reused"))
        return item

    def list_activity_segments(
        self,
        channel_id: str,
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM activity_segments WHERE channel_id = ?"
        params: list[Any] = [str(channel_id)]
        if start is not None:
            sql += " AND end_time > ?"
            params.append(str(start))
        if end is not None:
            sql += " AND start_time < ?"
            params.append(str(end))
        sql += " ORDER BY start_time ASC, id ASC"
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._segment_public(row) for row in rows]

    def merge_activity_segment(
        self,
        *,
        channel_id: str,
        start_time: str,
        end_time: str,
        max_persons: int,
        avg_persons: float,
        max_confidence: float,
        avg_confidence: float,
        samples: int,
        sample_fps: float,
        model_name: str,
        source_task_id: str | None,
        reused: bool = False,
        tolerance_sec: float = 0.05,
    ) -> dict[str, Any]:
        """写入活动片段，并把重叠/相邻（间隔 ≤ tolerance_sec）的已有片段合并。

        合并统计：max 取最大；avg 按样本数（samples）加权；重叠片段先删除再写入合并结果。
        """
        now = utc_now()
        new_start = _parse_iso_utc(start_time)
        new_end = _parse_iso_utc(end_time)
        tolerance = timedelta(seconds=max(0.0, float(tolerance_sec)))
        lower = _format_iso_utc(new_start - tolerance)
        upper = _format_iso_utc(new_end + tolerance)
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM activity_segments
                WHERE channel_id = ?
                  AND start_time <= ?
                  AND end_time >= ?
                ORDER BY start_time ASC, id ASC
                """,
                (str(channel_id), upper, lower),
            ).fetchall()
            matches = [dict(row) for row in rows]
            merged_start = new_start
            merged_end = new_end
            max_p = max(0, int(max_persons))
            max_c = max(0.0, float(max_confidence))
            total_samples = max(1, int(samples))
            weighted_persons = float(avg_persons) * total_samples
            weighted_conf = float(avg_confidence) * total_samples
            effective_fps = float(sample_fps)
            for row in matches:
                row_start = _parse_iso_utc(row["start_time"])
                row_end = _parse_iso_utc(row["end_time"])
                merged_start = min(merged_start, row_start)
                merged_end = max(merged_end, row_end)
                max_p = max(max_p, int(row.get("max_persons") or 0))
                max_c = max(max_c, float(row.get("max_confidence") or 0.0))
                row_samples = max(1, int(row.get("samples") or 1))
                total_samples += row_samples
                weighted_persons += float(row.get("avg_persons") or 0.0) * row_samples
                weighted_conf += float(row.get("avg_confidence") or 0.0) * row_samples
                effective_fps = max(effective_fps, float(row.get("sample_fps") or 0.0))
            merged_start_iso = _format_iso_utc(merged_start)
            merged_end_iso = _format_iso_utc(merged_end)
            duration = round((merged_end - merged_start).total_seconds(), 3)
            avg_p = round(weighted_persons / total_samples, 4)
            avg_c = round(weighted_conf / total_samples, 4)
            if matches:
                placeholders = ",".join("?" for _ in matches)
                conn.execute(
                    f"DELETE FROM activity_segments WHERE id IN ({placeholders})",
                    [int(row["id"]) for row in matches],
                )
            cur = conn.execute(
                """
                INSERT INTO activity_segments (
                    channel_id, start_time, end_time, duration_sec,
                    max_persons, avg_persons, max_confidence, avg_confidence,
                    samples, sample_fps, model_name, source_task_id,
                    reused, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(channel_id),
                    merged_start_iso,
                    merged_end_iso,
                    duration,
                    int(max_p),
                    avg_p,
                    round(max_c, 4),
                    avg_c,
                    int(total_samples),
                    round(effective_fps, 4),
                    str(model_name or ""),
                    source_task_id,
                    1 if reused else 0,
                    now,
                    now,
                ),
            )
            segment_id = int(cur.lastrowid)
            row = conn.execute(
                "SELECT * FROM activity_segments WHERE id = ?", (segment_id,)
            ).fetchone()
            return self._segment_public(row)  # type: ignore[arg-type]

    def mark_activity_segments_reused(
        self, channel_id: str, start: str, end: str
    ) -> int:
        """把该区间内已有活动片段标记为最近一次覆盖复用了缓存。"""
        with self.connection() as conn:
            cur = conn.execute(
                """
                UPDATE activity_segments
                SET reused = 1, updated_at = ?
                WHERE channel_id = ? AND end_time > ? AND start_time < ?
                """,
                (utc_now(), str(channel_id), str(start), str(end)),
            )
            return int(cur.rowcount)

    # ---------------- 临时播放 / 下载文件 ----------------

    @staticmethod
    def _temp_media_public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        return dict(row)

    def create_temp_media(
        self,
        *,
        media_id: str,
        kind: str,
        task_id: str | None,
        channel_id: str,
        start_time: str,
        end_time: str,
        file_path: str,
        filename: str,
        size_bytes: int,
        duration_sec: float,
        source_codec: str,
        expires_at: str,
    ) -> dict[str, Any]:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO temp_media (
                    id, kind, task_id, channel_id, start_time, end_time,
                    file_path, filename, size_bytes, duration_sec,
                    source_codec, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(media_id),
                    str(kind),
                    task_id,
                    str(channel_id),
                    str(start_time),
                    str(end_time),
                    str(file_path),
                    str(filename),
                    int(size_bytes),
                    float(duration_sec),
                    str(source_codec or ""),
                    utc_now(),
                    str(expires_at),
                ),
            )
        item = self.get_temp_media(media_id)
        assert item is not None
        return item

    def get_temp_media(self, media_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM temp_media WHERE id = ?", (str(media_id),)
            ).fetchone()
        return self._temp_media_public(row) if row is not None else None

    def mark_temp_media_deleted(
        self, media_id: str, reason: str
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE temp_media
                SET deleted_at = COALESCE(deleted_at, ?),
                    delete_reason = COALESCE(delete_reason, ?)
                WHERE id = ?
                """,
                (now, str(reason or "deleted"), str(media_id)),
            )
        return self.get_temp_media(media_id)

    def list_expired_temp_media(self, now: str | None = None) -> list[dict[str, Any]]:
        current = str(now or utc_now())
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM temp_media
                WHERE deleted_at IS NULL AND expires_at <= ?
                ORDER BY expires_at ASC
                """,
                (current,),
            ).fetchall()
        return [self._temp_media_public(row) for row in rows]

    def list_active_temp_media(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM temp_media WHERE deleted_at IS NULL ORDER BY created_at ASC"
            ).fetchall()
        return [self._temp_media_public(row) for row in rows]
