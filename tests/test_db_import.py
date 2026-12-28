from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from conftest import build_settings, copy_sample


def test_database_roundtrip_and_recovery(tmp_path: Path):
    settings = build_settings(tmp_path)
    db = Database(settings.db_path)
    db.initialize()
    video_id = db.create_video(
        original_name="demo.mp4",
        stored_path="videos/demo.mp4",
        source="upload",
        source_ref={"k": "v"},
        size_bytes=123,
        duration_sec=4.5,
        width=320,
        height=240,
        thumbnail_path="thumbnails/demo.jpg",
    )
    video = db.get_video(video_id)
    assert video is not None
    assert video["original_name"] == "demo.mp4"
    assert video["source_ref"] == {"k": "v"}
    assert db.count_videos() == 1
    assert db.list_videos()[0]["analysis_id"] is None

    queued = db.create_task(
        task_id="task-queued",
        task_type="analysis",
        params={"frame_fps": 1.0},
        video_id=video_id,
    )
    assert queued["status"] == "queued" and queued["params"] == {"frame_fps": 1.0}
    db.update_task(
        "task-queued",
        status="running",
        progress=150,
        message="处理中",
        result={"ok": True},
    )
    task = db.get_task("task-queued")
    assert task["status"] == "running"
    assert task["progress"] == 100
    assert task["result"] == {"ok": True}
    assert db.list_tasks()[0]["id"] == "task-queued"

    analysis = db.create_analysis(
        video_id=video_id,
        task_id="task-queued",
        frame_fps=1.0,
        confidence_threshold=0.4,
        iou_threshold=0.45,
        input_size=640,
        max_frames=100,
        model_name="fake",
    )
    db.update_video_status(video_id, "analyzing")

    recovered = db.recover_interrupted_tasks()
    assert recovered == {
        "tasks": 1,
        "analyses": 1,
        "videos": 1,
        "activity_chunks": 0,
    }
    assert db.get_task("task-queued")["status"] == "failed"
    assert db.get_task("task-queued")["error"] == "服务重启，任务中断，请重新提交"
    assert db.get_analysis(analysis["id"])["status"] == "failed"
    assert db.get_video(video_id)["status"] == "failed"


def test_local_import_api_metadata_and_security(tmp_path: Path, sample_video: Path):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "sample.mp4")
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post("/api/videos/import-local", json={"path": "sample.mp4"})
        assert resp.status_code == 201, resp.text
        body = resp.json()
        video = body["video"]
        assert body["task"] is None
        assert video["original_name"] == "sample.mp4"
        assert video["source"] == "local_path"
        assert video["source_ref"] == {"import_path": "sample.mp4"}
        assert video["duration_sec"] == 3.0 or abs(video["duration_sec"] - 3.0) <= 0.2
        assert (video["width"], video["height"]) == (320, 240)
        assert video["size_bytes"] == (settings.imports_dir / "sample.mp4").stat().st_size
        assert video["latest_analysis"] is None
        assert video["thumbnail_url"] and video["thumbnail_url"].startswith("/media/thumbnails/")
        assert video["status"] == "imported"

        # 原文件与托管副本都存在
        stored_rel = video["file_url"].replace("/media/", "")
        stored_abs = settings.data_dir / stored_rel
        assert stored_abs.is_file() and stored_abs.parent == settings.videos_dir
        assert (settings.imports_dir / "sample.mp4").is_file()

        thumb = client.get(video["thumbnail_url"])
        assert thumb.status_code == 200
        assert thumb.headers["content-type"].startswith("image/jpeg")
        assert thumb.content[:2] == b"\xff\xd8"

        listing = client.get("/api/videos")
        assert listing.status_code == 200
        listed = listing.json()
        assert listed["total"] == 1
        assert listed["items"][0]["id"] == video["id"]
        assert listed["items"][0]["latest_analysis"] is None

        detail = client.get(f"/api/videos/{video['id']}")
        assert detail.status_code == 200
        assert detail.json()["latest_analysis"] is None
        missing_results = client.get(f"/api/videos/{video['id']}/results")
        assert missing_results.status_code == 404
        assert "尚未分析" in missing_results.json()["detail"]

        # 路径越界（相对/绝对）与非法格式、损坏文件都应给出可读 400，且不产生孤儿记录
        outside = copy_sample(sample_video, settings.data_dir / "outside.mp4")
        for path in ("../outside.mp4", str(outside)):
            r = client.post("/api/videos/import-local", json={"path": path})
            assert r.status_code == 400, (path, r.text)
            assert "越界" in r.json()["detail"]

        (settings.imports_dir / "note.txt").write_text("not video", encoding="utf-8")
        r = client.post("/api/videos/import-local", json={"path": "note.txt"})
        assert r.status_code == 400
        assert "不支持" in r.json()["detail"]

        (settings.imports_dir / "corrupt.mp4").write_bytes(b"this is not an mp4 file")
        r = client.post("/api/videos/import-local", json={"path": "corrupt.mp4"})
        assert r.status_code == 400
        assert "视频" in r.json()["detail"]

        (settings.imports_dir / "empty.mp4").write_bytes(b"")
        r = client.post("/api/videos/import-local", json={"path": "empty.mp4"})
        assert r.status_code == 400
        assert "为空" in r.json()["detail"]

        assert client.get("/api/videos").json()["total"] == 1
        assert len(list(settings.videos_dir.iterdir())) == 1
        assert len(list(settings.thumbnails_dir.iterdir())) == 1

        unknown = client.get("/api/videos/99999")
        assert unknown.status_code == 404


def test_upload_api_metadata_and_validation(tmp_path: Path, sample_video: Path):
    settings = build_settings(tmp_path)
    app = create_app(settings)
    payload = sample_video.read_bytes()
    with TestClient(app) as client:
        resp = client.post(
            "/api/videos/upload",
            files={"file": ("家庭视频.mp4", payload, "video/mp4")},
        )
        assert resp.status_code == 201, resp.text
        video = resp.json()["video"]
        assert video["original_name"] == "家庭视频.mp4"
        assert video["source"] == "upload"
        assert video["source_ref"] is None
        assert video["size_bytes"] == len(payload)
        assert (video["width"], video["height"]) == (320, 240)
        assert abs(video["duration_sec"] - 3.0) <= 0.2
        assert len(list(settings.videos_dir.iterdir())) == 1

        thumb = client.get(video["thumbnail_url"])
        assert thumb.status_code == 200 and thumb.content[:2] == b"\xff\xd8"

        r = client.post(
            "/api/videos/upload",
            files={"file": ("evil.txt", b"not a video", "text/plain")},
        )
        assert r.status_code == 400 and "不支持" in r.json()["detail"]

        r = client.post(
            "/api/videos/upload",
            files={"file": ("empty.mp4", b"", "video/mp4")},
        )
        assert r.status_code == 400 and "为空" in r.json()["detail"]

        r = client.post(
            "/api/videos/upload",
            files={"file": ("broken.mp4", b"not really mp4 data", "video/mp4")},
        )
        assert r.status_code == 400
        assert "视频" in r.json()["detail"]

        assert client.get("/api/videos").json()["total"] == 1
        assert len(list(settings.videos_dir.iterdir())) == 1
        assert not list(settings.tmp_dir.glob("upload_*.part"))


def test_upload_size_limit_returns_413(tmp_path: Path):
    settings = build_settings(tmp_path, MAX_UPLOAD_MB=1)
    app = create_app(settings)
    too_big = b"\x00" * (1024 * 1024 + 16)
    with TestClient(app) as client:
        resp = client.post(
            "/api/videos/upload",
            files={"file": ("big.mp4", too_big, "video/mp4")},
        )
        assert resp.status_code == 413
        assert "大小限制" in resp.json()["detail"]
        assert client.get("/api/videos").json()["total"] == 0
        assert not list(settings.videos_dir.iterdir())
        assert not list(settings.tmp_dir.glob("upload_*.part"))
