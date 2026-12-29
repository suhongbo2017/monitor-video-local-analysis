"""MiBeeNvr HTTP 客户端：GB28181 设备/通道、手动 INVITE/BYE、录制列表与下载。

鉴权只使用本机 .env 中的 MIBEENVR_USERNAME / MIBEENVR_PASSWORD（HTTP Basic）。
异常消息不包含用户名、密码或 Authorization 头；调用方仍需经 redact_text 脱敏。
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .config import Settings
from .redact import redact_text
from .remote_files import RemoteFiles, RemoteFilesError, SshRemoteFiles

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class MiBeeNvrError(RuntimeError):
    """MiBeeNvr 客户端基础异常（消息已脱敏）。"""


class MiBeeNvrNotConfiguredError(MiBeeNvrError):
    def __init__(self, missing: list[str] | None = None):
        self.missing = list(missing or [])
        names = (
            " / ".join(self.missing)
            if self.missing
            else "MIBEENVR_BASE_URL / MIBEENVR_USERNAME / MIBEENVR_PASSWORD"
        )
        super().__init__(
            f"未配置 MiBeeNvr 接口（{names}）：请在项目根目录 .env 中设置后重启服务"
        )


class MiBeeNvrApiError(MiBeeNvrError):
    def __init__(self, message: str, *, status_code: int | None = None, path: str = ""):
        self.status_code = status_code
        self.path = path
        super().__init__(message)


def validate_identifier(value: Any, label: str = "ID") -> str:
    text = str(value or "").strip()
    if not text or not _IDENTIFIER_RE.match(text):
        raise ValueError(f"{label} 格式非法")
    return text


def parse_rfc3339(value: Any, label: str = "时间") -> datetime:
    """解析带时区的 RFC3339 时间并转换为 UTC。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            f"{label}必须是 RFC3339 格式（带时区，例如 2026-12-28T03:00:00Z）"
        ) from exc
    if parsed.tzinfo is None:
        raise ValueError(
            f"{label}必须包含时区（RFC3339），例如 2026-12-28T03:00:00Z 或 +08:00"
        )
    return parsed.astimezone(timezone.utc)


def format_rfc3339(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_fetch_mode(mode: Any) -> str:
    text = str(mode or "playback").strip().lower()
    if text not in {"playback", "download"}:
        raise ValueError("拉取方式仅支持 playback（回放）或 download（下载）")
    return text


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _normalize_device(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw.get("ID") or raw.get("id") or "").strip(),
        "name": str(raw.get("Name") or raw.get("name") or "").strip(),
        "status": str(raw.get("Status") or raw.get("status") or "").strip(),
        "manufacturer": str(raw.get("Manufacturer") or "").strip(),
        "model": str(raw.get("Model") or "").strip(),
        "last_keepalive": raw.get("LastKeepalive") or raw.get("last_keepalive"),
    }


def _normalize_channel(
    raw: dict[str, Any], *, device_id: str, device_name: str = ""
) -> dict[str, Any]:
    channel_id = str(raw.get("ID") or raw.get("id") or "").strip()
    camera_id = str(raw.get("CameraID") or raw.get("camera_id") or "").strip()
    return {
        "id": channel_id,
        "name": str(raw.get("Name") or raw.get("name") or "").strip(),
        "device_id": str(raw.get("DeviceID") or raw.get("device_id") or device_id).strip(),
        "device_name": device_name,
        "status": str(raw.get("Status") or raw.get("status") or "").strip(),
        "camera_id": camera_id or f"gb-{channel_id}",
        "ptz_type": _safe_int(raw.get("PTZType", raw.get("ptz_type", 0))),
    }


def _normalize_recording(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw.get("id") or raw.get("ID") or "").strip(),
        "camera_id": str(raw.get("camera_id") or raw.get("CameraID") or "").strip(),
        "started_at": str(raw.get("started_at") or raw.get("StartedAt") or ""),
        "ended_at": str(raw.get("ended_at") or raw.get("EndedAt") or ""),
        "duration": round(_safe_float(raw.get("duration", raw.get("Duration"))), 3),
        "file_size": _safe_int(raw.get("file_size", raw.get("FileSize"))),
        "format": str(raw.get("format") or raw.get("Format") or ""),
        "merge_status": str(raw.get("merge_status") or raw.get("MergeStatus") or ""),
    }


def _recording_file_paths(raw: dict[str, Any]) -> list[str]:
    """提取 MiBeeNvr 录像的磁盘路径（仅在客户端内部用于删除校验，不对外返回）。"""
    paths: list[str] = []
    for key in ("file_path", "merge_path"):
        value = str(raw.get(key) or "").strip()
        if value and value not in paths:
            paths.append(value)
    return paths


def _normalize_device_record(raw: dict[str, Any]) -> dict[str, Any]:
    name = str(raw.get("name") or raw.get("Name") or "").strip()
    start_raw = str(raw.get("start_time") or raw.get("StartTime") or "").strip()
    end_raw = str(raw.get("end_time") or raw.get("EndTime") or "").strip()
    duration = 0.0
    try:
        start_dt = parse_rfc3339(start_raw, "开始时间")
        end_dt = parse_rfc3339(end_raw, "结束时间")
        if end_dt > start_dt:
            duration = round((end_dt - start_dt).total_seconds(), 3)
    except ValueError:
        pass
    # 不回传设备侧 file_path（可能暴露 VPS 本地目录结构）
    return {
        "name": name,
        "start_time": start_raw,
        "end_time": end_raw,
        "duration_sec": duration,
    }


def _normalize_fetch_status(
    raw: dict[str, Any], *, channel_id: str, mode: str
) -> dict[str, Any]:
    return {
        "active": bool(raw.get("active")),
        "kind": str(raw.get("kind") or mode),
        "channel_id": str(raw.get("channel_id") or channel_id),
        "device_id": str(raw.get("device_id") or ""),
        "camera_id": str(raw.get("camera_id") or ""),
        "start": str(raw.get("start") or ""),
        "end": str(raw.get("end") or ""),
        "frames": _safe_int(raw.get("frames"), 0),
        "last_pts_ticks": _safe_int(raw.get("last_pts_ticks"), 0),
        "started_at": str(raw.get("started_at") or ""),
        "paused": bool(raw.get("paused")),
        "scale": _safe_float(raw.get("scale"), 0.0),
    }


class MiBeeNvrClient:
    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.Client | None = None,
        remote_files: RemoteFiles | None = None,
    ):
        self.settings = settings
        self._base_url = str(settings.mibeenvr_base_url).rstrip("/")
        self._remote_files: RemoteFiles = remote_files or SshRemoteFiles(settings)
        self._username = settings.mibeenvr_username
        self._password = settings.mibeenvr_password
        self._timeout_sec = float(settings.mibeenvr_timeout_sec)
        self._download_timeout_sec = float(settings.mibeenvr_download_timeout_sec)
        self._timeout = httpx.Timeout(self._timeout_sec)
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
        )
        self._secrets = tuple(secret for secret in (self._password,) if secret)

    @property
    def configured(self) -> bool:
        return self.settings.gb28181_configured

    def missing_environment(self) -> list[str]:
        return self.settings.missing_gb28181_env()

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    # ---------------- 底层请求 ----------------

    def _url(self, path: str) -> str:
        return self._base_url + path

    def _auth(self) -> tuple[str, str]:
        return (self._username, self._password)

    def _clean(self, text: object, limit: int = 300) -> str:
        return redact_text(str(text or ""), secrets=self._secrets, limit=limit)

    def _require_configured(self) -> None:
        if not self.configured:
            raise MiBeeNvrNotConfiguredError(self.missing_environment())

    def _api_error(
        self, response: httpx.Response, *, method: str, path: str
    ) -> MiBeeNvrApiError:
        if response.status_code in (401, 403):
            return MiBeeNvrApiError(
                "MiBeeNvr 鉴权失败：请检查 MIBEENVR_USERNAME / MIBEENVR_PASSWORD",
                status_code=response.status_code,
                path=path,
            )
        detail = ""
        try:
            data = response.json()
            if isinstance(data, dict):
                detail = str(
                    data.get("error") or data.get("detail") or data.get("message") or ""
                )
        except ValueError:
            detail = ""
        if not detail:
            detail = (response.text or "").strip()
        detail = self._clean(detail, limit=240)
        suffix = f"：{detail}" if detail else ""
        return MiBeeNvrApiError(
            f"MiBeeNvr 接口 {method} {path} 返回错误（HTTP {response.status_code}）{suffix}",
            status_code=response.status_code,
            path=path,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        self._require_configured()
        try:
            response = self._http.request(
                method,
                self._url(path),
                params=params,
                json=json,
                auth=self._auth(),
                timeout=self._timeout,
            )
        except httpx.TimeoutException as exc:
            raise MiBeeNvrError(
                f"连接 MiBeeNvr 超时（{method} {path}，{self.settings.mibeenvr_timeout_sec} 秒）"
            ) from exc
        except httpx.HTTPError as exc:
            raise MiBeeNvrError(
                self._clean(f"连接 MiBeeNvr 失败（{method} {path}）：{exc}")
            ) from exc
        if response.status_code >= 400:
            raise self._api_error(response, method=method, path=path)
        return response

    def _get_json(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        response = self._request(method, path, params=params, json=json)
        try:
            return response.json()
        except ValueError as exc:
            raise MiBeeNvrError(
                f"MiBeeNvr 接口 {method} {path} 返回了无法解析的响应"
            ) from exc

    # ---------------- 设备 / 通道 ----------------

    def list_devices(self) -> list[dict[str, Any]]:
        data = self._get_json("/api/gb28181/devices", params={"limit": 500})
        if not isinstance(data, list):
            raise MiBeeNvrError("MiBeeNvr 设备列表响应格式异常")
        devices: list[dict[str, Any]] = []
        for raw in data:
            if not isinstance(raw, dict):
                continue
            device = _normalize_device(raw)
            if device["id"]:
                devices.append(device)
        return devices

    def list_channels(self, device_id: str) -> list[dict[str, Any]]:
        device = validate_identifier(device_id, "设备 ID")
        data = self._get_json(
            f"/api/gb28181/devices/{quote(device, safe='')}/channels"
        )
        if not isinstance(data, list):
            raise MiBeeNvrError(f"MiBeeNvr 设备 {device} 的通道列表响应格式异常")
        channels: list[dict[str, Any]] = []
        for raw in data:
            if not isinstance(raw, dict):
                continue
            channel = _normalize_channel(raw, device_id=device)
            if channel["id"]:
                channels.append(channel)
        return channels

    def get_channel(self, channel_id: str) -> dict[str, Any] | None:
        target = validate_identifier(channel_id, "通道 ID")
        for device in self.list_devices():
            device_id = device["id"]
            for channel in self.list_channels(device_id):
                if channel["id"] == target:
                    channel["device_name"] = device.get("name") or ""
                    channel["device_status"] = device.get("status") or ""
                    return channel
        return None

    # ---------------- 取流 / 录制 ----------------

    def invite_channel(self, channel_id: str) -> dict[str, Any]:
        channel = validate_identifier(channel_id, "通道 ID")
        data = self._get_json(
            f"/api/gb28181/channels/{quote(channel, safe='')}/invite",
            method="POST",
        )
        if not isinstance(data, dict):
            raise MiBeeNvrError("MiBeeNvr INVITE 响应格式异常")
        return {
            "status": str(data.get("status") or "invite_sent"),
            "device_id": str(data.get("device_id") or ""),
            "channel_id": str(data.get("channel_id") or channel),
        }

    def bye_channel(self, channel_id: str) -> dict[str, Any]:
        channel = validate_identifier(channel_id, "通道 ID")
        data = self._get_json(
            f"/api/gb28181/channels/{quote(channel, safe='')}/bye",
            method="POST",
        )
        if not isinstance(data, dict):
            raise MiBeeNvrError("MiBeeNvr BYE 响应格式异常")
        return {
            "status": str(data.get("status") or "bye_sent"),
            "channel_id": str(data.get("channel_id") or channel),
        }

    def get_camera(self, camera_id: str) -> dict[str, Any]:
        camera = validate_identifier(camera_id, "摄像头 ID")
        data = self._get_json(f"/api/cameras/{quote(camera, safe='')}")
        if not isinstance(data, dict):
            raise MiBeeNvrError(f"MiBeeNvr 摄像头 {camera} 响应格式异常")
        return data

    def set_recording_enabled(self, camera_id: str, enabled: bool) -> dict[str, Any]:
        camera = validate_identifier(camera_id, "摄像头 ID")
        data = self._get_json(
            f"/api/cameras/{quote(camera, safe='')}",
            method="PUT",
            json={"recording_enabled": bool(enabled)},
        )
        return data if isinstance(data, dict) else {}

    # ---------------- NVR 已保存录像（设备 RecordInfo + 回放/下载拉取） ----------------

    def list_channel_records(
        self, channel_id: str, start: Any, end: Any
    ) -> list[dict[str, Any]]:
        """查询设备侧（NVR）在指定时间范围内的已保存录像索引。"""
        channel = validate_identifier(channel_id, "通道 ID")
        start_dt = parse_rfc3339(start, "开始时间")
        end_dt = parse_rfc3339(end, "结束时间")
        if end_dt <= start_dt:
            raise ValueError("结束时间必须晚于开始时间")
        if end_dt - start_dt > timedelta(days=7):
            raise ValueError("查询时间范围不能超过 7 天")
        data = self._get_json(
            f"/api/gb28181/channels/{quote(channel, safe='')}/records",
            params={
                "start": format_rfc3339(start_dt),
                "end": format_rfc3339(end_dt),
            },
        )
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            raise MiBeeNvrError("MiBeeNvr 历史录像查询响应格式异常")
        return [
            _normalize_device_record(raw)
            for raw in data["records"]
            if isinstance(raw, dict)
        ]

    def start_channel_fetch(
        self,
        channel_id: str,
        start: Any,
        end: Any,
        *,
        mode: str = "playback",
    ) -> dict[str, Any]:
        """启动设备侧历史录像拉取（playback 回放/下载或 download 文件级下载）。"""
        channel = validate_identifier(channel_id, "通道 ID")
        fetch_mode = validate_fetch_mode(mode)
        start_dt = parse_rfc3339(start, "开始时间")
        end_dt = parse_rfc3339(end, "结束时间")
        if end_dt <= start_dt:
            raise ValueError("结束时间必须晚于开始时间")
        limit = timedelta(hours=24) if fetch_mode == "playback" else timedelta(days=7)
        if end_dt - start_dt > limit:
            label = "24 小时" if fetch_mode == "playback" else "7 天"
            raise ValueError(f"单次 {fetch_mode} 拉取时间范围不能超过 {label}")
        data = self._get_json(
            f"/api/gb28181/channels/{quote(channel, safe='')}/{fetch_mode}",
            method="POST",
            json={
                "start": format_rfc3339(start_dt),
                "end": format_rfc3339(end_dt),
            },
        )
        if not isinstance(data, dict):
            raise MiBeeNvrError("MiBeeNvr 历史录像拉取响应格式异常")
        return {
            "status": str(data.get("status") or f"{fetch_mode}_started"),
            "channel_id": str(data.get("channel_id") or channel),
            "mode": fetch_mode,
        }

    def get_channel_fetch_status(
        self, channel_id: str, *, mode: str = "playback"
    ) -> dict[str, Any]:
        channel = validate_identifier(channel_id, "通道 ID")
        fetch_mode = validate_fetch_mode(mode)
        data = self._get_json(
            f"/api/gb28181/channels/{quote(channel, safe='')}/{fetch_mode}"
        )
        if not isinstance(data, dict):
            raise MiBeeNvrError("MiBeeNvr 历史录像拉取状态响应格式异常")
        return _normalize_fetch_status(data, channel_id=channel, mode=fetch_mode)

    def stop_channel_fetch(
        self, channel_id: str, *, mode: str = "playback"
    ) -> dict[str, Any]:
        channel = validate_identifier(channel_id, "通道 ID")
        fetch_mode = validate_fetch_mode(mode)
        data = self._get_json(
            f"/api/gb28181/channels/{quote(channel, safe='')}/{fetch_mode}",
            method="DELETE",
        )
        if not isinstance(data, dict):
            return {"status": "playback_stopped", "channel_id": channel}
        return {
            "status": str(data.get("status") or "playback_stopped"),
            "channel_id": str(data.get("channel_id") or channel),
        }

    # ---------------- 录制列表 / 下载 ----------------

    def list_recordings(
        self, camera_id: str, *, limit: int = 20
    ) -> dict[str, Any]:
        camera = validate_identifier(camera_id, "摄像头 ID")
        count = max(1, min(int(limit), 100))
        data = self._get_json(
            "/api/recordings",
            params={"camera_id": camera, "limit": count},
        )
        if not isinstance(data, dict) or not isinstance(data.get("recordings"), list):
            raise MiBeeNvrError("MiBeeNvr 录制列表响应格式异常")
        recordings = [
            _normalize_recording(raw)
            for raw in data["recordings"]
            if isinstance(raw, dict)
        ]
        recordings = [rec for rec in recordings if rec["id"]]
        total = _safe_int(data.get("total"), default=len(recordings))
        return {"recordings": recordings, "total": total}

    def download_recording(
        self,
        recording_id: str,
        dest_path: str | Path,
        *,
        timeout_sec: float | None = None,
        max_bytes: int | None = None,
    ) -> Path:
        self._require_configured()
        recording = validate_identifier(recording_id, "录像 ID")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = dest.with_name(dest.name + ".part")
        path = f"/api/recordings/{quote(recording, safe='')}/download"
        timeout = httpx.Timeout(
            float(timeout_sec or self._download_timeout_sec),
            connect=self._timeout_sec,
        )
        total = 0
        limit = int(max_bytes) if max_bytes is not None and int(max_bytes) > 0 else None
        try:
            with self._http.stream(
                "GET",
                self._url(path),
                auth=self._auth(),
                timeout=timeout,
            ) as response:
                if response.status_code >= 400:
                    try:
                        response.read()
                    except httpx.HTTPError:
                        pass
                    raise self._api_error(response, method="GET", path=path)
                with open(temp, "wb") as handle:
                    for chunk in response.iter_bytes(1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if limit is not None and total > limit:
                            raise MiBeeNvrError(
                                f"下载录像 {recording} 超过大小上限"
                                f"（{limit // (1024 * 1024)} MB），已中止"
                            )
                        handle.write(chunk)
            if total <= 0:
                raise MiBeeNvrError(
                    f"下载录像 {recording} 失败：MiBeeNvr 返回空文件"
                )
            temp.replace(dest)
            return dest
        except MiBeeNvrError:
            temp.unlink(missing_ok=True)
            raise
        except httpx.TimeoutException as exc:
            temp.unlink(missing_ok=True)
            raise MiBeeNvrError(f"下载录像 {recording} 超时") from exc
        except httpx.HTTPError as exc:
            temp.unlink(missing_ok=True)
            raise MiBeeNvrError(
                self._clean(f"下载录像 {recording} 失败：{exc}")
            ) from exc
        except OSError as exc:
            temp.unlink(missing_ok=True)
            raise MiBeeNvrError(
                f"保存录像文件失败：{type(exc).__name__}"
            ) from exc

    def delete_recording(
        self, recording_id: str, *, verify_remote_files: bool = True
    ) -> dict[str, Any]:
        """删除 MiBeeNvr 上的录像并确认 DB 记录与 VPS 磁盘文件均已消失。

        优先使用 MiBeeNvr API `DELETE /api/recordings/{id}`；若 API 不可用（405/501）
        或 API 删除后文件仍留在磁盘，则通过现有 SSH 配置兜底删除并再次校验。
        任何一步失败都会抛出 MiBeeNvrError，不静默当作成功。
        `verify_remote_files=False` 时仅完成 API 删除与 404 复核，返回待 SSH 复核的
        `remote_paths`，供调用方在批量下载后一次 SSH 校验，减少往返开销。
        """
        recording = validate_identifier(recording_id, "录像 ID")
        path = f"/api/recordings/{quote(recording, safe='')}"
        file_paths: list[str] = []
        existed_before = True
        try:
            raw = self._get_json(path)
        except MiBeeNvrApiError as exc:
            if exc.status_code == 404:
                existed_before = False
            else:
                raise MiBeeNvrError(
                    f"查询待删除录像 {recording} 失败：{self._clean(exc)}"
                ) from exc
        except MiBeeNvrError as exc:
            raise MiBeeNvrError(
                f"查询待删除录像 {recording} 失败：{self._clean(exc)}"
            ) from exc
        else:
            if not isinstance(raw, dict):
                raise MiBeeNvrError(f"查询待删除录像 {recording} 响应格式异常")
            file_paths = _recording_file_paths(raw)

        api_deleted = False
        api_unavailable = False
        try:
            self._request("DELETE", path)
            api_deleted = True
        except MiBeeNvrApiError as exc:
            if exc.status_code == 404:
                # 记录已不存在（幂等删除或删除前刚消失）；继续做接口/文件复核
                api_deleted = True
            elif exc.status_code in (405, 501):
                api_unavailable = True
            else:
                raise MiBeeNvrError(
                    f"删除 MiBeeNvr 录像 {recording} 失败：{self._clean(exc)}"
                ) from exc
        except MiBeeNvrError as exc:
            raise MiBeeNvrError(
                f"删除 MiBeeNvr 录像 {recording} 失败：{self._clean(exc)}"
            ) from exc

        if api_unavailable:
            if not file_paths:
                raise MiBeeNvrError(
                    f"删除 MiBeeNvr 录像 {recording} 失败：删除接口不可用且无法获取 VPS 文件路径"
                )
        else:
            try:
                self._get_json(path)
            except MiBeeNvrApiError as exc:
                if exc.status_code != 404:
                    raise MiBeeNvrError(
                        f"校验 MiBeeNvr 录像 {recording} 删除结果失败：{self._clean(exc)}"
                    ) from exc
            except MiBeeNvrError as exc:
                raise MiBeeNvrError(
                    f"校验 MiBeeNvr 录像 {recording} 删除结果失败：{self._clean(exc)}"
                ) from exc
            else:
                raise MiBeeNvrError(
                    f"删除 MiBeeNvr 录像 {recording} 失败：删除接口返回成功但录像记录仍然存在"
                )
            if not existed_before and not file_paths:
                result = {
                    "status": "already_deleted",
                    "recording_id": recording,
                    "verified": True,
                    "remote_files_checked": 0,
                    "remote_removed_via_ssh": 0,
                }
                if not verify_remote_files:
                    result["remote_paths"] = []
                return result

        remote_removed = 0
        if verify_remote_files:
            try:
                remote_removed = self._verify_remote_paths(file_paths)
            except Exception as exc:
                raise MiBeeNvrError(
                    f"删除 MiBeeNvr 录像 {recording} 后确认 VPS 文件不存在失败：{self._clean(exc)}"
                ) from exc

        result = {
            "status": "deleted_via_ssh" if api_unavailable else "deleted",
            "recording_id": recording,
            "verified": True,
            "remote_files_checked": len(file_paths) if verify_remote_files else 0,
            "remote_removed_via_ssh": remote_removed,
        }
        if not verify_remote_files:
            result["remote_paths"] = list(file_paths)
        return result

    def _verify_remote_paths(self, file_paths: list[str]) -> int:
        if not file_paths:
            return 0
        existing = self._remote_files.existing_many(file_paths)
        if not existing:
            return 0
        # MiBeeNvr 删除接口的磁盘删除是非致命的；文件仍在时通过 SSH 兜底删除并复核
        self._remote_files.remove_many(existing)
        if self._remote_files.existing_many(existing):
            raise RemoteFilesError("SSH 删除后 VPS 录像文件仍然存在")
        return len(existing)

    def verify_remote_files_deleted(self, paths: list[str]) -> dict[str, int]:
        """批量通过 SSH 复核/兜底删除 VPS 录像文件（用于单块多片段的统一清理校验）。"""
        targets = [str(path) for path in paths if str(path or "").strip()]
        try:
            removed = self._verify_remote_paths(targets)
        except Exception as exc:
            raise MiBeeNvrError(
                f"确认 VPS 录像文件不存在失败：{self._clean(exc)}"
            ) from exc
        return {
            "remote_files_checked": len(targets),
            "remote_removed_via_ssh": removed,
        }
