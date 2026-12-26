"""SQLite 数据层：每个操作使用独立连接，兼容后台线程并发访问。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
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
    imported_at TEXT NOT NULL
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

CREATE TABLE IF NOT EXISTS cloud_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    begin_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    size TEXT,
    thumb_url TEXT,
    encrypt_mode INTEGER,
    record_region_id TEXT,
    type TEXT,
    raw_json TEXT,
    fetched_at TEXT NOT NULL,
    UNIQUE(device_id, channel_id, record_id)
);
CREATE INDEX IF NOT EXISTS idx_cloud_records_time
    ON cloud_records(device_id, channel_id, begin_time);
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
        return {"tasks": tasks, "analyses": analyses, "videos": videos}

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

    # ---------------- cloud records ----------------

    def upsert_cloud_records(self, records: Sequence[dict[str, Any]]) -> int:
        if not records:
            return 0
        fetched_at = utc_now()
        rows = []
        for rec in records:
            raw = rec.get("raw")
            raw_json = raw if isinstance(raw, str) else _json_dumps(raw) if raw is not None else None
            rows.append(
                (
                    str(rec.get("device_id", "")),
                    str(rec.get("channel_id", "")),
                    str(rec.get("record_id", "")),
                    str(rec.get("begin_time", "")),
                    str(rec.get("end_time", "")),
                    None if rec.get("size") is None else str(rec.get("size")),
                    rec.get("thumb_url"),
                    None if rec.get("encrypt_mode") is None else int(rec["encrypt_mode"]),
                    rec.get("record_region_id"),
                    None if rec.get("type") is None else str(rec.get("type")),
                    raw_json,
                    fetched_at,
                )
            )
        with self.connection() as conn:
            conn.executemany(
                """
                INSERT INTO cloud_records (
                    device_id, channel_id, record_id, begin_time, end_time,
                    size, thumb_url, encrypt_mode, record_region_id, type,
                    raw_json, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, channel_id, record_id) DO UPDATE SET
                    begin_time = excluded.begin_time,
                    end_time = excluded.end_time,
                    size = excluded.size,
                    thumb_url = excluded.thumb_url,
                    encrypt_mode = excluded.encrypt_mode,
                    record_region_id = excluded.record_region_id,
                    type = excluded.type,
                    raw_json = excluded.raw_json,
                    fetched_at = excluded.fetched_at
                """,
                rows,
            )
        return len(rows)
