from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402

_ENV_KEYS = (
    "APP_HOST",
    "APP_PORT",
    "AUTH_SESSION_TTL_HOURS",
    "DATA_DIR",
    "IMPORT_ALLOWED_ROOTS",
    "FRAME_FPS",
    "FRAME_MAX_WIDTH",
    "MAX_FRAMES",
    "CONFIDENCE_THRESHOLD",
    "IOU_THRESHOLD",
    "MODEL_INPUT_SIZE",
    "MAX_UPLOAD_MB",
    "FFMPEG_EXTRACT_TIMEOUT_SEC",
    "TASK_WORKERS",
    "VIDEO_STORAGE_MAX_MB",
    "MODEL_DIR",
    "MODEL_PATH",
    "MODEL_URL",
    "MODEL_SHA256",
    "AUTO_DOWNLOAD_MODEL",
    "ORT_INTRA_OP_THREADS",
    "FFMPEG_BINARY",
    "MIBEENVR_BASE_URL",
    "MIBEENVR_USERNAME",
    "MIBEENVR_PASSWORD",
    "MIBEENVR_TIMEOUT_SEC",
    "MIBEENVR_DOWNLOAD_TIMEOUT_SEC",
    "MIBEENVR_RECORD_SECONDS",
    "MIBEENVR_MAX_RECORD_SECONDS",
    "MIBEENVR_RECORDING_WAIT_SEC",
    "MIBEENVR_POLL_INTERVAL_SEC",
    "MIBEENVR_HISTORY_TIMEOUT_SEC",
    "MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC",
    "MIBEENVR_HISTORY_TIMEOUT_MAX_SEC",
    "MIBEENVR_HISTORY_MAX_FETCH_SEC",
    "ACTIVITY_CHUNK_SEC",
    "UI_HIDDEN_VIEWS",
    "MIBEENVR_TUNNEL_ENABLED",
    "MIBEENVR_TUNNEL_HOST",
    "MIBEENVR_TUNNEL_USER",
    "MIBEENVR_TUNNEL_LOCAL_PORT",
    "MIBEENVR_TUNNEL_REMOTE_PORT",
    "MIBEENVR_TUNNEL_SSH_BINARY",
    "MIBEENVR_REMOTE_STORAGE_DIR",
    "DAHUA_NVR_HOST",
    "DAHUA_NVR_PORT",
    "DAHUA_NVR_USERNAME",
    "DAHUA_NVR_PASSWORD",
    "DAHUA_NETSDK_DIR",
    "DAHUA_NVR_TIMEOUT_SEC",
    "DAHUA_DOWNLOAD_TIMEOUT_SEC",
    "DAHUA_DOWNLOAD_MAX_SEC",
    "DAHUA_DOWNLOAD_MAX_MB",
    "DAHUA_NVR_TZ_OFFSET",
    "DAHUA_NVR_STREAM_TYPE",
    "DAHUA_NVR_CHANNEL_MAP",
)


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key in list(os.environ):
        if key.startswith("DAHUA_NVR_"):
            monkeypatch.delenv(key, raising=False)


def build_settings(tmp_path: Path, **extra: Any) -> Settings:
    """测试用隔离配置：临时数据目录、不联网下载模型、默认不配置 MiBeeNvr 凭据。"""
    data_dir = Path(extra.pop("DATA_DIR", tmp_path / "data"))
    overrides: dict[str, Any] = {
        "DATA_DIR": str(data_dir),
        "IMPORT_ALLOWED_ROOTS": [str(data_dir / "imports")],
        "MODEL_DIR": str(tmp_path / "models"),
        "MODEL_SHA256": "",
        "AUTO_DOWNLOAD_MODEL": False,
        "MIBEENVR_BASE_URL": "http://127.0.0.1:19090",
        "MIBEENVR_USERNAME": "",
        "MIBEENVR_PASSWORD": "",
        "MIBEENVR_TIMEOUT_SEC": 10,
        "MIBEENVR_DOWNLOAD_TIMEOUT_SEC": 30,
        "MIBEENVR_RECORD_SECONDS": 30,
        "MIBEENVR_MAX_RECORD_SECONDS": 300,
        "MIBEENVR_RECORDING_WAIT_SEC": 5,
        "MIBEENVR_POLL_INTERVAL_SEC": 1.0,
        "MIBEENVR_HISTORY_TIMEOUT_SEC": 0,
        "MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC": 30,
        "MIBEENVR_HISTORY_TIMEOUT_MAX_SEC": 1800,
        "MIBEENVR_HISTORY_MAX_FETCH_SEC": 120,
        "ACTIVITY_CHUNK_SEC": 300,
        "MIBEENVR_TUNNEL_ENABLED": False,
        "MIBEENVR_REMOTE_STORAGE_DIR": "/var/lib/mibee-nvr",
        "DAHUA_NVR_HOST": "",
        "DAHUA_NVR_PORT": 37777,
        "DAHUA_NVR_USERNAME": "",
        "DAHUA_NVR_PASSWORD": "",
        "DAHUA_NETSDK_DIR": str(tmp_path / "dahua_sdk"),
        "DAHUA_NVR_TIMEOUT_SEC": 2,
        "DAHUA_DOWNLOAD_TIMEOUT_SEC": 10,
        "DAHUA_DOWNLOAD_MAX_SEC": 1800,
        "DAHUA_DOWNLOAD_MAX_MB": 50,
        "DAHUA_NVR_TZ_OFFSET": "+08:00",
        "DAHUA_NVR_STREAM_TYPE": "main",
        "DAHUA_NVR_CHANNEL_MAP": "",
        "TASK_WORKERS": 1,
        "VIDEO_STORAGE_MAX_MB": 1024,
        "MAX_UPLOAD_MB": 20,
        "FRAME_FPS": 1.0,
        "MAX_FRAMES": 100,
        "CONFIDENCE_THRESHOLD": 0.35,
        "IOU_THRESHOLD": 0.45,
        "MODEL_INPUT_SIZE": 640,
        "ORT_INTRA_OP_THREADS": 1,
    }
    for key, value in extra.items():
        overrides[key] = value
    return Settings.from_env(
        project_root=tmp_path,
        env_file=tmp_path / "missing.env",
        overrides=overrides,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return build_settings(tmp_path)


def _get_ffmpeg_exe() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """用 ffmpeg lavfi 生成 3 秒 320x240@10fps 的测试 MP4（不含真实人物，用于逻辑测试）。"""
    exe = _get_ffmpeg_exe()
    out_dir = tmp_path_factory.mktemp("sample_media")
    out = out_dir / "sample.mp4"
    sources = [
        "testsrc2=size=320x240:rate=10",
        "color=c=steelblue:size=320x240:rate=10",
    ]
    last_error = ""
    for source in sources:
        cmd = [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            source,
            "-t",
            "3",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-movflags",
            "+faststart",
            str(out),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=60)
        if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return out
        last_error = proc.stderr.decode("utf-8", errors="replace")[-300:]
    pytest.fail(f"无法生成测试视频：{last_error}")


def copy_sample(sample_video: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sample_video, dest)
    return dest


class FakeRemoteFiles:
    """测试用 VPS 远端文件表：模拟 SSH 文件存在性校验与兜底删除。"""

    def __init__(self, paths: list[str] | None = None):
        self.paths = set(paths or [])
        self.remove_calls: list[str] = []
        self.exists_calls: list[str] = []
        self.remove_errors: list[str] = []

    def exists(self, path: str) -> bool:
        self.exists_calls.append(path)
        return path in self.paths

    def remove(self, path: str) -> None:
        self.remove_calls.append(path)
        if self.remove_errors:
            raise RuntimeError(self.remove_errors.pop(0))
        self.paths.discard(path)

    def existing_many(self, paths: list[str]) -> list[str]:
        return [path for path in paths if path in self.paths]

    def remove_many(self, paths: list[str]) -> None:
        for path in paths:
            self.remove(path)


@pytest.fixture
def wait_task() -> Callable[..., dict[str, Any]]:
    def _wait(client, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: dict[str, Any] | None = None
        while time.time() < deadline:
            resp = client.get(f"/api/tasks/{task_id}")
            assert resp.status_code == 200, resp.text
            last = resp.json()
            if last["status"] in {"succeeded", "failed", "cancelled"}:
                return last
            time.sleep(0.05)
        raise AssertionError(f"任务超时未结束：{task_id}，最后状态：{last}")

    return _wait


class FakeDahuaDll:
    """模拟 dhnetsdk.dll 的 C 接口，供单元/接口测试验证 ctypes 封装逻辑。"""

    def __init__(self, sdk: "FakeDahuaSdk") -> None:
        self.sdk = sdk

    def CLIENT_LoginEx2(self, ip, port, username, password, spec_cap, cap_param, device_ptr, error_ptr):
        self.sdk.login_calls.append((ip, port, username, password))
        if self.sdk.fail_login_code:
            self.sdk._last_error = self.sdk.fail_login_code
            if error_ptr is not None:
                error_ptr.contents.value = self.sdk.fail_login_code
            return 0
        profile = self.sdk.nvr_profiles.get(bytes(ip), {})
        login_id = int(profile.get("login_id", 1001))
        self.sdk.profile_by_login[login_id] = profile
        try:
            info = device_ptr.contents
            info.nChanNum = int(profile.get("channel_count", self.sdk.channel_count))
            info.nDVRType = 1
            info.nDiskNum = 4
            info.nAlarmInPortNum = 2
            info.nAlarmOutPortNum = 2
            info.sSerialNumber = b"FAKE-SERIAL-001"
        except Exception:
            pass
        return login_id

    def CLIENT_Logout(self, login_id):
        self.sdk.logout_calls.append(int(login_id))
        return 1

    def CLIENT_SetDeviceMode(self, login_id, mode, value):
        try:
            stream_value = ctypes.cast(value, ctypes.POINTER(ctypes.c_int)).contents.value
        except Exception:
            stream_value = -1
        self.sdk.stream_mode_calls.append((int(login_id), int(mode), int(stream_value)))
        return 1

    def CLIENT_QueryRecordFile(
        self,
        login_id,
        channel,
        record_type,
        start_ptr,
        end_ptr,
        cardid,
        buffer_ptr,
        max_len,
        count_ptr,
        wait_time,
        by_time,
    ):
        self.sdk.query_calls.append((int(login_id), int(channel), int(record_type), int(by_time)))
        if self.sdk.fail_query_code:
            self.sdk._last_error = self.sdk.fail_query_code
            return 0
        from app.dahua_netsdk import NET_RECORDFILE_INFO, NET_TIME

        array = ctypes.cast(buffer_ptr, ctypes.POINTER(NET_RECORDFILE_INFO))
        records = self.sdk.query_result
        for index, record in enumerate(records):
            item = NET_RECORDFILE_INFO()
            item.ch = index + 0
            item.filename = record["filename"].encode("gbk")
            item.framenum = record.get("framenum", 100)
            item.size = record.get("size_kb", 1234)
            st = record["start_local"]
            et = record["end_local"]
            item.starttime = NET_TIME(
                dwYear=st[0], dwMonth=st[1], dwDay=st[2],
                dwHour=st[3], dwMinute=st[4], dwSecond=st[5],
            )
            item.endtime = NET_TIME(
                dwYear=et[0], dwMonth=et[1], dwDay=et[2],
                dwHour=et[3], dwMinute=et[4], dwSecond=et[5],
            )
            item.nRecordFileType = 0
            array[index] = item
        if count_ptr is not None:
            count_ptr.contents.value = len(records)
        return 1

    def CLIENT_DownloadByTimeEx(
        self,
        login_id,
        channel,
        record_type,
        start_ptr,
        end_ptr,
        saved_file,
        callback,
        user,
        data_callback,
        data_user,
        reserved,
    ):
        self.sdk.download_calls.append((int(login_id), int(channel), saved_file))
        if self.sdk.fail_download_start:
            self.sdk._last_error = self.sdk.fail_download_start
            return 0
        path = Path(saved_file.decode("mbcs") if isinstance(saved_file, bytes) else str(saved_file))
        handle = 2002
        self.sdk.download_handles.append(handle)
        from app.dahua_netsdk import DOWNLOAD_END, NET_RECORDFILE_INFO

        def emit() -> None:
            try:
                time.sleep(0.02)
                path.write_bytes(b"DHAV" + b"\x00" * max(16, self.sdk.download_bytes))
                if callback is not None:
                    callback(handle, 100, 50, 0, NET_RECORDFILE_INFO(), user)
                    time.sleep(0.02)
                    callback(handle, 100, 100, 0, NET_RECORDFILE_INFO(), user)
                    callback(handle, 100, DOWNLOAD_END, 0, NET_RECORDFILE_INFO(), user)
            except Exception:
                self.sdk.download_thread_errors.append("emit failed")

        thread = threading.Thread(target=emit, daemon=True)
        self.sdk.download_threads.append(thread)
        thread.start()
        return handle

    def CLIENT_GetDownloadPos(self, handle, total_ptr, down_ptr):
        if total_ptr is not None:
            total_ptr.contents.value = 100
        if down_ptr is not None:
            down_ptr.contents.value = 100
        return 1

    def CLIENT_StopDownload(self, handle):
        value = handle.value if hasattr(handle, "value") else handle
        self.sdk.stop_download_calls.append(int(value))
        return 1

    def CLIENT_GetNewDevConfig(
        self, login_id, command, channel, buffer_ptr, size, error_ptr, wait_time, reserved
    ):
        self.sdk.channel_title_config_calls.append((int(login_id), command, int(channel)))
        if self.sdk.fail_channel_title_config:
            self.sdk._last_error = 0x8000000B
            if error_ptr is not None:
                error_ptr.contents.value = 0x8000000B
            return 0
        import json as _json

        profile = self.sdk.profile_by_login.get(int(login_id), {})
        all_titles = profile.get("channel_titles", self.sdk.channel_titles)
        count = int(profile.get("channel_count", self.sdk.channel_count))
        titles = all_titles[:count]
        payload = _json.dumps(
            {"id": 3348, "params": {"table": [{"Name": name} for name in titles]}},
            ensure_ascii=False,
        ).encode("utf-8")
        buffer_ptr.value = payload
        if error_ptr is not None:
            error_ptr.contents.value = 0
        return 1

    def CLIENT_SnapPictureToFile(self, login_id, in_ptr, out_ptr, wait_time):
        from app.dahua_netsdk import (
            NET_IN_SNAP_PIC_TO_FILE_PARAM,
            NET_OUT_SNAP_PIC_TO_FILE_PARAM,
        )

        in_obj = getattr(in_ptr, "_obj", None)
        if in_obj is None:
            in_obj = ctypes.cast(
                in_ptr, ctypes.POINTER(NET_IN_SNAP_PIC_TO_FILE_PARAM)
            ).contents
        out_obj = getattr(out_ptr, "_obj", None)
        if out_obj is None:
            out_obj = ctypes.cast(
                out_ptr, ctypes.POINTER(NET_OUT_SNAP_PIC_TO_FILE_PARAM)
            ).contents
        channel = int(in_obj.stuParam.Channel)
        self.sdk.snapshot_calls.append((int(login_id), channel, int(wait_time)))
        if self.sdk.snapshot_delay_sec:
            time.sleep(self.sdk.snapshot_delay_sec)
        if channel in self.sdk.fail_snapshot_channels:
            self.sdk._last_error = self.sdk.fail_snapshot_code
            return 0
        data = self.sdk.snapshot_image(channel)
        if len(data) > int(out_obj.dwPicBufLen) or not out_obj.szPicBuf:
            self.sdk._last_error = 0x80000007
            return 0
        ctypes.memmove(int(out_obj.szPicBuf), data, len(data))
        out_obj.dwPicBufRetLen = len(data)
        return 1

    def CLIENT_QueryChannelName(self, login_id, buffer_ptr, max_len, count_ptr, wait_time):
        self.sdk.query_channel_name_calls.append((int(login_id), int(max_len)))
        if self.sdk.fail_query_channel_name:
            self.sdk._last_error = 0x8000000B
            return 0
        profile = self.sdk.profile_by_login.get(int(login_id), {})
        all_titles = profile.get("channel_titles", self.sdk.channel_titles)
        count = int(profile.get("channel_count", self.sdk.channel_count))
        titles = all_titles[:count]
        raw = b"".join(name.encode("gbk")[:31].ljust(32, b"\x00") for name in titles)
        ctypes.memmove(buffer_ptr, raw, len(raw))
        if count_ptr is not None:
            count_ptr.contents.value = len(titles)
        return 1


class FakeDahuaSdk:
    """DahuaSdkLibrary 的测试替身。"""

    def __init__(self, *, channel_count: int = 8) -> None:
        self.channel_count = channel_count
        self._last_error = 0
        self.fail_login_code = 0
        self.fail_query_code = 0
        self.fail_download_start = 0
        self.fail_channel_title_config = False
        self.fail_query_channel_name = False
        self.snapshot_calls: list[tuple[int, int, int]] = []
        self.fail_snapshot_channels: set[int] = set()
        self.fail_snapshot_code = 0x80000007
        self.snapshot_payloads: dict[int, bytes] = {}
        self.snapshot_delay_sec = 0.0
        self.login_seen: list[int] = []
        self.channel_titles: list[str] = ["大门入口", "仓库A", "仓库B", "仓库C", "通道E", "通道F", "通道G", "通道H"]
        self.channel_title_config_calls: list[tuple[int, bytes, int]] = []
        self.query_channel_name_calls: list[tuple[int, int]] = []
        self.nvr_profiles: dict[bytes, dict[str, Any]] = {}
        self.profile_by_login: dict[int, dict[str, Any]] = {}
        self.download_bytes = 2048
        self.login_calls: list[tuple[Any, ...]] = []
        self.logout_calls: list[int] = []
        self.stream_mode_calls: list[tuple[int, int, int]] = []
        self.query_calls: list[tuple[int, int, int, int]] = []
        self.download_calls: list[tuple[int, int, bytes]] = []
        self.download_handles: list[int] = []
        self.stop_download_calls: list[int] = []
        self.download_threads: list[threading.Thread] = []
        self.download_thread_errors: list[str] = []
        self.query_result: list[dict[str, Any]] = [
            {
                "filename": "rec-0001",
                "start_local": (2026, 12, 29, 12, 0, 0),
                "end_local": (2026, 12, 29, 12, 5, 0),
                "size_kb": 4096,
                "framenum": 300,
            },
            {
                "filename": "rec-0002",
                "start_local": (2026, 12, 29, 12, 5, 0),
                "end_local": (2026, 12, 29, 12, 10, 0),
                "size_kb": 2048,
                "framenum": 150,
            },
        ]
        self.dll = FakeDahuaDll(self)

    def snapshot_image(self, channel: int) -> bytes:
        if channel in self.snapshot_payloads:
            return self.snapshot_payloads[channel]
        return b"\xff\xd8\xff\xe0FAKE-JPEG-" + f"ch{channel:04d}".encode("ascii") + b"\xff\xd9"

    def init(self, connect_timeout_sec: int = 15) -> None:
        self.init_calls = getattr(self, "init_calls", 0) + 1

    def last_error(self) -> int:
        return self._last_error

    def cleanup(self) -> None:
        pass
