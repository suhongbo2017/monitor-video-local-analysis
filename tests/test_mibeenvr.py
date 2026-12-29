from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from app.config import ConfigError
from app.mibeenvr import (
    MiBeeNvrApiError,
    MiBeeNvrClient,
    MiBeeNvrError,
    MiBeeNvrNotConfiguredError,
    validate_identifier,
)
from conftest import build_settings

USERNAME = "unit-admin"
PASSWORD = "unit-secret-9f3a"


def _configured(tmp_path: Path, **extra: Any):
    defaults = {
        "MIBEENVR_BASE_URL": "http://mibee.test:19090",
        "MIBEENVR_USERNAME": USERNAME,
        "MIBEENVR_PASSWORD": PASSWORD,
    }
    defaults.update(extra)
    return build_settings(tmp_path, **defaults)


def _client(tmp_path: Path, handler: Callable[[httpx.Request], httpx.Response], **extra: Any):
    settings = _configured(tmp_path, **extra)
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    return MiBeeNvrClient(settings, http_client=http_client)


def _expected_auth() -> str:
    token = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
    return f"Basic {token}"


def test_config_defaults_validation_and_secret_repr(tmp_path: Path):
    settings = build_settings(tmp_path)
    assert settings.mibeenvr_base_url == "http://127.0.0.1:19090"
    assert settings.gb28181_configured is False
    assert settings.missing_gb28181_env() == ["MIBEENVR_USERNAME", "MIBEENVR_PASSWORD"]
    assert settings.mibeenvr_record_seconds == 30
    assert settings.mibeenvr_max_record_seconds == 300

    configured = _configured(tmp_path)
    assert configured.gb28181_configured is True
    assert configured.missing_gb28181_env() == []
    text = repr(configured)
    assert USERNAME not in text
    assert PASSWORD not in text

    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_BASE_URL="192.168.1.10:19090")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_BASE_URL="http://user:pass@127.0.0.1:19090")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_RECORD_SECONDS=301, MIBEENVR_MAX_RECORD_SECONDS=300)
    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_POLL_INTERVAL_SEC=0)


def test_devices_channels_camera_and_recording_gate(tmp_path: Path):
    calls: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, str(request.url.query)))
        assert request.headers.get("authorization") == _expected_auth()
        if request.url.path == "/api/gb28181/devices":
            return httpx.Response(
                200,
                json=[
                    {
                        "ID": "34020000001180000001",
                        "Name": "GB-Device",
                        "Status": "online",
                        "Manufacturer": "Dahua",
                        "Model": "DH-808",
                        "LastKeepalive": "2026-12-28T02:51:27Z",
                    }
                ],
            )
        if request.url.path == "/api/gb28181/devices/34020000001180000001/channels":
            return httpx.Response(
                200,
                json=[
                    {
                        "ID": "34020000001310000001",
                        "DeviceID": "34020000001180000001",
                        "Name": "成品仓2",
                        "Status": "idle",
                        "CameraID": "gb-34020000001310000001",
                        "PTZType": 0,
                    },
                    {
                        "ID": "34020000001310000002",
                        "DeviceID": "34020000001180000001",
                        "Name": "3F仓库",
                        "Status": "idle",
                        "PTZType": 1,
                    },
                ],
            )
        if request.url.path == "/api/cameras/gb-34020000001310000001":
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "id": "gb-34020000001310000001",
                        "recording_enabled": False,
                        "encoding": "h265",
                    },
                )
            assert request.method == "PUT"
            assert json.loads(request.content) == {"recording_enabled": True}
            return httpx.Response(200, json={"id": "gb-34020000001310000001", "recording_enabled": True})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    client = _client(tmp_path, handler)
    devices = client.list_devices()
    assert devices == [
        {
            "id": "34020000001180000001",
            "name": "GB-Device",
            "status": "online",
            "manufacturer": "Dahua",
            "model": "DH-808",
            "last_keepalive": "2026-12-28T02:51:27Z",
        }
    ]
    channels = client.list_channels("34020000001180000001")
    assert [c["id"] for c in channels] == [
        "34020000001310000001",
        "34020000001310000002",
    ]
    assert channels[0]["camera_id"] == "gb-34020000001310000001"
    assert channels[1]["camera_id"] == "gb-34020000001310000002"
    assert channels[1]["ptz_type"] == 1

    channel = client.get_channel("34020000001310000002")
    assert channel is not None
    assert channel["name"] == "3F仓库"
    assert channel["device_name"] == "GB-Device"
    assert client.get_channel("99999999999999999999") is None

    camera = client.get_camera("gb-34020000001310000001")
    assert camera["recording_enabled"] is False
    assert client.set_recording_enabled("gb-34020000001310000001", True)["recording_enabled"] is True
    assert calls[-1][0:2] == ("PUT", "/api/cameras/gb-34020000001310000001")


def test_invite_bye_recordings_and_download(tmp_path: Path):
    seen: list[tuple[str, str, dict[str, str]]] = []
    file_bytes = b"fake-mp4-bytes" * 100

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.method,
                request.url.path,
                dict(request.url.params),
            )
        )
        if request.url.path.endswith("/invite"):
            return httpx.Response(
                202,
                json={
                    "status": "invite_sent",
                    "device_id": "34020000001180000001",
                    "channel_id": "34020000001310000001",
                },
            )
        if request.url.path.endswith("/bye"):
            return httpx.Response(200, json={"status": "bye_sent", "channel_id": "34020000001310000001"})
        if request.url.path == "/api/recordings":
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "recordings": [
                        {
                            "id": "1798420113658897992",
                            "camera_id": "gb-34020000001310000001",
                            "started_at": "2026-12-28T01:07:56.497Z",
                            "ended_at": "2026-12-28T01:08:43.543Z",
                            "duration": 47.045833994,
                            "file_size": 4849531,
                            "format": "h265",
                            "merge_status": "merged",
                            "file_path": "/var/lib/mibee-nvr/secret.mp4",
                        }
                    ],
                },
            )
        if request.url.path == "/api/recordings/1798420113658897992/download":
            return httpx.Response(
                200,
                content=file_bytes,
                headers={"content-type": "video/mp4"},
            )
        raise AssertionError(f"unexpected {request.method} {request.url}")

    client = _client(tmp_path, handler)
    invited = client.invite_channel("34020000001310000001")
    assert invited == {
        "status": "invite_sent",
        "device_id": "34020000001180000001",
        "channel_id": "34020000001310000001",
    }
    bye = client.bye_channel("34020000001310000001")
    assert bye == {"status": "bye_sent", "channel_id": "34020000001310000001"}

    listing = client.list_recordings("gb-34020000001310000001", limit=5)
    assert listing["total"] == 2
    assert len(listing["recordings"]) == 1
    record = listing["recordings"][0]
    assert record["id"] == "1798420113658897992"
    assert record["duration"] == 47.046
    assert record["file_size"] == 4849531
    assert "file_path" not in record
    assert seen[-1][2] == {"camera_id": "gb-34020000001310000001", "limit": "5"}

    dest = tmp_path / "out" / "clip.mp4"
    result = client.download_recording("1798420113658897992", dest)
    assert result == dest
    assert dest.read_bytes() == file_bytes
    assert not dest.with_name(dest.name + ".part").exists()
    assert seen[-1][0:2] == (
        "GET",
        "/api/recordings/1798420113658897992/download",
    )

    for bad in ("", "../a", "a/b", "a" * 65):
        with pytest.raises(ValueError):
            validate_identifier(bad, "通道 ID")
    with pytest.raises(ValueError):
        client.invite_channel("bad/id")


def test_unconfigured_client_raises_without_http(tmp_path: Path):
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        raise AssertionError("unexpected HTTP")

    settings = build_settings(tmp_path, MIBEENVR_USERNAME="", MIBEENVR_PASSWORD="")
    client = MiBeeNvrClient(
        settings, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert client.configured is False
    assert client.missing_environment() == ["MIBEENVR_USERNAME", "MIBEENVR_PASSWORD"]
    with pytest.raises(MiBeeNvrNotConfiguredError) as exc_info:
        client.list_devices()
    assert "未配置 MiBeeNvr" in str(exc_info.value)
    assert "MIBEENVR_USERNAME" in str(exc_info.value)
    with pytest.raises(MiBeeNvrNotConfiguredError):
        client.download_recording("123", tmp_path / "x.mp4")
    assert called is False


def test_error_mapping_redacts_credentials_and_never_logs_header(tmp_path: Path):
    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": f"bad credentials {PASSWORD}"})

    client = _client(tmp_path, unauthorized)
    with pytest.raises(MiBeeNvrApiError) as exc_info:
        client.invite_channel("34020000001310000001")
    message = str(exc_info.value)
    assert "鉴权失败" in message
    assert PASSWORD not in message
    assert USERNAME not in message
    assert exc_info.value.status_code == 401

    def conflict(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "error": f"device offline Authorization: Basic {_expected_auth()} {PASSWORD} http://leak.test/x"
            },
        )

    client = _client(tmp_path, conflict)
    with pytest.raises(MiBeeNvrApiError) as exc_info:
        client.invite_channel("34020000001310000001")
    message = str(exc_info.value)
    assert "HTTP 409" in message
    assert "device offline" in message
    assert PASSWORD not in message
    assert "Basic " not in message
    assert "leak.test" not in message

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    client = _client(tmp_path, timeout)
    with pytest.raises(MiBeeNvrError) as exc_info:
        client.list_devices()
    assert "超时" in str(exc_info.value)
    assert PASSWORD not in str(exc_info.value)

    def empty_download(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    client = _client(tmp_path, empty_download)
    dest = tmp_path / "empty.mp4"
    with pytest.raises(MiBeeNvrError) as exc_info:
        client.download_recording("123", dest)
    assert "空文件" in str(exc_info.value)
    assert not dest.exists()
    assert not dest.with_name(dest.name + ".part").exists()

    def failed_download(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": f"not found {PASSWORD}"})

    client = _client(tmp_path, failed_download)
    with pytest.raises(MiBeeNvrApiError) as exc_info:
        client.download_recording("123", dest)
    assert exc_info.value.status_code == 404
    assert PASSWORD not in str(exc_info.value)
    assert not dest.exists()


def test_delete_recording_deferred_remote_verification_batch(tmp_path: Path):
    from conftest import FakeRemoteFiles

    paths = {
        "rec-1": "/var/lib/mibee-nvr/gb-x/202612/28/09/clip-1.mp4",
        "rec-2": "/var/lib/mibee-nvr/gb-x/202612/28/09/clip-2.mp4",
    }
    deleted: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        rec_id = request.url.path.rstrip("/").split("/")[-1]
        if request.method == "GET":
            if rec_id in deleted:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(
                200, json={"id": rec_id, "file_path": paths[rec_id], "merge_path": ""}
            )
        if request.method == "DELETE":
            deleted.add(rec_id)
            return httpx.Response(200, json={"status": "deleted"})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    remote_files = FakeRemoteFiles(list(paths.values()))
    client = _client(tmp_path, handler)
    client._remote_files = remote_files
    deferred: list[str] = []
    for rec_id in paths:
        result = client.delete_recording(rec_id, verify_remote_files=False)
        assert result["verified"] is True
        assert result["remote_paths"] == [paths[rec_id]]
        # 延后复核：API 删除成功但尚未执行 SSH 检查
        assert paths[rec_id] in remote_files.paths
        deferred.extend(result["remote_paths"])
    summary = client.verify_remote_files_deleted(deferred)
    assert summary == {"remote_files_checked": 2, "remote_removed_via_ssh": 2}
    assert remote_files.remove_calls == list(paths.values())
    assert remote_files.paths == set()


def test_delete_recording_api_verification_and_ssh_fallback(tmp_path: Path):
    from conftest import FakeRemoteFiles

    recording_id = "1798420113658897992"
    remote_path = "/var/lib/mibee-nvr/gb-x/202612/28/09/clip.mp4"
    state = {
        "exists": True,
        "file_exists": True,
        "delete_error": None,
        "api_unavailable": False,
        "delete_keeps_file": False,
        "calls": [],
    }
    remote_files = FakeRemoteFiles([remote_path])

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append((request.method, request.url.path))
        path = request.url.path
        if request.method == "GET" and path == f"/api/recordings/{recording_id}":
            if state["exists"]:
                return httpx.Response(
                    200,
                    json={
                        "id": recording_id,
                        "file_path": remote_path,
                        "merge_path": "",
                    },
                )
            return httpx.Response(404, json={"error": "recording not found"})
        if request.method == "DELETE" and path == f"/api/recordings/{recording_id}":
            if state["api_unavailable"]:
                return httpx.Response(405, json={"error": "method not allowed"})
            if state["delete_error"] is not None:
                code, message = state["delete_error"]
                return httpx.Response(code, json={"error": message})
            if not state["exists"]:
                return httpx.Response(404, json={"error": "recording not found"})
            state["exists"] = False
            if not state["delete_keeps_file"]:
                remote_files.paths.discard(remote_path)
            return httpx.Response(200, json={"status": "deleted"})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    client = _client(tmp_path, handler)
    # 1) 正常删除：API 返回 deleted，复核记录 404，SSH 确认文件已消失
    client._remote_files = remote_files
    result = client.delete_recording(recording_id)
    assert result["status"] == "deleted"
    assert result["verified"] is True
    assert result["remote_files_checked"] == 1
    assert result["remote_removed_via_ssh"] == 0
    assert state["exists"] is False
    assert remote_path not in remote_files.paths
    assert ("DELETE", f"/api/recordings/{recording_id}") in state["calls"]

    # 2) API 删除留下磁盘文件：通过 SSH 兜底删除并复核
    state.update({"exists": True, "delete_keeps_file": True})
    state["calls"].clear()
    remote_files.paths.add(remote_path)
    result = client.delete_recording(recording_id)
    assert result["remote_removed_via_ssh"] == 1
    assert remote_files.remove_calls == [remote_path]
    assert remote_path not in remote_files.paths

    # 3) API 删除失败：明确抛错且不静默成功
    state.update({"exists": True, "delete_error": (500, f"boom {PASSWORD} http://leak.test/x")})
    with pytest.raises(MiBeeNvrError) as exc_info:
        client.delete_recording(recording_id)
    message = str(exc_info.value)
    assert "删除 MiBeeNvr 录像" in message and "HTTP 500" in message
    assert PASSWORD not in message and "leak.test" not in message

    # 4) SSH 校验/兜底删除失败也要明确报错
    state.update({"exists": True, "delete_error": None, "delete_keeps_file": False})
    remote_files.paths.add(remote_path)
    remote_files.remove_errors.append("ssh failed")
    # API 返回成功但文件仍在 -> 尝试 SSH remove 失败
    state["delete_keeps_file"] = True
    with pytest.raises(MiBeeNvrError) as exc_info:
        client.delete_recording(recording_id)
    assert "确认 VPS 文件不存在失败" in str(exc_info.value)

    # 5) API 不可用（405）时使用 SSH 删除并复核
    remote_files.remove_errors.clear()
    state.update(
        {
            "exists": True,
            "api_unavailable": True,
            "delete_keeps_file": False,
        }
    )
    remote_files.paths.add(remote_path)
    result = client.delete_recording(recording_id)
    assert result["status"] == "deleted_via_ssh"
    assert result["remote_removed_via_ssh"] == 1
    assert remote_path not in remote_files.paths
