from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from conftest import build_settings, copy_sample


class FakePersonDetector:
    model_name = "FakePersonDetector"

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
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
            3.0,
        )


class BrokenDetector:
    model_name = "BrokenDetector"

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
        raise RuntimeError("模拟推理失败")


def _storage_summary(settings) -> dict:
    total = 0
    for path in settings.videos_dir.rglob("*"):
        if path.is_file():
            total += path.stat().st_size
    return {"used": total}


def test_analysis_completion_deletes_source_keeps_results_and_storage_api(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "sample.mp4")
    app = create_app(settings, detector_factory=lambda opts: FakePersonDetector())
    with TestClient(app) as client:
        imported = client.post(
            "/api/videos/import-local",
            json={"path": "sample.mp4", "auto_analyze": True},
        )
        assert imported.status_code == 201, imported.text
        body = imported.json()
        video_id = body["video"]["id"]
        task = wait_task(client, body["task"]["id"], timeout=20)
        assert task["status"] == "succeeded", task
        assert task["result"]["source_video_deleted"] is True

        detail = client.get(f"/api/videos/{video_id}").json()["video"]
        assert detail["status"] == "analyzed"
        assert detail["file_available"] is False
        assert detail["file_url"] is None
        assert detail["file_deleted_at"]
        assert detail["file_deleted_reason"] == "analysis_completed"
        stored_abs = settings.data_dir / detail["stored_path"]
        assert not stored_abs.exists()
        assert client.get(f"/media/{detail['stored_path']}").status_code == 404
        # 缩略图与结果帧/标注图仍可访问
        thumb = client.get(detail["thumbnail_url"])
        assert thumb.status_code == 200 and thumb.content[:2] == b"\xff\xd8"
        results = client.get(f"/api/videos/{video_id}/results")
        assert results.status_code == 200
        bundle = results.json()
        assert bundle["analysis"]["status"] == "succeeded"
        assert len(bundle["frames"]) >= 1
        first = bundle["frames"][0]
        assert client.get(first["image_url"]).status_code == 200
        assert first["annotated_url"]
        assert client.get(first["annotated_url"]).status_code == 200
        # 导出接口不依赖源视频
        exported_json = client.get(f"/api/videos/{video_id}/export?format=json")
        assert exported_json.status_code == 200
        assert len(exported_json.json()["frames"]) == len(bundle["frames"])
        exported_csv = client.get(f"/api/videos/{video_id}/export?format=csv")
        assert exported_csv.status_code == 200
        assert "person" in exported_csv.text

        # 源视频已删除后不能再次分析
        reanalyze = client.post(f"/api/videos/{video_id}/analyze", json={"frame_fps": 1})
        assert reanalyze.status_code == 400
        assert "源视频已删除" in reanalyze.json()["detail"]

        storage = client.get("/api/storage").json()
        assert storage["limit_mb"] == 1024
        assert storage["limit_bytes"] == 1024 * 1024 * 1024
        assert storage["used_bytes"] == 0
        assert storage["over_limit"] is False
        assert client.get("/api/health").json()["storage"]["used_bytes"] == 0
        cfg = client.get("/api/config").json()
        assert cfg["defaults"]["video_storage_max_mb"] == 1024
        index = client.get("/").text
        assert "overviewStorage" in index or "actDlCheck" in index
        assert "/api/storage" in client.get("/static/app.js").text


def test_failed_analysis_keeps_source_video(tmp_path: Path, sample_video: Path, wait_task):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "broken.mp4")
    app = create_app(settings, detector_factory=lambda opts: BrokenDetector())
    with TestClient(app) as client:
        imported = client.post(
            "/api/videos/import-local",
            json={"path": "broken.mp4", "auto_analyze": True},
        )
        body = imported.json()
        task = wait_task(client, body["task"]["id"], timeout=20)
        assert task["status"] == "failed"
        detail = client.get(f"/api/videos/{body['video']['id']}").json()["video"]
        assert detail["file_available"] is True
        assert detail["file_deleted_at"] is None
        assert (settings.data_dir / detail["stored_path"]).is_file()
        assert client.get("/api/storage").json()["used_bytes"] > 0


SEED_FILE_SIZE = 280_000


def _seed_video(
    settings,
    db: Database,
    sample_video: Path,
    name: str,
    *,
    status: str,
    with_analysis: bool = False,
    task_status: str | None = None,
) -> tuple[int, Path]:
    dest = copy_sample(sample_video, settings.videos_dir / f"{name}.mp4")
    payload = dest.read_bytes()
    if len(payload) < SEED_FILE_SIZE:
        payload += b"\x00" * (SEED_FILE_SIZE - len(payload))
    dest.write_bytes(payload)
    video_id = db.create_video(
        original_name=f"{name}.mp4",
        stored_path=f"videos/{name}.mp4",
        source="upload",
        source_ref=None,
        size_bytes=dest.stat().st_size,
        duration_sec=3.0,
        width=320,
        height=240,
        thumbnail_path=None,
        status=status,
    )
    if with_analysis:
        analysis = db.create_analysis(
            video_id=video_id,
            task_id=None,
            frame_fps=1.0,
            confidence_threshold=0.35,
            iou_threshold=0.45,
            input_size=640,
            max_frames=10,
            model_name="fake",
        )
        db.save_analysis_result(
            int(analysis["id"]),
            [],
            {
                "frames_total": 0,
                "frames_with_person": 0,
                "total_detections": 0,
                "max_persons": 0,
                "first_seen_sec": None,
                "last_seen_sec": None,
                "max_persons_sec": None,
                "avg_inference_ms": 0.0,
                "total_elapsed_ms": 1.0,
            },
        )
    if task_status:
        db.create_task(
            task_id=f"task-{name}",
            task_type="analysis",
            params={},
            video_id=video_id,
            status=task_status,
        )
    return video_id, dest


def test_storage_limit_evicts_only_oldest_analyzed_and_recalculates(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(tmp_path, VIDEO_STORAGE_MAX_MB=1)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "new1.mp4")
    copy_sample(sample_video, settings.imports_dir / "new2.mp4")
    app = create_app(settings, detector_factory=lambda opts: FakePersonDetector())
    sample_size = sample_video.stat().st_size
    limit = 1024 * 1024
    assert SEED_FILE_SIZE * 3 + sample_size <= limit
    assert SEED_FILE_SIZE * 3 + sample_size * 2 > limit
    seed_total = SEED_FILE_SIZE * 4

    with TestClient(app) as client:
        db = Database(settings.db_path)
        old_analyzed, _ = _seed_video(
            settings, db, sample_video, "old_analyzed", status="analyzed", with_analysis=True
        )
        analyzing, _ = _seed_video(
            settings, db, sample_video, "analyzing", status="analyzing"
        )
        imported, _ = _seed_video(
            settings, db, sample_video, "imported", status="imported"
        )
        protected_by_task, _ = _seed_video(
            settings,
            db,
            sample_video,
            "protected_task",
            status="analyzed",
            with_analysis=True,
            task_status="running",
        )
        assert _storage_summary(settings)["used"] == seed_total
        before = client.get("/api/storage").json()
        assert before["used_bytes"] == seed_total
        assert before["over_limit"] is True

        # 导入新视频前先淘汰最旧的已完成分析视频 old_analyzed，直到不超限
        imported_new = client.post("/api/videos/import-local", json={"path": "new1.mp4"})
        assert imported_new.status_code == 201, imported_new.text
        new_id = imported_new.json()["video"]["id"]
        old_row = db.get_video(old_analyzed)
        assert old_row["file_deleted_at"]
        assert old_row["file_deleted_reason"] == "storage_limit"
        assert not (settings.data_dir / old_row["stored_path"]).is_file()
        # 正在分析 / 未分析 / 有运行中任务保护 / 新导入视频均不可淘汰
        for protected_id in (analyzing, imported, protected_by_task, new_id):
            row = db.get_video(protected_id)
            assert row["file_deleted_at"] is None, row
            assert (settings.data_dir / row["stored_path"]).is_file(), row
        after = client.get("/api/storage").json()
        assert after["used_bytes"] == SEED_FILE_SIZE * 3 + sample_size
        assert after["used_bytes"] <= after["limit_bytes"]
        assert after["over_limit"] is False

        # 再导入一个：已无任何可淘汰的已完成分析视频（保护中的任务/未分析不能删），必须拒绝且不超限
        rejected = client.post("/api/videos/import-local", json={"path": "new2.mp4"})
        assert rejected.status_code == 400, rejected.text
        assert "存储已达上限" in rejected.json()["detail"]
        final = client.get("/api/storage").json()
        assert final["used_bytes"] == SEED_FILE_SIZE * 3 + sample_size
        assert final["over_limit"] is False
        assert db.count_videos() == 5  # 4 条种子记录 + new1；old_analyzed 记录仍保留
        assert not any(settings.videos_dir.glob("*new2*"))


def test_legacy_database_migrates_storage_columns(tmp_path: Path):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    conn = sqlite3.connect(settings.db_path)
    conn.execute(
        """
        CREATE TABLE videos (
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
        )
        """
    )
    conn.commit()
    conn.close()
    db = Database(settings.db_path)
    db.initialize()
    with db.connection() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(videos)").fetchall()}
    assert {"file_deleted_at", "file_deleted_reason"} <= columns
