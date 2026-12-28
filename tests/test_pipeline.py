from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.detector import DetectorManager, ModelError
from app.main import create_app
from app.pipeline import normalize_analysis_options
from conftest import build_settings, copy_sample


class FakePersonDetector:
    """确定性假检测器：按调用次数返回 1/2/0 个 person，用于验证流水线与存储。"""

    model_name = "FakePersonDetector"

    def __init__(self) -> None:
        self.calls = 0

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
        self.calls += 1
        i = self.calls
        if i % 4 == 0:
            return (
                [
                    {"class_id": 0, "class_name": "person", "confidence": 0.92, "x1": 20, "y1": 30, "x2": 100, "y2": 200},
                    {"class_id": 0, "class_name": "person", "confidence": 0.81, "x1": 150, "y1": 40, "x2": 230, "y2": 210},
                ],
                6.0,
            )
        if i % 2 == 1:
            return (
                [
                    {"class_id": 0, "class_name": "person", "confidence": 0.9, "x1": 40, "y1": 50, "x2": 120, "y2": 220},
                ],
                5.0,
            )
        return [], 4.0


def _expected_pattern(frames_total: int) -> list[int]:
    counts = []
    for i in range(1, frames_total + 1):
        if i % 4 == 0:
            counts.append(2)
        elif i % 2 == 1:
            counts.append(1)
        else:
            counts.append(0)
    return counts


def _summary_from_frames(frames: list[dict[str, Any]]) -> dict[str, Any]:
    counts = [f["person_count"] for f in frames]
    seen = [f for f in frames if f["person_count"] > 0]
    max_persons = max(counts) if counts else 0
    max_frame = next((f for f in frames if f["person_count"] == max_persons), None) if max_persons > 0 else None
    return {
        "frames_total": len(frames),
        "frames_with_person": len(seen),
        "total_detections": sum(len(f["detections"]) for f in frames),
        "max_persons": max_persons,
        "first_seen_sec": seen[0]["timestamp_sec"] if seen else None,
        "last_seen_sec": seen[-1]["timestamp_sec"] if seen else None,
        "max_persons_sec": max_frame["timestamp_sec"] if max_frame else None,
    }


def test_normalize_analysis_options(tmp_path: Path):
    settings = build_settings(tmp_path)

    opts = normalize_analysis_options(settings, {"frame_interval_seconds": 2})
    assert opts["frame_fps"] == 0.5
    assert "frame_interval_seconds" not in opts
    assert opts["confidence_threshold"] == settings.confidence_threshold
    assert opts["max_frames"] == settings.max_frames

    opts2 = normalize_analysis_options(
        settings, {"frame_fps": 2.5, "confidence_threshold": 0.6, "iou_threshold": 0.3, "max_frames": 12, "input_size": 320}
    )
    assert opts2 == {
        "frame_fps": 2.5,
        "confidence_threshold": 0.6,
        "iou_threshold": 0.3,
        "max_frames": 12,
        "input_size": 320,
    }
    # 归一化结果可幂等再次传入（任务执行时读取存储参数会再次归一化）
    assert normalize_analysis_options(settings, opts2) == opts2

    bad_overrides = [
        {"frame_fps": 0.01},
        {"frame_fps": 11},
        {"frame_interval_seconds": 30},
        {"frame_interval_seconds": 0.01},
        {"frame_fps": 1, "frame_interval_seconds": 1},
        {"frame_fps": "abc"},
        {"confidence_threshold": 0},
        {"confidence_threshold": 1.01},
        {"iou_threshold": 0},
        {"iou_threshold": 1.2},
        {"max_frames": 0},
        {"max_frames": 10001},
        {"max_frames": 1.5},
        {"input_size": 500},
    ]
    for override in bad_overrides:
        with pytest.raises(ValueError):
            normalize_analysis_options(settings, override)


def test_detector_manager_missing_model_is_readable(tmp_path: Path):
    settings = build_settings(tmp_path)
    manager = DetectorManager(settings)
    with pytest.raises(ModelError) as exc_info:
        manager.get_detector()
    assert "未找到人形检测模型" in str(exc_info.value)
    with pytest.raises(ModelError):
        manager.get_detector(input_size=999)


def test_analysis_pipeline_end_to_end_with_fake_detector(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "sample.mp4")
    fake = FakePersonDetector()
    app = create_app(settings, detector_factory=lambda opts: fake)

    with TestClient(app) as client:
        imported = client.post("/api/videos/import-local", json={"path": "sample.mp4"})
        assert imported.status_code == 201, imported.text
        video_id = imported.json()["video"]["id"]

        # 非法参数在提交前拒绝
        for bad in (
            {"frame_fps": 99},
            {"frame_fps": 1, "frame_interval_seconds": 1},
            {"input_size": 500},
            {"confidence_threshold": 0},
        ):
            r = client.post(f"/api/videos/{video_id}/analyze", json=bad)
            assert r.status_code == 400, (bad, r.status_code, r.text)
        r = client.post("/api/videos/999999/analyze", json={})
        assert r.status_code == 404

        submitted = client.post(
            f"/api/videos/{video_id}/analyze",
            json={
                "frame_fps": 2,
                "confidence_threshold": 0.5,
                "iou_threshold": 0.45,
                "max_frames": 20,
                "input_size": 640,
            },
        )
        assert submitted.status_code == 202, submitted.text
        body = submitted.json()
        task_id = body["task_id"]
        assert body["status"] in {"queued", "running"}
        assert body["task"]["type"] == "analysis"

        task = wait_task(client, task_id)
        assert task["status"] == "succeeded", task
        assert task["progress"] == 100
        assert task["error"] is None
        analysis_id = task["result"]["analysis_id"]
        summary = task["result"]["summary"]
        frames_total = summary["frames_total"]
        assert frames_total == 6, f"3 秒视频 2fps 应抽 6 帧，实际 {frames_total}"
        assert fake.calls == frames_total

        pattern = _expected_pattern(frames_total)
        assert summary["frames_with_person"] == sum(1 for c in pattern if c > 0)
        assert summary["total_detections"] == sum(pattern)
        assert summary["max_persons"] == 2
        assert summary["first_seen_sec"] == pytest.approx(0.0)
        assert summary["max_persons_sec"] == pytest.approx(3 / 2)  # 第 4 次调用 -> index 3
        last_person_index = max(i for i, c in enumerate(pattern) if c > 0)
        assert summary["last_seen_sec"] == pytest.approx(last_person_index / 2)
        expected_inf = []
        for i in range(1, frames_total + 1):
            expected_inf.append(6.0 if i % 4 == 0 else 5.0 if i % 2 == 1 else 4.0)
        assert summary["avg_inference_ms"] == pytest.approx(sum(expected_inf) / frames_total, abs=0.01)
        assert summary["total_elapsed_ms"] > 0
        assert summary["frame_fps"] == 2.0
        assert summary["confidence_threshold"] == 0.5
        assert summary["model_name"] == "FakePersonDetector"

        detail = client.get(f"/api/videos/{video_id}").json()
        assert detail["video"]["status"] == "analyzed"
        assert detail["latest_analysis"]["id"] == analysis_id
        assert detail["latest_analysis"]["frames_total"] == frames_total
        assert detail["latest_analysis"]["status"] == "succeeded"
        assert detail["latest_task"]["id"] == task_id

        results = client.get(f"/api/videos/{video_id}/results")
        assert results.status_code == 200
        bundle = results.json()
        assert bundle["analysis"]["id"] == analysis_id
        assert len(bundle["frames"]) == frames_total
        assert bundle["counts"]["frames"] == frames_total
        assert bundle["counts"]["detections"] == sum(pattern)
        rebuilt = _summary_from_frames(bundle["frames"])
        for key in ("frames_total", "frames_with_person", "total_detections", "max_persons", "first_seen_sec", "last_seen_sec", "max_persons_sec"):
            assert rebuilt[key] == summary[key], key

        for index, frame in enumerate(bundle["frames"]):
            assert frame["frame_index"] == index
            assert frame["timestamp_sec"] == pytest.approx(index / 2)
            assert frame["person_count"] == pattern[index]
            assert frame["image_url"].startswith("/media/frames/")
            assert len(frame["detections"]) == pattern[index]
            img = client.get(frame["image_url"])
            assert img.status_code == 200 and img.content[:2] == b"\xff\xd8"
            if pattern[index] > 0:
                assert frame["annotated_url"] and frame["annotated_url"].startswith("/media/annotated/")
                ann = client.get(frame["annotated_url"])
                assert ann.status_code == 200 and ann.content[:2] == b"\xff\xd8"
                assert (settings.data_dir / frame["annotated_url"].replace("/media/", "")).is_file()
            else:
                assert frame["annotated_url"] is None
                assert frame["detections"] == []
        # 帧文件确实存在
        for frame in bundle["frames"]:
            assert (settings.data_dir / frame["image_url"].replace("/media/", "")).is_file()

        # 数据库内容一致
        db = Database(settings.db_path)
        assert len(db.list_analysis_frames(analysis_id)) == frames_total
        assert len(db.list_analysis_detections(analysis_id)) == sum(pattern)

        only = client.get(f"/api/videos/{video_id}/results?only_with_person=true").json()
        assert len(only["frames"]) == sum(1 for c in pattern if c > 0)
        assert all(f["person_count"] > 0 for f in only["frames"])

        # JSON 导出
        export_json = client.get(f"/api/videos/{video_id}/export?format=json")
        assert export_json.status_code == 200
        assert "attachment" in export_json.headers["content-disposition"]
        exported = json.loads(export_json.content.decode("utf-8"))
        assert exported["analysis"]["id"] == analysis_id
        assert len(exported["frames"]) == frames_total
        assert exported["counts"]["detections"] == sum(pattern)

        # CSV 导出：每个检测框一行；无检测帧保留一行空检测
        export_csv = client.get(f"/api/videos/{video_id}/export?format=csv")
        assert export_csv.status_code == 200
        assert export_csv.headers["content-type"].startswith("text/csv")
        csv_text = export_csv.content.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        expected_rows = sum(max(1, c) for c in pattern)
        assert len(rows) == expected_rows
        assert rows[0]["frame_index"] == "0"
        assert rows[0]["class_name"] == "person"
        person_rows = [r for r in rows if r["class_name"] == "person"]
        assert len(person_rows) == sum(pattern)
        assert all(float(r["confidence"]) > 0 for r in person_rows)

        export_only_csv = client.get(
            f"/api/videos/{video_id}/export?format=csv&only_with_person=true"
        )
        rows_only = list(csv.DictReader(io.StringIO(export_only_csv.content.decode("utf-8-sig"))))
        assert len(rows_only) == sum(pattern)
        assert all(r["class_name"] == "person" for r in rows_only)

        assert client.get(f"/api/videos/{video_id}/export?format=xml").status_code == 400
        assert client.get(f"/api/videos/{video_id}/export?analysis_id=99999").status_code == 404

        tasks = client.get("/api/tasks?limit=10").json()["items"]
        assert tasks[0]["id"] == task_id and tasks[0]["status"] == "succeeded"
        assert client.get("/api/tasks/not-exist").status_code == 404
        assert client.get("/api/tasks?type=bad").status_code == 400


def test_analysis_failure_is_recorded_and_cleaned(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "broken.mp4")

    class BrokenDetector:
        model_name = "BrokenDetector"

        def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
            raise RuntimeError("模拟推理失败：单元测试注入错误")

    app = create_app(settings, detector_factory=lambda opts: BrokenDetector())
    with TestClient(app) as client:
        video_id = client.post(
            "/api/videos/import-local", json={"path": "broken.mp4"}
        ).json()["video"]["id"]
        submitted = client.post(f"/api/videos/{video_id}/analyze", json={"frame_fps": 1})
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"])
        assert task["status"] == "failed"
        assert "模拟推理失败" in task["error"]

        detail = client.get(f"/api/videos/{video_id}").json()
        assert detail["video"]["status"] == "failed"
        assert detail["latest_analysis"]["status"] == "failed"
        assert "模拟推理失败" in detail["latest_analysis"]["error"]

        bundle = client.get(f"/api/videos/{video_id}/results").json()
        assert bundle["analysis"]["status"] == "failed"
        assert bundle["frames"] == []

        with Database(settings.db_path).connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] == 0
            # 失败后清理抽帧目录
            assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 1
        video_frames_dir = settings.frames_dir / str(video_id)
        assert not video_frames_dir.exists() or not list(video_frames_dir.rglob("*.jpg"))


def test_auto_analyze_on_upload_and_local_import(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(tmp_path)
    settings.ensure_dirs()
    copy_sample(sample_video, settings.imports_dir / "auto_local.mp4")
    fake = FakePersonDetector()
    app = create_app(settings, detector_factory=lambda opts: fake)
    with TestClient(app) as client:
        uploaded = client.post(
            "/api/videos/upload",
            files={"file": ("auto_upload.mp4", sample_video.read_bytes(), "video/mp4")},
            data={"auto_analyze": "true"},
        )
        assert uploaded.status_code == 201, uploaded.text
        up_body = uploaded.json()
        assert up_body["task"] is not None
        up_task = wait_task(client, up_body["task"]["id"])
        assert up_task["status"] == "succeeded", up_task
        up_video_id = up_body["video"]["id"]
        up_detail = client.get(f"/api/videos/{up_video_id}").json()
        assert up_detail["video"]["status"] == "analyzed"
        assert up_detail["latest_analysis"]["status"] == "succeeded"
        assert up_detail["latest_analysis"]["frames_total"] >= 1

        local = client.post(
            "/api/videos/import-local",
            json={"path": "auto_local.mp4", "auto_analyze": True},
        )
        assert local.status_code == 201, local.text
        local_body = local.json()
        assert local_body["task"] is not None
        local_task = wait_task(client, local_body["task"]["id"])
        assert local_task["status"] == "succeeded", local_task
        local_detail = client.get(f"/api/videos/{local_body['video']['id']}").json()
        assert local_detail["video"]["status"] == "analyzed"
        assert local_detail["latest_analysis"]["status"] == "succeeded"
        assert local_detail["latest_task"]["id"] == local_task["id"]
        assert client.get("/api/videos").json()["total"] == 2
