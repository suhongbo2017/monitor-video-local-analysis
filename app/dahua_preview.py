"""大华 NVR 通道预览：一次登录顺序截取单台录像机全部通道的一帧图片。"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config import Settings
from .dahua_netsdk import (
    DahuaNetSdkError,
    DahuaNetSdkPool,
    DahuaNotConfiguredError,
    DahuaSdkUnavailableError,
)
from .redact import redact_text
from .timeutil import utc_now

logger = logging.getLogger("monitor_video.dahua_preview")

_NVR_ID_RE = re.compile(r"^[a-z0-9]+$")
_NVR_FILE_RE = re.compile(r"^ch_(\d+)\.jpg$")


class DahuaPreviewBusyError(RuntimeError):
    """已有录像机预览截取任务正在运行。"""


class DahuaPreviewNotFoundError(LookupError):
    """预览任务或图片不存在。"""


class DahuaPreviewService:
    """管理预览截取任务、图片与每台 NVR 的最新清单（全局一次只截取一台）。"""

    def __init__(self, settings: Settings, pool: DahuaNetSdkPool):
        self.settings = settings
        self.pool = pool
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active_job_id: str | None = None
        self._threads: dict[str, threading.Thread] = {}

    # ---------- 路径 ----------

    def root_dir(self) -> Path:
        return self.settings.data_dir / "dahua_previews"

    def nvr_dir(self, nvr_id: str) -> Path:
        key = str(nvr_id or "").strip().lower()
        if not _NVR_ID_RE.match(key):
            raise ValueError("无效的录像机 ID")
        return self.root_dir() / key

    def image_path(self, nvr_id: str, channel: int) -> Path:
        if int(channel) < 0:
            raise ValueError("无效的通道号")
        return self.nvr_dir(nvr_id) / f"ch_{int(channel):04d}.jpg"

    def _manifest_path(self, nvr_id: str) -> Path:
        return self.nvr_dir(nvr_id) / "latest.json"

    def _image_url(self, nvr_id: str, channel: int, version: str | int | None) -> str:
        suffix = f"?v={version}" if version not in (None, "") else ""
        return f"/api/dahua/preview/image/{nvr_id}/{int(channel)}{suffix}"

    def _redact(self, message: Any) -> str:
        secrets = [n.password for n in self.settings.dahua_nvr_list if n.password]
        return redact_text(str(message), secrets=secrets, limit=400)

    def _write_json_atomic(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(path)

    # ---------- 任务状态 ----------

    def _public_job(self, job: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(job)

    def _active_job(self) -> dict[str, Any] | None:
        with self._lock:
            if self._active_job_id:
                job = self._jobs.get(self._active_job_id)
                if job is not None and job.get("status") == "running":
                    return job
            return None

    def start_capture(
        self, nvr_id: str = "", stream_type: str = ""
    ) -> dict[str, Any]:
        """启动后台截取任务；同一时间只允许一台录像机的任务在运行。"""
        client = self.pool.select_client(nvr_id or None)
        if not client.configured:
            raise DahuaNotConfiguredError(client.missing_environment)
        if not client.sdk_available:
            status = client.status()
            raise DahuaSdkUnavailableError(
                status.get("message")
                or "未找到大华 NetSDK（dhnetsdk.dll），请按 README 安装官方 SDK"
            )
        stream = str(stream_type or client.stream_type or "main").strip().lower()
        if stream not in {"main", "sub"}:
            raise ValueError("stream_type 仅支持 main 或 sub")

        with self._lock:
            active = self._active_job()
            if active is not None:
                raise DahuaPreviewBusyError(
                    f"正在截取录像机「{active.get('nvr_name') or active.get('nvr_id')}」的通道画面，"
                    "请等待本次截取完成后再刷新"
                )

        channel_payload = client.list_channels()
        channels: list[dict[str, Any]] = []
        for item in channel_payload.get("channels") or []:
            channels.append(
                {
                    "channel": int(item["channel"]),
                    "name": item.get("name") or f"通道 {item['channel']}",
                    "channel_id": item.get("channel_id"),
                    "status": "pending",
                    "captured_at": None,
                    "elapsed_ms": None,
                    "size_bytes": 0,
                    "error": None,
                    "version": None,
                    "image_url": None,
                }
            )
        job_id = uuid4().hex[:12]
        job: dict[str, Any] = {
            "job_id": job_id,
            "nvr_id": client.nvr_id,
            "nvr_name": client.name,
            "host": client.host,
            "port": client.port,
            "stream_type": stream,
            "status": "running",
            "total": len(channels),
            "completed": 0,
            "succeeded": 0,
            "failed": 0,
            "current_channel": None,
            "started_at": utc_now(),
            "finished_at": None,
            "elapsed_ms": None,
            "error": None,
            "channels": channels,
        }
        with self._lock:
            active = self._active_job()
            if active is not None:
                raise DahuaPreviewBusyError(
                    f"正在截取录像机「{active.get('nvr_name') or active.get('nvr_id')}」的通道画面，"
                    "请等待本次截取完成后再刷新"
                )
            self._jobs[job_id] = job
            self._active_job_id = job_id
        thread = threading.Thread(
            target=self._run_job,
            args=(job_id, client, [c["channel"] for c in channels], stream),
            name=f"dahua-preview-{job_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[job_id] = thread
        thread.start()
        with self._lock:
            return self._public_job(self._jobs[job_id])

    def _update_channel(
        self,
        job_id: str,
        channel: int,
        *,
        status: str,
        captured_at: str | None = None,
        elapsed_ms: float | None = None,
        size_bytes: int = 0,
        error: str | None = None,
        version: str | None = None,
        image_url: str | None = None,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for item in job["channels"]:
                if int(item["channel"]) == int(channel):
                    item.update(
                        {
                            "status": status,
                            "captured_at": captured_at,
                            "elapsed_ms": elapsed_ms,
                            "size_bytes": size_bytes,
                            "error": error,
                            "version": version,
                            "image_url": image_url,
                        }
                    )
                    break
            job["current_channel"] = int(channel)
            job["completed"] = sum(
                1 for item in job["channels"] if item["status"] != "pending"
            )
            job["succeeded"] = sum(
                1 for item in job["channels"] if item["status"] == "ok"
            )
            job["failed"] = sum(
                1 for item in job["channels"] if item["status"] == "error"
            )

    def _run_job(
        self,
        job_id: str,
        client: Any,
        channels: list[int],
        stream: str,
    ) -> None:
        started = time.perf_counter()
        out_dir = self.nvr_dir(client.nvr_id)
        out_dir.mkdir(parents=True, exist_ok=True)

        def on_result(item: dict[str, Any]) -> None:
            channel = int(item["channel"])
            elapsed_ms = item.get("elapsed_ms")
            data = item.get("data")
            if item.get("status") == "ok" and data:
                try:
                    target = self.image_path(client.nvr_id, channel)
                    tmp = target.with_name(f".ch_{channel:04d}.{uuid4().hex}.tmp")
                    tmp.write_bytes(data)
                    tmp.replace(target)
                    captured_at = utc_now()
                    version = str(int(time.time() * 1000))
                    self._update_channel(
                        job_id,
                        channel,
                        status="ok",
                        captured_at=captured_at,
                        elapsed_ms=elapsed_ms,
                        size_bytes=len(data),
                        version=version,
                        image_url=self._image_url(client.nvr_id, channel, version),
                    )
                except Exception as exc:
                    logger.error(
                        "saving dahua preview channel %s failed: %s",
                        channel,
                        type(exc).__name__,
                    )
                    self._update_channel(
                        job_id,
                        channel,
                        status="error",
                        elapsed_ms=elapsed_ms,
                        error=f"保存预览图片失败：{type(exc).__name__}",
                    )
            else:
                self._update_channel(
                    job_id,
                    channel,
                    status="error",
                    elapsed_ms=elapsed_ms,
                    error=self._redact(item.get("error") or "截取失败"),
                )

        try:
            client.capture_channel_snapshots(
                channels,
                stream_type=stream,
                on_result=on_result,
            )
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                snapshot = self._public_job(job)
            # 清理本次未成功截取的旧图，避免页面把旧画面当作当前画面展示
            success = {
                int(item["channel"])
                for item in snapshot["channels"]
                if item["status"] == "ok"
            }
            for path in out_dir.iterdir():
                match = _NVR_FILE_RE.match(path.name)
                if match and int(match.group(1)) not in success:
                    try:
                        path.unlink()
                    except OSError:
                        pass
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            succeeded = int(snapshot["succeeded"])
            manifest = {
                "nvr_id": snapshot["nvr_id"],
                "nvr_name": snapshot["nvr_name"],
                "host": snapshot["host"],
                "port": snapshot["port"],
                "stream_type": snapshot["stream_type"],
                "captured_at": utc_now(),
                "elapsed_ms": elapsed_ms,
                "total": snapshot["total"],
                "succeeded": succeeded,
                "failed": snapshot["failed"],
                "status": "completed" if succeeded > 0 else "failed",
                "error": None if succeeded > 0 else "所有通道均截取失败",
                "channels": snapshot["channels"],
            }
            self._write_json_atomic(self._manifest_path(client.nvr_id), manifest)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = manifest["status"]
                    job["finished_at"] = utc_now()
                    job["elapsed_ms"] = elapsed_ms
                    if succeeded == 0:
                        job["error"] = manifest["error"]
                    job["current_channel"] = None
                    if self._active_job_id == job_id:
                        self._active_job_id = None
        except Exception as exc:
            message = self._redact(str(exc) or type(exc).__name__)
            logger.warning("dahua preview job %s failed: %s", job_id, message)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = "failed"
                    job["finished_at"] = utc_now()
                    job["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
                    job["error"] = message
                    job["current_channel"] = None
                if self._active_job_id == job_id:
                    self._active_job_id = None
        finally:
            with self._lock:
                self._threads.pop(job_id, None)

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(str(job_id or ""))
            if job is None:
                raise DahuaPreviewNotFoundError("预览截取任务不存在或服务已重启")
            return self._public_job(job)

    def latest(self, nvr_id: str = "") -> dict[str, Any]:
        client = self.pool.select_client(nvr_id or None)
        manifest_path = self._manifest_path(client.nvr_id)
        if manifest_path.is_file():
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("nvr_id", client.nvr_id)
                    data.setdefault("nvr_name", client.name)
                    return data
            except (OSError, ValueError):
                logger.warning("读取大华预览清单失败：%s", manifest_path)
        return {
            "nvr_id": client.nvr_id,
            "nvr_name": client.name,
            "host": client.host,
            "port": client.port,
            "stream_type": client.stream_type,
            "captured_at": None,
            "elapsed_ms": None,
            "total": 0,
            "succeeded": 0,
            "failed": 0,
            "status": "empty",
            "error": None,
            "channels": [],
        }
