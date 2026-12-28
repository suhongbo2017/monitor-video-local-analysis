from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from app.mibeenvr import MiBeeNvrClient
from conftest import FakeRemoteFiles, build_settings

DEVICE_ID = "34020000001180000001"
CH1 = "34020000001310000001"
CH2 = "34020000001310000002"
CAM1 = f"gb-{CH1}"
CAM2 = f"gb-{CH2}"
USERNAME = "unit-admin"
PASSWORD = "unit-secret-9f3a"


class FakePersonDetector:
    model_name = "FakePersonDetector"

    def __init__(self) -> None:
        self.calls = 0

    def detect(self, image, *, confidence_threshold=0.35, iou_threshold=0.45):
        self.calls += 1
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


class FakeMiBeeBackend:
    """模拟 MiBeeNvr 的 GB28181 / 摄像头录制门 / 录制列表 / 下载接口。"""

    def __init__(self, sample_bytes: bytes):
        self.sample_bytes = sample_bytes
        self.devices = [
            {
                "ID": DEVICE_ID,
                "Name": "GB-Device",
                "Status": "online",
                "Manufacturer": "Dahua",
                "Model": "DH-808",
                "LastKeepalive": "2026-12-28T02:51:27Z",
            }
        ]
        self.channels = [
            {
                "ID": CH1,
                "DeviceID": DEVICE_ID,
                "Name": "成品仓2",
                "Status": "idle",
                "CameraID": CAM1,
                "PTZType": 0,
            },
            {
                "ID": CH2,
                "DeviceID": DEVICE_ID,
                "Name": "3F仓库",
                "Status": "idle",
                "CameraID": CAM2,
                "PTZType": 0,
            },
        ]
        self.recording_enabled: dict[str, bool] = {CAM1: False, CAM2: False}
        self.recordings: dict[str, list[dict[str, Any]]] = {
            CAM1: [
                {
                    "id": "old-1",
                    "camera_id": CAM1,
                    "started_at": "2026-12-28T01:07:56Z",
                    "ended_at": "2026-12-28T01:08:43Z",
                    "duration": 47.05,
                    "file_size": 12345,
                    "format": "h265",
                    "merge_status": "merged",
                    "file_path": "/var/lib/mibee-nvr/old.mp4",
                }
            ],
            CAM2: [],
        }
        self.active_channels: set[str] = set()
        self.pending_recording: str | None = None
        self.pending_recording_payload: dict[str, Any] | None = None
        self.produce_recording = True
        self.invite_error: tuple[int, str] | None = None
        self.bye_error: tuple[int, str] | None = None
        self.download_error: tuple[int, str] | None = None
        self.delete_error: tuple[int, str] | None = None
        self.delete_keeps_file = False
        self.enable_error_applied = False
        self.delete_calls: list[str] = []
        self.calls: list[tuple[str, str]] = []
        self.gate_history: list[tuple[str, bool]] = []
        self._recording_seq = 0
        self.remote_files = FakeRemoteFiles(
            [
                row.get("file_path")
                for rows in self.recordings.values()
                for row in rows
                if row.get("file_path")
            ]
        )

    def _new_recording(self, channel_id: str) -> dict[str, Any]:
        self._recording_seq += 1
        camera_id = f"gb-{channel_id}"
        rec_id = f"rec-new-{self._recording_seq}"
        rec = {
            "id": rec_id,
            "camera_id": camera_id,
            "started_at": "2026-12-28T03:00:00Z",
            "ended_at": "2026-12-28T03:00:03Z",
            "duration": 3.0,
            "file_size": len(self.sample_bytes),
            "format": "h265",
            "merge_status": "",
            "file_path": "/var/lib/mibee-nvr/new-secret-path.mp4",
        }
        if self.pending_recording_payload:
            rec.update(self.pending_recording_payload)
        self.recordings.setdefault(camera_id, []).insert(0, rec)
        if rec.get("file_path"):
            self.remote_files.paths.add(str(rec["file_path"]))
        return rec

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path
        query = dict(request.url.params)
        if method == "GET" and path == "/api/gb28181/devices":
            return httpx.Response(200, json=self.devices)
        if (
            method == "GET"
            and path.startswith("/api/gb28181/devices/")
            and path.endswith("/channels")
        ):
            device_id = path.split("/")[4]
            if device_id != DEVICE_ID:
                return httpx.Response(404, json={"error": "device not found"})
            return httpx.Response(200, json=self.channels)
        if method == "POST" and path.startswith("/api/gb28181/channels/"):
            parts = path.split("/")
            channel_id = parts[4]
            action = parts[5] if len(parts) > 5 else ""
            self.calls.append((action, channel_id))
            if action == "invite":
                if self.invite_error is not None:
                    code, message = self.invite_error
                    return httpx.Response(code, json={"error": message})
                if channel_id not in {CH1, CH2}:
                    return httpx.Response(404, json={"error": "channel not found"})
                self.active_channels.add(channel_id)
                camera_id = f"gb-{channel_id}"
                if self.recording_enabled.get(camera_id) is True:
                    self.pending_recording = channel_id
                return httpx.Response(
                    202,
                    json={
                        "status": "invite_sent",
                        "device_id": DEVICE_ID,
                        "channel_id": channel_id,
                    },
                )
            if action == "bye":
                if self.bye_error is not None:
                    code, message = self.bye_error
                    return httpx.Response(code, json={"error": message})
                self.active_channels.discard(channel_id)
                if self.pending_recording == channel_id:
                    if self.produce_recording:
                        self._new_recording(channel_id)
                    self.pending_recording = None
                return httpx.Response(
                    200, json={"status": "bye_sent", "channel_id": channel_id}
                )
        if path.startswith("/api/cameras/"):
            camera_id = path.split("/")[3]
            if camera_id not in self.recording_enabled:
                return httpx.Response(404, json={"error": "camera not found"})
            if method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "id": camera_id,
                        "recording_enabled": self.recording_enabled[camera_id],
                        "encoding": "h265",
                    },
                )
            if method == "PUT":
                body = json.loads(request.content.decode("utf-8") or "{}")
                assert list(body.keys()) == ["recording_enabled"]
                value = bool(body["recording_enabled"])
                self.recording_enabled[camera_id] = value
                self.gate_history.append((camera_id, value))
                if value and self.enable_error_applied:
                    return httpx.Response(
                        500, json={"error": f"enable timeout after apply {PASSWORD}"}
                    )
                return httpx.Response(
                    200, json={"id": camera_id, "recording_enabled": value}
                )
        if method == "GET" and path == "/api/recordings":
            camera_id = query.get("camera_id", "")
            limit = int(query.get("limit", "20"))
            rows = self.recordings.get(camera_id, [])[:limit]
            return httpx.Response(
                200,
                json={"recordings": rows, "total": len(self.recordings.get(camera_id, []))},
            )
        if (
            path.startswith("/api/recordings/")
            and path.count("/") == 3
        ):
            recording_id = path.split("/")[3]
            if method == "GET":
                for rows in self.recordings.values():
                    for row in rows:
                        if row["id"] == recording_id:
                            return httpx.Response(200, json=row)
                return httpx.Response(404, json={"error": "recording not found"})
            if method == "DELETE":
                self.delete_calls.append(recording_id)
                if self.delete_error is not None:
                    code, message = self.delete_error
                    return httpx.Response(code, json={"error": message})
                for rows in self.recordings.values():
                    for row in rows:
                        if row["id"] == recording_id:
                            rows.remove(row)
                            if not self.delete_keeps_file:
                                for key in ("file_path", "merge_path"):
                                    if row.get(key):
                                        self.remote_files.paths.discard(str(row[key]))
                            return httpx.Response(200, json={"status": "deleted"})
                return httpx.Response(404, json={"error": "recording not found"})
        if (
            method == "GET"
            and path.startswith("/api/recordings/")
            and path.endswith("/download")
        ):
            recording_id = path.split("/")[3]
            self.calls.append(("download", recording_id))
            if self.download_error is not None:
                code, message = self.download_error
                return httpx.Response(code, json={"error": message})
            for rows in self.recordings.values():
                if any(row["id"] == recording_id for row in rows):
                    return httpx.Response(
                        200, content=self.sample_bytes, headers={"content-type": "video/mp4"}
                    )
            return httpx.Response(404, json={"error": "recording not found"})
        raise AssertionError(f"unexpected MiBeeNvr request: {method} {request.url}")


def _make_app(tmp_path: Path, sample_video: Path, sample_bytes: bytes, **extra: Any):
    defaults: dict[str, Any] = {
        "MIBEENVR_BASE_URL": "http://mibee.test:19090",
        "MIBEENVR_USERNAME": USERNAME,
        "MIBEENVR_PASSWORD": PASSWORD,
        "MIBEENVR_RECORD_SECONDS": 1,
        "MIBEENVR_RECORDING_WAIT_SEC": 1,
        "MIBEENVR_POLL_INTERVAL_SEC": 0.05,
    }
    defaults.update(extra)
    settings = build_settings(tmp_path, **defaults)
    backend = FakeMiBeeBackend(sample_bytes)
    http_client = httpx.Client(transport=httpx.MockTransport(backend.handler))
    client = MiBeeNvrClient(
        settings, http_client=http_client, remote_files=backend.remote_files
    )
    fake_detector = FakePersonDetector()
    app = create_app(settings, detector_factory=lambda opts: fake_detector, mibee_client=client)
    return app, settings, backend, fake_detector


def test_unconfigured_gb28181_endpoints(tmp_path: Path, sample_video: Path):
    settings = build_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["gb28181"]["configured"] is False
        assert health["gb28181"]["missing"] == ["MIBEENVR_USERNAME", "MIBEENVR_PASSWORD"]
        assert "未配置 MiBeeNvr" in health["gb28181"]["message"]
        assert PASSWORD not in json.dumps(health, ensure_ascii=False)

        cfg = client.get("/api/config").json()
        assert cfg["gb28181"]["configured"] is False
        assert cfg["gb28181"]["default_record_seconds"] == 30
        assert "defaults" in cfg and "gb28181" in cfg

        status = client.get("/api/gb28181/status")
        assert status.status_code == 200
        assert status.json()["configured"] is False
        assert PASSWORD not in status.text

        endpoints = [
            ("GET", "/api/gb28181/channels", None),
            ("POST", f"/api/gb28181/channels/{CH1}/invite", None),
            ("POST", f"/api/gb28181/channels/{CH1}/bye", None),
            ("GET", f"/api/gb28181/channels/{CH1}/recordings", None),
            ("POST", f"/api/gb28181/channels/{CH1}/capture", {"duration_sec": 1}),
            (
                "POST",
                f"/api/gb28181/channels/{CH1}/recordings/rec-1/import",
                {"auto_analyze": False},
            ),
        ]
        for method, url, payload in endpoints:
            response = client.request(method, url, json=payload)
            assert response.status_code == 503, (method, url, response.text)
            assert "未配置 MiBeeNvr" in response.json()["detail"]
            assert PASSWORD not in response.text

        index = client.get("/")
        assert index.status_code == 200
        assert "监控视频分析" in index.text
        assert "gbCard" in index.text and "gbCapture" in index.text
        assert "localImportCard" in index.text and "videosCard" in index.text
        assert "MIBEENVR_" not in index.text
        app_js = client.get("/static/app.js").text
        assert "/api/gb28181/channels" in app_js
        assert client.get("/static/app.css").status_code == 200
        assert client.get("/favicon.ico").status_code == 204


def test_channels_invite_bye_recordings_and_error_redaction(
    tmp_path: Path, sample_video: Path
):
    app, settings, backend, _ = _make_app(tmp_path, sample_video, sample_video.read_bytes())
    with TestClient(app) as client:
        status = client.get("/api/gb28181/status").json()
        assert status["configured"] is True
        assert status["base_url"] == "http://mibee.test:19090"
        assert USERNAME not in json.dumps(status) and PASSWORD not in json.dumps(status)

        resp = client.get("/api/gb28181/channels")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["configured"] is True
        assert [d["id"] for d in body["devices"]] == [DEVICE_ID]
        assert body["count"] == 2
        first = body["channels"][0]
        assert first == {
            "id": CH1,
            "name": "成品仓2",
            "device_id": DEVICE_ID,
            "device_name": "GB-Device",
            "status": "idle",
            "camera_id": CAM1,
        }
        assert PASSWORD not in resp.text

        invite = client.post(f"/api/gb28181/channels/{CH1}/invite")
        assert invite.status_code == 200, invite.text
        assert invite.json()["status"] == "invite_sent"
        assert backend.active_channels == {CH1}

        bye = client.post(f"/api/gb28181/channels/{CH1}/bye")
        assert bye.status_code == 200, bye.text
        assert bye.json()["status"] == "bye_sent"
        assert backend.active_channels == set()

        records = client.get(f"/api/gb28181/channels/{CH1}/recordings?limit=5")
        assert records.status_code == 200, records.text
        data = records.json()
        assert data["count"] == 1
        assert data["total"] == 1
        assert data["recordings"][0]["id"] == "old-1"
        assert "file_path" not in data["recordings"][0]
        assert "old-secret" not in records.text and PASSWORD not in records.text

        backend.invite_error = (409, f"device is offline {PASSWORD}")
        failed = client.post(f"/api/gb28181/channels/{CH1}/invite")
        assert failed.status_code == 502
        detail = failed.json()["detail"]
        assert "HTTP 409" in detail and "device is offline" in detail
        assert PASSWORD not in detail
        backend.invite_error = None

        bad = client.post("/api/gb28181/channels/bad!id/invite")
        assert bad.status_code == 400


def test_capture_download_import_analyze_and_cleanup(
    tmp_path: Path, sample_video: Path, wait_task
):
    sample_bytes = sample_video.read_bytes()
    app, settings, backend, detector = _make_app(tmp_path, sample_video, sample_bytes)
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={
                "duration_sec": 1,
                "auto_analyze": True,
                "frame_fps": 2,
                "max_frames": 20,
                "input_size": 640,
            },
        )
        assert submitted.status_code == 202, submitted.text
        body = submitted.json()
        assert body["task"]["type"] == "gb28181_capture"
        task = wait_task(client, body["task_id"], timeout=20)
        assert task["status"] == "succeeded", task
        assert task["error"] is None
        result = task["result"]
        assert result["channel_id"] == CH1
        assert result["channel_name"] == "成品仓2"
        assert result["camera_id"] == CAM1
        assert result["duration_sec"] == 1
        assert result["recordings_found"] == 1
        assert result["errors"] == []
        assert len(result["videos"]) == 1
        video_entry = result["videos"][0]
        assert video_entry["recording_id"] == "rec-new-1"
        assert video_entry["analysis_id"]
        assert video_entry["summary"]["frames_total"] == 6
        assert video_entry["summary"]["frames_with_person"] == 6
        assert video_entry["summary"]["total_detections"] == 6
        assert video_entry["vps_deleted"] is True
        assert video_entry["vps_delete_error"] is None
        assert backend.delete_calls == ["rec-new-1"]
        assert "/var/lib/mibee-nvr/new-secret-path.mp4" not in backend.remote_files.paths
        assert backend.remote_files.remove_calls == []
        assert PASSWORD not in json.dumps(task, ensure_ascii=False)

        # 单路取流与录制门清理顺序：开录制 -> INVITE -> BYE -> 关录制
        assert backend.active_channels == set()
        assert backend.recording_enabled[CAM1] is False
        assert backend.gate_history == [(CAM1, True), (CAM1, False)]
        invite_index = backend.calls.index(("invite", CH1))
        bye_index = backend.calls.index(("bye", CH1))
        assert invite_index < bye_index
        assert ("download", "rec-new-1") in backend.calls

        video = client.get(f"/api/videos/{video_entry['video_id']}").json()
        assert video["video"]["source"] == "gb28181"
        ref = video["video"]["source_ref"]
        assert ref["kind"] == "gb28181"
        assert ref["device_id"] == DEVICE_ID
        assert ref["channel_id"] == CH1
        assert ref["channel_name"] == "成品仓2"
        assert ref["recording_id"] == "rec-new-1"
        assert PASSWORD not in json.dumps(video, ensure_ascii=False)
        # 分析完成后源视频被删除，但缩略图/检测结果仍保留可访问
        assert not (settings.data_dir / video["video"]["stored_path"]).is_file()
        assert video["video"]["file_available"] is False
        assert video["video"]["file_url"] is None
        assert video["video"]["file_deleted_at"]
        assert video["latest_analysis"]["status"] == "succeeded"
        assert (settings.data_dir / video["video"]["thumbnail_path"]).is_file()

        results = client.get(f"/api/videos/{video_entry['video_id']}/results")
        assert results.status_code == 200
        assert len(results.json()["frames"]) == 6
        assert results.json()["counts"]["detections"] == 6
        first_frame = results.json()["frames"][0]
        assert client.get(first_frame["annotated_url"]).status_code == 200

        tasks = client.get("/api/tasks?type=gb28181_capture").json()["items"]
        assert tasks[0]["id"] == body["task_id"]
        assert client.get("/api/tasks?type=gb28181_import").json()["items"] == []
        assert client.get("/api/tasks?type=unknown_type").status_code == 400

        # 参数校验
        assert client.post(f"/api/gb28181/channels/{CH1}/capture", json={"duration_sec": 0}).status_code == 400
        assert client.post(f"/api/gb28181/channels/{CH1}/capture", json={"duration_sec": 301}).status_code == 400
        assert client.post(f"/api/gb28181/channels/{CH1}/capture", json={"frame_fps": 99}).status_code == 400
        assert client.post("/api/gb28181/channels/bad!id/capture", json={}).status_code == 400
        assert client.post(f"/api/gb28181/channels/{CH1}/capture", json={"duration_sec": "abc"}).status_code == 422

        # 视频总数：rec-new-1 一个
        assert client.get("/api/videos").json()["total"] == 1
        assert detector.calls == 6


def test_capture_restores_gate_and_byes_on_invite_failure(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, sample_video.read_bytes()
    )
    backend.invite_error = (409, f"device is offline {PASSWORD}")
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={"duration_sec": 5, "auto_analyze": False},
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"], timeout=10)
        assert task["status"] == "failed"
        error = task["error"]
        assert "发送 INVITE 失败" in error
        assert "HTTP 409" in error and "device is offline" in error
        assert PASSWORD not in error
        assert backend.active_channels == set()
        assert backend.recording_enabled[CAM1] is False
        assert backend.gate_history == [(CAM1, True), (CAM1, False)]
        assert ("bye", CH1) in backend.calls
        assert client.get("/api/videos").json()["total"] == 0


def test_capture_without_new_recording_fails_after_bye(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, sample_video.read_bytes()
    )
    backend.produce_recording = False
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={"duration_sec": 1, "auto_analyze": False},
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "failed"
        assert "未在 MiBeeNvr 录制列表中发现新的可下载片段" in task["error"]
        assert backend.active_channels == set()
        assert backend.recording_enabled[CAM1] is False
        assert ("bye", CH1) in backend.calls
        assert client.get("/api/videos").json()["total"] == 0


def test_import_existing_recording_and_failure_branches(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, sample_video.read_bytes()
    )
    with TestClient(app) as client:
        # 已有录制片段直接下载导入并自动分析；下载后立即删除 MiBeeNvr 上的录像
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/recordings/old-1/import",
            json={"auto_analyze": True, "frame_fps": 2, "max_frames": 20},
        )
        assert submitted.status_code == 202, submitted.text
        assert submitted.json()["task"]["type"] == "gb28181_import"
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["recording_id"] == "old-1"
        assert result["recordings_found"] == 1
        video_entry = result["videos"][0]
        assert video_entry["analysis_id"]
        assert video_entry["summary"]["frames_total"] == 6
        assert video_entry["vps_deleted"] is True
        assert backend.delete_calls == ["old-1"]
        assert "/var/lib/mibee-nvr/old.mp4" not in backend.remote_files.paths

        # 同一录像已从 MiBeeNvr 删除：再次导入应明确失败
        repeated = client.post(
            f"/api/gb28181/channels/{CH1}/recordings/old-1/import",
            json={"auto_analyze": False},
        )
        task_repeat = wait_task(client, repeated.json()["task_id"], timeout=15)
        assert task_repeat["status"] == "failed"
        assert "未找到录制片段 old-1" in task_repeat["error"]

        # 不自动分析：视频已导入但无 analysis，源文件保留
        backend.recordings[CAM1].insert(
            0,
            {
                "id": "old-2",
                "camera_id": CAM1,
                "started_at": "2026-12-28T02:00:00Z",
                "ended_at": "2026-12-28T02:00:05Z",
                "duration": 5.0,
                "file_size": len(backend.sample_bytes),
                "format": "h265",
                "merge_status": "merged",
                "file_path": "/var/lib/mibee-nvr/old-2.mp4",
            },
        )
        backend.remote_files.paths.add("/var/lib/mibee-nvr/old-2.mp4")
        submitted2 = client.post(
            f"/api/gb28181/channels/{CH1}/recordings/old-2/import",
            json={"auto_analyze": False},
        )
        task2 = wait_task(client, submitted2.json()["task_id"], timeout=15)
        assert task2["status"] == "succeeded", task2
        entry2 = task2["result"]["videos"][0]
        assert entry2["analysis_id"] is None
        assert entry2["vps_deleted"] is True
        assert task2["result"]["errors"] == []
        video2 = client.get(f"/api/videos/{entry2['video_id']}").json()["video"]
        assert video2["file_available"] is True
        assert (settings.data_dir / video2["stored_path"]).is_file()
        assert "/var/lib/mibee-nvr/old-2.mp4" not in backend.remote_files.paths

        # 不存在的录制片段
        missing = client.post(
            f"/api/gb28181/channels/{CH1}/recordings/missing-1/import",
            json={"auto_analyze": True},
        )
        assert missing.status_code == 202
        task3 = wait_task(client, missing.json()["task_id"], timeout=15)
        assert task3["status"] == "failed"
        assert "未找到录制片段 missing-1" in task3["error"]

        # 下载失败：消息脱敏且不登记视频
        backend.recordings[CAM1].insert(
            0,
            {
                "id": "old-3",
                "camera_id": CAM1,
                "started_at": "2026-12-28T02:10:00Z",
                "ended_at": "2026-12-28T02:10:05Z",
                "duration": 5.0,
                "file_size": len(backend.sample_bytes),
                "format": "h265",
                "merge_status": "merged",
                "file_path": "/var/lib/mibee-nvr/old-3.mp4",
            },
        )
        backend.remote_files.paths.add("/var/lib/mibee-nvr/old-3.mp4")
        backend.download_error = (500, f"download boom {PASSWORD} http://leak.test/x")
        before_videos = client.get("/api/videos").json()["total"]
        failed = client.post(
            f"/api/gb28181/channels/{CH1}/recordings/old-3/import",
            json={"auto_analyze": False},
        )
        task4 = wait_task(client, failed.json()["task_id"], timeout=15)
        assert task4["status"] == "failed"
        error = task4["error"]
        assert "下载/导入录制片段失败" in error
        assert "HTTP 500" in error and "download boom" in error
        assert PASSWORD not in error and "leak.test" not in error
        assert client.get("/api/videos").json()["total"] == before_videos
        # 下载失败时不删除 VPS 上的录像
        assert "old-3" in [row["id"] for row in backend.recordings[CAM1]]
        assert "/var/lib/mibee-nvr/old-3.mp4" in backend.remote_files.paths
        assert client.post(
            f"/api/gb28181/channels/{CH1}/recordings/bad!id/import", json={}
        ).status_code == 400
        assert client.get("/api/tasks?type=gb28181_import").json()["items"]


def test_capture_deletes_vps_recording_and_restores_gate_on_errors(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(
        tmp_path, sample_video, sample_video.read_bytes()
    )
    backend.enable_error_applied = True
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={"duration_sec": 1, "auto_analyze": False},
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"], timeout=10)
        assert task["status"] == "failed"
        assert "开启录制开关失败" in task["error"]
        assert PASSWORD not in task["error"]
        # PUT 报错但服务端已生效时，finally 仍恢复为原值 false 并校验
        assert backend.recording_enabled[CAM1] is False
        assert backend.gate_history == [(CAM1, True), (CAM1, False)]
        assert client.get("/api/videos").json()["total"] == 0

    app2, _, backend2, _ = _make_app(
        tmp_path / "bye_case", sample_video, sample_video.read_bytes()
    )
    backend2.bye_error = (500, f"bye boom {PASSWORD}")
    with TestClient(app2) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={"duration_sec": 1, "auto_analyze": False},
        )
        task = wait_task(client, submitted.json()["task_id"], timeout=10)
        assert task["status"] == "failed"
        assert "BYE 失败" in task["error"]
        assert PASSWORD not in task["error"]
        assert backend2.recording_enabled[CAM1] is False
        assert backend2.gate_history[-1] == (CAM1, False)


def test_capture_vps_delete_failure_is_recorded_and_ssh_fallback_verified(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, _ = _make_app(
        tmp_path / "ssh_fallback", sample_video, sample_video.read_bytes()
    )
    # API 删除成功但磁盘文件残留：客户端应通过 SSH 兜底删除并复核
    backend.delete_keeps_file = True
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={"duration_sec": 1, "auto_analyze": False},
        )
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "succeeded", task
        entry = task["result"]["videos"][0]
        assert entry["vps_deleted"] is True
        assert entry["vps_delete_error"] is None
        assert "/var/lib/mibee-nvr/new-secret-path.mp4" in backend.remote_files.remove_calls
        assert "/var/lib/mibee-nvr/new-secret-path.mp4" not in backend.remote_files.paths
        assert task["result"]["errors"] == []

    app2, _, backend2, _ = _make_app(
        tmp_path / "delete_fail", sample_video, sample_video.read_bytes()
    )
    backend2.delete_error = (500, f"delete boom {PASSWORD} http://leak.test/x")
    with TestClient(app2) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/capture",
            json={"duration_sec": 1, "auto_analyze": False},
        )
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        # 本地已下载并在 VPS 删除失败时明确记录错误，不静默当作成功
        assert task["status"] == "succeeded", task
        assert "失败" in task["message"]
        entry = task["result"]["videos"][0]
        assert entry["vps_deleted"] is False
        assert "删除" in entry["vps_delete_error"]
        assert PASSWORD not in entry["vps_delete_error"]
        errors = task["result"]["errors"]
        assert any(item["stage"] == "vps_delete" for item in errors)
        message = errors[0]["message"]
        assert "删除并校验 MiBeeNvr 上的录像失败" in message
        assert PASSWORD not in message and "leak.test" not in message
        # 本地源视频仍保留（未自动分析），VPS 录像仍在
        assert client.get("/api/videos").json()["total"] == 1
        assert any(row["id"].startswith("rec-new-") for row in backend2.recordings[CAM1])
