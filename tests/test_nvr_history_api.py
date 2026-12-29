from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.mibeenvr import MiBeeNvrClient
from conftest import FakeRemoteFiles, build_settings

DEVICE_ID = "34020000001180000001"
CH1 = "34020000001310000001"
CH2 = "34020000001310000002"
CAM1 = f"gb-{CH1}"
USERNAME = "nvr-unit-admin"
PASSWORD = "nvr-unit-secret-7c1d"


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


def _parse_iso(value: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("timezone required")
    return parsed.astimezone(timezone.utc)


class FakeHistoryBackend:
    """模拟 MiBeeNvr 的设备录像索引、回放/下载拉取与录制列表/下载接口。"""

    def __init__(self, sample_bytes: bytes):
        self.sample_bytes = sample_bytes
        self.devices = [
            {
                "ID": DEVICE_ID,
                "Name": "GB-NVR",
                "Status": "online",
                "Manufacturer": "Dahua",
                "Model": "DH-NVR",
                "LastKeepalive": "2026-12-28T03:29:47Z",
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
                "CameraID": f"gb-{CH2}",
                "PTZType": 0,
            },
        ]
        self.device_records: dict[str, list[dict[str, Any]]] = {
            CH1: [
                {
                    "name": "NVR",
                    "file_path": "/var/lib/mibee-nvr/secret-device-path.mp4",
                    "start_time": "2026-12-28T03:00:00Z",
                    "end_time": "2026-12-28T03:10:00Z",
                },
                {
                    "name": "NVR",
                    "file_path": "/var/lib/mibee-nvr/secret-device-path-2.mp4",
                    "start_time": "2026-12-28T03:10:00Z",
                    "end_time": "2026-12-28T03:20:00Z",
                },
            ],
            CH2: [],
        }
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
                }
            ],
            f"gb-{CH2}": [],
        }
        self.behavior = "success"
        self.status_error: tuple[int, str] | None = None
        self.start_error: tuple[int, str] | None = None
        self.record_query_error: tuple[int, str] | None = None
        self.download_error: tuple[int, str] | None = None
        self.records_override: list[dict[str, Any]] | None = None
        self.fetch_posts: list[tuple[str, str, dict[str, Any]]] = []
        self.stop_calls: list[tuple[str, str]] = []
        self.records_queries: list[tuple[str, str, str]] = []
        self.delay_polls = 20
        self.downloads: list[str] = []
        self.delete_calls: list[str] = []
        self.delete_error: tuple[int, str] | None = None
        self.fetch_state: dict[str, Any] = {
            "active": False,
            "mode": "",
            "channel": "",
            "frames": 0,
            "polls": 0,
        }
        self._new_seq = 0
        self.remote_files = FakeRemoteFiles(
            [
                row.get("file_path")
                for rows in self.recordings.values()
                for row in rows
                if row.get("file_path")
            ]
        )

    def _add_history_recording(self, channel: str, start: str, end: str) -> None:
        camera_id = f"gb-{channel}"
        self._new_seq += 1
        rec_id = f"hist-new-{self._new_seq}"
        self.recordings.setdefault(camera_id, []).insert(
            0,
            {
                "id": rec_id,
                "camera_id": camera_id,
                "started_at": start,
                "ended_at": end,
                "duration": 10.0,
                "file_size": len(self.sample_bytes),
                "format": "h265",
                "merge_status": "merged",
                "file_path": "/var/lib/mibee-nvr/hidden-history.mp4",
            },
        )
        self.remote_files.paths.add("/var/lib/mibee-nvr/hidden-history.mp4")

    def _finish_fetch(self, *, add_recording: bool) -> None:
        self.fetch_state["active"] = False
        if add_recording:
            start = str(self.fetch_state.get("start") or "2026-12-28T03:00:00Z")
            end = str(self.fetch_state.get("end") or "2026-12-28T03:00:10Z")
            self._add_history_recording(str(self.fetch_state["channel"]), start, end)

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
            if path.split("/")[4] != DEVICE_ID:
                return httpx.Response(404, json={"error": "device not found"})
            return httpx.Response(200, json=self.channels)

        if path.startswith("/api/gb28181/channels/"):
            parts = path.split("/")
            # /api/gb28181/channels/{id}/{action}
            channel = parts[4]
            action = parts[5] if len(parts) > 5 else ""
            camera_id = f"gb-{channel}"
            if action == "records" and method == "GET":
                if channel not in {CH1, CH2}:
                    return httpx.Response(404, json={"error": "channel not found"})
                if self.record_query_error is not None:
                    code, message = self.record_query_error
                    return httpx.Response(code, json={"code": "UPSTREAM", "error": message})
                try:
                    start_dt = _parse_iso(query.get("start", ""))
                    end_dt = _parse_iso(query.get("end", ""))
                except ValueError:
                    return httpx.Response(
                        400, json={"code": "BAD_REQUEST", "error": "start must be RFC3339"}
                    )
                if end_dt <= start_dt or end_dt - start_dt > timedelta(days=7):
                    return httpx.Response(
                        400, json={"code": "BAD_REQUEST", "error": "invalid range"}
                    )
                self.records_queries.append(
                    (channel, query.get("start", ""), query.get("end", ""))
                )
                rows = (
                    self.records_override
                    if self.records_override is not None
                    else self.device_records.get(channel, [])
                )
                matched = []
                for raw in rows:
                    try:
                        r_start = _parse_iso(str(raw["start_time"]))
                        r_end = _parse_iso(str(raw["end_time"]))
                    except (KeyError, ValueError):
                        matched.append(raw)
                        continue
                    if r_end > start_dt and r_start < end_dt:
                        matched.append(raw)
                return httpx.Response(
                    200,
                    json={
                        "channel_id": channel,
                        "count": len(matched),
                        "records": matched,
                    },
                )

            if action in {"playback", "download"}:
                if method == "POST":
                    if channel not in {CH1, CH2}:
                        return httpx.Response(404, json={"error": "channel not found"})
                    if self.start_error is not None:
                        code, message = self.start_error
                        return httpx.Response(code, json={"error": message})
                    body = json.loads(request.content.decode("utf-8") or "{}")
                    self.fetch_posts.append((action, channel, body))
                    self.fetch_state = {
                        "active": True,
                        "mode": action,
                        "channel": channel,
                        "frames": 0,
                        "polls": 0,
                        "start": body.get("start"),
                        "end": body.get("end"),
                    }
                    return httpx.Response(
                        202,
                        json={
                            "status": f"{action}_started",
                            "channel_id": channel,
                        },
                    )
                if method == "GET":
                    st = self.fetch_state
                    if not st["active"] or st["channel"] != channel:
                        return httpx.Response(
                            200, json={"active": False, "channel_id": channel}
                        )
                    if self.status_error is not None:
                        code, message = self.status_error
                        return httpx.Response(code, json={"error": message})
                    st["polls"] += 1
                    polls = st["polls"]
                    if self.behavior == "success":
                        st["frames"] = polls * 2
                        if polls >= 2:
                            self._finish_fetch(add_recording=True)
                        return httpx.Response(
                            200, json=self._status_payload(channel, action, st)
                        )
                    if self.behavior == "bye_immediate":
                        self._finish_fetch(add_recording=False)
                        return httpx.Response(
                            200,
                            json={
                                "active": False,
                                "kind": action,
                                "channel_id": channel,
                                "camera_id": camera_id,
                                "frames": 0,
                            },
                        )
                    if self.behavior == "bye_zero":
                        if polls >= 2:
                            self._finish_fetch(add_recording=False)
                            return httpx.Response(
                                200,
                                json={
                                    "active": False,
                                    "kind": action,
                                    "channel_id": channel,
                                    "camera_id": camera_id,
                                    "frames": 0,
                                },
                            )
                        return httpx.Response(
                            200, json=self._status_payload(channel, action, st)
                        )
                    if self.behavior == "timeout_zero":
                        return httpx.Response(
                            200, json=self._status_payload(channel, action, st)
                        )
                    if self.behavior == "delayed_success":
                        st["frames"] = polls * 2
                        if polls >= self.delay_polls:
                            self._finish_fetch(add_recording=True)
                        return httpx.Response(
                            200, json=self._status_payload(channel, action, st)
                        )
                    if self.behavior == "frames_no_recording":
                        st["frames"] = 3
                        if polls >= 2:
                            self._finish_fetch(add_recording=False)
                            return httpx.Response(
                                200,
                                json={
                                    "active": False,
                                    "kind": action,
                                    "channel_id": channel,
                                    "camera_id": camera_id,
                                    "frames": 3,
                                },
                            )
                        return httpx.Response(
                            200, json=self._status_payload(channel, action, st)
                        )
                    raise AssertionError(f"unknown behavior: {self.behavior}")
                if method == "DELETE":
                    self.stop_calls.append((action, channel))
                    self.fetch_state["active"] = False
                    return httpx.Response(
                        200,
                        json={
                            "status": "playback_stopped",
                            "channel_id": channel,
                        },
                    )

        if path.startswith("/api/cameras/"):
            return httpx.Response(200, json={"id": path.split("/")[3]})

        if method == "GET" and path == "/api/recordings":
            camera_id = query.get("camera_id", "")
            limit = int(query.get("limit", "20"))
            rows = self.recordings.get(camera_id, [])[:limit]
            return httpx.Response(
                200,
                json={
                    "recordings": rows,
                    "total": len(self.recordings.get(camera_id, [])),
                },
            )
        if path.startswith("/api/recordings/") and path.count("/") == 3:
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
            self.downloads.append(recording_id)
            if self.download_error is not None:
                code, message = self.download_error
                return httpx.Response(code, json={"error": message})
            if any(
                row["id"] == recording_id
                for rows in self.recordings.values()
                for row in rows
            ):
                return httpx.Response(
                    200,
                    content=self.sample_bytes,
                    headers={"content-type": "video/mp4"},
                )
            return httpx.Response(404, json={"error": "recording not found"})

        raise AssertionError(f"unexpected MiBeeNvr request: {method} {request.url}")

    def _status_payload(
        self, channel: str, action: str, st: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "active": bool(self.fetch_state.get("active")),
            "kind": action,
            "channel_id": channel,
            "device_id": DEVICE_ID,
            "camera_id": f"gb-{channel}",
            "start": st.get("start") or "2026-12-28T03:00:00Z",
            "end": st.get("end") or "2026-12-28T03:02:00Z",
            "frames": st.get("frames", 0),
            "last_pts_ticks": 0,
            "started_at": "2026-12-28T03:30:00Z",
            "paused": False,
            "scale": 1.0,
        }


def _make_app(
    tmp_path: Path, sample_video: Path, **extra: Any
) -> tuple[Any, Any, FakeHistoryBackend, FakePersonDetector]:
    defaults: dict[str, Any] = {
        "MIBEENVR_BASE_URL": "http://mibee.nvr.test:19090",
        "MIBEENVR_USERNAME": USERNAME,
        "MIBEENVR_PASSWORD": PASSWORD,
        "MIBEENVR_RECORDING_WAIT_SEC": 1,
        "MIBEENVR_POLL_INTERVAL_SEC": 0.05,
        "MIBEENVR_HISTORY_TIMEOUT_SEC": 5,
        "MIBEENVR_HISTORY_MAX_FETCH_SEC": 120,
    }
    defaults.update(extra)
    settings = build_settings(tmp_path, **defaults)
    backend = FakeHistoryBackend(sample_video.read_bytes())
    http_client = httpx.Client(transport=httpx.MockTransport(backend.handler))
    client = MiBeeNvrClient(
        settings, http_client=http_client, remote_files=backend.remote_files
    )
    detector = FakePersonDetector()
    app = create_app(
        settings,
        detector_factory=lambda opts: detector,
        mibee_client=client,
    )
    return app, settings, backend, detector


def test_history_fetch_without_indexed_records_fails_fast_without_stream(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, detector = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH2}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=10)
        assert task["status"] == "failed"
        error = task["error"]
        assert "没有已保存录像" in error
        assert "未启动设备回放/下载" in error
        assert "导入本地视频" in error
        assert backend.fetch_posts == []
        assert backend.stop_calls == []
        assert backend.downloads == []
        assert detector.calls == 0


def test_history_fetch_stops_stale_active_session_before_starting(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, detector = _make_app(tmp_path, sample_video)
    backend.fetch_state = {
        "active": True,
        "mode": "playback",
        "channel": CH1,
        "frames": 4,
        "polls": 0,
        "start": QUERY_START,
        "end": "2026-12-28T03:00:30Z",
    }
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={
                "start": QUERY_START,
                "end": "2026-12-28T03:00:30Z",
                "mode": "playback",
                "auto_analyze": False,
            },
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "succeeded", task
        assert backend.stop_calls == [("playback", CH1)]
        assert len(backend.fetch_posts) == 1
        assert backend.fetch_state["active"] is False
        warnings = task["result"].get("warnings") or []
        assert any("残留" in item and "已停止" in item for item in warnings), warnings
        assert detector.calls == 0


def test_history_fetch_records_index_error_is_readable_and_redacted(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, _ = _make_app(tmp_path, sample_video)
    backend.record_query_error = (500, f"records boom {PASSWORD} http://leak.test/x")
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=10)
        assert task["status"] == "failed"
        error = task["error"]
        assert "查询 NVR 录像索引失败" in error
        assert "HTTP 500" in error and "records boom" in error
        assert PASSWORD not in error and "leak.test" not in error
        assert backend.fetch_posts == []


QUERY_START = "2026-12-28T03:00:00Z"
QUERY_END = "2026-12-28T03:10:00Z"


def test_records_query_normalization_validation_and_errors(tmp_path: Path, sample_video: Path):
    app, _, backend, _ = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        status = client.get("/api/gb28181/status").json()
        assert status["history_timeout_sec"] == 5
        assert status["history_timeout_margin_sec"] == 30
        assert status["history_timeout_max_sec"] == 1800
        assert status["history_max_fetch_sec"] == 120

        resp = client.get(
            f"/api/gb28181/channels/{CH1}/records",
            params={"start": QUERY_START, "end": QUERY_END},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["channel_id"] == CH1
        assert data["channel_name"] == "成品仓2"
        assert data["start"] == QUERY_START
        assert data["end"] == QUERY_END
        assert data["count"] == 1
        record = data["records"][0]
        assert record == {
            "name": "NVR",
            "start_time": "2026-12-28T03:00:00Z",
            "end_time": "2026-12-28T03:10:00Z",
            "duration_sec": 600.0,
        }
        assert "file_path" not in data["records"][0]
        assert "secret-device-path" not in resp.text
        assert PASSWORD not in resp.text and USERNAME not in resp.text

        # 空录像区间返回 200/count=0，不报错
        empty = client.get(
            f"/api/gb28181/channels/{CH2}/records",
            params={"start": QUERY_START, "end": QUERY_END},
        )
        assert empty.status_code == 200
        assert empty.json()["count"] == 0
        assert empty.json()["records"] == []

        # 参数校验：缺失/无时区/倒序/超过 7 天/非法通道
        bad = client.get(f"/api/gb28181/channels/{CH1}/records")
        assert bad.status_code == 400
        assert "开始时间不能为空" in bad.json()["detail"]
        naive = client.get(
            f"/api/gb28181/channels/{CH1}/records",
            params={"start": "2026-12-28T03:00:00", "end": QUERY_END},
        )
        assert naive.status_code == 400
        assert "时区" in naive.json()["detail"]
        reversed_range = client.get(
            f"/api/gb28181/channels/{CH1}/records",
            params={"start": QUERY_END, "end": QUERY_START},
        )
        assert reversed_range.status_code == 400
        too_long = client.get(
            f"/api/gb28181/channels/{CH1}/records",
            params={"start": "2026-12-01T00:00:00Z", "end": QUERY_END},
        )
        assert too_long.status_code == 400
        assert "7 天" in too_long.json()["detail"]
        assert client.get("/api/gb28181/channels/bad!id/records").status_code == 400

        # 上游错误：502 且脱敏
        backend.record_query_error = (
            500,
            f"records boom {PASSWORD} http://leak.test/records",
        )
        failed = client.get(
            f"/api/gb28181/channels/{CH1}/records",
            params={"start": QUERY_START, "end": QUERY_END},
        )
        assert failed.status_code == 502
        detail = failed.json()["detail"]
        assert "HTTP 500" in detail and "records boom" in detail
        assert PASSWORD not in detail and "leak.test" not in detail


def test_history_fetch_success_clamps_range_imports_and_analyzes(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, detector = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={
                "start": QUERY_START,
                "end": QUERY_END,
                "mode": "playback",
                "auto_analyze": True,
                "frame_fps": 2,
                "max_frames": 20,
                "input_size": 640,
            },
        )
        assert submitted.status_code == 202, submitted.text
        body = submitted.json()
        assert body["task"]["type"] == "gb28181_history"
        assert body["task"]["params"]["fetch_clamped"] is True
        assert body["task"]["params"]["start"] == QUERY_START
        assert body["task"]["params"]["end"] == "2026-12-28T03:02:00Z"

        task = wait_task(client, body["task_id"], timeout=20)
        assert task["status"] == "succeeded", task
        assert task["error"] is None
        result = task["result"]
        assert result["channel_id"] == CH1
        assert result["channel_name"] == "成品仓2"
        assert result["camera_id"] == CAM1
        assert result["mode"] == "playback"
        assert result["requested_start"] == QUERY_START
        assert result["requested_end"] == QUERY_END
        assert result["fetch_start"] == QUERY_START
        assert result["fetch_end"] == "2026-12-28T03:02:00Z"
        assert result["fetch_clamped"] is True
        assert result["frames_seen"] == 4
        assert result["recordings_found"] == 1
        assert result["errors"] == []
        assert "warnings" not in result

        # 向上游请求的区间已按单次上限截断
        assert len(backend.fetch_posts) == 1
        action, channel, payload = backend.fetch_posts[0]
        assert action == "playback" and channel == CH1
        assert payload == {
            "start": "2026-12-28T03:00:00Z",
            "end": "2026-12-28T03:02:00Z",
        }
        assert backend.fetch_state["active"] is False
        assert backend.stop_calls == []
        assert backend.downloads == ["hist-new-1"]
        assert backend.delete_calls == ["hist-new-1"]
        assert "/var/lib/mibee-nvr/hidden-history.mp4" not in backend.remote_files.paths
        assert [row["id"] for row in backend.recordings[CAM1]] == ["old-1"]

        entry = result["videos"][0]
        assert entry["recording_id"] == "hist-new-1"
        assert entry["analysis_id"]
        assert entry["vps_deleted"] is True
        assert entry["vps_delete_error"] is None
        assert entry["summary"]["frames_total"] == 6
        assert entry["summary"]["frames_with_person"] == 6
        assert detector.calls == 6

        video = client.get(f"/api/videos/{entry['video_id']}").json()
        assert video["video"]["source"] == "gb28181"
        ref = video["video"]["source_ref"]
        assert ref["kind"] == "gb28181"
        assert ref["origin"] == "nvr_history"
        assert ref["channel_id"] == CH1
        assert ref["fetch_mode"] == "playback"
        assert ref["requested_end"] == QUERY_END
        assert ref["fetch_end"] == "2026-12-28T03:02:00Z"
        assert ref["fetch_clamped"] is True
        assert ref["frames_seen"] == 4
        assert video["video"]["file_available"] is False
        assert video["video"]["file_url"] is None
        assert not (Path(settings.data_dir) / video["video"]["stored_path"]).is_file()
        assert (Path(settings.data_dir) / video["video"]["thumbnail_path"]).is_file()
        assert PASSWORD not in json.dumps(task, ensure_ascii=False)
        assert PASSWORD not in json.dumps(video, ensure_ascii=False)

        listed = client.get("/api/tasks", params={"type": "gb28181_history"}).json()
        assert [item["id"] for item in listed["items"]] == [body["task_id"]]
        tasks_all = client.get("/api/tasks").json()["items"]
        assert tasks_all[0]["type"] == "gb28181_history"


def test_history_fetch_download_mode_without_auto_analyze(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, settings, backend, detector = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={
                "start": "2026-12-28T03:00:00Z",
                "end": "2026-12-28T03:00:30Z",
                "mode": "download",
                "auto_analyze": False,
            },
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=20)
        assert task["status"] == "succeeded", task
        result = task["result"]
        assert result["mode"] == "download"
        assert result["fetch_clamped"] is False
        assert backend.fetch_posts[0][0] == "download"
        assert backend.fetch_posts[0][2] == {
            "start": "2026-12-28T03:00:00Z",
            "end": "2026-12-28T03:00:30Z",
        }
        entry = result["videos"][0]
        assert entry["analysis_id"] is None
        assert entry["vps_deleted"] is True
        assert backend.delete_calls == ["hist-new-1"]
        assert detector.calls == 0

        video = client.get(f"/api/videos/{entry['video_id']}").json()
        ref = video["video"]["source_ref"]
        assert ref["origin"] == "nvr_history"
        assert ref["fetch_mode"] == "download"
        assert video["video"]["status"] == "imported"
        assert video["video"]["file_available"] is True
        assert (Path(settings.data_dir) / video["video"]["stored_path"]).is_file()
        assert video["latest_analysis"] is None


@pytest.mark.parametrize("behavior", ["bye_zero", "bye_immediate"])
def test_history_fetch_zero_frames_bye_fails_with_fallback(
    tmp_path: Path, sample_video: Path, wait_task, behavior: str
):
    app, _, backend, detector = _make_app(tmp_path, sample_video)
    backend.behavior = behavior
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "failed"
        error = task["error"]
        assert "NVR 历史录像回放失败" in error
        assert "0 帧" in error
        assert "BYE" in error
        assert "导入本地视频" in error
        assert "MiBeeNvr" in error
        assert PASSWORD not in error
        assert backend.fetch_state["active"] is False
        assert backend.downloads == []
        assert detector.calls == 0
        assert client.get("/api/videos").json()["total"] == 0


def test_history_fetch_timeout_zero_frames_stops_and_fails(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, detector = _make_app(
        tmp_path, sample_video, MIBEENVR_HISTORY_TIMEOUT_SEC=1
    )
    backend.behavior = "timeout_zero"
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "failed"
        error = task["error"]
        assert "等待 1 秒后仍为 0 帧" in error
        assert "已停止拉取" in error
        assert "导入本地视频" in error
        assert PASSWORD not in error
        # 超时后必须调用 DELETE 停止上游拉取，避免残留活动流
        assert backend.stop_calls == [("playback", CH1)]
        assert backend.fetch_state["active"] is False
        assert backend.downloads == []
        assert detector.calls == 0
        assert client.get("/api/videos").json()["total"] == 0


def test_resolve_history_timeout_dynamic_cap_and_explicit_override(
    tmp_path: Path,
):
    from datetime import datetime, timezone
    from app.pipeline import resolve_history_timeout_sec

    settings = build_settings(tmp_path)
    start = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
    assert settings.mibeenvr_history_timeout_sec == 0
    assert resolve_history_timeout_sec(
        settings, start, start + timedelta(seconds=60)
    ) == 90.0
    assert resolve_history_timeout_sec(
        settings, start, start + timedelta(seconds=300)
    ) == 330.0
    # 受 max 上限约束，不会无限等待
    assert resolve_history_timeout_sec(
        settings, start, start + timedelta(hours=2)
    ) == 1800.0

    # 显式固定超时兼容旧配置，同样受 max 上限约束
    fixed = build_settings(tmp_path, MIBEENVR_HISTORY_TIMEOUT_SEC=45)
    assert resolve_history_timeout_sec(
        fixed, start, start + timedelta(seconds=60)
    ) == 45.0
    capped = build_settings(
        tmp_path,
        MIBEENVR_HISTORY_TIMEOUT_SEC=0,
        MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC=30,
        MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=120,
    )
    assert resolve_history_timeout_sec(
        capped, start, start + timedelta(seconds=300)
    ) == 120.0

    with pytest.raises(Exception):
        build_settings(tmp_path, MIBEENVR_HISTORY_TIMEOUT_SEC=-1)
    with pytest.raises(Exception):
        build_settings(tmp_path, MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=0)


def test_history_fetch_auto_timeout_waits_for_delayed_stream_and_reports_timeout(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, _ = _make_app(
        tmp_path,
        sample_video,
        MIBEENVR_HISTORY_TIMEOUT_SEC=0,
        MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC=1,
        MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=60,
        MIBEENVR_POLL_INTERVAL_SEC=0.05,
    )
    backend.behavior = "delayed_success"
    backend.delay_polls = 20
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={
                "start": QUERY_START,
                "end": "2026-12-28T03:00:02Z",
                "auto_analyze": False,
            },
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "succeeded", task
        # 2 秒窗口 + 1 秒余量 = 3 秒动态超时（旧固定 1 秒会截断/失败）
        assert task["result"]["timeout_sec"] == 3.0
        assert backend.stop_calls == []
        entry = task["result"]["videos"][0]
        assert entry["vps_deleted"] is True
        assert [row["id"] for row in backend.recordings[f"gb-{CH1}"]] == ["old-1"]


def test_history_fetch_auto_timeout_capped_and_cleans_up_on_zero_frames(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, detector = _make_app(
        tmp_path,
        sample_video,
        MIBEENVR_HISTORY_TIMEOUT_SEC=0,
        MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC=30,
        MIBEENVR_HISTORY_TIMEOUT_MAX_SEC=1,
        MIBEENVR_POLL_INTERVAL_SEC=0.05,
    )
    backend.behavior = "timeout_zero"
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "failed"
        assert "等待 1 秒后仍为 0 帧" in task["error"]
        assert backend.stop_calls == [("playback", CH1)]
        assert backend.fetch_state["active"] is False
        assert backend.downloads == []
        assert detector.calls == 0


def test_history_fetch_frames_but_no_recording_fails(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, detector = _make_app(
        tmp_path, sample_video, MIBEENVR_RECORDING_WAIT_SEC=1
    )
    backend.behavior = "frames_no_recording"
    with TestClient(app) as client:
        submitted = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert submitted.status_code == 202, submitted.text
        task = wait_task(client, submitted.json()["task_id"], timeout=15)
        assert task["status"] == "failed"
        error = task["error"]
        assert "观测到 3 帧" in error
        assert "未在 MiBeeNvr 录制列表中发现新的可下载片段" in error
        assert "导入本地视频" in error
        assert PASSWORD not in error
        assert backend.fetch_state["active"] is False
        assert backend.downloads == []
        assert detector.calls == 0


def test_history_fetch_upstream_errors_are_readable_and_redacted(
    tmp_path: Path, sample_video: Path, wait_task
):
    app, _, backend, detector = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        # 启动拉取失败（上游 502）
        backend.start_error = (502, f"device rejected {PASSWORD} http://leak.test/x")
        started = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert started.status_code == 202
        task = wait_task(client, started.json()["task_id"], timeout=15)
        assert task["status"] == "failed"
        error = task["error"]
        assert "启动 NVR 历史录像回放失败" in error
        assert "HTTP 502" in error and "device rejected" in error
        assert "导入本地视频" in error
        assert PASSWORD not in error and "leak.test" not in error
        backend.start_error = None

        # 状态查询失败：错误脱敏，且仍会尝试 DELETE 清理
        backend.status_error = (500, f"status boom {PASSWORD}")
        started2 = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        task2 = wait_task(client, started2.json()["task_id"], timeout=15)
        assert task2["status"] == "failed"
        error2 = task2["error"]
        assert "查询 NVR 历史录像回放状态失败" in error2
        assert "HTTP 500" in error2 and "status boom" in error2
        assert "导入本地视频" in error2
        assert PASSWORD not in error2
        assert backend.stop_calls == [("playback", CH1)]
        assert backend.fetch_state["active"] is False
        assert detector.calls == 0
        backend.status_error = None

        # 下载阶段失败：任务失败且不登记视频
        backend.download_error = (500, f"download boom {PASSWORD}")
        backend.behavior = "success"
        started3 = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        task3 = wait_task(client, started3.json()["task_id"], timeout=15)
        assert task3["status"] == "failed"
        assert "下载/导入录制片段失败" in task3["error"]
        assert "HTTP 500" in task3["error"]
        assert PASSWORD not in task3["error"]
        assert client.get("/api/videos").json()["total"] == 0


def test_history_fetch_validation_and_unconfigured_endpoints(
    tmp_path: Path, sample_video: Path
):
    app, _, _, _ = _make_app(tmp_path, sample_video)
    with TestClient(app) as client:
        bad_requests = [
            ({}, "开始时间不能为空"),
            ({"start": QUERY_START}, "结束时间不能为空"),
            ({"start": "2026-12-28 03:00:00", "end": QUERY_END}, "RFC3339"),
            ({"start": QUERY_END, "end": QUERY_START}, "结束时间必须晚于开始时间"),
            (
                {"start": "2026-12-01T00:00:00Z", "end": QUERY_END},
                "不能超过 7 天",
            ),
            (
                {"start": QUERY_START, "end": "2026-12-28T03:00:30Z", "mode": "bad"},
                "playback",
            ),
        ]
        for payload, expected in bad_requests:
            resp = client.post(
                f"/api/gb28181/channels/{CH1}/records/fetch", json=payload
            )
            assert resp.status_code == 400, (payload, resp.text)
            assert expected in resp.json()["detail"]
        assert (
            client.post(
                "/api/gb28181/channels/bad!id/records/fetch",
                json={"start": QUERY_START, "end": QUERY_END},
            ).status_code
            == 400
        )

    # 未配置凭据：两个新接口都返回 503，不含凭据要求以外的信息
    settings = build_settings(tmp_path)
    unconfigured = create_app(settings)
    with TestClient(unconfigured) as client:
        records = client.get(
            f"/api/gb28181/channels/{CH1}/records",
            params={"start": QUERY_START, "end": QUERY_END},
        )
        assert records.status_code == 503
        assert "未配置 MiBeeNvr" in records.json()["detail"]
        fetch = client.post(
            f"/api/gb28181/channels/{CH1}/records/fetch",
            json={"start": QUERY_START, "end": "2026-12-28T03:00:30Z"},
        )
        assert fetch.status_code == 503
        assert "未配置 MiBeeNvr" in fetch.json()["detail"]
        assert PASSWORD not in fetch.text
