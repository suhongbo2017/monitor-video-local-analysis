from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.activity import (
    ACTIVITY_MERGE_GAP_SEC,
    ActivityService,
    build_segments_from_positives,
    merge_intervals,
    resolve_activity_range,
    split_interval,
    subtract_intervals,
)
from app.main import create_app
from app.pipeline import Gb28181Error, OperationCancelled
from app.mibeenvr import MiBeeNvrClient
from conftest import build_settings
from test_nvr_history_api import CH1, CH2, PASSWORD, USERNAME, FakeHistoryBackend

SCAN_START = "2026-12-28T03:00:00Z"
SCAN_END = "2026-12-28T03:00:06Z"


class SequenceDetector:
    """按调用顺序返回指定人数/置信度的假检测器。"""

    model_name = "SequenceDetector"

    def __init__(
        self,
        counts: list[int] | None = None,
        *,
        sleep_sec: float = 0.0,
        default_count: int = 1,
    ) -> None:
        self.counts = list(counts) if counts is not None else None
        self.sleep_sec = sleep_sec
        self.default_count = default_count
        self.calls = 0

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
        if self.sleep_sec:
            time.sleep(self.sleep_sec)
        index = self.calls
        self.calls += 1
        if self.counts is None:
            count = self.default_count
        elif not self.counts:
            count = 0
        else:
            count = self.counts[index] if index < len(self.counts) else self.counts[-1]
        detections = [
            {
                "class_id": 0,
                "class_name": "person",
                "confidence": round(0.8 + 0.05 * min(i, 2), 4),
                "x1": 10,
                "y1": 12,
                "x2": 90,
                "y2": 160,
            }
            for i in range(max(0, int(count)))
        ]
        return detections, 2.0


def _make_app(
    tmp_path: Path,
    sample_video: Path,
    *,
    detector: SequenceDetector | None = None,
    handler_override: Any = None,
    **extra: Any,
):
    defaults: dict[str, Any] = {
        "MIBEENVR_BASE_URL": "http://mibee.nvr.test:19090",
        "MIBEENVR_USERNAME": USERNAME,
        "MIBEENVR_PASSWORD": PASSWORD,
        "MIBEENVR_RECORDING_WAIT_SEC": 1,
        "MIBEENVR_POLL_INTERVAL_SEC": 0.05,
        "MIBEENVR_HISTORY_TIMEOUT_SEC": 5,
        "ACTIVITY_CHUNK_SEC": 2,
        "PLAYBACK_TTL_SEC": 300,
        "DOWNLOAD_TTL_SEC": 600,
    }
    defaults.update(extra)
    settings = build_settings(tmp_path, **defaults)
    backend = FakeHistoryBackend(sample_video.read_bytes())
    original_handler = backend.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if handler_override is not None:
            return handler_override(request, original_handler)
        return original_handler(request)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    mibee = MiBeeNvrClient(
        settings, http_client=http_client, remote_files=backend.remote_files
    )
    det = detector or SequenceDetector()
    app = create_app(
        settings,
        detector_factory=lambda opts: det,
        mibee_client=mibee,
    )
    return app, settings, backend, det


# ---------------- 纯函数：范围 / 分块 / 合并 ----------------


def test_activity_range_helpers_and_day_query() -> None:
    start, end = resolve_activity_range(
        date_value="2026-12-28", tz_offset="+08:00"
    )
    assert start == datetime(2026, 12, 27, 16, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 28, 16, 0, tzinfo=timezone.utc)
    start2, end2 = resolve_activity_range(
        start_date="2026-12-27", end_date="2026-12-28", tz_offset="+00:00"
    )
    assert start2 == datetime(2026, 12, 27, tzinfo=timezone.utc)
    assert end2 == datetime(2026, 12, 29, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="同时使用"):
        resolve_activity_range(date_value="2026-12-28", start="2026-12-28T00:00:00Z")
    with pytest.raises(ValueError, match="不能超过 31 天"):
        resolve_activity_range(
            start="2026-11-01T00:00:00Z", end="2026-12-28T00:00:00Z"
        )

    base = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
    chunks = split_interval(base, base + timedelta(seconds=5), 2)
    assert [(int((e - s).total_seconds()), s) for s, e in chunks] == [
        (2, base),
        (2, base + timedelta(seconds=2)),
        (1, base + timedelta(seconds=4)),
    ]
    covered = [(base, base + timedelta(seconds=2)), (base + timedelta(seconds=4), base + timedelta(seconds=6))]
    missing = subtract_intervals(base, base + timedelta(seconds=8), covered)
    assert missing == [
        (base + timedelta(seconds=2), base + timedelta(seconds=4)),
        (base + timedelta(seconds=6), base + timedelta(seconds=8)),
    ]
    assert merge_intervals(covered) == [
        (base, base + timedelta(seconds=2)),
        (base + timedelta(seconds=4), base + timedelta(seconds=6)),
    ]


def test_db_segment_merge_30s_boundary() -> None:
    import tempfile

    from app.db import Database

    # 使用真实临时文件数据库（:memory: 每个连接独立，不适用于 initialize）

    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "activity.db")
        db.initialize()

        def add(start: str, end: str, persons: int, conf: float) -> dict[str, Any]:
            return db.merge_activity_segment(
                channel_id=CH1,
                start_time=start,
                end_time=end,
                max_persons=persons,
                avg_persons=float(persons),
                max_confidence=conf,
                avg_confidence=conf,
                samples=1,
                sample_fps=1.0,
                model_name="test",
                source_task_id="t",
                tolerance_sec=29.0,
            )

        first = add("2026-12-28T03:00:00Z", "2026-12-28T03:00:01Z", 1, 0.8)
        # 相邻检出时间差 30 秒（下一次检出在 +30s）：合并
        merged = add("2026-12-28T03:00:30Z", "2026-12-28T03:00:31Z", 2, 0.9)
        assert merged["start_time"] == "2026-12-28T03:00:00Z"
        assert merged["end_time"] == "2026-12-28T03:00:31Z"
        assert merged["samples"] == 2
        assert merged["max_persons"] == 2
        assert merged["max_confidence"] == 0.9
        assert merged["avg_persons"] == pytest.approx(1.5)
        assert merged["avg_confidence"] == pytest.approx(0.85)
        # 下一次检出在 +61s（间隔 31 秒）：新段
        split = add("2026-12-28T03:01:01Z", "2026-12-28T03:01:02Z", 3, 0.95)
        rows = db.list_activity_segments(CH1)
        assert len(rows) == 2
        assert [row["start_time"] for row in rows] == [
            "2026-12-28T03:00:00Z",
            "2026-12-28T03:01:01Z",
        ]
        # +90s 处（与 61s 段最后一次检出间隔 29 秒）会合并到第二段
        merged2 = add("2026-12-28T03:01:30Z", "2026-12-28T03:01:31Z", 1, 0.7)
        assert merged2["start_time"] == "2026-12-28T03:01:01Z"
        assert merged2["samples"] == 2
        assert len(db.list_activity_segments(CH1)) == 2


def test_build_segments_merges_detections_within_30s() -> None:
    start = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=80)

    def sample(offset: int, persons: int, conf: float) -> dict[str, Any]:
        return {
            "timestamp": start + timedelta(seconds=offset),
            "person_count": persons,
            "max_confidence": conf,
        }

    segments = build_segments_from_positives(
        [
            sample(0, 1, 0.8),
            sample(1, 2, 0.9),
            sample(31, 1, 0.7),  # 与 1s 处检出间隔 30s：合并
            sample(62, 3, 0.95),  # 与 31s 处间隔 31s：新段
        ],
        start,
        end,
    )
    assert len(segments) == 2
    first, second = segments
    assert first["start_time"] == "2026-12-28T03:00:00Z"
    assert first["end_time"] == "2026-12-28T03:00:32Z"
    assert first["duration_sec"] == 32.0
    assert first["max_persons"] == 2
    assert first["avg_persons"] == pytest.approx((1 + 2 + 1) / 3, abs=1e-3)
    assert first["max_confidence"] == 0.9
    assert first["avg_confidence"] == pytest.approx((0.8 + 0.9 + 0.7) / 3, abs=1e-3)
    assert first["samples"] == 3
    assert second["start_time"] == "2026-12-28T03:01:02Z"
    assert second["end_time"] == "2026-12-28T03:01:03Z"
    assert second["max_persons"] == 3
    assert second["max_confidence"] == 0.95
    assert second["samples"] == 1
    assert ACTIVITY_MERGE_GAP_SEC == 30.0


# ---------------- 活动扫描：分块 / 合并 / 查询 / 增量复用 ----------------


def test_activity_scan_chunks_merges_and_reuses_cache(
    tmp_path: Path, sample_video: Path, wait_task
):
    detector = SequenceDetector([1, 1, 0, 2, 0, 0])
    app, settings, backend, det = _make_app(tmp_path, sample_video, detector=detector)
    with TestClient(app) as client:
        config = client.get("/api/activity/config").json()
        assert config["activity"]["sample_fps"] == 1.0
        assert config["activity"]["merge_gap_sec"] == 30.0
        assert config["activity"]["transcode"] is False
        assert "不调用乐橙云" in config["activity"]["traffic"]
        public_cfg = client.get("/api/config").json()
        assert public_cfg["activity"]["chunk_sec"] == 2
        assert public_cfg["activity"]["playback_max_sec"] == 600
        assert public_cfg["activity"]["download_max_sec"] == 600

        resp = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        task_id = body["task_id"]
        assert body["task"]["type"] == "activity_scan"
        assert body["params"]["sample_fps"] == 1.0
        assert body["params"]["chunk_sec"] == 2

        task = wait_task(client, task_id, timeout=30)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["channel_id"] == CH1
        assert result["chunks_total"] == 3
        assert result["chunks_reused"] == 0
        assert result["chunks_scanned"] == 3
        assert result["reused"] is False
        assert result["frames_total"] == 6
        assert result["frames_with_person"] == 3
        assert result["recordings_total"] == 3
        assert result["segments_found"] == 1
        assert result["coverage"]["covered_percent"] == 100.0
        assert len(result["segments"]) == 1
        segment = result["segments"][0]
        assert segment["start_time"] == "2026-12-28T03:00:00Z"
        assert segment["end_time"] == "2026-12-28T03:00:04Z"
        assert segment["duration_sec"] == 4.0
        assert segment["max_persons"] == 2
        assert segment["avg_persons"] == pytest.approx(4 / 3, abs=1e-3)
        assert segment["max_confidence"] == 0.85
        assert segment["avg_confidence"] == pytest.approx(
            (0.8 + 0.8 + 0.85) / 3, abs=1e-3
        )
        assert segment["samples"] == 3
        assert segment["sample_fps"] == 1.0
        assert segment["reused"] is False
        assert segment["model_name"] == "SequenceDetector"
        assert det.calls == 6
        # 每块都经 MiBeeNvr 单路回放拉取，下载后立即删除 VPS 录像并复核
        assert len(backend.fetch_posts) == 3
        assert all(action == "playback" and channel == CH1 for action, channel, _ in backend.fetch_posts)
        assert backend.fetch_state["active"] is False
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert len(backend.delete_calls) == 3
        # 预查询一次整段录像索引，3 个分块复用，避免每块重复 RecordInfo 往返
        assert len(backend.records_queries) == 1

        # 扫描任务状态/分块/覆盖范围接口
        status = client.get(f"/api/activity/scans/{task_id}")
        assert status.status_code == 200, status.text
        status_body = status.json()
        assert status_body["task"]["id"] == task_id
        assert len(status_body["chunks"]) == 3
        assert all(c["status"] == "succeeded" for c in status_body["chunks"])
        assert all(c["frames_total"] == 2 for c in status_body["chunks"])
        assert status_body["coverage"]["covered_percent"] == 100.0
        assert client.get("/api/activity/scans/unknown").status_code == 404

        # 活动时间段查询：范围 / 按天（+08:00）
        seg_resp = client.get(
            "/api/activity/segments",
            params={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert seg_resp.status_code == 200, seg_resp.text
        seg_data = seg_resp.json()
        assert seg_data["count"] == 1
        assert seg_data["segments"][0]["id"] == segment["id"]
        assert seg_data["coverage"]["covered_percent"] == 100.0
        day_resp = client.get(
            "/api/activity/segments",
            params={"channel_id": CH1, "date": "2026-12-28", "tz_offset": "+08:00"},
        )
        assert day_resp.status_code == 200
        assert day_resp.json()["count"] == 1

        # 再次扫描同一范围：全部复用缓存，不再拉流/不再检测
        fetches_before = len(backend.fetch_posts)
        download_count_before = len(backend.downloads)
        resp2 = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp2.status_code == 202, resp2.text
        task2 = wait_task(client, resp2.json()["task_id"], timeout=20)
        assert task2["status"] == "succeeded", task2
        assert task2["result"]["chunks_reused"] == 3
        assert task2["result"]["chunks_scanned"] == 0
        assert task2["result"]["reused"] is True
        assert "复用" in task2["message"]
        assert len(backend.fetch_posts) == fetches_before
        assert len(backend.downloads) == download_count_before
        assert det.calls == 6
        reused_segments = client.get(
            "/api/activity/segments",
            params={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        ).json()["segments"]
        assert reused_segments[0]["reused"] is True

        # 增量扫描：只补未覆盖的尾段
        resp3 = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:04Z",
                "end": "2026-12-28T03:00:08Z",
            },
        )
        assert resp3.status_code == 202, resp3.text
        task3 = wait_task(client, resp3.json()["task_id"], timeout=20)
        assert task3["status"] == "succeeded", task3
        assert task3["result"]["chunks_total"] == 2
        assert task3["result"]["chunks_reused"] == 1
        assert task3["result"]["chunks_scanned"] == 1
        assert len(backend.fetch_posts) == fetches_before + 1

        # 不落本地视频/源文件（存储策略兼容）；临时目录清理干净
        videos = client.get("/api/videos").json()
        assert videos["total"] == 0
        assert not any(settings.videos_dir.iterdir())
        assert not any(
            p.name.startswith("activity_") for p in settings.tmp_dir.iterdir()
        )
        assert PASSWORD not in json.dumps(task, ensure_ascii=False)


def test_activity_scan_no_recording_chunks_succeed_without_pull(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, det = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH2,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:04Z",
            },
        )
        assert resp.status_code == 202, resp.text
        task = wait_task(client, resp.json()["task_id"], timeout=20)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["chunks_total"] == 2
        assert result["chunks_scanned"] == 2
        assert result["recordings_total"] == 0
        assert result["frames_total"] == 0
        assert result["frames_with_person"] == 0
        assert result["segments_found"] == 0
        assert result["coverage"]["covered_percent"] == 100.0
        assert backend.fetch_posts == []
        assert backend.downloads == []
        assert det.calls == 0
        chunks = client.get(f"/api/activity/scans/{task['id']}").json()["chunks"]
        assert all(c["status"] == "succeeded" and c["recordings_total"] == 0 for c in chunks)
        # 无录像区间已记为已扫描覆盖，后续增量/断点不会重复查询拉取
        resp2 = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH2,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:04Z",
            },
        )
        task2 = wait_task(client, resp2.json()["task_id"], timeout=20)
        assert task2["status"] == "succeeded"
        assert task2["result"]["chunks_reused"] == 2
        assert task2["result"]["chunks_scanned"] == 0


# ---------------- 活动扫描：失败 / 断点续扫 / 取消 / 并发冲突 ----------------


def test_activity_scan_failure_then_resume_from_completed_chunks(
    tmp_path: Path, sample_video: Path, wait_task
):
    counter = {"posts": 0, "fail_second": True}

    def handler_override(request: httpx.Request, orig):
        if (
            counter["fail_second"]
            and request.method == "POST"
            and request.url.path.endswith("/playback")
        ):
            counter["posts"] += 1
            if counter["posts"] == 2:
                return httpx.Response(502, json={"error": f"playback boom {PASSWORD}"})
        return orig(request)

    app, _, backend, det = _make_app(
        tmp_path,
        sample_video,
        detector=SequenceDetector([1, 1, 1, 1, 1, 1]),
        handler_override=handler_override,
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp.status_code == 202, resp.text
        task_id = resp.json()["task_id"]
        task = wait_task(client, task_id, timeout=30)
        assert task["status"] == "failed", task
        assert "分块 2/3" in task["error"]
        assert "启动 NVR 录像回放失败" in task["error"]
        assert "HTTP 502" in task["error"]
        assert PASSWORD not in task["error"]
        status = client.get(f"/api/activity/scans/{task_id}").json()
        chunks = status["chunks"]
        assert [c["status"] for c in chunks] == ["succeeded", "failed", "cancelled"]
        assert "HTTP 502" in chunks[1]["error"]
        assert "前序分块失败" in chunks[2]["error"]
        assert status["coverage"]["covered_seconds"] == 2.0
        assert status["coverage"]["covered_percent"] == pytest.approx(33.33, abs=0.05)
        assert backend.fetch_state["active"] is False
        assert not any(
            p.name.startswith("activity_")
            for p in tmp_path.joinpath("data", "tmp").iterdir()
        )
        # 第一次成功分块已落盘片段；失败不留下临时视频/VPS 录像
        segments = client.get(
            "/api/activity/segments",
            params={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        ).json()["segments"]
        assert len(segments) == 1
        assert segments[0]["start_time"] == "2026-12-28T03:00:00Z"
        assert segments[0]["end_time"] == "2026-12-28T03:00:02Z"
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()

        # 修复后重新提交同一范围：复用已完成第 1 块，只补第 2、3 块
        counter["fail_second"] = False
        resp2 = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp2.status_code == 202, resp2.text
        task2 = wait_task(client, resp2.json()["task_id"], timeout=30)
        assert task2["status"] == "succeeded", task2
        result = task2["result"]
        assert result["chunks_total"] == 3
        assert result["chunks_reused"] == 1
        assert result["chunks_scanned"] == 2
        assert result["coverage"]["covered_percent"] == 100.0
        assert result["segments_found"] == 1
        assert result["segments"][0]["start_time"] == "2026-12-28T03:00:00Z"
        assert result["segments"][0]["end_time"] == "2026-12-28T03:00:06Z"
        assert det.calls == 6
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert not any(
            p.name.startswith("activity_") for p in tmp_path.joinpath("data", "tmp").iterdir()
        )


def test_activity_scan_cancel_marks_chunks_and_keeps_completed(
    tmp_path: Path, sample_video: Path, wait_task
):
    detector = SequenceDetector([1, 1, 1, 1, 1, 1, 1, 1, 1, 1], sleep_sec=0.35)
    app, settings, backend, det = _make_app(
        tmp_path, sample_video, detector=detector
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:10Z",
            },
        )
        assert resp.status_code == 202, resp.text
        task_id = resp.json()["task_id"]
        # 等至少一个分块完成、下一分块进行中时请求取消
        deadline = time.time() + 10
        while time.time() < deadline:
            status = client.get(f"/api/activity/scans/{task_id}").json()
            if status["task"]["status"] == "running" and any(
                c["status"] == "succeeded" for c in status["chunks"]
            ):
                break
            time.sleep(0.03)
        assert any(c["status"] == "succeeded" for c in status["chunks"])
        cancel = client.post(f"/api/activity/scans/{task_id}/cancel")
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["cancel_requested"] is True
        task = wait_task(client, task_id, timeout=30)
        assert task["status"] == "cancelled", task
        assert task["error"] == "用户取消扫描"
        result = task["result"]
        assert result["cancelled"] is True
        assert "取消" in task["message"]
        status = client.get(f"/api/activity/scans/{task_id}").json()
        chunk_statuses = [c["status"] for c in status["chunks"]]
        assert "cancelled" in chunk_statuses
        assert "running" not in chunk_statuses
        assert all(s in {"succeeded", "cancelled"} for s in chunk_statuses)
        assert 2.0 <= status["coverage"]["covered_seconds"] < 10.0
        assert backend.fetch_state["active"] is False
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert not any(
            p.name.startswith("activity_") for p in settings.tmp_dir.iterdir()
        )
        # 已结束任务再次取消：幂等返回无需取消
        again = client.post(f"/api/activity/scans/{task_id}/cancel")
        assert again.status_code == 200
        assert again.json()["cancel_requested"] is False
        # 取消后再次扫描：从已完成分块继续
        fetches_before = len(backend.fetch_posts)
        detector.sleep_sec = 0.0
        resp2 = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:10Z",
            },
        )
        assert resp2.status_code == 202, resp2.text
        task2 = wait_task(client, resp2.json()["task_id"], timeout=30)
        assert task2["status"] == "succeeded", task2
        assert task2["result"]["chunks_reused"] >= 1
        assert task2["result"]["coverage"]["covered_percent"] == 100.0
        assert len(backend.fetch_posts) > fetches_before


def test_activity_scan_single_active_conflict_and_recover_chunks(
    tmp_path: Path, sample_video: Path, wait_task
):
    detector = SequenceDetector([1, 1], sleep_sec=0.25)
    app, settings, backend, det = _make_app(
        tmp_path, sample_video, detector=detector
    )
    with TestClient(app) as client:
        first = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:04Z",
            },
        )
        assert first.status_code == 202, first.text
        second = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:04Z",
            },
        )
        assert second.status_code == 409, second.text
        assert "已有扫描任务" in second.json()["detail"]
        task = wait_task(client, first.json()["task_id"], timeout=30)
        assert task["status"] == "succeeded", task

        # 服务重启恢复：running 分块标记失败、pending 标记取消，succeeded 保留用于续扫
        db = app.state.db
        task_id = task["id"]
        chunks = db.list_activity_scan_chunks(task_id=task_id)
        # 模拟遗留：把一块改回 running、额外插一条 pending
        db.update_activity_scan_chunk(chunks[0]["id"], status="running")
        db.create_activity_scan_chunks(
            "legacy-task",
            CH1,
            [
                {
                    "window_start": "2026-12-28T03:01:00Z",
                    "window_end": "2026-12-28T03:01:02Z",
                    "status": "pending",
                    "reused": False,
                    "sample_fps": 1.0,
                }
            ],
        )
        recovered = db.recover_interrupted_tasks()
        assert recovered["activity_chunks"] >= 2
        after = db.list_activity_scan_chunks(task_id=task_id)
        statuses = {c["id"]: c["status"] for c in after}
        assert statuses[chunks[0]["id"]] == "failed"
        assert statuses[chunks[1]["id"]] == "succeeded"
        legacy = db.list_activity_scan_chunks(task_id="legacy-task")
        assert legacy[0]["status"] == "cancelled"


# ---------------- 活动片段播放（原样 H.265 不转码 / Range / 清理） ----------------


def test_activity_playback_original_no_transcode_range_and_delete(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(tmp_path, sample_video)
    sample_bytes = sample_video.read_bytes()
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/play",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:03Z",
            },
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["clamped"] is False
        assert body["playback_sec"] == 3.0
        assert body["task"]["type"] == "activity_playback"
        task = wait_task(client, body["task_id"], timeout=30)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["playback_id"]
        assert result["transcoded"] is False
        assert result["video_codec"] == "h264"
        assert result["duration_sec"] == pytest.approx(3.0, abs=0.2)
        assert result["size_bytes"] == len(sample_bytes)
        assert result["file_url"] == f"/api/activity/play/{result['playback_id']}/file"
        assert result["download_url"] == f"/api/activity/play/{result['playback_id']}/download"
        assert result["delete_url"] == f"/api/activity/play/{result['playback_id']}"
        assert result["vps_deleted"] is True
        assert result["expires_at"]
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert backend.downloads == ["hist-new-1"]
        assert backend.delete_calls == ["hist-new-1"]

        media_path = settings.playback_dir / f"{result['playback_id']}.mp4"
        assert media_path.is_file()
        assert media_path.read_bytes() == sample_bytes  # 原样文件，不转码
        # 无临时视频落入 data/videos，不影响本地视频存储统计
        assert client.get("/api/videos").json()["total"] == 0
        assert not any(settings.videos_dir.iterdir())
        assert client.get("/api/storage").json()["used_bytes"] == 0

        # 完整播放文件（inline，支持 Range）
        full = client.get(result["file_url"])
        assert full.status_code == 200, full.text
        assert full.headers["content-type"].startswith("video/mp4")
        assert full.headers.get("accept-ranges") == "bytes"
        assert full.content == sample_bytes
        assert "inline" in full.headers.get("content-disposition", "")
        ranged = client.get(result["file_url"], headers={"Range": "bytes=0-99"})
        assert ranged.status_code == 206, ranged.text
        assert ranged.headers.get("content-range") == f"bytes 0-99/{len(sample_bytes)}"
        assert ranged.content == sample_bytes[:100]

        # 原文件下载入口（attachment）
        dl = client.get(result["download_url"])
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith("video/mp4")
        assert "attachment" in dl.headers.get("content-disposition", "")

        # 播放结束回调 DELETE：删除临时文件并标记原因
        deleted = client.delete(result["delete_url"])
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        assert deleted.json()["already_deleted"] is False
        assert not media_path.exists()
        assert client.get(result["file_url"]).status_code == 404
        again = client.delete(result["delete_url"])
        assert again.status_code == 200
        assert again.json()["already_deleted"] is True
        assert client.delete("/api/activity/play/unknown").status_code == 404
        # 无残留临时目录
        assert not any(
            p.name.startswith("play_") for p in settings.tmp_dir.iterdir()
        )


def test_activity_playback_truncates_over_10_minutes_and_ttl_cleanup(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, PLAYBACK_MAX_SEC=5
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/play",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:30Z",
            },
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["clamped"] is True
        assert body["playback_sec"] == 5.0
        assert "5 秒" in (body["notice"] or "")
        task = wait_task(client, body["task_id"], timeout=30)
        assert task["status"] == "succeeded", task
        assert task["result"]["clamped"] is True
        assert "5 秒" in task["result"]["notice"]
        # 拉取给 MiBeeNvr 的窗口被截断
        action, channel, payload = backend.fetch_posts[0]
        assert action == "playback" and channel == CH1
        assert payload == {
            "start": "2026-12-28T03:00:00Z",
            "end": "2026-12-28T03:00:05Z",
        }
        media_path = settings.playback_dir / f"{task['result']['playback_id']}.mp4"
        assert media_path.is_file()

        # TTL 过期清理（后台清理线程调用同一 cleanup_expired）
        service: ActivityService = app.state.activity
        future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        cleaned = service.cleanup_expired(now=future)
        assert task["result"]["playback_id"] in cleaned["ids"]
        assert not media_path.exists()
        assert client.get(task["result"]["file_url"]).status_code == 404
        row = app.state.db.get_temp_media(task["result"]["playback_id"])
        assert row["deleted_at"] is not None
        assert row["delete_reason"] == "expired"

        # 超过 24 小时请求直接 400；非法参数 400
        too_long = client.post(
            "/api/activity/play",
            json={
                "channel_id": CH1,
                "start": "2026-12-27T00:00:00Z",
                "end": "2026-12-28T03:00:00Z",
            },
        )
        assert too_long.status_code == 400
        assert "24 小时" in too_long.json()["detail"]


def test_activity_playback_failure_cleans_temp_and_vps(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(tmp_path, sample_video)
    backend.behavior = "bye_zero"
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/play",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:03Z",
            },
        )
        assert resp.status_code == 202
        task = wait_task(client, resp.json()["task_id"], timeout=20)
        assert task["status"] == "failed", task
        assert "0 帧" in task["error"]
        assert "BYE" in task["error"]
        assert backend.fetch_state["active"] is False
        assert list(settings.playback_dir.iterdir()) == []
        assert not any(p.name.startswith("play_") for p in settings.tmp_dir.iterdir())
        assert backend.downloads == []


# ---------------- 任意时间段下载（原样 / 上限 / 完成清理 / 失败清理） ----------------


def test_nvr_download_success_cleans_after_full_download_and_supports_range_delete(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(tmp_path, sample_video)
    sample_bytes = sample_video.read_bytes()
    with TestClient(app) as client:
        resp = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:03Z"},
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["task"]["type"] == "nvr_download"
        assert body["max_download_sec"] == 600
        assert body["max_download_mb"] == 200
        task = wait_task(client, body["task_id"], timeout=30)
        assert task["status"] == "succeeded", task
        result = task["result"]
        download_id = result["download_id"]
        assert result["transcoded"] is False
        assert result["video_codec"] == "h264"
        assert result["size_bytes"] == len(sample_bytes)
        assert result["duration_sec"] == pytest.approx(3.0, abs=0.2)
        assert result["filename"].startswith(f"nvr_{CH1}_")
        assert result["filename"].endswith(".mp4")
        assert result["download_url"] == f"/api/gb28181/downloads/{download_id}/file"
        assert result["delete_url"] == f"/api/gb28181/downloads/{download_id}"
        assert result["vps_deleted"] is True
        assert result["nvr_records"] == 1
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert backend.delete_calls == ["hist-new-1"]
        media_path = settings.downloads_dir / f"{download_id}.mp4"
        assert media_path.is_file()
        assert media_path.read_bytes() == sample_bytes  # 原样 H.265/H.264 文件，不转码
        assert client.get("/api/videos").json()["total"] == 0
        assert client.get("/api/storage").json()["used_bytes"] == 0

        # 完整下载：attachment，响应完成后自动删除本地临时文件
        full = client.get(result["download_url"])
        assert full.status_code == 200, full.text
        assert full.content == sample_bytes
        assert full.headers["content-type"].startswith("video/mp4")
        assert "attachment" in full.headers.get("content-disposition", "")
        assert result["filename"] in full.headers.get("content-disposition", "")
        assert not media_path.exists()
        row = app.state.db.get_temp_media(download_id)
        assert row["deleted_at"] is not None
        assert row["delete_reason"] == "download_completed"
        assert client.get(result["download_url"]).status_code == 404
        assert not any(
            p.name.startswith("down_") for p in settings.tmp_dir.iterdir()
        )

        # 第二次：Range 请求不立即删除文件；DELETE 显式清理；TTL 清理路径
        resp2 = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:03Z", "end": "2026-12-28T03:00:06Z"},
        )
        task2 = wait_task(client, resp2.json()["task_id"], timeout=30)
        assert task2["status"] == "succeeded", task2
        result2 = task2["result"]
        path2 = settings.downloads_dir / f"{result2['download_id']}.mp4"
        assert path2.is_file()
        ranged = client.get(result2["download_url"], headers={"Range": "bytes=0-49"})
        assert ranged.status_code == 206, ranged.text
        assert ranged.content == sample_bytes[:50]
        assert path2.is_file()
        deleted = client.delete(result2["delete_url"])
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert not path2.exists()
        assert client.get(result2["download_url"]).status_code == 404
        assert client.delete("/api/gb28181/downloads/unknown").status_code == 404

        # 第三次：TTL 过期清理
        resp3 = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:06Z", "end": "2026-12-28T03:00:09Z"},
        )
        task3 = wait_task(client, resp3.json()["task_id"], timeout=30)
        assert task3["status"] == "succeeded", task3
        result3 = task3["result"]
        path3 = settings.downloads_dir / f"{result3['download_id']}.mp4"
        assert path3.is_file()
        service: ActivityService = app.state.activity
        future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        cleaned = service.cleanup_expired(now=future)
        assert result3["download_id"] in cleaned["ids"]
        assert not path3.exists()
        assert client.get(result3["download_url"]).status_code == 404


def test_nvr_download_limits_no_records_and_failure_cleanup(
    tmp_path: Path, sample_video: Path, wait_task
):
    # 1) 超过时长上限：提交即 400
    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, DOWNLOAD_MAX_SEC=5
    )
    with TestClient(app) as client:
        over = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:20Z"},
        )
        assert over.status_code == 400
        detail = over.json()["detail"]
        assert "下载时长" in detail and "上限" in detail and "10 分钟" in detail
        assert backend.fetch_posts == []
        bad_range = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:10Z", "end": "2026-12-28T03:00:00Z"},
        )
        assert bad_range.status_code == 400
        assert "结束时间必须晚于开始时间" in bad_range.json()["detail"]
        bad_channel = client.post(
            "/api/gb28181/channels/bad!id/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:05Z"},
        )
        assert bad_channel.status_code == 400
        no_rec = client.post(
            f"/api/gb28181/channels/{CH2}/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:05Z"},
        )
        assert no_rec.status_code == 202
        task = wait_task(client, no_rec.json()["task_id"], timeout=20)
        assert task["status"] == "failed", task
        assert "没有已保存录像" in task["error"]
        assert backend.fetch_posts == []
        assert list(settings.downloads_dir.iterdir()) == []

    # 2) 超过大小上限（1 MB）：拒绝并删除 VPS 本次拉取录像，不下载大文件
    def oversize_override(request: httpx.Request, orig):
        response = orig(request)
        if request.method == "GET" and request.url.path == "/api/recordings":
            data = response.json()
            for row in data.get("recordings", []):
                if str(row.get("id", "")).startswith("hist-new"):
                    row["file_size"] = 2 * 1024 * 1024
            return httpx.Response(200, json=data)
        return response

    app3, settings3, backend3, _ = _make_app(
        tmp_path / "oversize2",
        sample_video,
        DOWNLOAD_MAX_MB=1,
        handler_override=oversize_override,
    )
    with TestClient(app3) as client:
        resp = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:03Z"},
        )
        assert resp.status_code == 202
        task = wait_task(client, resp.json()["task_id"], timeout=30)
        assert task["status"] == "failed", task
        assert "超过上限" in task["error"]
        assert "1 MB" in task["error"]
        assert backend3.downloads == []
        assert [row["id"] for row in backend3.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend3.remote_files.paths == set()
        assert list(settings3.downloads_dir.iterdir()) == []
        assert not any(p.name.startswith("down_") for p in settings3.tmp_dir.iterdir())

    # 3) 下载接口失败：记录失败、清理 VPS 本次录像与临时目录
    app4, settings4, backend4, _ = _make_app(tmp_path / "dlfail", sample_video)
    backend4.download_error = (500, f"download boom {PASSWORD}")
    with TestClient(app4) as client:
        resp = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:03Z"},
        )
        task = wait_task(client, resp.json()["task_id"], timeout=30)
        assert task["status"] == "failed", task
        assert "下载录像片段" in task["error"]
        assert "HTTP 500" in task["error"]
        assert PASSWORD not in task["error"]
        assert backend4.delete_calls == ["hist-new-1"]
        assert [row["id"] for row in backend4.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend4.remote_files.paths == set()
        assert list(settings4.downloads_dir.iterdir()) == []
        assert not any(p.name.startswith("down_") for p in settings4.tmp_dir.iterdir())

    # 4) 删除 VPS 录像失败：任务失败并清理本地下载的临时文件
    app5, settings5, backend5, _ = _make_app(tmp_path / "vpsdelete", sample_video)
    backend5.delete_error = (500, "delete boom")
    with TestClient(app5) as client:
        resp = client.post(
            f"/api/gb28181/channels/{CH1}/download",
            json={"start": "2026-12-28T03:00:00Z", "end": "2026-12-28T03:00:03Z"},
        )
        task = wait_task(client, resp.json()["task_id"], timeout=30)
        assert task["status"] == "failed", task
        assert "删除 MiBeeNvr 服务端录像" in task["error"]
        assert "delete boom" in task["error"]
        assert list(settings5.downloads_dir.iterdir()) == []
        assert list(settings5.playback_dir.iterdir()) == []
        assert not any(p.name.startswith("down_") for p in settings5.tmp_dir.iterdir())


# ---------------- 参数校验 / 未配置 / 任务类型 / 无乐橙审计 ----------------


def test_activity_api_validation_and_unconfigured(
    tmp_path: Path, sample_video: Path
):
    app, _, backend, _ = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        cases = [
            (
                {"channel_id": CH1, "start": SCAN_START},
                "结束时间不能为空",
            ),
            (
                {"channel_id": CH1, "start": SCAN_END, "end": SCAN_START},
                "结束时间必须晚于开始时间",
            ),
            (
                {
                    "channel_id": CH1,
                    "start": "2026-12-27T00:00:00Z",
                    "end": "2026-12-28T03:00:00Z",
                },
                "24 小时",
            ),
            (
                {"channel_id": "bad!id", "start": SCAN_START, "end": SCAN_END},
                "通道 ID 格式非法",
            ),
            (
                {"start": SCAN_START, "end": SCAN_END},
                "通道 ID 格式非法",
            ),
        ]
        for payload, expected in cases:
            resp = client.post("/api/activity/scans", json=payload)
            assert resp.status_code == 400, (payload, resp.text)
            assert expected in resp.json()["detail"]
        assert backend.fetch_posts == []

        seg_bad = client.get(
            "/api/activity/segments",
            params={"channel_id": CH1, "date": "2026/12/28"},
        )
        assert seg_bad.status_code == 400
        assert "YYYY-MM-DD" in seg_bad.json()["detail"]
        seg_missing = client.get("/api/activity/segments", params={"start": SCAN_START, "end": SCAN_END})
        assert seg_missing.status_code == 400
        default_range = client.get(
            "/api/activity/segments", params={"channel_id": CH1}
        )
        assert default_range.status_code == 200
        assert default_range.json()["count"] == 0

        assert client.get("/api/tasks", params={"type": "activity_scan"}).status_code == 200
        assert client.get("/api/tasks", params={"type": "activity_playback"}).status_code == 200
        assert client.get("/api/tasks", params={"type": "nvr_download"}).status_code == 200
        assert client.get("/api/tasks", params={"type": "bad"}).status_code == 400
        assert client.get("/api/activity/scans/any/cancel").status_code == 405

        # 未配置 MiBeeNvr：扫描/播放/下载 503；配置/本地查询可用
        unconfigured_settings = build_settings(tmp_path / "unconfigured")
        unconfigured = create_app(unconfigured_settings)
        with TestClient(unconfigured) as uclient:
            cfg = uclient.get("/api/activity/config")
            assert cfg.status_code == 200
            assert cfg.json()["activity"]["sample_fps"] == 1.0
            local = uclient.get("/api/activity/segments", params={"channel_id": CH1})
            assert local.status_code == 200
            for method, url, payload in [
                ("POST", "/api/activity/scans", {"channel_id": CH1, "start": SCAN_START, "end": SCAN_END}),
                ("POST", "/api/activity/play", {"channel_id": CH1, "start": SCAN_START, "end": SCAN_END}),
                (
                    "POST",
                    f"/api/gb28181/channels/{CH1}/download",
                    {"start": SCAN_START, "end": SCAN_END},
                ),
            ]:
                resp = uclient.request(method, url, json=payload)
                assert resp.status_code == 503, (url, resp.text)
                assert "未配置 MiBeeNvr" in resp.json()["detail"]




# ---------------- item 65 C：下载/分析流水线重叠 ----------------


def test_activity_scan_pipeline_overlaps_next_fetch_with_previous_download_and_post(
    tmp_path: Path, sample_video: Path, wait_task
):
    download_started = threading.Event()
    second_fetch_started = threading.Event()
    state = {"posts": 0}

    def handler_override(request: httpx.Request, orig):
        if request.method == "POST" and request.url.path.endswith("/playback"):
            state["posts"] += 1
            if state["posts"] >= 2:
                second_fetch_started.set()
            return orig(request)
        if (
            request.method == "GET"
            and request.url.path.startswith("/api/recordings/")
            and request.url.path.endswith("/download")
        ):
            if not download_started.is_set():
                download_started.set()
                assert second_fetch_started.wait(timeout=10), (
                    "下一块 fetch 未能在上一块下载完成前启动"
                )
            return orig(request)
        return orig(request)

    # 全部帧都检出 1 人：跨分块应合并为一个连续活动段（无重复写入）
    detector = SequenceDetector([1, 1, 1, 1, 1, 1])
    app, settings, backend, det = _make_app(
        tmp_path,
        sample_video,
        detector=detector,
        handler_override=handler_override,
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp.status_code == 202, resp.text
        task = wait_task(client, resp.json()["task_id"], timeout=30)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["pipeline"]["overlap"] is True
        assert result["pipeline"]["fetch_concurrency"] == 1
        assert result["pipeline"]["post_workers"] == 1
        assert result["chunks_scanned"] == 3
        assert result["coverage"]["covered_percent"] == 100.0
        assert result["frames_total"] == 6
        assert result["frames_with_person"] == 6
        assert det.calls == 6
        # 流水线重叠：第 2 块 fetch 在第 1 块下载完成前已开始
        timings = sorted(result["chunk_timings"], key=lambda t: t["window_start"])
        assert len(timings) == 3
        assert all(t["status"] == "succeeded" for t in timings)
        assert timings[1]["fetch_start"] < timings[0]["download_end"]
        assert timings[1]["fetch_start"] < timings[0]["post_end"]
        assert timings[0]["post_sec"] >= 0
        assert timings[0]["download_sec"] >= 0
        # 跨分块合并：1 个连续段，6 个采样，无重复段
        segments = result["segments"]
        assert len(segments) == 1
        assert segments[0]["start_time"] == "2026-12-28T03:00:00Z"
        assert segments[0]["end_time"] == "2026-12-28T03:00:06Z"
        assert segments[0]["samples"] == 6
        assert segments[0]["source_task_id"] == task["id"]
        # 顺序处理：最终只保留原有 old-1 与唯一活动段
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert len(backend.delete_calls) == 3
        assert not any(
            p.name.startswith("activity_") for p in settings.tmp_dir.iterdir()
        )


def test_activity_scan_cancel_during_postprocessing_does_not_cover_and_resumes(
    tmp_path: Path, sample_video: Path, wait_task
):
    class BlockingDetector:
        model_name = "BlockingDetector"

        def __init__(self) -> None:
            self.entered = threading.Event()
            self.release = threading.Event()
            self.block = True

        def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
            if self.block:
                self.entered.set()
                self.release.wait(timeout=10)
            return (
                [
                    {
                        "class_id": 0,
                        "class_name": "person",
                        "confidence": 0.9,
                        "x1": 10,
                        "y1": 12,
                        "x2": 90,
                        "y2": 160,
                    }
                ],
                1.0,
            )

    detector = BlockingDetector()
    app, settings, backend, det = _make_app(
        tmp_path, sample_video, detector=detector
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp.status_code == 202, resp.text
        task_id = resp.json()["task_id"]
        assert detector.entered.wait(timeout=10), "后处理未开始"
        # 后处理尚未完成：分块必须仍为 running，不得提前记为 succeeded/覆盖
        status = client.get(f"/api/activity/scans/{task_id}").json()
        statuses = [c["status"] for c in status["chunks"]]
        assert "succeeded" not in statuses
        assert "running" in statuses
        assert status["coverage"]["covered_seconds"] == 0.0
        assert client.get(
            "/api/activity/segments",
            params={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        ).json()["count"] == 0

        cancel = client.post(f"/api/activity/scans/{task_id}/cancel")
        assert cancel.status_code == 200
        detector.release.set()
        task = wait_task(client, task_id, timeout=30)
        assert task["status"] == "cancelled", task
        status = client.get(f"/api/activity/scans/{task_id}").json()
        assert all(c["status"] == "cancelled" for c in status["chunks"])
        assert status["coverage"]["covered_seconds"] == 0.0
        assert backend.fetch_state["active"] is False
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert not any(
            p.name.startswith("activity_") for p in settings.tmp_dir.iterdir()
        )

        # 取消/中断后重新扫描同一范围：未完成分块全部重扫（不复用），最终 100% 覆盖
        detector.block = False
        resp2 = client.post(
            "/api/activity/scans",
            json={"channel_id": CH1, "start": SCAN_START, "end": SCAN_END},
        )
        assert resp2.status_code == 202, resp2.text
        task2 = wait_task(client, resp2.json()["task_id"], timeout=30)
        assert task2["status"] == "succeeded", task2
        result2 = task2["result"]
        assert result2["chunks_reused"] == 0
        assert result2["chunks_scanned"] == 3
        assert result2["coverage"]["covered_percent"] == 100.0
        assert result2["segments_found"] == 1
        assert result2["segments"][0]["samples"] == 6
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()


def test_activity_scan_timeout_zero_frames_fails_and_cleans_vps_and_temp(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, det = _make_app(
        tmp_path,
        sample_video,
        MIBEENVR_HISTORY_TIMEOUT_SEC=1,
        MIBEENVR_POLL_INTERVAL_SEC=0.05,
    )
    backend.behavior = "timeout_zero"
    with TestClient(app) as client:
        resp = client.post(
            "/api/activity/scans",
            json={
                "channel_id": CH1,
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:02Z",
            },
        )
        assert resp.status_code == 202, resp.text
        task = wait_task(client, resp.json()["task_id"], timeout=20)
        assert task["status"] == "failed", task
        assert "等待 1 秒后仍为 0 帧" in task["error"]
        assert backend.stop_calls == [("playback", CH1)]
        assert backend.fetch_state["active"] is False
        assert backend.downloads == []
        assert backend.delete_calls == []
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert det.calls == 0
        status = client.get(f"/api/activity/scans/{task['id']}").json()
        assert status["chunks"][0]["status"] == "failed"
        assert status["coverage"]["covered_seconds"] == 0.0
        assert not any(
            p.name.startswith("activity_") for p in settings.tmp_dir.iterdir()
        )


def _add_multi_recordings(backend: Any, sample_bytes: bytes, count: int = 3) -> list[dict[str, Any]]:
    camera = f"gb-{CH1}"
    added: list[dict[str, Any]] = []
    for i in range(1, count + 1):
        rec_id = f"multi-{i}"
        file_path = f"/var/lib/mibee-nvr/multi-{i}.mp4"
        row = {
            "id": rec_id,
            "camera_id": camera,
            "started_at": "2026-12-28T03:00:00Z",
            "ended_at": "2026-12-28T03:00:02Z",
            "duration": 2.0,
            "file_size": len(sample_bytes),
            "format": "h265",
            "merge_status": "merged",
            "file_path": file_path,
        }
        backend.recordings[camera].append(row)
        backend.remote_files.paths.add(file_path)
        added.append(row)
    return added


def test_download_nvr_recordings_failure_cleans_all_selected_records_and_local_files(
    tmp_path: Path, sample_video: Path
):
    app, settings, backend, _ = _make_app(tmp_path, sample_video)
    records = _add_multi_recordings(backend, sample_video.read_bytes(), 3)
    backend.download_error = (500, "multi download boom")
    with TestClient(app):
        pipeline = app.state.pipeline
        dest = settings.tmp_dir / "multi_dl_fail"
        with pytest.raises(Gb28181Error, match="下载录像片段"):
            pipeline.download_nvr_recordings(
                records,
                dest,
                camera_id=f"gb-{CH1}",
                max_bytes=settings.download_max_bytes,
            )
        # 失败片段 + 尚未下载的后续片段都在 VPS 删除并 SSH 复核
        assert set(backend.delete_calls) == {"multi-1", "multi-2", "multi-3"}
        assert [
            row["id"] for row in backend.recordings[f"gb-{CH1}"]
        ] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert list(dest.iterdir()) == []


def test_download_nvr_recordings_cancel_cleans_remaining_vps_and_local_files(
    tmp_path: Path, sample_video: Path
):
    cancel_event = threading.Event()

    def handler_override(request: httpx.Request, orig):
        response = orig(request)
        if (
            request.method == "GET"
            and request.url.path.startswith("/api/recordings/")
            and request.url.path.endswith("/download")
        ):
            cancel_event.set()
        return response

    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, handler_override=handler_override
    )
    records = _add_multi_recordings(backend, sample_video.read_bytes(), 3)
    with TestClient(app):
        pipeline = app.state.pipeline
        dest = settings.tmp_dir / "multi_dl_cancel"
        with pytest.raises(OperationCancelled):
            pipeline.download_nvr_recordings(
                records,
                dest,
                camera_id=f"gb-{CH1}",
                cancel_event=cancel_event,
                max_bytes=settings.download_max_bytes,
            )
        assert set(backend.delete_calls) == {"multi-1", "multi-2", "multi-3"}
        assert [
            row["id"] for row in backend.recordings[f"gb-{CH1}"]
        ] == ["old-1"]
        assert backend.remote_files.paths == set()
        assert list(dest.iterdir()) == []


def test_no_lecheng_cloud_paths_and_docs(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    forbidden = [
        "openapi.lechange.cn",
        "lechange.cn",
        "easy4ip",
        "ezviz",
        "lcapi",
        "imou-life",
        "openapi.imou",
    ]
    app_files = [
        p
        for p in (root / "app").rglob("*")
        if p.is_file() and p.suffix in {".py", ".js", ".html", ".css"}
    ]
    env_example = root / ".env.example"
    for path in [*app_files, env_example]:
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for token in forbidden:
            assert token not in text, f"{path} 包含禁止的乐橙/云接口标识：{token}"
    for doc in [
        root / "README.md",
        root / "docs" / "ARCHITECTURE.md",
        root / "docs" / "API_NVR_ACTIVITY_PLAYBACK.md",
    ]:
        assert doc.is_file(), f"缺少文档：{doc}"
        text = doc.read_text(encoding="utf-8")
        assert "不调用乐橙云" in text, f"{doc} 未写明不调用乐橙云"
        assert "MiBeeNvr" in text
    # 默认 MiBeeNvr 地址只走本机 SSH 隧道回环地址
    settings = build_settings(tmp_path)
    assert settings.mibeenvr_base_url == "http://127.0.0.1:19090"
    assert settings.mibeenvr_tunnel_host == "47.116.199.150"
