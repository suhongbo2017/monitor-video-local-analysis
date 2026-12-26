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
from app.imou import ImouApiError
from app.main import create_app
from app.pipeline import normalize_analysis_options, normalize_cloud_pull_options
from app.timeutil import format_cloud_time, parse_cloud_time, parse_cloud_time_range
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


def test_normalize_analysis_and_cloud_options(tmp_path: Path):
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

    payload = {
        "device_id": " DEV1 ",
        "channel_id": "0",
        "begin_time": "2026-12-20T00:00:00",
        "end_time": "2026-12-20 06:00:00",
        "method": "getCloudRecords",
        "max_records": 2,
        "analyze": True,
        "frame_fps": 2,
        "confidence_threshold": 0.5,
    }
    cloud = normalize_cloud_pull_options(settings, payload)
    assert cloud["device_id"] == "DEV1"
    assert cloud["channel_id"] == "0"
    assert cloud["begin_time"] == "2026-12-20 00:00:00"
    assert cloud["end_time"] == "2026-12-20 06:00:00"
    assert cloud["record_type"] == "cloud"
    assert cloud["method"] == "getCloudRecords"
    assert cloud["max_records"] == 2
    assert cloud["analyze"] is True
    assert cloud["analysis_options"]["frame_fps"] == 2
    assert cloud["analysis_options"]["confidence_threshold"] == 0.5

    local = normalize_cloud_pull_options(
        settings,
        {**payload, "record_type": "local", "method": "getCloudRecords"},
    )
    assert local["record_type"] == "local"
    assert local["method"] == "queryLocalRecords"
    assert local["max_records"] == 2

    no_analysis = normalize_cloud_pull_options(
        settings,
        {**payload, "analyze": False, "device_id": "OTHER"},
    )
    assert no_analysis["analyze"] is False and no_analysis["analysis_options"] is None

    bad_cloud = [
        {**payload, "device_id": "  "},
        {**payload, "channel_id": ""},
        {**payload, "begin_time": "2026-12-20 06:00:00", "end_time": "2026-12-20 00:00:00"},
        {**payload, "begin_time": "2026-01-01 00:00:00", "end_time": "2026-02-15 00:00:00"},
        {**payload, "method": "unknown"},
        {**payload, "max_records": 0},
        {**payload, "max_records": 4},
        {**payload, "record_type": "unknown"},
        {**payload, "record_type": "cloudRecord"},
        {**payload, "begin_time": "2026-12-20T00:00:00+08:00"},
    ]
    for bad in bad_cloud:
        with pytest.raises(ValueError):
            normalize_cloud_pull_options(settings, bad)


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


class FakeImouClient:
    configured = True

    def __init__(
        self,
        records: list[dict[str, Any]],
        *,
        playback_error: str | None = None,
        protocol: str = "flv",
    ):
        self.records = records
        self.playback_error = playback_error
        self.protocol = protocol
        self.query_calls: list[dict[str, Any]] = []
        self.playback_calls: list[dict[str, Any]] = []
        self.closed = False

    def missing_environment(self) -> list[str]:
        return []

    def close(self) -> None:
        self.closed = True

    def query_cloud_records(
        self,
        device_id,
        channel_id,
        begin,
        end,
        *,
        method="queryCloudRecords",
        page_size=None,
        max_pages=None,
    ):
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        self.query_calls.append(
            {
                "device_id": device_id,
                "channel_id": channel_id,
                "begin": format_cloud_time(begin_dt),
                "end": format_cloud_time(end_dt),
                "method": method,
                "page_size": page_size,
            }
        )
        matched = []
        for rec in self.records:
            rec_begin = parse_cloud_time(rec["begin_time"])
            if begin_dt <= rec_begin < end_dt:
                matched.append(dict(rec))
        return matched

    def query_local_records(
        self,
        device_id,
        channel_id,
        begin,
        end,
        *,
        file_type="All",
        page_size=None,
        max_pages=None,
    ):
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        self.query_calls.append(
            {
                "device_id": device_id,
                "channel_id": channel_id,
                "begin": format_cloud_time(begin_dt),
                "end": format_cloud_time(end_dt),
                "method": "queryLocalRecords",
                "file_type": file_type,
                "page_size": page_size,
            }
        )
        matched = []
        for rec in self.records:
            rec_begin = parse_cloud_time(rec["begin_time"])
            rec_end = parse_cloud_time(rec["end_time"])
            if rec_begin < end_dt and rec_end > begin_dt:
                matched.append(dict(rec))
        return matched

    def create_playback_url(
        self,
        device_id,
        channel_id,
        begin,
        end,
        *,
        allow_hls_fallback=True,
        record_type="cloud",
    ):
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        call = {
            "device_id": device_id,
            "channel_id": channel_id,
            "begin": format_cloud_time(begin_dt),
            "end": format_cloud_time(end_dt),
            "span_sec": (end_dt - begin_dt).total_seconds(),
            "allow_hls_fallback": allow_hls_fallback,
            "record_type": record_type,
        }
        self.playback_calls.append(call)
        if self.playback_error:
            raise ImouApiError("OP1021", self.playback_error, method="createDeviceFlvLive")
        return {
            "url": f"https://example.invalid/playback.{self.protocol}?token=super-secret-token",
            "protocol": self.protocol,
            "method": "createDeviceFlvLive" if self.protocol == "flv" else "createDeviceRecordHls",
            "quality": "hd",
        }


def _cloud_record(record_id: str, begin: str, end: str) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "device_id": "DEV1",
        "channel_id": "0",
        "begin_time": begin,
        "end_time": end,
        "size": "1000",
        "thumb_url": "https://example.invalid/thumb.jpg",
        "encrypt_mode": 0,
        "record_region_id": "region-1",
        "type": "2000",
        "record_type": "cloud",
        "raw": {"recordId": record_id},
    }


def _local_record(record_id: str, begin: str, end: str) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "device_id": "DEV1",
        "channel_id": "0",
        "begin_time": begin,
        "end_time": end,
        "size": "959000000",
        "thumb_url": None,
        "encrypt_mode": None,
        "record_region_id": None,
        "type": "normal",
        "record_type": "local",
        "raw": {"recordId": record_id},
    }


def test_cloud_pull_splits_long_ranges_and_analyzes(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = build_settings(
        tmp_path,
        IMOU_APP_ID="dummyapp",
        IMOU_APP_SECRET="dummy-secret-for-test",
        CLOUD_PULL_MAX_RECORDS=2,
        MAX_FRAMES=5,
    )
    settings.ensure_dirs()
    fake_imou = FakeImouClient(
        [_cloud_record("rec-1", "2026-12-20 00:00:00", "2026-12-21 02:00:00")]
    )
    downloads: list[dict[str, Any]] = []

    def fake_download(url, dest_path, exe, *, timeout_sec=600, rw_timeout_sec=15):
        downloads.append({"url": url, "dest": str(dest_path), "timeout_sec": timeout_sec})
        shutil.copyfile(sample_video, dest_path)
        return Path(dest_path)

    monkeypatch.setattr("app.pipeline.download_playback_stream", fake_download)
    app = create_app(
        settings,
        detector_factory=lambda opts: FakePersonDetector(),
        imou_client=fake_imou,
    )

    with TestClient(app) as client:
        status = client.get("/api/cloud/status").json()
        assert status["configured"] is True

        submitted = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-19 23:00:00",
                "end_time": "2026-12-21 03:00:00",  # 28 小时，查询自动拆两段
                "method": "queryCloudRecords",
                "max_records": 1,
                "analyze": True,
                "frame_fps": 2,
                "confidence_threshold": 0.5,
                "max_frames": 5,
                "input_size": 640,
            },
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=40)
        assert task["status"] == "succeeded", task
        assert task["type"] == "cloud_pull"
        result = task["result"]

        # 查询按 24h 拆成 2 段；录像被跨段去重为 1 条
        assert result["query_chunks"] == 2
        assert result["records_found"] == 1
        assert result["records_selected"] == 1
        assert result["errors"] == []
        assert len(fake_imou.query_calls) == 2
        assert [(c["begin"], c["end"]) for c in fake_imou.query_calls] == [
            ("2026-12-19 23:00:00", "2026-12-20 23:00:00"),
            ("2026-12-20 23:00:00", "2026-12-21 03:00:00"),
        ]
        for call in fake_imou.query_calls:
            assert call["device_id"] == "DEV1" and call["channel_id"] == "0"
            assert call["method"] == "queryCloudRecords"

        # 单条 26 小时录像拆成 2 个 ≤24h 回放分段
        assert len(fake_imou.playback_calls) == 2
        assert all(c["span_sec"] <= 24 * 3600 for c in fake_imou.playback_calls)
        assert [(c["begin"], c["end"]) for c in fake_imou.playback_calls] == [
            ("2026-12-20 00:00:00", "2026-12-21 00:00:00"),
            ("2026-12-21 00:00:00", "2026-12-21 02:00:00"),
        ]
        assert all(c["allow_hls_fallback"] is True for c in fake_imou.playback_calls)

        assert len(downloads) == 2
        assert all(d["url"] == "https://example.invalid/playback.flv?token=super-secret-token" for d in downloads)
        assert len(result["videos"]) == 2
        for item in result["videos"]:
            assert item["analysis_id"] is not None
            assert item["summary"]["frames_total"] == 5  # max_frames=5
            assert item["summary"]["model_name"] == "FakePersonDetector"
            assert item["playback_protocol"] == "flv"

        task_blob = json.dumps(task, ensure_ascii=False)
        assert "super-secret-token" not in task_blob
        assert "example.invalid" not in task_blob

        # 云录像片段已入库
        db = Database(settings.db_path)
        with db.connection() as conn:
            rows = conn.execute("SELECT * FROM cloud_records").fetchall()
            assert len(rows) == 1
            assert rows[0]["record_id"] == "rec-1"
            assert rows[0]["begin_time"] == "2026-12-20 00:00:00"
            assert rows[0]["end_time"] == "2026-12-21 02:00:00"
            assert rows[0]["type"] == "2000"

        videos = client.get("/api/videos").json()["items"]
        assert len(videos) == 2
        assert all(v["source"] == "cloud_record" for v in videos)
        assert all(v["latest_analysis"]["status"] == "succeeded" for v in videos)
        assert all(v["original_name"].startswith("cloud_DEV1_0_rec-1") for v in videos)
        for video in videos:
            detail = client.get(f"/api/videos/{video['id']}").json()
            ref = detail["video"]["source_ref"]
            assert ref["kind"] == "cloud_record"
            assert ref["record_id"] == "rec-1"
            assert ref["playback_protocol"] == "flv"
            assert ref["parts_total"] == 2
            assert ref["query_method"] == "queryCloudRecords"
            results = client.get(f"/api/videos/{video['id']}/results")
            assert results.status_code == 200
            assert len(results.json()["frames"]) == 5

        # 拉取任务也可在任务列表查询
        cloud_tasks = client.get("/api/tasks?type=cloud_pull").json()["items"]
        assert len(cloud_tasks) == 1 and cloud_tasks[0]["id"] == task["id"]

    assert fake_imou.closed is True


def test_cloud_pull_no_records_and_error_redaction(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(
        tmp_path,
        IMOU_APP_ID="dummyapp",
        IMOU_APP_SECRET="dummy-secret-for-test",
    )
    settings.ensure_dirs()

    # 1) 无录像：任务失败并给出可读提示
    empty_imou = FakeImouClient([])
    app_empty = create_app(settings, imou_client=empty_imou)
    with TestClient(app_empty) as client:
        submitted = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 06:00:00",
                "analyze": False,
            },
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"])
        assert task["status"] == "failed"
        assert "未查询到云录像片段" in task["error"]
        assert len(empty_imou.query_calls) == 1
        assert client.get("/api/videos").json()["total"] == 0

    # 2) 回放地址失败信息里的 URL/token/secret 全部脱敏
    failing_imou = FakeImouClient(
        [_cloud_record("rec-2", "2026-12-20 01:00:00", "2026-12-20 01:10:00")],
        playback_error=(
            "播放地址失败 https://secret.example/x?token=leak-me "
            "At_leaktoken123456 dummy-secret-for-test"
        ),
    )
    app_fail = create_app(settings, imou_client=failing_imou)
    with TestClient(app_fail) as client:
        submitted = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 02:00:00",
                "max_records": 1,
                "analyze": False,
            },
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"])
        assert task["status"] == "failed"
        error = task["error"]
        assert "播放地址失败" in error
        assert "secret.example" not in error
        assert "leak-me" not in error
        assert "At_leaktoken" not in error
        assert "dummy-secret-for-test" not in error
        assert len(failing_imou.playback_calls) == 1
        assert client.get("/api/videos").json()["total"] == 0


def test_local_pull_clamps_short_window_and_analyzes(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch
):
    settings = build_settings(
        tmp_path,
        IMOU_APP_ID="dummyapp",
        IMOU_APP_SECRET="dummy-secret-for-test",
        CLOUD_PULL_MAX_RECORDS=2,
        MAX_FRAMES=5,
    )
    settings.ensure_dirs()
    fake_imou = FakeImouClient(
        [
            _local_record(
                "/mnt/dvr/2026-12-20/0/dav/09/1/1/497808/09.00.00-10.00.00[R][0@0][0].dav",
                "2026-12-20 09:00:00",
                "2026-12-20 10:00:00",
            )
        ]
    )
    downloads: list[dict[str, Any]] = []

    def fake_download(url, dest_path, exe, *, timeout_sec=600, rw_timeout_sec=15):
        downloads.append({"url": url, "dest": str(dest_path), "timeout_sec": timeout_sec})
        shutil.copyfile(sample_video, dest_path)
        return Path(dest_path)

    monkeypatch.setattr("app.pipeline.download_playback_stream", fake_download)
    app = create_app(
        settings,
        detector_factory=lambda opts: FakePersonDetector(),
        imou_client=fake_imou,
    )

    with TestClient(app) as client:
        submitted = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 09:10:06",
                "end_time": "2026-12-20 09:10:21",
                "method": "queryCloudRecords",  # local 忽略 method
                "max_records": 1,
                "analyze": True,
                "frame_fps": 1,
                "max_frames": 5,
                "input_size": 640,
            },
        )
        assert submitted.status_code == 202, submitted.text
        assert submitted.json()["task"]["params"]["record_type"] == "local"
        assert submitted.json()["task"]["params"]["method"] == "queryLocalRecords"
        task = wait_task(client, submitted.json()["task_id"], timeout=40)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["record_type"] == "local"
        assert result["query_method"] == "queryLocalRecords"
        assert result["records_found"] == 1
        assert result["records_selected"] == 1
        assert result["errors"] == []

        # 查询走 queryLocalRecords，记录本身是 1 小时整段
        assert len(fake_imou.query_calls) == 1
        query_call = fake_imou.query_calls[0]
        assert query_call["method"] == "queryLocalRecords"
        assert query_call["device_id"] == "DEV1"
        assert query_call["channel_id"] == "0"
        assert query_call["begin"] == "2026-12-20 09:10:06"
        assert query_call["end"] == "2026-12-20 09:10:21"
        assert query_call["file_type"] == "All"

        # 回放只拉取请求窗口（15 秒），而不是整小时；recordType=localRecord
        assert len(fake_imou.playback_calls) == 1
        playback_call = fake_imou.playback_calls[0]
        assert playback_call["record_type"] == "local"
        assert playback_call["begin"] == "2026-12-20 09:10:06"
        assert playback_call["end"] == "2026-12-20 09:10:21"
        assert playback_call["span_sec"] == 15
        assert len(downloads) == 1
        assert "local_" in Path(downloads[0]["dest"]).name

        assert len(result["videos"]) == 1
        item = result["videos"][0]
        assert item["analysis_id"] is not None
        assert item["summary"]["frames_total"] >= 1
        assert item["summary"]["model_name"] == "FakePersonDetector"
        assert item["playback_protocol"] == "flv"

        # 保存的本地录像片段缓存与视频来源信息
        db = Database(settings.db_path)
        with db.connection() as conn:
            rows = conn.execute("SELECT * FROM cloud_records").fetchall()
            assert len(rows) == 1
            assert rows[0]["record_id"].startswith("/mnt/dvr/")
            assert rows[0]["type"] == "normal"

        videos = client.get("/api/videos").json()["items"]
        assert len(videos) == 1
        assert videos[0]["source"] == "local_record"
        assert videos[0]["original_name"].startswith("local_DEV1_0_")
        ref = client.get(f"/api/videos/{videos[0]['id']}").json()["video"]["source_ref"]
        assert ref["kind"] == "local_record"
        assert ref["record_type"] == "local"
        assert ref["record_begin_time"] == "2026-12-20 09:00:00"
        assert ref["record_end_time"] == "2026-12-20 10:00:00"
        assert ref["segment_begin_time"] == "2026-12-20 09:10:06"
        assert ref["segment_end_time"] == "2026-12-20 09:10:21"
        assert ref["query_method"] == "queryLocalRecords"

        task_blob = json.dumps(task, ensure_ascii=False)
        assert "super-secret-token" not in task_blob
        assert "example.invalid" not in task_blob


def test_local_pull_no_records_and_error_redaction(
    tmp_path: Path, sample_video: Path, wait_task
):
    settings = build_settings(
        tmp_path,
        IMOU_APP_ID="dummyapp",
        IMOU_APP_SECRET="dummy-secret-for-test",
    )
    settings.ensure_dirs()

    # 无本地录像：任务失败并提示确认设备在线/本地有录像
    empty_imou = FakeImouClient([])
    app_empty = create_app(settings, imou_client=empty_imou)
    with TestClient(app_empty) as client:
        submitted = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 00:00:00",
                "end_time": "2026-12-20 06:00:00",
                "analyze": False,
            },
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"])
        assert task["status"] == "failed"
        assert "未查询到设备本地录像片段" in task["error"]
        assert "设备在线" in task["error"]
        assert len(empty_imou.query_calls) == 1
        assert empty_imou.query_calls[0]["method"] == "queryLocalRecords"

    # 本地回放失败：错误信息脱敏
    failing_imou = FakeImouClient(
        [
            _local_record(
                "/mnt/dvr/rec-local",
                "2026-12-20 01:00:00",
                "2026-12-20 02:00:00",
            )
        ],
        playback_error=(
            "播放地址失败 https://secret.example/x?token=leak-me "
            "At_leaktoken123456 dummy-secret-for-test"
        ),
    )
    app_fail = create_app(settings, imou_client=failing_imou)
    with TestClient(app_fail) as client:
        submitted = client.post(
            "/api/cloud/pull",
            json={
                "device_id": "DEV1",
                "channel_id": "0",
                "record_type": "local",
                "begin_time": "2026-12-20 01:05:00",
                "end_time": "2026-12-20 01:05:20",
                "max_records": 1,
                "analyze": False,
            },
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"])
        assert task["status"] == "failed"
        error = task["error"]
        assert "设备本地录像拉取失败" in error
        assert "播放地址失败" in error
        assert "secret.example" not in error
        assert "leak-me" not in error
        assert "At_leaktoken" not in error
        assert "dummy-secret-for-test" not in error
        assert client.get("/api/videos").json()["total"] == 0
