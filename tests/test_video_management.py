"""视频重命名 / 删除接口测试（item 59）。"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.storage as storage_module
from app.db import Database
from app.main import create_app
from conftest import build_settings, copy_sample


class PersonDetector:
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
            2.5,
        )


def _make_app(tmp_path: Path, sample_video: Path, *, detector=None, **extra):
    settings = build_settings(tmp_path, **extra)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "sample.mp4")
    app = create_app(settings, detector_factory=lambda opts: detector or PersonDetector())
    return app, settings


def _import(client: TestClient, *, auto_analyze: bool = False) -> dict:
    resp = client.post(
        "/api/videos/import-local",
        json={"path": "sample.mp4", "auto_analyze": auto_analyze},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _row_counts(db_path: Path, video_id: int) -> dict[str, int]:
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            "videos": conn.execute(
                "SELECT COUNT(*) FROM videos WHERE id = ?", (video_id,)
            ).fetchone()[0],
            "analyses": conn.execute(
                "SELECT COUNT(*) FROM analyses WHERE video_id = ?", (video_id,)
            ).fetchone()[0],
            "frames": conn.execute(
                "SELECT COUNT(*) FROM frames WHERE video_id = ?", (video_id,)
            ).fetchone()[0],
            "detections": conn.execute(
                "SELECT COUNT(*) FROM detections WHERE video_id = ?", (video_id,)
            ).fetchone()[0],
            "tasks": conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE video_id = ?", (video_id,)
            ).fetchone()[0],
        }
    finally:
        conn.close()


def test_rename_video_success_validation_and_404(tmp_path: Path, sample_video: Path):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        imported = _import(client)
        video = imported["video"]
        video_id = video["id"]
        stored_abs = settings.data_dir / video["stored_path"]
        thumb_abs = settings.data_dir / video["thumbnail_path"]
        original_bytes = stored_abs.read_bytes()
        storage_before = client.get("/api/storage").json()

        resp = client.patch(
            f"/api/videos/{video_id}", json={"name": "  新名称 仓库.mp4  "}
        )
        assert resp.status_code == 200, resp.text
        updated = resp.json()["video"]
        assert updated["id"] == video_id
        assert updated["original_name"] == "新名称 仓库.mp4"
        assert updated["stored_path"] == video["stored_path"]
        assert updated["thumbnail_path"] == video["thumbnail_path"]
        assert updated["size_bytes"] == video["size_bytes"]
        assert updated["file_available"] is True
        assert stored_abs.is_file() and stored_abs.read_bytes() == original_bytes
        assert thumb_abs.is_file()
        assert client.get("/api/storage").json() == storage_before

        detail = client.get(f"/api/videos/{video_id}").json()["video"]
        assert detail["original_name"] == "新名称 仓库.mp4"
        listed = client.get("/api/videos").json()["items"][0]
        assert listed["original_name"] == "新名称 仓库.mp4"

        # 1 字符与 120 字符边界可接受
        assert client.patch(f"/api/videos/{video_id}", json={"name": "a"}).status_code == 200
        exact_120 = "视" * 120
        ok_120 = client.patch(f"/api/videos/{video_id}", json={"name": exact_120})
        assert ok_120.status_code == 200
        assert ok_120.json()["video"]["original_name"] == exact_120

        invalid_bodies = [
            ({"name": ""}, "不能为空"),
            ({"name": "   "}, "不能为空"),
            ({}, "不能为空"),
            ({"name": "x" * 121}, "120"),
            ({"name": "合法\n换行"}, "控制字符"),
            ({"name": "tab\tname"}, "控制字符"),
            ({"name": "null\x00byte"}, "控制字符"),
            ({"name": "del\x7fchar"}, "控制字符"),
        ]
        for body, expected in invalid_bodies:
            bad = client.patch(f"/api/videos/{video_id}", json=body)
            assert bad.status_code == 400, (body, bad.text)
            assert expected in bad.json()["detail"]
        # 非字符串名称也不能悄悄覆盖
        non_string = client.patch(f"/api/videos/{video_id}", json={"name": 123})
        assert non_string.status_code in {400, 422}
        assert client.get(f"/api/videos/{video_id}").json()["video"]["original_name"] == exact_120

        missing = client.patch("/api/videos/999999", json={"name": "不存在"})
        assert missing.status_code == 404
        assert missing.json()["detail"] == "视频不存在"


def test_delete_video_removes_source_thumbnail_tasks_and_updates_storage(
    tmp_path: Path, sample_video: Path
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        imported = _import(client)
        video = imported["video"]
        video_id = video["id"]
        stored_abs = settings.data_dir / video["stored_path"]
        thumb_abs = settings.data_dir / video["thumbnail_path"]
        assert stored_abs.is_file() and thumb_abs.is_file()

        db = Database(settings.db_path)
        db.create_task(
            task_id="history-task-1",
            task_type="analysis",
            params={"frame_fps": 1.0},
            video_id=video_id,
            status="succeeded",
            message="分析完成",
        )
        db.create_task(
            task_id="unrelated-task",
            task_type="activity_scan",
            params={},
            video_id=None,
            status="succeeded",
            message="活动扫描完成",
        )
        storage_before = client.get("/api/storage").json()
        assert storage_before["used_bytes"] > 0
        assert storage_before["video_files"] == 1

        resp = client.delete(f"/api/videos/{video_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["deleted"] is True
        assert body["video_id"] == video_id
        assert video["stored_path"] in body["deleted_files"]
        assert video["thumbnail_path"] in body["deleted_files"]
        assert body["storage"]["used_bytes"] == 0
        assert body["storage"]["video_files"] == 0
        assert body["storage"]["remaining_bytes"] == storage_before["limit_bytes"]
        assert body["storage"]["usage_percent"] == 0.0
        assert body["storage"]["over_limit"] is False

        assert not stored_abs.exists()
        assert not thumb_abs.exists()
        storage_after = client.get("/api/storage").json()
        assert storage_after == body["storage"]
        assert storage_after["used_bytes"] == 0
        assert storage_after["video_files"] == 0
        assert client.get("/api/videos").json()["total"] == 0
        assert client.get(f"/api/videos/{video_id}").status_code == 404
        assert client.get(f"/api/videos/{video_id}/results").status_code == 404
        assert client.get(f"/api/videos/{video_id}/export?format=json").status_code == 404
        assert client.get(video["thumbnail_url"]).status_code == 404

        counts = _row_counts(settings.db_path, video_id)
        assert counts == {
            "videos": 0,
            "analyses": 0,
            "frames": 0,
            "detections": 0,
            "tasks": 0,
        }
        assert db.get_task("history-task-1") is None
        assert db.get_task("unrelated-task") is not None

        # 已删除视频再次 DELETE -> 404
        again = client.delete(f"/api/videos/{video_id}")
        assert again.status_code == 404
        assert again.json()["detail"] == "视频不存在"
        assert client.delete("/api/videos/999999").status_code == 404


def test_delete_analyzed_video_removes_frames_annotated_results_and_keeps_other_video(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        analyzed_import = _import(client, auto_analyze=True)
        analyzed_id = analyzed_import["video"]["id"]
        task = wait_task(client, analyzed_import["task"]["id"], timeout=30)
        assert task["status"] == "succeeded", task

        other_import = _import(client, auto_analyze=False)
        other_id = other_import["video"]["id"]
        other_source = settings.data_dir / other_import["video"]["stored_path"]
        other_thumb = settings.data_dir / other_import["video"]["thumbnail_path"]
        assert other_source.is_file() and other_thumb.is_file()

        analyzed_before = client.get(f"/api/videos/{analyzed_id}").json()["video"]
        assert analyzed_before["file_available"] is False
        assert analyzed_before["file_deleted_reason"] == "analysis_completed"
        thumb_abs = settings.data_dir / analyzed_before["thumbnail_path"]
        frames_dir = settings.frames_dir / str(analyzed_id)
        annotated_dir = settings.annotated_dir / str(analyzed_id)
        assert thumb_abs.is_file()
        assert list(frames_dir.rglob("*.jpg"))
        assert list(annotated_dir.rglob("*.jpg"))

        results_before = client.get(f"/api/videos/{analyzed_id}/results")
        assert results_before.status_code == 200
        bundle = results_before.json()
        frame_urls = [
            url
            for frame in bundle["frames"]
            for url in (frame["image_url"], frame["annotated_url"])
            if url
        ]
        assert frame_urls and all(client.get(url).status_code == 200 for url in frame_urls)
        analysis_id = bundle["analysis"]["id"]

        # 重命名已分析视频：不影响分析结果与源文件路径
        renamed = client.patch(
            f"/api/videos/{analyzed_id}", json={"name": "已重命名_分析结果保留.mp4"}
        )
        assert renamed.status_code == 200
        assert renamed.json()["video"]["original_name"] == "已重命名_分析结果保留.mp4"
        results_after_rename = client.get(f"/api/videos/{analyzed_id}/results")
        assert results_after_rename.status_code == 200
        assert results_after_rename.json()["analysis"]["id"] == analysis_id
        assert results_after_rename.json()["video"]["original_name"] == "已重命名_分析结果保留.mp4"
        assert client.get(f"/api/videos/{analyzed_id}").json()["video"]["status"] == "analyzed"

        counts_before = _row_counts(settings.db_path, analyzed_id)
        assert counts_before["videos"] == 1
        assert counts_before["analyses"] >= 1
        assert counts_before["frames"] > 0
        assert counts_before["tasks"] >= 1
        storage_before = client.get("/api/storage").json()

        resp = client.delete(f"/api/videos/{analyzed_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["deleted"] is True
        assert body["records"]["analyses"] >= 1
        assert body["records"]["frames"] > 0
        assert body["records"]["detections"] > 0
        assert body["records"]["tasks"] >= 1
        assert not thumb_abs.exists()
        assert not frames_dir.exists()
        assert not annotated_dir.exists()
        assert all(client.get(url).status_code == 404 for url in frame_urls)
        assert client.get(f"/api/videos/{analyzed_id}").status_code == 404
        assert client.get(f"/api/videos/{analyzed_id}/results").status_code == 404
        assert client.get(f"/api/videos/{analyzed_id}/export?format=csv").status_code == 404
        assert _row_counts(settings.db_path, analyzed_id) == {
            "videos": 0,
            "analyses": 0,
            "frames": 0,
            "detections": 0,
            "tasks": 0,
        }
        # 存储统计只减少源文件数：另一个视频源文件仍在，未受影响
        storage_after = body["storage"]
        assert storage_after["used_bytes"] == storage_before["used_bytes"]
        assert storage_after["video_files"] == 1
        assert storage_after["used_bytes"] == other_source.stat().st_size
        assert other_source.is_file() and other_thumb.is_file()
        other_detail = client.get(f"/api/videos/{other_id}")
        assert other_detail.status_code == 200
        assert other_detail.json()["video"]["original_name"] == "sample.mp4"
        assert other_detail.json()["video"]["file_available"] is True
        assert client.get(other_detail.json()["video"]["thumbnail_url"]).status_code == 200

        # 删除另一个视频后存储归零
        other_delete = client.delete(f"/api/videos/{other_id}")
        assert other_delete.status_code == 200
        assert other_delete.json()["storage"]["used_bytes"] == 0
        assert other_delete.json()["storage"]["video_files"] == 0
        assert not other_source.exists() and not other_thumb.exists()
        assert client.get("/api/storage").json()["used_bytes"] == 0


def test_delete_video_with_active_task_returns_409_until_finished(
    tmp_path: Path, sample_video: Path
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        imported = _import(client)
        video_id = imported["video"]["id"]
        video = imported["video"]
        stored_abs = settings.data_dir / video["stored_path"]
        thumb_abs = settings.data_dir / video["thumbnail_path"]
        db = Database(settings.db_path)
        db.create_task(
            task_id="running-task-1234567890",
            task_type="analysis",
            params={},
            video_id=video_id,
            status="running",
            message="正在分析",
        )
        resp = client.delete(f"/api/videos/{video_id}")
        assert resp.status_code == 409, resp.text
        assert "进行中" in resp.json()["detail"]
        assert "running-" in resp.json()["detail"]
        assert client.get(f"/api/videos/{video_id}").status_code == 200
        assert stored_abs.is_file() and thumb_abs.is_file()
        assert client.get("/api/storage").json()["used_bytes"] > 0
        assert db.get_task("running-task-1234567890") is not None

        # 任务结束后可安全删除
        db.update_task("running-task-1234567890", status="succeeded", progress=100)
        ok = client.delete(f"/api/videos/{video_id}")
        assert ok.status_code == 200, ok.text
        assert ok.json()["deleted"] is True
        assert db.get_task("running-task-1234567890") is None
        assert not stored_abs.exists() and not thumb_abs.exists()


def test_delete_video_with_running_analysis_returns_409(
    tmp_path: Path, sample_video: Path
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        imported = _import(client)
        video_id = imported["video"]["id"]
        db = Database(settings.db_path)
        analysis = db.create_analysis(
            video_id=video_id,
            task_id=None,
            frame_fps=1.0,
            confidence_threshold=0.35,
            iou_threshold=0.45,
            input_size=640,
            max_frames=10,
            model_name="FakePersonDetector",
        )
        db.update_video_status(video_id, "analyzing")
        resp = client.delete(f"/api/videos/{video_id}")
        assert resp.status_code == 409
        assert "分析中" in resp.json()["detail"]
        assert client.get(f"/api/videos/{video_id}").status_code == 200

        db.fail_analysis(analysis["id"], "测试中断")
        db.update_video_status(video_id, "failed")
        ok = client.delete(f"/api/videos/{video_id}")
        assert ok.status_code == 200, ok.text
        assert ok.json()["deleted"] is True


def test_delete_video_path_safety_skips_foreign_paths_and_keeps_other_files(
    tmp_path: Path, sample_video: Path
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        other_import = _import(client)
        other = other_import["video"]
        other_source = settings.data_dir / other["stored_path"]
        other_thumb = settings.data_dir / other["thumbnail_path"]
        assert other_source.is_file() and other_thumb.is_file()

        outside_source = tmp_path / "outside.mp4"
        outside_source.write_bytes(b"outside-video-sentinel")
        outside_thumb = tmp_path / "outside_thumb.jpg"
        outside_thumb.write_bytes(b"outside-thumb-sentinel")
        outside_frame = tmp_path / "outside_frame.jpg"
        outside_frame.write_bytes(b"outside-frame-sentinel")
        stray_thumb = settings.data_dir / "outside_thumb.jpg"
        stray_thumb.write_bytes(b"stray-inside-data-sentinel")

        db = Database(settings.db_path)
        # 越界源文件路径 + 试图复用另一个视频的缩略图路径
        malicious_id = db.create_video(
            original_name="malicious.mp4",
            stored_path="../outside.mp4",
            source="upload",
            source_ref=None,
            size_bytes=10,
            duration_sec=1.0,
            width=100,
            height=100,
            thumbnail_path=other["thumbnail_path"],
        )
        analysis = db.create_analysis(
            video_id=malicious_id,
            task_id=None,
            frame_fps=1.0,
            confidence_threshold=0.35,
            iou_threshold=0.45,
            input_size=640,
            max_frames=10,
            model_name="FakePersonDetector",
        )
        db.save_analysis_result(
            analysis["id"],
            [
                {
                    "video_id": malicious_id,
                    "frame_index": 0,
                    "timestamp_sec": 0.0,
                    "image_path": other["stored_path"],
                    "annotated_path": "../outside_frame.jpg",
                    "width": 100,
                    "height": 100,
                    "person_count": 0,
                    "inference_ms": 1.0,
                    "detections": [],
                }
            ],
            {
                "frames_total": 1,
                "frames_with_person": 0,
                "total_detections": 0,
                "max_persons": 0,
                "first_seen_sec": None,
                "last_seen_sec": None,
                "max_persons_sec": None,
                "avg_inference_ms": 1.0,
                "total_elapsed_ms": 1.0,
            },
        )
        resp = client.delete(f"/api/videos/{malicious_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["deleted"] is True
        assert body["skipped_paths"], "越界路径应被跳过并记录"
        assert outside_source.is_file()
        assert outside_thumb.is_file()
        assert outside_frame.is_file()
        assert stray_thumb.is_file()
        assert other_source.is_file() and other_thumb.is_file()

        # 绝对路径注入（source / thumbnail 指向 data 之外）同样被跳过
        abs_id = db.create_video(
            original_name="abs.mp4",
            stored_path=str(outside_source),
            source="upload",
            source_ref=None,
            size_bytes=10,
            duration_sec=1.0,
            width=100,
            height=100,
            thumbnail_path=str(outside_thumb),
        )
        abs_resp = client.delete(f"/api/videos/{abs_id}")
        assert abs_resp.status_code == 200, abs_resp.text
        assert abs_resp.json()["skipped_paths"]
        assert outside_source.is_file() and outside_thumb.is_file()
        assert stray_thumb.is_file()
        assert client.get(f"/api/videos/{other['id']}").status_code == 200
        storage = client.get("/api/storage").json()
        assert storage["video_files"] == 1
        assert storage["used_bytes"] == other_source.stat().st_size

        # 删除恶意记录后，其他视频仍可正常删除
        other_resp = client.delete(f"/api/videos/{other['id']}")
        assert other_resp.status_code == 200
        assert not other_source.exists() and not other_thumb.exists()
        assert outside_source.is_file() and outside_thumb.is_file()
        assert outside_frame.is_file()
        assert stray_thumb.is_file()


def test_delete_video_skips_frame_files_outside_own_video_directory(
    tmp_path: Path, sample_video: Path
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        imported = _import(client)
        video = imported["video"]
        video_id = video["id"]
        other_frames_dir = settings.frames_dir / "999999" / "analysis_1"
        other_frames_dir.mkdir(parents=True, exist_ok=True)
        other_file = other_frames_dir / "frame_000001.jpg"
        other_file.write_bytes(b"other-video-frame")

        db = Database(settings.db_path)
        analysis = db.create_analysis(
            video_id=video_id,
            task_id=None,
            frame_fps=1.0,
            confidence_threshold=0.35,
            iou_threshold=0.45,
            input_size=640,
            max_frames=10,
            model_name="FakePersonDetector",
        )
        db.save_analysis_result(
            analysis["id"],
            [
                {
                    "video_id": video_id,
                    "frame_index": 0,
                    "timestamp_sec": 0.0,
                    "image_path": "frames/999999/analysis_1/frame_000001.jpg",
                    "annotated_path": None,
                    "width": 100,
                    "height": 100,
                    "person_count": 0,
                    "inference_ms": 1.0,
                    "detections": [],
                }
            ],
            {
                "frames_total": 1,
                "frames_with_person": 0,
                "total_detections": 0,
                "max_persons": 0,
                "first_seen_sec": None,
                "last_seen_sec": None,
                "max_persons_sec": None,
                "avg_inference_ms": 1.0,
                "total_elapsed_ms": 1.0,
            },
        )
        resp = client.delete(f"/api/videos/{video_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "frames/999999/analysis_1/frame_000001.jpg" in body["skipped_paths"]
        assert other_file.is_file()
        assert client.get(f"/api/videos/{video_id}").status_code == 404


def test_delete_video_busy_file_rolls_back_and_returns_409(
    tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch
):
    app, settings = _make_app(tmp_path, sample_video)
    monkeypatch.setattr(storage_module, "_DELETE_RETRY_DELAYS", (0.0, 0.0))
    with TestClient(app) as client:
        imported = _import(client)
        video = imported["video"]
        video_id = video["id"]
        stored_abs = settings.data_dir / video["stored_path"]
        thumb_abs = settings.data_dir / video["thumbnail_path"]
        assert stored_abs.is_file() and thumb_abs.is_file()
        counts_before = _row_counts(settings.db_path, video_id)
        storage_before = client.get("/api/storage").json()

        real_move = storage_module._move_path
        calls = {"n": 0}

        def flaky_move(source: Path, destination: Path) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise PermissionError(13, "模拟文件被占用", str(source))
            real_move(source, destination)

        monkeypatch.setattr(storage_module, "_move_path", flaky_move)
        resp = client.delete(f"/api/videos/{video_id}")
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert "占用" in detail and "未修改任何数据" in detail

        # 第一个已暂存的文件必须回滚，DB 与存储统计保持不变
        assert stored_abs.is_file() and thumb_abs.is_file()
        assert _row_counts(settings.db_path, video_id) == counts_before
        assert client.get("/api/storage").json() == storage_before
        assert client.get(f"/api/videos/{video_id}").status_code == 200
        assert list(settings.tmp_dir.glob("delete_*")) == []

        monkeypatch.setattr(storage_module, "_move_path", real_move)
        ok = client.delete(f"/api/videos/{video_id}")
        assert ok.status_code == 200, ok.text
        assert not stored_abs.exists() and not thumb_abs.exists()
        assert client.get(f"/api/videos/{video_id}").status_code == 404
        assert list(settings.tmp_dir.glob("delete_*")) == []


def test_delete_video_retries_transient_busy_then_succeeds(
    tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch
):
    app, settings = _make_app(tmp_path, sample_video)
    monkeypatch.setattr(storage_module, "_DELETE_RETRY_DELAYS", (0.0, 0.0, 0.0))
    with TestClient(app) as client:
        imported = _import(client)
        video = imported["video"]
        video_id = video["id"]
        stored_abs = settings.data_dir / video["stored_path"]
        thumb_abs = settings.data_dir / video["thumbnail_path"]

        real_replace = storage_module.os.replace
        attempts = {"n": 0}

        def transient_busy(source, destination) -> None:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise PermissionError(32, "模拟瞬时占用", str(source))
            real_replace(source, destination)

        monkeypatch.setattr(storage_module.os, "replace", transient_busy)
        resp = client.delete(f"/api/videos/{video_id}")
        assert resp.status_code == 200, resp.text
        assert attempts["n"] >= 2
        assert resp.json()["deleted"] is True
        assert not stored_abs.exists() and not thumb_abs.exists()
        assert client.get(f"/api/videos/{video_id}").status_code == 404


@pytest.mark.skipif(sys.platform != "win32", reason="仅 Windows 文件占用语义可复现")
def test_delete_video_windows_open_handle_returns_409_until_closed(
    tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch
):
    app, settings = _make_app(tmp_path, sample_video)
    monkeypatch.setattr(storage_module, "_DELETE_RETRY_DELAYS", (0.0, 0.0))
    with TestClient(app) as client:
        imported = _import(client)
        video = imported["video"]
        video_id = video["id"]
        stored_abs = settings.data_dir / video["stored_path"]
        thumb_abs = settings.data_dir / video["thumbnail_path"]
        handle = open(stored_abs, "rb")
        try:
            resp = client.delete(f"/api/videos/{video_id}")
            assert resp.status_code == 409, resp.text
            assert "占用" in resp.json()["detail"]
            assert thumb_abs.is_file() and stored_abs.is_file()
            assert client.get(f"/api/videos/{video_id}").status_code == 200
        finally:
            handle.close()
        ok = client.delete(f"/api/videos/{video_id}")
        assert ok.status_code == 200, ok.text
        assert not stored_abs.exists() and not thumb_abs.exists()


def test_delete_video_cleans_pending_staging_dirs_only(
    tmp_path: Path, sample_video: Path
):
    app, settings = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        stale = settings.tmp_dir / "delete_1_abcdef"
        stale.mkdir(parents=True, exist_ok=True)
        (stale / "x.mp4").write_bytes(b"stale")
        keep = settings.tmp_dir / "playback_keep.mp4"
        keep.write_bytes(b"keep")
        storage = app.state.storage
        result = storage.cleanup_pending_deletions()
        assert "delete_1_abcdef" in result["removed"]
        assert not stale.exists()
        assert keep.is_file()
