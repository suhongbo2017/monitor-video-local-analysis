from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError, Settings
from app.db import Database
from app.main import create_app
from app.nvr import (
    NvrNotConfiguredError,
    NvrPullError,
    build_dahua_playback_url,
    download_nvr_clip,
    parse_nvr_time_range,
)
from app.pipeline import normalize_nvr_pull_options
from app.redact import redact_text
from conftest import build_settings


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


def _configured(tmp_path: Path, **extra: Any) -> Settings:
    return build_settings(
        tmp_path,
        NVR_HOST="10.10.0.20",
        NVR_USERNAME="admin",
        NVR_PASSWORD="NvrSecret@123",
        **extra,
    )


def _install_fake_popen(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int = 0,
    stderr: bytes = b"",
    write_dest: bool = True,
    timeout: bool = False,
):
    calls: dict[str, Any] = {"cmds": [], "kwargs": [], "killed": False, "timeouts": []}

    class FakeProc:
        def __init__(self, cmd: list[str]):
            self.cmd = cmd
            self.returncode = returncode
            self._done = False

        def communicate(self, input=None, timeout=None):
            calls["timeouts"].append(timeout)
            if timeout is not None and _fake_timeout_flag(self):
                raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=timeout)
            if write_dest:
                Path(self.cmd[-1]).write_bytes(b"fake-mkv-data")
            self._done = True
            return (b"", stderr)

        def poll(self):
            if not self._done:
                return None
            return self.returncode

        def kill(self):
            calls["killed"] = True
            self.returncode = -9
            self._done = True

    timeout_flag = {"value": timeout}

    def _fake_timeout_flag(_proc) -> bool:
        return timeout_flag["value"]

    def fake_popen(cmd, **kwargs):
        calls["cmds"].append(list(cmd))
        calls["kwargs"].append(kwargs)
        return FakeProc(list(cmd))

    monkeypatch.setattr("app.nvr.subprocess.Popen", fake_popen)
    return calls


def test_nvr_config_defaults_validation_and_env_loading(tmp_path: Path):
    settings = build_settings(tmp_path)
    assert settings.nvr_configured is False
    assert settings.missing_nvr_env() == ["NVR_HOST", "NVR_USERNAME", "NVR_PASSWORD"]
    assert settings.nvr_http_port == 80
    assert settings.nvr_rtsp_port == 554
    assert settings.nvr_default_channel == 1
    assert settings.nvr_timeout_sec == 30
    assert settings.nvr_max_clip_minutes == 30
    with pytest.raises(NvrNotConfiguredError) as exc_info:
        build_dahua_playback_url(
            settings,
            channel=1,
            begin=datetime(2026, 12, 26, 13, 0, 0),
            end=datetime(2026, 12, 26, 13, 0, 20),
        )
    assert "NVR_HOST / NVR_USERNAME / NVR_PASSWORD" in str(exc_info.value)

    partial = build_settings(tmp_path, NVR_HOST="10.10.0.20", NVR_USERNAME="admin")
    assert partial.missing_nvr_env() == ["NVR_PASSWORD"]
    assert partial.nvr_configured is False

    password = "VerySecret@Passw0rd"
    configured = build_settings(
        tmp_path,
        NVR_HOST="192.168.16.1",
        NVR_USERNAME="admin",
        NVR_PASSWORD=password,
        NVR_HTTP_PORT=8080,
        NVR_RTSP_PORT=1554,
        NVR_DEFAULT_CHANNEL=3,
        NVR_TIMEOUT_SEC=12,
        NVR_MAX_CLIP_MINUTES=15,
    )
    assert configured.nvr_configured is True
    assert configured.missing_nvr_env() == []
    assert configured.nvr_http_port == 8080
    assert configured.nvr_rtsp_port == 1554
    assert configured.nvr_default_channel == 3
    assert configured.nvr_timeout_sec == 12
    assert configured.nvr_max_clip_minutes == 15
    assert password not in repr(configured)

    bad_overrides = [
        {"NVR_HOST": "rtsp://10.10.0.20"},
        {"NVR_HOST": "10.10.0.20/cam"},
        {"NVR_HTTP_PORT": 0},
        {"NVR_HTTP_PORT": 70000},
        {"NVR_RTSP_PORT": 0},
        {"NVR_RTSP_PORT": "abc"},
        {"NVR_DEFAULT_CHANNEL": 0},
        {"NVR_TIMEOUT_SEC": 0},
        {"NVR_MAX_CLIP_MINUTES": 0},
    ]
    for overrides in bad_overrides:
        with pytest.raises(ConfigError):
            build_settings(tmp_path, **overrides)

    with pytest.raises(ConfigError) as host_exc:
        build_settings(tmp_path, NVR_HOST="rtsp://admin:leak-me@10.10.0.20")
    assert "leak-me" not in str(host_exc.value)

    env_file = tmp_path / "nvr.env"
    env_file.write_text(
        "NVR_HOST=10.10.0.20\n"
        "NVR_USERNAME=admin\n"
        "NVR_PASSWORD=from-dotenv-file\n"
        "NVR_HTTP_PORT=8081\n"
        "NVR_RTSP_PORT=1555\n",
        encoding="utf-8",
    )
    from_file = Settings.from_env(project_root=tmp_path, env_file=env_file)
    assert from_file.nvr_configured is True
    assert from_file.nvr_host == "10.10.0.20"
    assert from_file.nvr_password == "from-dotenv-file"
    assert from_file.nvr_http_port == 8081
    assert from_file.nvr_rtsp_port == 1555


def test_build_dahua_playback_url_encodes_credentials_and_time(tmp_path: Path):
    password = "p@ss:w/rd#?&%"
    settings = build_settings(
        tmp_path,
        NVR_HOST="10.10.0.20",
        NVR_USERNAME="admin user",
        NVR_PASSWORD=password,
        NVR_HTTP_PORT=8080,
        NVR_RTSP_PORT=1554,
    )
    url = build_dahua_playback_url(
        settings,
        channel=3,
        begin=datetime(2026, 12, 26, 13, 0, 0),
        end=datetime(2026, 12, 26, 13, 20, 5),
    )
    assert url == (
        f"rtsp://admin%20user:{quote(password, safe='')}@10.10.0.20:1554"
        "/cam/playback?channel=3&subtype=0"
        "&starttime=2026_12_26_13_00_00&endtime=2026_12_26_13_20_05"
    )
    assert quote(password, safe="") == "p%40ss%3Aw%2Frd%23%3F%26%25"

    direct = build_settings(
        tmp_path,
        NVR_HOST="192.168.16.1",
        NVR_USERNAME="admin",
        NVR_PASSWORD="abc",
    )
    direct_url = build_dahua_playback_url(
        direct,
        channel=1,
        begin=datetime(2026, 12, 26, 0, 0, 1),
        end=datetime(2026, 12, 26, 0, 0, 2),
    )
    assert direct_url == (
        "rtsp://admin:abc@192.168.16.1:554/cam/playback?channel=1&subtype=0"
        "&starttime=2026_12_26_00_00_01&endtime=2026_12_26_00_00_02"
    )

    ipv6 = build_settings(
        tmp_path,
        NVR_HOST="fd7a:115c:a1e0::20",
        NVR_USERNAME="admin",
        NVR_PASSWORD="abc",
    )
    ipv6_url = build_dahua_playback_url(
        ipv6,
        channel=2,
        begin=datetime(2026, 12, 26, 0, 0, 1),
        end=datetime(2026, 12, 26, 0, 0, 2),
    )
    assert "@[fd7a:115c:a1e0::20]:554/" in ipv6_url

    with pytest.raises(ValueError):
        build_dahua_playback_url(
            direct,
            channel=0,
            begin=datetime(2026, 12, 26, 0, 0, 1),
            end=datetime(2026, 12, 26, 0, 0, 2),
        )
    with pytest.raises(ValueError):
        build_dahua_playback_url(
            direct,
            channel=1,
            begin=datetime(2026, 12, 26, 0, 0, 2),
            end=datetime(2026, 12, 26, 0, 0, 1),
        )


def test_normalize_nvr_pull_options_and_span_validation(tmp_path: Path):
    settings = build_settings(tmp_path, NVR_DEFAULT_CHANNEL=2, NVR_MAX_CLIP_MINUTES=30)

    normalized = normalize_nvr_pull_options(
        settings,
        {
            "begin_time": "2026-12-26T13:00:00",
            "end_time": "2026-12-26 13:30:00",
            "frame_fps": 2,
            "confidence_threshold": 0.5,
            "max_frames": 10,
        },
    )
    assert normalized == {
        "channel": 2,
        "begin_time": "2026-12-26 13:00:00",
        "end_time": "2026-12-26 13:30:00",
        "auto_analyze": True,
        "analysis_options": {
            "frame_fps": 2.0,
            "confidence_threshold": 0.5,
            "iou_threshold": 0.45,
            "max_frames": 10,
            "input_size": 640,
        },
    }

    no_analysis = normalize_nvr_pull_options(
        settings,
        {
            "channel": "3",
            "begin_time": "2026-12-26 13:00:00",
            "end_time": "2026-12-26 13:05:00",
            "auto_analyze": False,
        },
    )
    assert no_analysis["channel"] == 3
    assert no_analysis["auto_analyze"] is False
    assert no_analysis["analysis_options"] is None

    begin_dt, end_dt = parse_nvr_time_range(
        settings, "2026-12-26 13:00:00", "2026-12-26 13:30:00"
    )
    assert (end_dt - begin_dt).total_seconds() == 1800

    bad_payloads = [
        {"channel": 0, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": -1, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": 257, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": "abc", "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": 1.5, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": True, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": 1, "end_time": "2026-12-26 13:01:00"},
        {"channel": 1, "begin_time": "2026-12-26 13:00:00"},
        {"channel": 1, "begin_time": "2026-12-26 13:01:00", "end_time": "2026-12-26 13:00:00"},
        {"channel": 1, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:31:00"},
        {"channel": 1, "begin_time": "2026-12-26T13:00:00+08:00", "end_time": "2026-12-26 13:01:00"},
        {"channel": 1, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00", "auto_analyze": "maybe"},
        {"channel": 1, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:01:00", "frame_fps": 0},
    ]
    for payload in bad_payloads:
        with pytest.raises(ValueError):
            normalize_nvr_pull_options(settings, payload)


def test_redaction_removes_rtsp_credentials_and_short_secrets():
    password = "p@ss:word"
    url = (
        "rtsp://admin:p%40ss%3Aword@10.10.0.20:554/cam/playback"
        "?channel=1&subtype=0&starttime=2026_12_26_13_00_00"
    )
    text = redact_text(f"failed to open {url} with raw {password}", secrets=(password,))
    assert "rtsp://<redacted>" in text
    assert "10.10.0.20" not in text
    assert "admin" not in text
    assert "p@ss" not in text and "p%40ss" not in text
    assert redact_text("url https://example.com/x?token=abc") == "url https://<redacted>"
    assert redact_text("pw=x", secrets=("x",)) == "pw=<redacted>"


def test_download_nvr_clip_builds_rtsp_tcp_command_and_writes_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls = _install_fake_popen(monkeypatch)
    url = (
        "rtsp://admin:secret@10.10.0.20:554/cam/playback"
        "?channel=1&subtype=0&starttime=2026_12_26_13_00_00&endtime=2026_12_26_13_00_20"
    )
    dest = tmp_path / "data" / "videos" / "nvr_test.mkv"
    result = download_nvr_clip(
        url,
        dest,
        "ffmpeg-custom",
        timeout_sec=5,
        clip_seconds=20,
        secrets=("secret",),
    )
    assert result == dest
    assert dest.read_bytes() == b"fake-mkv-data"
    assert len(calls["cmds"]) == 1
    cmd = calls["cmds"][0]
    assert cmd[0] == "ffmpeg-custom"
    assert "-y" in cmd and "-nostdin" in cmd
    assert cmd[cmd.index("-rtsp_transport") + 1] == "tcp"
    assert cmd.index("-rtsp_transport") < cmd.index("-i")
    assert cmd[cmd.index("-i") + 1] == url
    assert cmd[cmd.index("-rw_timeout") + 1] == "5000000"
    assert cmd[cmd.index("-t") + 1] == "20.000"
    assert cmd[-2] == "matroska"
    assert cmd[-1] == str(dest)
    assert calls["kwargs"][0].get("stdout") == subprocess.PIPE
    assert calls["kwargs"][0].get("stderr") == subprocess.PIPE
    assert calls["killed"] is False


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (b"method DESCRIBE failed: 401 Unauthorized", "认证失败"),
        (b"rtsp://admin:secret@10.10.0.20: Connection refused", "无法连接 NVR"),
        (b"Network is unreachable", "无法访问 NVR"),
        (b"Connection timed out", "超时"),
        (b"method DESCRIBE failed: 404 Not Found", "无录像"),
        (b"Connection reset by peer", "中断了回放连接"),
        (
            b"weird ffmpeg failure rtsp://admin:secret@10.10.0.20:554/cam/playback?channel=1 secret",
            "ffmpeg 拉取 NVR 录像失败",
        ),
    ],
)
def test_download_nvr_clip_failure_mapping_redacts_password(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stderr: bytes,
    expected: str,
):
    _install_fake_popen(monkeypatch, returncode=1, stderr=stderr, write_dest=False)
    url = (
        "rtsp://admin:secret@10.10.0.20:554/cam/playback"
        "?channel=1&subtype=0&starttime=2026_12_26_13_00_00&endtime=2026_12_26_13_00_20"
    )
    dest = tmp_path / "data" / "videos" / "nvr_fail.mkv"
    with pytest.raises(NvrPullError) as exc_info:
        download_nvr_clip(
            url,
            dest,
            "ffmpeg",
            timeout_sec=3,
            clip_seconds=5,
            secrets=("secret",),
        )
    message = str(exc_info.value)
    assert expected in message
    assert "secret" not in message
    assert "rtsp://admin" not in message
    assert "10.10.0.20" not in message
    assert not dest.exists()


def test_download_nvr_clip_timeout_kills_process_and_cleans_dest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls = _install_fake_popen(monkeypatch, timeout=True, write_dest=False)
    dest = tmp_path / "data" / "videos" / "nvr_timeout.mkv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"partial")
    with pytest.raises(NvrPullError) as exc_info:
        download_nvr_clip(
            "rtsp://admin:secret@10.10.0.20:554/cam/playback?channel=1",
            dest,
            "ffmpeg",
            timeout_sec=3,
            clip_seconds=1,
            overall_timeout_sec=4,
            secrets=("secret",),
        )
    message = str(exc_info.value)
    assert "超时" in message and "已终止" in message
    assert calls["killed"] is True
    assert calls["timeouts"][0] == 4
    assert not dest.exists()
    assert "secret" not in message and "rtsp://" not in message


def test_download_nvr_clip_zero_output_and_missing_ffmpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _install_fake_popen(monkeypatch, returncode=0, write_dest=False)
    dest = tmp_path / "data" / "videos" / "nvr_empty.mkv"
    with pytest.raises(NvrPullError) as exc_info:
        download_nvr_clip(
            "rtsp://admin:secret@10.10.0.20:554/cam/playback?channel=1",
            dest,
            "ffmpeg",
            timeout_sec=3,
            clip_seconds=5,
        )
    assert "未返回有效录像" in str(exc_info.value)
    assert not dest.exists()

    def missing_popen(*args, **kwargs):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr("app.nvr.subprocess.Popen", missing_popen)
    with pytest.raises(NvrPullError) as missing_exc:
        download_nvr_clip(
            "rtsp://admin:secret@10.10.0.20:554/cam/playback?channel=1",
            dest,
            "ffmpeg",
            timeout_sec=3,
            clip_seconds=5,
        )
    assert "无法启动 ffmpeg" in str(missing_exc.value)
    assert not dest.exists()


def test_nvr_status_unconfigured_and_pull_503(tmp_path: Path):
    settings = build_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        status = client.get("/api/nvr/status")
        assert status.status_code == 200
        body = status.json()
        assert body["configured"] is False
        assert body["host"] == ""
        assert body["http_port"] == 80
        assert body["rtsp_port"] == 554
        assert body["default_channel"] == 1
        assert body["missing"] == ["NVR_HOST", "NVR_USERNAME", "NVR_PASSWORD"]
        assert "未配置 NVR 直连" in body["message"]
        assert "NVR_HOST" in body["message"] and "VPN" in body["message"]
        assert "password" not in {key.lower() for key in body}

        health = client.get("/api/health").json()
        assert health["nvr"]["configured"] is False
        cfg = client.get("/api/config").json()
        assert cfg["nvr"]["configured"] is False
        assert cfg["nvr"]["max_clip_minutes"] == 30
        assert cfg["nvr"]["timeout_sec"] == 30

        pull = client.post(
            "/api/nvr/pull",
            json={
                "channel": 1,
                "begin_time": "2026-12-26 13:00:00",
                "end_time": "2026-12-26 13:00:20",
            },
        )
        assert pull.status_code == 503
        detail = pull.json()["detail"]
        assert "NVR_HOST" in detail and "NVR_PASSWORD" in detail
        assert "VPN" in detail

        index = client.get("/")
        assert "nvrCard" in index.text
        assert "NVR 直连（局域网/VPN，免云带宽）" in index.text
        assert "pullNvr" in index.text and "nvrBanner" in index.text
        assert "nvrResultsLink" in index.text
        assert client.get("/static/app.js").status_code == 200
        assert "NVR 直连" in client.get("/static/app.js").text


def test_nvr_pull_register_analyze_and_redact_password(
    tmp_path: Path,
    sample_video: Path,
    wait_task,
    monkeypatch: pytest.MonkeyPatch,
):
    password = "NvrSecret@123"
    settings = build_settings(
        tmp_path,
        NVR_HOST="10.10.0.20",
        NVR_USERNAME="admin",
        NVR_PASSWORD=password,
        NVR_HTTP_PORT=8080,
        NVR_RTSP_PORT=1554,
        NVR_DEFAULT_CHANNEL=2,
        NVR_TIMEOUT_SEC=12,
        MAX_FRAMES=5,
    )
    calls: list[dict[str, Any]] = []

    def fake_download(
        url,
        dest_path,
        exe,
        *,
        timeout_sec=30,
        clip_seconds,
        overall_timeout_sec=None,
        secrets=(),
    ):
        calls.append(
            {
                "url": url,
                "dest_path": Path(dest_path),
                "exe": exe,
                "timeout_sec": timeout_sec,
                "clip_seconds": clip_seconds,
                "secrets": tuple(secrets),
            }
        )
        assert Path(dest_path).resolve().parent == settings.videos_dir.resolve()
        assert Path(dest_path).name.startswith("nvr_")
        shutil.copyfile(sample_video, dest_path)
        return Path(dest_path)

    monkeypatch.setattr("app.pipeline.download_nvr_clip", fake_download)
    fake_detector = FakePersonDetector()
    app = create_app(settings, detector_factory=lambda opts: fake_detector)

    with TestClient(app) as client:
        status = client.get("/api/nvr/status").json()
        assert status["configured"] is True
        assert status["host"] == "10.10.0.20"
        assert status["http_port"] == 8080
        assert status["rtsp_port"] == 1554
        assert status["default_channel"] == 2
        assert status["missing"] == []
        status_text = json.dumps(status, ensure_ascii=False)
        assert password not in status_text
        assert "NvrSecret" not in status_text
        assert "admin" not in status_text

        submitted = client.post(
            "/api/nvr/pull",
            json={
                "channel": 1,
                "begin_time": "2026-12-26T13:00:00",
                "end_time": "2026-12-26 13:00:20",
                "auto_analyze": True,
                "frame_fps": 2,
                "max_frames": 5,
            },
        )
        assert submitted.status_code == 202, submitted.text
        submitted_body = submitted.json()
        assert submitted_body["status"] in {"queued", "running"}
        assert submitted_body["task"]["type"] == "nvr_pull"
        assert submitted_body["task"]["params"]["channel"] == 1
        assert submitted_body["task"]["params"]["analysis_options"]["max_frames"] == 5

        task = wait_task(client, submitted_body["task_id"], timeout=40)
        assert task["status"] == "succeeded", task
        assert task["type"] == "nvr_pull"
        result = task["result"]
        video_id = result["video_id"]
        assert task["video_id"] == video_id
        assert result["channel"] == 1
        assert result["begin_time"] == "2026-12-26 13:00:00"
        assert result["end_time"] == "2026-12-26 13:00:20"
        assert result["analysis_id"] is not None
        assert result["videos"][0]["video_id"] == video_id
        assert result["videos"][0]["analysis_id"] == result["analysis_id"]
        assert result["videos"][0]["summary"]["frames_total"] == 5
        assert task["message"] == "NVR 直连拉取并人形分析完成"
        assert fake_detector.calls == 5

        assert len(calls) == 1
        call = calls[0]
        assert call["url"] == (
            f"rtsp://admin:{quote(password, safe='')}@10.10.0.20:1554/cam/playback"
            "?channel=1&subtype=0&starttime=2026_12_26_13_00_00"
            "&endtime=2026_12_26_13_00_20"
        )
        assert call["timeout_sec"] == 12
        assert call["clip_seconds"] == 20.0
        assert password in call["secrets"]
        assert quote(password, safe="") in call["secrets"]
        assert call["exe"]

        video_detail = client.get(f"/api/videos/{video_id}").json()
        video = video_detail["video"]
        assert video["source"] == "nvr_direct"
        assert video["original_name"].startswith("nvr_ch1_")
        ref = video["source_ref"]
        assert ref["kind"] == "nvr_direct"
        assert ref["host"] == "10.10.0.20"
        assert ref["rtsp_port"] == 1554
        assert ref["channel"] == 1
        assert ref["begin_time"] == "2026-12-26 13:00:00"
        assert "username" not in ref and "password" not in ref
        assert video_detail["latest_analysis"]["frames_total"] == 5

        results = client.get(f"/api/videos/{video_id}/results")
        assert results.status_code == 200
        assert len(results.json()["frames"]) == 5
        assert results.json()["frames"][0]["person_count"] == 1

        nvr_tasks = client.get("/api/tasks?type=nvr_pull").json()["items"]
        assert len(nvr_tasks) == 1
        assert nvr_tasks[0]["id"] == task["id"]
        assert nvr_tasks[0]["video_id"] == video_id

        # 任务、状态、视频详情、数据库与产物中均不得出现密码
        blobs = [
            json.dumps(task, ensure_ascii=False),
            json.dumps(submitted_body, ensure_ascii=False),
            json.dumps(status, ensure_ascii=False),
            json.dumps(video_detail, ensure_ascii=False),
            json.dumps(client.get("/api/config").json(), ensure_ascii=False),
            json.dumps(client.get("/api/health").json(), ensure_ascii=False),
        ]
        for blob in blobs:
            assert password not in blob
            assert quote(password, safe="") not in blob
        db = Database(settings.db_path)
        with db.connection() as conn:
            for table in ("videos", "tasks", "analyses", "frames", "detections"):
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                dumped = json.dumps(
                    [dict(row) for row in rows], ensure_ascii=False, default=str
                )
                assert password not in dumped
                assert quote(password, safe="") not in dumped


def test_nvr_pull_without_auto_analyze_registers_video_only(
    tmp_path: Path, sample_video: Path, wait_task, monkeypatch: pytest.MonkeyPatch
):
    settings = build_settings(
        tmp_path,
        NVR_HOST="192.168.16.1",
        NVR_USERNAME="admin",
        NVR_PASSWORD="secret-password",
        MAX_FRAMES=5,
    )

    def fake_download(
        url,
        dest_path,
        exe,
        *,
        timeout_sec=30,
        clip_seconds,
        overall_timeout_sec=None,
        secrets=(),
    ):
        assert "@192.168.16.1:554/" in url
        shutil.copyfile(sample_video, dest_path)
        return Path(dest_path)

    def forbidden_detector_factory(options):
        raise AssertionError("auto_analyze=false 不应加载检测器")

    monkeypatch.setattr("app.pipeline.download_nvr_clip", fake_download)
    app = create_app(settings, detector_factory=forbidden_detector_factory)
    with TestClient(app) as client:
        submitted = client.post(
            "/api/nvr/pull",
            json={
                "begin_time": "2026-12-26 13:00:00",
                "end_time": "2026-12-26 13:00:10",
                "auto_analyze": False,
            },
        )
        assert submitted.status_code == 202, submitted.text
        assert submitted.json()["task"]["params"]["channel"] == 1
        task = wait_task(client, submitted.json()["task_id"], timeout=40)
        assert task["status"] == "succeeded", task
        assert task["message"] == "NVR 直连拉取完成（未自动分析）"
        result = task["result"]
        assert result["analysis_id"] is None
        assert result["videos"][0]["analysis_id"] is None
        assert result["video_id"] == task["video_id"]
        video = client.get(f"/api/videos/{task['video_id']}").json()
        assert video["video"]["source"] == "nvr_direct"
        assert video["latest_analysis"] is None
        db = Database(settings.db_path)
        with db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0


def test_nvr_pull_api_validation_errors(tmp_path: Path):
    settings = _configured(tmp_path, NVR_MAX_CLIP_MINUTES=30)
    app = create_app(settings)
    with TestClient(app) as client:
        base = {
            "channel": 1,
            "begin_time": "2026-12-26 13:00:00",
            "end_time": "2026-12-26 13:00:20",
        }
        cases = [
            ({**base, "channel": 0}, "channel"),
            ({**base, "channel": 257}, "channel"),
            ({**base, "channel": "abc"}, "整数"),
            ({**base, "channel": 1.5}, "整数"),
            (
                {**base, "begin_time": "2026-12-26 13:10:00", "end_time": "2026-12-26 13:00:00"},
                "开始时间",
            ),
            (
                {**base, "begin_time": "2026-12-26 13:00:00", "end_time": "2026-12-26 13:31:00"},
                "30 分钟",
            ),
            (
                {**base, "begin_time": "2026-12-26T13:00:00+08:00"},
                "时区",
            ),
            ({**base, "frame_fps": 0}, "帧率"),
        ]
        for payload, expected in cases:
            resp = client.post("/api/nvr/pull", json=payload)
            assert resp.status_code == 400, (payload, resp.text)
            assert expected in resp.json()["detail"]
            assert "NvrSecret" not in resp.text
        assert client.get("/api/tasks?type=nvr_pull").json() == {"items": []}


def test_nvr_pull_failure_redacts_password_and_cleans_files(
    tmp_path: Path, wait_task, monkeypatch: pytest.MonkeyPatch
):
    password = "SuperSecret@999"
    settings = build_settings(
        tmp_path,
        NVR_HOST="10.10.0.20",
        NVR_USERNAME="admin",
        NVR_PASSWORD=password,
    )

    def failing_download(
        url,
        dest_path,
        exe,
        *,
        timeout_sec=30,
        clip_seconds,
        overall_timeout_sec=None,
        secrets=(),
    ):
        Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
        Path(dest_path).write_bytes(b"partial")
        raise NvrPullError(f"ffmpeg 拉取失败：{url} 使用密码 {password}")

    monkeypatch.setattr("app.pipeline.download_nvr_clip", failing_download)
    app = create_app(settings)
    with TestClient(app) as client:
        submitted = client.post(
            "/api/nvr/pull",
            json={
                "channel": 1,
                "begin_time": "2026-12-26 13:00:00",
                "end_time": "2026-12-26 13:00:20",
                "auto_analyze": False,
            },
        )
        assert submitted.status_code == 202
        task = wait_task(client, submitted.json()["task_id"], timeout=30)
        assert task["status"] == "failed"
        error = task["error"]
        assert "ffmpeg 拉取失败" in error
        assert password not in error
        assert "SuperSecret" not in error
        assert quote(password, safe="") not in error
        assert "rtsp://admin" not in error
        assert "10.10.0.20" not in error
        assert "rtsp://<redacted>" in error
        assert client.get("/api/videos").json()["total"] == 0
        assert list(settings.videos_dir.glob("nvr_*.mkv")) == []
