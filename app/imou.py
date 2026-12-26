"""乐橙开放平台 HTTP 客户端：签名、accessToken 缓存、设备/云录像/本地录像/回放地址。

接口契约（2026-12 官方文档 open.imoulife.com / open.imou.com）：
- 基础地址 https://openapi.lechange.cn/openapi
- 请求体 {"system": {ver, appId, sign, time, nonce}, "id": uuid, "params": {...}}
- sign = Base64(HMAC-SHA256("time:{time},nonce:{nonce},appSecret:{appSecret}", password))
  password = lowercase hex SHA-256(appSecret)
- accessToken 有效期 3 天；接口返回 TK1002 时刷新并重试一次
- device.detail.page 当前路径为 /openapi/v2/device.detail.page，分页参数 page/pageSize
- queryCloudRecords 使用 queryRange，下一页 beginTime=本批最大 endTime
- getCloudRecords 使用 count，下一页 endTime=本批最小 beginTime（减 1 秒避免边界重复）
- queryLocalRecords 查询设备本地录像（NVR/SD 卡）：queryRange="1-N"，下一页 beginTime=本批最大 endTime
- createDeviceFlvLive(playback/cloudRecord|localRecord) 单次跨度 ≤24 小时，可跨自然日
- createDeviceRecordHls 仅支持同一天（recordType 可为 cloudRecord 或 localRecord），作为 FLV 失败时的补充回退
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

import httpx

from .config import Settings
from .redact import redact_text
from .timeutil import (
    format_cloud_time,
    is_same_calendar_day,
    parse_cloud_time,
    parse_cloud_time_range,
)

DEVICE_DETAIL_PATH = "v2/device.detail.page"
CLOUD_RECORD_METHODS = frozenset({"queryCloudRecords", "getCloudRecords"})
LOCAL_RECORD_QUERY_METHOD = "queryLocalRecords"
RECORD_TYPES = frozenset({"cloud", "local"})
RECORD_TYPE_API = {"cloud": "cloudRecord", "local": "localRecord"}
TOKEN_TTL_SECONDS = 3 * 24 * 3600
FLV_PLAYBACK_MAX_SPAN = timedelta(hours=24)
DEVICE_PAGE_SIZE_LIMIT = 50
RECORD_PAGE_SIZE_LIMIT = 100
DEVICE_SOURCES = frozenset({"bind", "share", "bindAndShare"})

_CODE_HINTS: dict[str, str] = {
    "SN1001": "签名校验失败，请核对系统时间与 IMOU_APP_SECRET",
    "SN1005": "nonce 重复或时间偏差过大，请检查系统时间",
    "TK1002": "accessToken 过期或无效，请检查凭据与系统时间",
    "OP1002": "缺少必填参数",
    "OP1003": "参数不合法",
    "OP1009": "权限不足，请检查应用权限或设备授权",
    "OP1013": "接口总次数超限，请降低调用频率",
    "OP1014": "接口日限额超限，请明天再试",
    "OP1039": "分钟级限流，请稍后重试",
    "OP1040": "调用超限，请降低调用频率",
    "OP1019": "该时间段无录像（云录像请确认已开通云存储；本地录像请确认设备在线且本地有录像）",
    "OP1021": "获取播放地址失败，请检查直播状态与套餐",
    "OP1022": "需在 App 中开启云解码授权",
    "FL1003": "当前使用带宽超过额度限制，请在乐橙开放平台确认带宽/流量套餐",
    "FL1005": "开发者没有可用带宽且剩余流量不足，请在乐橙开放平台确认带宽/流量套餐",
    "FL1006": "回放并发路数已达套餐上限，请稍后重试或升级套餐",
    "RC1001": "云/本地录像不存在",
    "SUB1001": "子账号无接口权限",
    "SUB1002": "子账号无接口权限",
    "SUB1005": "子账号 token 过期，请重新获取",
    "SUB1006": "子账号与设备无授权",
    "SUB1008": "子账号未绑定应用",
    "DV1007": "设备离线或超时",
    "DV1009": "设备正忙，请稍后重试",
    "DV1012": "分享/授权设备权限不足",
    "DV1019": "设备能力集不支持",
    "DV1020": "通道离线",
    "DV1026": "设备不支持此功能",
    "DV1028": "设备未绑定或通道不存在",
    "DV1030": "设备休眠，请先唤醒",
    "DV2003": "设备未声明该能力（设备或固件不支持）",
    "DV2007": "channelId 与接口范围不匹配",
    "DV2008": "请求混用设备级与通道级参数",
    "DV2009": "productId 与设备不一致",
    "DV2011": "设备无该能力权限",
    "OP_SUB_NO_USE": "该接口不支持子账号/用户模式 token，请使用管理员 accessToken",
}


class ImouError(RuntimeError):
    """乐橙客户端基础异常。"""


class ImouNotConfiguredError(ImouError):
    def __init__(self, missing: list[str] | None = None):
        self.missing = list(missing or [])
        names = " / ".join(self.missing) if self.missing else "IMOU_APP_ID / IMOU_APP_SECRET"
        super().__init__(
            f"未配置乐橙凭据（{names}）：请在项目根目录 .env 中设置后重启服务"
        )


class ImouApiError(ImouError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        method: str | None = None,
        http_status: int | None = None,
        raw_msg: str | None = None,
    ):
        self.code = str(code)
        self.message = message
        self.method = method
        self.http_status = http_status
        self.raw_msg = raw_msg
        super().__init__(message)


# ---------------------------------------------------------------------------
# 签名（标准向量见 tests/test_imou_sign.py）
# ---------------------------------------------------------------------------


def derive_password(app_secret: str) -> str:
    """password = lowercase hex SHA-256(appSecret)。"""
    return hashlib.sha256(app_secret.encode("utf-8")).hexdigest().lower()


def make_sign(app_secret: str, timestamp: int, nonce: str) -> str:
    """sign = Base64(HMAC-SHA256("time:{time},nonce:{nonce},appSecret:{appSecret}", password))。"""
    password = derive_password(app_secret)
    source = f"time:{int(timestamp)},nonce:{nonce},appSecret:{app_secret}"
    digest = hmac.new(
        password.encode("utf-8"), source.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def build_system(
    app_id: str,
    app_secret: str,
    *,
    timestamp: int | float | None = None,
    nonce: str | None = None,
) -> dict[str, Any]:
    ts = int(time.time() if timestamp is None else timestamp)
    nonce_value = nonce or str(uuid.uuid4())
    return {
        "ver": "1.0",
        "appId": app_id,
        "sign": make_sign(app_secret, ts, nonce_value),
        "time": ts,
        "nonce": nonce_value,
    }


def build_payload(
    app_id: str,
    app_secret: str,
    params: Mapping[str, Any] | None,
    *,
    timestamp: int | float | None = None,
    nonce: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "system": build_system(
            app_id, app_secret, timestamp=timestamp, nonce=nonce
        ),
        "id": request_id or str(uuid.uuid4()),
        "params": dict(params or {}),
    }


def _api_error_message(
    method: str, code: str, server_msg: str, *, secrets: tuple[str, ...] = ()
) -> str:
    hint = _CODE_HINTS.get(code)
    clean_server = redact_text(server_msg, secrets=secrets, limit=200) if server_msg else ""
    if hint and clean_server and clean_server not in hint:
        detail = f"{hint}（服务端：{clean_server}）"
    elif hint:
        detail = hint
    else:
        detail = clean_server or "未知错误"
    return f"乐橙接口 {method} 返回错误 {code}：{detail}"


# ---------------------------------------------------------------------------
# 凭据校验辅助
# ---------------------------------------------------------------------------


def _require_text(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    return text


def _validate_int_range(value: Any, label: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是整数") from exc
    if number < low or number > high:
        raise ValueError(f"{label} 必须在 {low} 到 {high} 之间")
    return number


def _validate_playback_url(url: Any, method: str) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ImouApiError(
            "INVALID_RESPONSE", f"乐橙接口 {method} 未返回播放地址", method=method
        )
    value = url.strip()
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ImouApiError(
            "INVALID_RESPONSE", f"乐橙接口 {method} 返回的播放地址格式非法", method=method
        )
    return value


def normalize_record_type(value: Any = None) -> str:
    """规范化录像类型：cloud（云录像，默认）或 local（设备本地录像）。"""
    text = str(value if value is not None else "cloud").strip().lower()
    if not text:
        text = "cloud"
    if text not in RECORD_TYPES:
        raise ValueError("record_type 只能是 cloud 或 local")
    return text


def _normalize_channel(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    channel_id = raw.get("channelId")
    if channel_id is None or str(channel_id).strip() == "":
        return None
    resolutions: list[dict[str, Any]] = []
    for item in raw.get("resolutions") or []:
        if isinstance(item, dict):
            resolutions.append(
                {
                    "name": item.get("name"),
                    "imageSize": item.get("imageSize"),
                    "streamType": item.get("streamType"),
                }
            )
    return {
        "channelId": str(channel_id),
        "channelName": str(raw.get("channelName") or f"通道 {channel_id}"),
        "channelStatus": raw.get("channelStatus"),
        "cameraStatus": raw.get("cameraStatus"),
        "csStatus": raw.get("csStatus"),
        "channelPicUrl": raw.get("channelPicUrl"),
        "resolutions": resolutions,
    }


def _normalize_device(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    device_id = raw.get("deviceId")
    if device_id is None or str(device_id).strip() == "":
        return None
    channels = [
        channel
        for channel in (_normalize_channel(item) for item in raw.get("channelList") or [])
        if channel is not None
    ]
    return {
        "deviceId": str(device_id),
        "deviceName": str(raw.get("deviceName") or device_id),
        "deviceModel": raw.get("deviceModel"),
        "deviceStatus": raw.get("deviceStatus"),
        "source": raw.get("source"),
        "channelNum": raw.get("channelNum"),
        "channels": channels,
    }


def _normalize_cloud_record(
    raw: Any, default_device_id: str, default_channel_id: str
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        begin_dt = parse_cloud_time(str(raw.get("beginTime") or ""))
        end_dt = parse_cloud_time(str(raw.get("endTime") or ""))
    except ValueError as exc:
        raise ImouApiError(
            "INVALID_RESPONSE",
            "云录像记录缺少有效的时间字段（beginTime / endTime）",
        ) from exc

    record_id = str(raw.get("recordId") or "").strip()
    device_id = str(raw.get("deviceId") or default_device_id)
    channel_id = str(raw.get("channelId") or default_channel_id)
    size = raw.get("size")
    if not record_id:
        # 极少数响应缺少 recordId 时生成稳定标识，保证去重与数据库唯一键可用。
        seed = "|".join(
            [
                device_id,
                channel_id,
                format_cloud_time(begin_dt),
                format_cloud_time(end_dt),
                str(size or ""),
                str(raw.get("recordRegionId") or ""),
                str(raw.get("thumbUrl") or ""),
            ]
        )
        record_id = "auto-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]

    encrypt_mode: int | None
    try:
        encrypt_mode = (
            None if raw.get("encryptMode") is None else int(raw.get("encryptMode"))
        )
    except (TypeError, ValueError):
        encrypt_mode = None

    return {
        "record_id": record_id,
        "device_id": device_id,
        "channel_id": channel_id,
        "begin_time": format_cloud_time(begin_dt),
        "end_time": format_cloud_time(end_dt),
        "size": None if size is None else str(size),
        "thumb_url": raw.get("thumbUrl"),
        "encrypt_mode": encrypt_mode,
        "record_region_id": raw.get("recordRegionId"),
        "type": None if raw.get("type") is None else str(raw.get("type")),
        "record_type": "cloud",
        "raw": raw,
    }


def _normalize_local_record(
    raw: Any, default_device_id: str, default_channel_id: str
) -> dict[str, Any] | None:
    """规范化 queryLocalRecords 返回的本地录像片段（按设备路径 recordId 标识）。"""
    if not isinstance(raw, dict):
        return None
    try:
        begin_dt = parse_cloud_time(str(raw.get("beginTime") or ""))
        end_dt = parse_cloud_time(str(raw.get("endTime") or ""))
    except ValueError as exc:
        raise ImouApiError(
            "INVALID_RESPONSE",
            "本地录像记录缺少有效的时间字段（beginTime / endTime）",
            method=LOCAL_RECORD_QUERY_METHOD,
        ) from exc

    record_id = str(raw.get("recordId") or raw.get("fileName") or "").strip()
    device_id = str(raw.get("deviceId") or default_device_id)
    channel_id = str(raw.get("channelId") or raw.get("channelID") or default_channel_id)
    file_length = raw.get("fileLength")
    if file_length is None:
        file_length = raw.get("size")
    if not record_id:
        seed = "|".join(
            [
                device_id,
                channel_id,
                format_cloud_time(begin_dt),
                format_cloud_time(end_dt),
                str(file_length or ""),
                str(raw.get("type") or ""),
            ]
        )
        record_id = "auto-local-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]

    return {
        "record_id": record_id,
        "device_id": device_id,
        "channel_id": channel_id,
        "begin_time": format_cloud_time(begin_dt),
        "end_time": format_cloud_time(end_dt),
        "size": None if file_length is None else str(file_length),
        "thumb_url": None,
        "encrypt_mode": None,
        "record_region_id": None,
        "type": None if raw.get("type") is None else str(raw.get("type")),
        "record_type": "local",
        "raw": raw,
    }


class ImouClient:
    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] | None = None,
        nonce_factory: Callable[[], str] | None = None,
        request_id_factory: Callable[[], str] | None = None,
    ):
        self._api_base = str(settings.imou_api_base).rstrip("/")
        self._app_id = settings.imou_app_id.strip()
        self._app_secret = settings.imou_app_secret.strip()
        self._timeout_sec = int(settings.imou_http_timeout_sec)
        self._refresh_margin = int(settings.imou_token_refresh_margin_sec)
        self._default_query_page_size = int(settings.cloud_query_page_size)
        self._default_query_max_pages = int(settings.cloud_query_max_pages)

        self._clock = clock or time.time
        self._nonce_factory = nonce_factory or (lambda: str(uuid.uuid4()))
        self._request_id_factory = request_id_factory or (lambda: str(uuid.uuid4()))
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(
            timeout=httpx.Timeout(self._timeout_sec), trust_env=True
        )
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._token_lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._app_id and self._app_secret)

    def missing_environment(self) -> list[str]:
        missing: list[str] = []
        if not self._app_id:
            missing.append("IMOU_APP_ID")
        if not self._app_secret:
            missing.append("IMOU_APP_SECRET")
        return missing

    def close(self) -> None:
        try:
            self._http.close()
        except Exception:
            pass

    def _require_configured(self) -> None:
        if not self.configured:
            raise ImouNotConfiguredError(self.missing_environment())

    # ---------------- HTTP / 签名 / token ----------------

    def _post(
        self, method: str, params: Mapping[str, Any], *, path: str | None = None
    ) -> dict[str, Any]:
        self._require_configured()
        rel_path = (path or method).lstrip("/")
        url = f"{self._api_base}/{rel_path}"
        timestamp = int(self._clock())
        nonce = self._nonce_factory()
        request_id = self._request_id_factory()
        payload = build_payload(
            self._app_id,
            self._app_secret,
            params,
            timestamp=timestamp,
            nonce=nonce,
            request_id=request_id,
        )
        try:
            response = self._http.post(
                url,
                json=payload,
                timeout=httpx.Timeout(self._timeout_sec),
                headers={"Content-Type": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise ImouApiError(
                "NETWORK_TIMEOUT",
                f"乐橙接口 {method} 请求超时（{self._timeout_sec} 秒）",
                method=method,
            ) from exc
        except httpx.HTTPError as exc:
            raise ImouApiError(
                "NETWORK_ERROR",
                f"乐橙接口 {method} 网络请求失败（{type(exc).__name__}）",
                method=method,
            ) from exc

        body: Any = None
        try:
            body = response.json()
        except ValueError:
            body = None

        result = body.get("result") if isinstance(body, dict) else None
        code = str(result.get("code")) if isinstance(result, dict) and result.get("code") is not None else ""
        server_msg = str(result.get("msg") or "") if isinstance(result, dict) else ""

        if code and code != "0":
            raise ImouApiError(
                code,
                _api_error_message(method, code, server_msg, secrets=(self._app_secret,)),
                method=method,
                http_status=response.status_code,
                raw_msg=redact_text(server_msg, secrets=(self._app_secret,), limit=500),
            )

        if response.status_code >= 400:
            raise ImouApiError(
                f"HTTP_{response.status_code}",
                f"乐橙接口 {method} 返回 HTTP {response.status_code}",
                method=method,
                http_status=response.status_code,
            )
        if not isinstance(body, dict) or not isinstance(result, dict):
            raise ImouApiError(
                "INVALID_RESPONSE",
                f"乐橙接口 {method} 返回了无法解析的响应",
                method=method,
                http_status=response.status_code,
            )
        if code != "0":
            raise ImouApiError(
                "INVALID_RESPONSE",
                f"乐橙接口 {method} 响应缺少有效的返回码",
                method=method,
                http_status=response.status_code,
            )
        data = result.get("data")
        if data is None:
            return {}
        if isinstance(data, dict):
            return data
        return {"data": data}

    def _api_call(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        use_token: bool = True,
        path: str | None = None,
        allow_token_retry: bool = True,
    ) -> dict[str, Any]:
        if not use_token:
            return self._post(method, params, path=path)

        token = self.get_token()
        call_params = {**dict(params), "token": token}
        try:
            return self._post(method, call_params, path=path)
        except ImouApiError as exc:
            if exc.code != "TK1002" or not allow_token_retry:
                raise
        new_token = self.get_token(force_refresh=True, stale_token=token)
        retry_params = {**dict(params), "token": new_token}
        return self._post(method, retry_params, path=path)

    def get_token(
        self, *, force_refresh: bool = False, stale_token: str | None = None
    ) -> str:
        """获取/缓存管理员 accessToken（有效期最多 3 天）。"""
        self._require_configured()
        with self._token_lock:
            now = float(self._clock())
            usable = bool(
                self._token
                and now < self._token_expires_at - max(0, self._refresh_margin)
            )
            if usable and not force_refresh:
                return self._token  # type: ignore[return-value]
            if (
                usable
                and force_refresh
                and stale_token is not None
                and self._token != stale_token
            ):
                # 其他线程已用 TK1002 触发过刷新，本次直接复用新 token。
                return self._token  # type: ignore[return-value]

            data = self._post("accessToken", {})
            token = data.get("accessToken") or data.get("token")
            if not isinstance(token, str) or not token.strip():
                raise ImouApiError(
                    "INVALID_RESPONSE",
                    "accessToken 接口未返回 token",
                    method="accessToken",
                )
            token = token.strip()
            expire_raw = data.get("expireTime")
            try:
                ttl = float(expire_raw) if expire_raw is not None else TOKEN_TTL_SECONDS
            except (TypeError, ValueError):
                ttl = float(TOKEN_TTL_SECONDS)
            if ttl <= 0:
                ttl = float(TOKEN_TTL_SECONDS)
            ttl = min(ttl, float(TOKEN_TTL_SECONDS))
            self._token = token
            self._token_expires_at = now + ttl
            return token

    # ---------------- 设备 ----------------

    def list_devices_page(
        self, page: int = 1, page_size: int = 20, source: str = "bindAndShare"
    ) -> dict[str, Any]:
        page = _validate_int_range(page, "page", 1, 1_000_000)
        page_size = _validate_int_range(
            page_size, "pageSize", 1, DEVICE_PAGE_SIZE_LIMIT
        )
        if source not in DEVICE_SOURCES:
            raise ValueError("source 只能是 bind / share / bindAndShare")
        data = self._api_call(
            "device.detail.page",
            {"page": page, "pageSize": page_size, "source": source},
            path=DEVICE_DETAIL_PATH,
        )
        raw_devices = data.get("deviceList") or []
        if not isinstance(raw_devices, list):
            raise ImouApiError(
                "INVALID_RESPONSE", "device.detail.page 响应中的 deviceList 格式非法"
            )
        devices = [
            device
            for device in (_normalize_device(item) for item in raw_devices)
            if device is not None
        ]
        count_raw = data.get("count")
        try:
            count = int(count_raw) if count_raw is not None else len(devices)
        except (TypeError, ValueError):
            count = len(devices)
        return {"devices": devices, "count": count, "page": page, "page_size": page_size}

    def list_devices(
        self,
        *,
        source: str = "bindAndShare",
        page_size: int = DEVICE_PAGE_SIZE_LIMIT,
        fetch_all: bool = True,
        max_pages: int = 10,
    ) -> dict[str, Any]:
        """查询设备与通道；默认自动翻页（上限 max_pages，避免异常循环）。"""
        page_size = _validate_int_range(
            page_size, "pageSize", 1, DEVICE_PAGE_SIZE_LIMIT
        )
        max_pages = _validate_int_range(max_pages, "max_pages", 1, 100)
        devices: list[dict[str, Any]] = []
        page = 1
        pages = 0
        complete = False
        while page <= max_pages:
            result = self.list_devices_page(page, page_size, source)
            batch = result["devices"]
            devices.extend(batch)
            pages += 1
            if len(batch) < page_size:
                complete = True
                break
            if not fetch_all:
                break
            page += 1
        return {
            "devices": devices,
            "fetched_pages": pages,
            "complete": complete or not fetch_all,
            "page_size": page_size,
        }

    # ---------------- 云录像查询 ----------------

    def query_cloud_records(
        self,
        device_id: str,
        channel_id: str,
        begin: str | datetime,
        end: str | datetime,
        *,
        method: str = "queryCloudRecords",
        page_size: int | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        """按时间段分页查询云录像片段，返回按开始时间升序去重后的列表。

        queryCloudRecords（正序）：传 queryRange="1-N"；下一页 beginTime=本批最大 endTime。
        getCloudRecords（倒序）：传 count=N；下一页 endTime=本批最小 beginTime - 1 秒。
        """
        if method not in CLOUD_RECORD_METHODS:
            raise ValueError("method 只能是 queryCloudRecords 或 getCloudRecords")
        device_id = _require_text(device_id, "device_id")
        channel_id = _require_text(channel_id, "channel_id")
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        page_size = _validate_int_range(
            self._default_query_page_size if page_size is None else page_size,
            "page_size",
            1,
            RECORD_PAGE_SIZE_LIMIT,
        )
        max_pages = _validate_int_range(
            self._default_query_max_pages if max_pages is None else max_pages,
            "max_pages",
            1,
            10_000,
        )

        records: list[dict[str, Any]] = []
        seen: set[str] = set()

        def collect(raw_records: Any) -> tuple[list[dict[str, Any]], int]:
            if raw_records is None:
                raw_records = []
            if not isinstance(raw_records, list):
                raise ImouApiError(
                    "INVALID_RESPONSE", f"{method} 响应中的 records 格式非法", method=method
                )
            normalized: list[dict[str, Any]] = []
            for raw in raw_records:
                record = _normalize_cloud_record(raw, device_id, channel_id)
                if record is None:
                    continue
                normalized.append(record)
                if record["record_id"] not in seen:
                    seen.add(record["record_id"])
                    records.append(record)
            return normalized, len(raw_records)

        pages = 0
        if method == "queryCloudRecords":
            cursor = begin_dt
            while cursor < end_dt:
                if pages >= max_pages:
                    raise ImouApiError(
                        "PAGINATION_LIMIT",
                        f"云录像查询超过最大页数（{max_pages}），请缩小时间范围",
                        method=method,
                    )
                params = {
                    "deviceId": device_id,
                    "channelId": channel_id,
                    "beginTime": format_cloud_time(cursor),
                    "endTime": format_cloud_time(end_dt),
                    "queryRange": f"1-{page_size}",
                }
                try:
                    data = self._api_call(method, params)
                except ImouApiError as exc:
                    if exc.code == "OP1019":
                        break
                    raise
                batch, raw_len = collect(data.get("records"))
                pages += 1
                if raw_len == 0 or raw_len < page_size or not batch:
                    break
                max_end = max(parse_cloud_time(rec["end_time"]) for rec in batch)
                if max_end >= end_dt or max_end <= cursor:
                    break
                cursor = max_end
        else:
            cursor = end_dt
            while cursor > begin_dt:
                if pages >= max_pages:
                    raise ImouApiError(
                        "PAGINATION_LIMIT",
                        f"云录像查询超过最大页数（{max_pages}），请缩小时间范围",
                        method=method,
                    )
                params = {
                    "deviceId": device_id,
                    "channelId": channel_id,
                    "beginTime": format_cloud_time(begin_dt),
                    "endTime": format_cloud_time(cursor),
                    "count": page_size,
                }
                try:
                    data = self._api_call(method, params)
                except ImouApiError as exc:
                    if exc.code == "OP1019":
                        break
                    raise
                batch, raw_len = collect(data.get("records"))
                pages += 1
                if raw_len == 0 or raw_len < page_size or not batch:
                    break
                min_begin = min(parse_cloud_time(rec["begin_time"]) for rec in batch)
                next_cursor = min_begin - timedelta(seconds=1)
                if next_cursor >= cursor:
                    break
                cursor = next_cursor

        records.sort(
            key=lambda rec: (rec["begin_time"], rec["end_time"], rec["record_id"])
        )
        return records

    # ---------------- 设备本地录像查询 ----------------

    def query_local_records(
        self,
        device_id: str,
        channel_id: str,
        begin: str | datetime,
        end: str | datetime,
        *,
        file_type: str = "All",
        page_size: int | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        """分页查询设备本地录像片段（NVR/SD 卡），返回按开始时间升序去重后的列表。

        使用兼容接口 queryLocalRecords：queryRange="1-N"（N≤100），
        下一页 beginTime=本批最大 endTime；同时传 type（默认 All）。
        OP1019（该时间段无录像）按空结果处理；按 recordId 去重。
        """
        device_id = _require_text(device_id, "device_id")
        channel_id = _require_text(channel_id, "channel_id")
        file_type = _require_text(file_type, "type")
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        page_size = _validate_int_range(
            self._default_query_page_size if page_size is None else page_size,
            "page_size",
            1,
            RECORD_PAGE_SIZE_LIMIT,
        )
        max_pages = _validate_int_range(
            self._default_query_max_pages if max_pages is None else max_pages,
            "max_pages",
            1,
            10_000,
        )

        records: list[dict[str, Any]] = []
        seen: set[str] = set()
        pages = 0
        cursor = begin_dt
        while cursor < end_dt:
            if pages >= max_pages:
                raise ImouApiError(
                    "PAGINATION_LIMIT",
                    f"本地录像查询超过最大页数（{max_pages}），请缩小时间范围",
                    method=LOCAL_RECORD_QUERY_METHOD,
                )
            params = {
                "deviceId": device_id,
                "channelId": channel_id,
                "beginTime": format_cloud_time(cursor),
                "endTime": format_cloud_time(end_dt),
                "type": file_type,
                "queryRange": f"1-{page_size}",
            }
            try:
                data = self._api_call(LOCAL_RECORD_QUERY_METHOD, params)
            except ImouApiError as exc:
                if exc.code == "OP1019":
                    break
                raise
            raw_records = data.get("records")
            if raw_records is None:
                raw_records = []
            if not isinstance(raw_records, list):
                raise ImouApiError(
                    "INVALID_RESPONSE",
                    f"{LOCAL_RECORD_QUERY_METHOD} 响应中的 records 格式非法",
                    method=LOCAL_RECORD_QUERY_METHOD,
                )
            batch: list[dict[str, Any]] = []
            for raw in raw_records:
                record = _normalize_local_record(raw, device_id, channel_id)
                if record is None:
                    continue
                batch.append(record)
                if record["record_id"] not in seen:
                    seen.add(record["record_id"])
                    records.append(record)
            pages += 1
            raw_len = len(raw_records)
            if raw_len == 0 or raw_len < page_size or not batch:
                break
            max_end = max(parse_cloud_time(rec["end_time"]) for rec in batch)
            if max_end >= end_dt or max_end <= cursor:
                break
            cursor = max_end

        records.sort(
            key=lambda rec: (rec["begin_time"], rec["end_time"], rec["record_id"])
        )
        return records

    # ---------------- 回放地址 ----------------

    def create_device_flv_live(
        self,
        device_id: str,
        channel_id: str,
        begin: str | datetime,
        end: str | datetime,
        *,
        record_type: str = "cloud",
    ) -> dict[str, Any]:
        device_id = _require_text(device_id, "device_id")
        channel_id = _require_text(channel_id, "channel_id")
        record_type = normalize_record_type(record_type)
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        if end_dt - begin_dt > FLV_PLAYBACK_MAX_SPAN:
            raise ValueError(
                "createDeviceFlvLive 回放跨度不能超过 24 小时，请先拆分为 ≤24 小时的时间段"
            )
        data = self._api_call(
            "createDeviceFlvLive",
            {
                "deviceId": device_id,
                "channelId": channel_id,
                "type": "playback",
                "beginTime": format_cloud_time(begin_dt),
                "endTime": format_cloud_time(end_dt),
                "recordType": RECORD_TYPE_API[record_type],
            },
        )
        flv_hd = data.get("flvHD")
        flv = data.get("flv")
        if flv_hd:
            url, quality = flv_hd, "hd"
        elif flv:
            url, quality = flv, "sd"
        else:
            raise ImouApiError(
                "INVALID_RESPONSE",
                "createDeviceFlvLive 未返回 FLV 回放地址",
                method="createDeviceFlvLive",
            )
        return {
            "url": _validate_playback_url(url, "createDeviceFlvLive"),
            "protocol": "flv",
            "method": "createDeviceFlvLive",
            "quality": quality,
        }

    def create_device_record_hls(
        self,
        device_id: str,
        channel_id: str,
        begin: str | datetime,
        end: str | datetime,
        *,
        record_type: str = "cloud",
    ) -> dict[str, Any]:
        device_id = _require_text(device_id, "device_id")
        channel_id = _require_text(channel_id, "channel_id")
        record_type = normalize_record_type(record_type)
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        if not is_same_calendar_day(begin_dt, end_dt):
            raise ValueError(
                "createDeviceRecordHls 仅支持起始与结束时间在同一自然日，请缩短时间段"
            )
        data = self._api_call(
            "createDeviceRecordHls",
            {
                "deviceId": device_id,
                "channelId": channel_id,
                "beginTime": format_cloud_time(begin_dt),
                "endTime": format_cloud_time(end_dt),
                "recordType": RECORD_TYPE_API[record_type],
            },
        )
        return {
            "url": _validate_playback_url(data.get("url"), "createDeviceRecordHls"),
            "protocol": "hls",
            "method": "createDeviceRecordHls",
            "quality": "default",
        }

    def create_playback_url(
        self,
        device_id: str,
        channel_id: str,
        begin: str | datetime,
        end: str | datetime,
        *,
        allow_hls_fallback: bool = True,
        record_type: str = "cloud",
    ) -> dict[str, Any]:
        """优先 createDeviceFlvLive；失败且同一自然日时回退 createDeviceRecordHls。"""
        record_type = normalize_record_type(record_type)
        begin_dt, end_dt = parse_cloud_time_range(begin, end)
        try:
            return self.create_device_flv_live(
                device_id,
                channel_id,
                begin_dt,
                end_dt,
                record_type=record_type,
            )
        except ImouApiError as flv_error:
            if not allow_hls_fallback:
                raise
            if is_same_calendar_day(begin_dt, end_dt):
                try:
                    return self.create_device_record_hls(
                        device_id,
                        channel_id,
                        begin_dt,
                        end_dt,
                        record_type=record_type,
                    )
                except ImouApiError as hls_error:
                    raise ImouApiError(
                        "PLAYBACK_FAILED",
                        f"生成回放地址失败：FLV 接口失败（{flv_error}）；"
                        f"HLS 回退失败（{hls_error}）",
                        method="createDeviceRecordHls",
                    ) from hls_error
            raise ImouApiError(
                flv_error.code,
                f"生成回放地址失败：{flv_error}；"
                "该时段跨自然日，createDeviceRecordHls 仅支持同一天，无法回退",
                method=flv_error.method,
                http_status=flv_error.http_status,
            ) from flv_error
