"""大华设备网络 SDK（NetSDK）局域网直连：录像查询与快速下载。

参考官方发布包 General_NetSDK_Eng_CSharp_Win64_IS_V3.058.0000004.0.R.2410211：
- Demos/PlayBackAndDownloadDemo/NetSDKCS/NetSDK.cs（QueryRecordFile / DownloadByTime / StopDownload / GetDownloadPos）
- Demos/PlayBackAndDownloadDemo/PlayBackAndDownloadDemo/PlayBackAndDownLoadDemo.cs（登录、设码流、按时间下载）
- Demos/PlayBackAndDownloadDemo/NetSDKCS/NetSDKStruct.cs（NET_TIME / NET_RECORDFILE_INFO / NET_DEVICEINFO_Ex）

本模块通过 ctypes 调用 SDK 的 dhnetsdk.dll，按官方 Demo 的流程：
    CLIENT_InitEx -> CLIENT_LoginEx2 -> CLIENT_SetDeviceMode(RECORD_STREAM_TYPE)
    -> CLIENT_QueryRecordFile / CLIENT_DownloadByTimeEx -> CLIENT_StopDownload -> CLIENT_Logout

SDK 二进制不提交 Git；通过 DAHUA_NETSDK_DIR 指向本机解压的 libs 目录。
"""
from __future__ import annotations

import atexit
import ctypes
import json
import logging
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from .config import DEFAULT_DAHUA_NVR_ID, DahuaNvrConfig, Settings

logger = logging.getLogger("monitor_video.dahua")

OFFICIAL_SDK_REFERENCE = (
    "General_NetSDK_Eng_CSharp_Win64_IS_V3.058.0000004.0.R.2410211 / PlayBackAndDownloadDemo"
)
SDK_DLL_NAME = "dhnetsdk.dll"

# EM_QUERY_RECORD_TYPE.ALL
EM_QUERY_RECORD_TYPE_ALL = 0
# EM_USEDEV_MODE.RECORD_STREAM_TYPE（枚举序号 6）
EM_USEDEV_MODE_RECORD_STREAM_TYPE = 6
# EM_STREAM_TYPE：MAIN=1, EXTRA_1=2
STREAM_TYPE_VALUES = {"main": 1, "sub": 2}
# 官方 Demo：回调 dwDownLoadSize 强转 int 后 -1=结束，-2=失败
DOWNLOAD_END = 0xFFFFFFFF
DOWNLOAD_FAILED = 0xFFFFFFFE

_MAX_RECORDS = 2000
_TZ_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
_CHANNEL_MAP_ITEM_RE = re.compile(r"^([A-Za-z0-9_.-]+)=(\d+)$")

# CLIENT_GetLastError 常见错误码（0x80000000 位为失败标志）
_SDK_ERRORS: dict[int, str] = {
    0x80000002: "网络错误",
    0x80000003: "设备协议不匹配",
    0x80000004: "无效句柄",
    0x80000005: "打开通道失败",
    0x80000007: "用户参数不合法",
    0x80000008: "SDK 初始化失败",
    0x80000009: "SDK 清理/未初始化错误",
    0x80000017: "设备不支持该操作",
    0x80000018: "未找到录像文件",
    0x8000001D: "SDK 未初始化",
    0x80000064: "密码不正确",
    0x80000065: "账户不存在",
    0x80000066: "等待登录返回超时",
    0x80000067: "账户已登录",
    0x80000068: "账户已被锁定",
    0x80000069: "账户在黑名单中",
    0x8000006A: "系统资源不足，设备忙",
    0x8000006B: "连接超时，请检查网络后重试",
    0x8000006C: "网络连接失败",
    0x8000006D: "登录成功但创建视频通道失败，请检查网络连接",
    0x8000006E: "超过最大连接数",
    0x8000006F: "设备仅支持协议 3",
    0x80000070: "UKey 丢失或信息错误",
    0x80000071: "客户端 IP 无权登录设备",
    0x80000075: "用户名或密码错误",
}

_ACTIVE_CALLBACKS: dict[int, "_DownloadContext"] = {}
_ACTIVE_CALLBACKS_LOCK = threading.Lock()
_CALLBACK_COUNTER = 0
_LIBRARIES: dict[str, "DahuaSdkLibrary"] = {}
_LIBRARIES_LOCK = threading.Lock()


class DahuaNetSdkError(RuntimeError):
    """大华 NetSDK 直连失败（消息可读且不含凭据）。"""


class DahuaNotConfiguredError(DahuaNetSdkError):
    def __init__(self, missing: list[str] | None = None):
        self.missing = list(missing or [])
        super().__init__(
            "未配置大华 NVR 直连（"
            + " / ".join(self.missing or ["DAHUA_NVR_HOST", "DAHUA_NVR_USERNAME", "DAHUA_NVR_PASSWORD"])
            + "）：请在项目根目录 .env 中设置后重启服务"
        )


class DahuaSdkUnavailableError(DahuaNetSdkError):
    """SDK 文件缺失、DLL 加载失败或非 Windows 平台。"""


class DahuaApiError(DahuaNetSdkError):
    def __init__(self, message: str, *, code: int | None = None):
        self.code = code
        super().__init__(message)


class DahuaDownloadCancelled(RuntimeError):
    """下载被调用方取消。"""


class DahuaSdkTimeout(DahuaNetSdkError):
    """下载等待超时。"""


# ---------------- 官方结构体 ----------------


class NET_TIME(ctypes.Structure):
    _fields_ = [
        ("dwYear", ctypes.c_uint32),
        ("dwMonth", ctypes.c_uint32),
        ("dwDay", ctypes.c_uint32),
        ("dwHour", ctypes.c_uint32),
        ("dwMinute", ctypes.c_uint32),
        ("dwSecond", ctypes.c_uint32),
    ]


class NET_RECORDFILE_INFO(ctypes.Structure):
    _fields_ = [
        ("ch", ctypes.c_uint32),
        ("filename", ctypes.c_char * 124),
        ("framenum", ctypes.c_uint32),
        ("size", ctypes.c_uint32),
        ("starttime", NET_TIME),
        ("endtime", NET_TIME),
        ("driveno", ctypes.c_uint32),
        ("startcluster", ctypes.c_uint32),
        ("nRecordFileType", ctypes.c_ubyte),
        ("bImportantRecID", ctypes.c_ubyte),
        ("bHint", ctypes.c_ubyte),
        ("bRecType", ctypes.c_ubyte),
    ]


class NET_DEVICEINFO_Ex(ctypes.Structure):
    _fields_ = [
        ("sSerialNumber", ctypes.c_char * 48),
        ("nAlarmInPortNum", ctypes.c_int),
        ("nAlarmOutPortNum", ctypes.c_int),
        ("nDiskNum", ctypes.c_int),
        ("nDVRType", ctypes.c_int),
        ("nChanNum", ctypes.c_int),
        ("byLimitLoginTime", ctypes.c_ubyte),
        ("byLeftLogTimes", ctypes.c_ubyte),
        ("bReserved", ctypes.c_ubyte * 2),
        ("nLockLeftTime", ctypes.c_int),
        ("Reserved", ctypes.c_ubyte * 24),
    ]


class NET_SNAP_PARAMS(ctypes.Structure):
    _fields_ = [
        ("Channel", ctypes.c_uint32),
        ("Quality", ctypes.c_uint32),
        ("ImageSize", ctypes.c_uint32),
        ("mode", ctypes.c_uint32),
        ("InterSnap", ctypes.c_uint32),
        ("CmdSerial", ctypes.c_uint32),
        ("Reserved", ctypes.c_uint32 * 4),
    ]


class NET_IN_SNAP_PIC_TO_FILE_PARAM(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("stuParam", NET_SNAP_PARAMS),
        ("szFilePath", ctypes.c_char * 260),
    ]


class NET_OUT_SNAP_PIC_TO_FILE_PARAM(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("szPicBuf", ctypes.c_void_p),
        ("dwPicBufLen", ctypes.c_uint32),
        ("dwPicBufRetLen", ctypes.c_uint32),
    ]


# CLIENT_SnapPictureToFile 的 JPEG 缓冲区上限（单帧 720p/1080p 通常 < 1MB）
SNAPSHOT_MAX_BYTES = 8 * 1024 * 1024


class _DownloadContext:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.failed: str | None = None
        self.total_kb = 0
        self.downloaded_kb = 0
        self.index = 0
        self.events = 0

    def update(self, total: int, downloaded: int, index: int) -> None:
        self.events += 1
        self.total_kb = max(0, int(total))
        self.downloaded_kb = max(0, int(downloaded))
        self.index = int(index)


# fTimeDownLoadPosCallBack(LLONG lPlayHandle, DWORD dwTotalSize, DWORD dwDownLoadSize,
#                          int index, NET_RECORDFILE_INFO recordfileinfo, LDWORD dwUser)
TIME_DOWNLOAD_CALLBACK = ctypes.CFUNCTYPE(
    None,
    ctypes.c_int64,
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_int,
    NET_RECORDFILE_INFO,
    ctypes.c_void_p,
)


@TIME_DOWNLOAD_CALLBACK
def _download_callback(
    _handle: int,
    total: int,
    downloaded: int,
    index: int,
    _record: NET_RECORDFILE_INFO,
    user: int | None,
) -> None:
    key = int(user or 0)
    with _ACTIVE_CALLBACKS_LOCK:
        ctx = _ACTIVE_CALLBACKS.get(key)
    if ctx is None:
        return
    try:
        if downloaded == DOWNLOAD_END:
            ctx.update(total, total if total > 0 else ctx.total_kb, index)
            ctx.done.set()
        elif downloaded == DOWNLOAD_FAILED:
            ctx.failed = "设备下载回调返回失败"
            ctx.done.set()
        else:
            ctx.update(total, downloaded, index)
    except Exception:  # pragma: no cover - 回调内不能抛异常
        logger.exception("dahua download callback error")


def _next_callback_key() -> int:
    global _CALLBACK_COUNTER
    with _ACTIVE_CALLBACKS_LOCK:
        _CALLBACK_COUNTER += 1
        key = _CALLBACK_COUNTER
        return key


def _register_callback(ctx: _DownloadContext) -> int:
    key = _next_callback_key()
    with _ACTIVE_CALLBACKS_LOCK:
        _ACTIVE_CALLBACKS[key] = ctx
    return key


def _unregister_callback(key: int) -> None:
    with _ACTIVE_CALLBACKS_LOCK:
        _ACTIVE_CALLBACKS.pop(key, None)


# ---------------- 错误与时间辅助 ----------------


def friendly_sdk_error(code: int) -> str:
    code32 = int(code) & 0xFFFFFFFF
    message = _SDK_ERRORS.get(code32)
    if message:
        return f"{message}（错误码 0x{code32:08X}）"
    return f"错误码 0x{code32:08X}"


def parse_tz_offset(value: str) -> timezone:
    match = _TZ_RE.fullmatch(str(value or "").strip())
    if not match:
        raise ValueError("DAHUA_NVR_TZ_OFFSET 格式必须为 +08:00 或 -05:00")
    sign, hours_text, minutes_text = match.groups()
    hours = int(hours_text)
    minutes = int(minutes_text)
    if hours > 14 or minutes > 59:
        raise ValueError("DAHUA_NVR_TZ_OFFSET 超出有效范围（-14:00 ~ +14:00）")
    delta = timedelta(hours=hours, minutes=minutes)
    if sign == "-":
        delta = -delta
    return timezone(delta)


def parse_dahua_time(
    value: Any,
    settings: Settings,
    label: str = "时间",
    *,
    tz_offset: str | None = None,
) -> datetime:
    """解析请求时间；无时区按 NVR 本地时区解释，返回 UTC datetime。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            f"{label}格式非法：应为 RFC3339（如 2026-12-29T03:00:00Z）或 YYYY-MM-DD HH:MM:SS"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=parse_tz_offset(tz_offset or settings.dahua_nvr_tz_offset)
        )
    return parsed.astimezone(timezone.utc)


def format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_net_time(value: datetime, tz_offset: str = "+08:00") -> NET_TIME:
    local = value.astimezone(parse_tz_offset(tz_offset))
    return NET_TIME(
        dwYear=local.year,
        dwMonth=local.month,
        dwDay=local.day,
        dwHour=local.hour,
        dwMinute=local.minute,
        dwSecond=local.second,
    )


def net_time_to_datetime(value: NET_TIME, tz_offset: str = "+08:00") -> datetime | None:
    try:
        if not (2000 <= int(value.dwYear) <= 2100):
            return None
        local = datetime(
            int(value.dwYear),
            int(value.dwMonth),
            int(value.dwDay),
            int(value.dwHour),
            int(value.dwMinute),
            int(value.dwSecond),
            tzinfo=parse_tz_offset(tz_offset),
        )
        return local.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def decode_native_text(raw: bytes) -> str:
    data = bytes(raw).split(b"\x00", 1)[0]
    for encoding in ("utf-8", "gbk", "latin1"):
        try:
            return data.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("latin1", errors="replace").strip()


def _ansi_bytes(value: str) -> bytes:
    text = str(value)
    try:
        return text.encode("mbcs")
    except (UnicodeEncodeError, LookupError):
        return text.encode("utf-8")


def parse_channel_titles_json(raw: bytes) -> list[str]:
    """解析 CLIENT_GetNewDevConfig('ChannelTitle', -1) 的 JSON：params.table[].Name。"""
    data = bytes(raw or b"").split(b"\x00", 1)[0].strip()
    if not data:
        return []
    payload: Any = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            payload = json.loads(data.decode(encoding))
            break
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    if not isinstance(payload, dict):
        return []
    params = payload.get("params")
    table = params.get("table") if isinstance(params, dict) else payload.get("table")
    if isinstance(table, dict):
        keys = list(table.keys())
        if keys and all(str(key).isdigit() for key in keys):
            keys.sort(key=lambda key: int(key))
        items = [table[key] for key in keys]
    elif isinstance(table, list):
        items = table
    else:
        return []
    titles: list[str] = []
    for item in items:
        if isinstance(item, dict):
            name = item.get("Name", item.get("name", ""))
        else:
            name = item
        titles.append("" if name is None else str(name).strip())
    return titles


def parse_channel_map(
    raw: str | None, *, env_name: str = "DAHUA_NVR_CHANNEL_MAP"
) -> dict[str, int]:
    """解析 DAHUA_NVR_CHANNEL_MAP：`gb_id=0,gb_id2=1`。"""
    text = str(raw or "").strip()
    result: dict[str, int] = {}
    if not text:
        return result
    for index, item in enumerate(re.split(r"[\s,;]+", text)):
        token = item.strip()
        if not token:
            continue
        match = _CHANNEL_MAP_ITEM_RE.fullmatch(token)
        if not match:
            raise ValueError(
                f"{env_name} 第 {index + 1} 项格式非法：应为 通道ID=非负整数"
            )
        channel_id, channel_text = match.groups()
        channel = int(channel_text)
        if channel < 0 or channel > 1023:
            raise ValueError(f"{env_name} 中通道号必须在 0 到 1023 之间")
        if channel_id in result:
            raise ValueError(f"{env_name} 中通道 ID 重复：{channel_id}")
        result[channel_id] = channel
    return result


def resolve_channel_selection(
    payload: Mapping[str, Any],
    channel_map: Mapping[str, int],
    *,
    env_name: str = "DAHUA_NVR_CHANNEL_MAP",
) -> tuple[int, str | None]:
    """从请求中的 channel / channel_id 解析 SDK 通道号（0 起始）。"""
    raw_channel = payload.get("channel")
    raw_channel_id = str(payload.get("channel_id") or "").strip() or None
    channel: int | None = None
    if raw_channel is not None and str(raw_channel).strip() != "":
        try:
            channel = int(raw_channel)
        except (TypeError, ValueError) as exc:
            raise ValueError("channel（NVR SDK 通道号）必须是整数（0 起始）") from exc
        if channel < 0 or channel > 1023:
            raise ValueError("channel（NVR SDK 通道号）必须在 0 到 1023 之间")
    if raw_channel_id is not None:
        mapped = channel_map.get(raw_channel_id)
        if mapped is None:
            raise ValueError(
                f"通道 ID {raw_channel_id} 未在 {env_name} 中映射到 NVR 通道号；"
                "请直接传 channel（0 起始）或配置映射"
            )
        if channel is not None and channel != mapped:
            raise ValueError(
                f"channel={channel} 与 {env_name} 中 {raw_channel_id}={mapped} 不一致"
            )
        channel = mapped
    if channel is None:
        raise ValueError("请提供 channel（NVR SDK 通道号，0 起始）或已映射的 channel_id")
    return channel, raw_channel_id


def format_channel_map(mapping: Mapping[str, int]) -> str:
    """把通道映射序列化为 `gb_id=channel,gb_id2=channel`（保持插入顺序）。"""
    tokens: list[str] = []
    seen_channels: dict[int, str] = {}
    for channel_id, channel in mapping.items():
        cid = str(channel_id or "").strip()
        if not cid or not _CHANNEL_MAP_ITEM_RE.fullmatch(f"{cid}=0"):
            raise ValueError(f"通道 ID 格式非法：{channel_id}")
        value = int(channel)
        if value < 0 or value > 1023:
            raise ValueError("通道号必须在 0 到 1023 之间")
        if value in seen_channels:
            raise ValueError(
                f"NVR 通道号 {value} 被重复映射：{seen_channels[value]} 与 {cid}"
            )
        seen_channels[value] = cid
        tokens.append(f"{cid}={value}")
    return ",".join(tokens)


def normalize_channel_name(name: str | None) -> str:
    """通道名归一化：去空白，并还原 GBK 字节被按 UTF-8 解码出的希腊字母乱码（如 涂头5F→Ϳͷ5F）。"""
    text = re.sub(r"\s+", "", str(name or "").strip())
    if not text:
        return ""
    if any(0x0370 <= ord(ch) <= 0x03FF for ch in text):
        try:
            fixed = text.encode("utf-8").decode("gbk")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        else:
            fixed = re.sub(r"\s+", "", fixed.strip())
            if fixed:
                text = fixed
    return text


def _channel_rows(
    gb_channels: list[Mapping[str, Any]], nvr_channels: list[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    gb_rows: list[dict[str, Any]] = []
    for raw in gb_channels:
        cid = str(raw.get("id") or "").strip()
        if not cid:
            continue
        name = str(raw.get("name") or "").strip()
        gb_rows.append(
            {
                "channel_id": cid,
                "name": name,
                "norm": normalize_channel_name(name),
            }
        )
    nvr_rows: list[dict[str, Any]] = []
    for raw in nvr_channels:
        try:
            index = int(raw.get("channel"))
        except (TypeError, ValueError):
            continue
        name = str(raw.get("name") or "").strip()
        nvr_rows.append(
            {
                "channel": index,
                "name": name,
                "norm": normalize_channel_name(name),
            }
        )
    nvr_rows.sort(key=lambda item: item["channel"])
    return gb_rows, nvr_rows


def mapping_view(
    gb_channels: list[Mapping[str, Any]],
    nvr_channels: list[Mapping[str, Any]],
    channel_map: Mapping[str, int],
) -> dict[str, Any]:
    """按当前映射生成页面/接口视图（已映射/未映射、NVR 通道名与编号）。"""
    gb_rows, nvr_rows = _channel_rows(gb_channels, nvr_channels)
    nvr_by_idx = {row["channel"]: row for row in nvr_rows}
    reverse: dict[int, str] = {}
    for cid, idx in channel_map.items():
        reverse.setdefault(int(idx), cid)
    gb_items: list[dict[str, Any]] = []
    for row in gb_rows:
        idx = channel_map.get(row["channel_id"])
        nvr_row = nvr_by_idx.get(int(idx)) if idx is not None else None
        if idx is not None and nvr_row is None:
            status, reason = "unmapped", f"映射的 NVR 通道 {idx} 不在当前通道列表中"
        elif idx is not None:
            status, reason = "mapped", None
        elif not row["name"]:
            status, reason = "unmapped", "通道名为空"
        else:
            status, reason = "unmapped", "尚未映射"
        gb_items.append(
            {
                "channel_id": row["channel_id"],
                "name": row["name"],
                "mapped_channel": int(idx) if idx is not None else None,
                "nvr_channel_name": nvr_row["name"] if nvr_row else None,
                "status": status,
                "reason": reason,
            }
        )
    nvr_items = [
        {
            "channel": row["channel"],
            "name": row["name"],
            "mapped_channel_id": reverse.get(row["channel"]),
        }
        for row in nvr_rows
    ]
    mapped = sum(1 for item in gb_items if item["status"] == "mapped")
    return {
        "channel_map": {cid: int(idx) for cid, idx in channel_map.items()},
        "channel_map_text": format_channel_map(channel_map) if channel_map else "",
        "gb_channels": gb_items,
        "nvr_channels": nvr_items,
        "counts": {
            "gb_total": len(gb_items),
            "gb_mapped": mapped,
            "gb_unmapped": len(gb_items) - mapped,
            "nvr_total": len(nvr_items),
            "nvr_mapped": mapped,
            "nvr_unmapped": len(nvr_items) - mapped,
        },
        "unmatched_gb": [
            {"channel_id": item["channel_id"], "name": item["name"]}
            for item in gb_items
            if item["status"] != "mapped"
        ],
        "warnings": [],
        "duplicate_names": [],
    }


def match_channel_mapping(
    gb_channels: list[Mapping[str, Any]],
    nvr_channels: list[Mapping[str, Any]],
    *,
    existing_map: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """按 NVR 通道名批量补齐映射：保留已有有效映射，其余按名称顺序对齐（LCS）。

    重名通道按两侧通道顺序一一对齐；数量不等或名称缺失的在 warnings/duplicate_names
    中报告，无法匹配的保持未映射，不猜测。
    """
    gb_rows, nvr_rows = _channel_rows(gb_channels, nvr_channels)
    gb_by_id = {row["channel_id"]: row for row in gb_rows}
    nvr_by_idx = {row["channel"]: row for row in nvr_rows}
    mapping: dict[str, int] = {}
    sources: dict[str, str] = {}
    claimed: set[int] = set()
    warnings: list[str] = []
    for cid, raw_idx in (existing_map or {}).items():
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        if cid not in gb_by_id:
            warnings.append(f"已有映射 {cid}→{idx} 的通道 ID 不在 GB28181 通道列表中，已忽略")
            continue
        if idx not in nvr_by_idx:
            warnings.append(f"已有映射 {cid}→{idx} 超出当前 NVR 通道范围，已忽略")
            continue
        if idx in claimed:
            warnings.append(f"已有映射 {cid}→{idx} 与其它通道重复占用同一 NVR 通道，已忽略")
            continue
        mapping[cid] = idx
        sources[cid] = "existing"
        claimed.add(idx)

    rem_gb = [
        row for row in gb_rows if row["channel_id"] not in mapping and row["norm"]
    ]
    rem_nvr = [row for row in nvr_rows if row["channel"] not in claimed]
    n, m = len(rem_gb), len(rem_nvr)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if rem_gb[i]["norm"] == rem_nvr[j]["norm"]:
                dp[i][j] = 1 + dp[i + 1][j + 1]
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    i = j = 0
    while i < n and j < m:
        if rem_gb[i]["norm"] == rem_nvr[j]["norm"]:
            cid = rem_gb[i]["channel_id"]
            idx = rem_nvr[j]["channel"]
            mapping[cid] = idx
            sources[cid] = "name"
            claimed.add(idx)
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1

    # 保持 GB 通道原始顺序序列化
    ordered = {
        row["channel_id"]: mapping[row["channel_id"]]
        for row in gb_rows
        if row["channel_id"] in mapping
    }
    view = mapping_view(gb_channels, nvr_channels, ordered)
    for item in view["gb_channels"]:
        if item["status"] == "mapped":
            item["match_source"] = sources.get(item["channel_id"])

    gb_names: dict[str, list[str]] = {}
    for row in gb_rows:
        if row["norm"]:
            gb_names.setdefault(row["norm"], []).append(row["channel_id"])
    nvr_names: dict[str, list[int]] = {}
    for row in nvr_rows:
        if row["norm"]:
            nvr_names.setdefault(row["norm"], []).append(row["channel"])
    duplicates: list[dict[str, Any]] = []
    for norm, gb_ids in gb_names.items():
        nvr_idxs = nvr_names.get(norm, [])
        if len(gb_ids) <= 1 and len(nvr_idxs) <= 1:
            continue
        matched = sum(1 for cid in gb_ids if cid in ordered)
        display = next(
            (row["name"] for row in gb_rows if row["norm"] == norm), norm
        )
        nvr_display = next(
            (row["name"] for row in nvr_rows if row["norm"] == norm), display
        )
        duplicates.append(
            {
                "name": display or nvr_display,
                "gb_count": len(gb_ids),
                "nvr_count": len(nvr_idxs),
                "matched": matched,
                "gb_channel_ids": gb_ids,
                "nvr_channels": nvr_idxs,
            }
        )
        warnings.append(
            f"同名通道「{display or nvr_display}」：GB {len(gb_ids)} 个 / NVR {len(nvr_idxs)} 个，"
            f"已按通道顺序匹配 {matched} 个"
            + (
                f"，剩余 GB {len(gb_ids) - matched} 个未映射"
                if len(gb_ids) > matched
                else ""
            )
        )
    for item in view["unmatched_gb"]:
        if item["name"]:
            warnings.append(f"未匹配 GB 通道：{item['name']}（{item['channel_id']}）")
    view.update(
        {
            "channel_map": ordered,
            "channel_map_text": format_channel_map(ordered) if ordered else "",
            "duplicate_names": duplicates,
            "warnings": warnings,
            "counts": {
                **view["counts"],
                "added_by_name": sum(1 for cid in ordered if sources.get(cid) == "name"),
                "kept_existing": sum(
                    1 for cid in ordered if sources.get(cid) == "existing"
                ),
            },
            "unmatched_gb": [
                {"channel_id": cid, "name": gb_by_id[cid]["name"]}
                for cid in gb_by_id
                if cid not in ordered
            ],
        }
    )
    return view


# ---------------- DLL 封装 ----------------


class DahuaSdkLibrary:
    """dhnetsdk.dll 的 ctypes 薄封装（与官方 C# Demo 使用相同的接口与结构体）。"""

    def __init__(self, libs_dir: str | Path):
        self.libs_dir = Path(libs_dir)
        self.dll_path = self.libs_dir / SDK_DLL_NAME
        if sys.platform != "win32":
            raise DahuaSdkUnavailableError("大华 NetSDK 直连当前仅支持 Windows x64")
        if not self.libs_dir.is_dir() or not self.dll_path.is_file():
            raise DahuaSdkUnavailableError(
                f"未找到大华 NetSDK（{SDK_DLL_NAME}）；"
                "请按 README 安装官方 General_NetSDK_*_Win64 的 libs 目录"
            )
        self._dll_dir_handle = None
        try:
            if hasattr(os, "add_dll_directory"):
                self._dll_dir_handle = os.add_dll_directory(str(self.libs_dir))
            os.environ["PATH"] = str(self.libs_dir) + os.pathsep + os.environ.get("PATH", "")
            self.dll = ctypes.CDLL(str(self.dll_path))
        except OSError as exc:
            raise DahuaSdkUnavailableError(
                f"加载大华 NetSDK dhnetsdk.dll 失败：{type(exc).__name__}（请确认 libs 目录完整）"
            ) from exc
        self._init_lock = threading.Lock()
        self._initialized = False
        self._bind()
        atexit.register(self.cleanup)

    def _bind(self) -> None:
        dll = self.dll
        dll.CLIENT_GetLastError.argtypes = []
        dll.CLIENT_GetLastError.restype = ctypes.c_int
        dll.CLIENT_InitEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        dll.CLIENT_InitEx.restype = ctypes.c_int
        dll.CLIENT_SetConnectTime.argtypes = [ctypes.c_int, ctypes.c_int]
        dll.CLIENT_SetConnectTime.restype = None
        dll.CLIENT_Cleanup.argtypes = []
        dll.CLIENT_Cleanup.restype = None
        dll.CLIENT_LoginEx2.argtypes = [
            ctypes.c_char_p,
            ctypes.c_ushort,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(NET_DEVICEINFO_Ex),
            ctypes.POINTER(ctypes.c_int),
        ]
        dll.CLIENT_LoginEx2.restype = ctypes.c_int64
        dll.CLIENT_Logout.argtypes = [ctypes.c_int64]
        dll.CLIENT_Logout.restype = ctypes.c_int
        dll.CLIENT_SetDeviceMode.argtypes = [
            ctypes.c_int64,
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        dll.CLIENT_SetDeviceMode.restype = ctypes.c_int
        dll.CLIENT_QueryRecordFile.argtypes = [
            ctypes.c_int64,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(NET_TIME),
            ctypes.POINTER(NET_TIME),
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_int,
            ctypes.c_int,
        ]
        dll.CLIENT_QueryRecordFile.restype = ctypes.c_int
        dll.CLIENT_DownloadByTimeEx.argtypes = [
            ctypes.c_int64,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(NET_TIME),
            ctypes.POINTER(NET_TIME),
            ctypes.c_char_p,
            TIME_DOWNLOAD_CALLBACK,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        dll.CLIENT_DownloadByTimeEx.restype = ctypes.c_int64
        dll.CLIENT_StopDownload.argtypes = [ctypes.c_int64]
        dll.CLIENT_StopDownload.restype = ctypes.c_int
        dll.CLIENT_GetDownloadPos.argtypes = [
            ctypes.c_int64,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ]
        dll.CLIENT_GetDownloadPos.restype = ctypes.c_int
        dll.CLIENT_GetNewDevConfig.argtypes = [
            ctypes.c_int64,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        dll.CLIENT_GetNewDevConfig.restype = ctypes.c_int
        dll.CLIENT_QueryChannelName.argtypes = [
            ctypes.c_int64,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_int,
        ]
        dll.CLIENT_QueryChannelName.restype = ctypes.c_int
        dll.CLIENT_SnapPictureToFile.argtypes = [
            ctypes.c_int64,
            ctypes.POINTER(NET_IN_SNAP_PIC_TO_FILE_PARAM),
            ctypes.POINTER(NET_OUT_SNAP_PIC_TO_FILE_PARAM),
            ctypes.c_int,
        ]
        dll.CLIENT_SnapPictureToFile.restype = ctypes.c_int

    def init(self, connect_timeout_sec: int = 15) -> None:
        with self._init_lock:
            if self._initialized:
                return
            ok = self.dll.CLIENT_InitEx(None, None, None)
            if not ok:
                code = self.dll.CLIENT_GetLastError()
                raise DahuaApiError(
                    f"初始化大华 NetSDK 失败：{friendly_sdk_error(code)}", code=code
                )
            # 与官方 Demo 一致：设置连接超时并只尝试 1 次，避免登录错误时长时间阻塞
            self.dll.CLIENT_SetConnectTime(
                max(1000, int(connect_timeout_sec) * 1000), 1
            )
            self._initialized = True

    def cleanup(self) -> None:
        with self._init_lock:
            if not self._initialized:
                return
            try:
                self.dll.CLIENT_Cleanup()
            except Exception:
                pass
            self._initialized = False

    def last_error(self) -> int:
        try:
            return int(self.dll.CLIENT_GetLastError())
        except Exception:
            return 0


def _get_library(libs_dir: str | Path) -> DahuaSdkLibrary:
    key = str(Path(libs_dir).resolve())
    with _LIBRARIES_LOCK:
        lib = _LIBRARIES.get(key)
        if lib is None:
            lib = DahuaSdkLibrary(libs_dir)
            _LIBRARIES[key] = lib
        return lib


# ---------------- 客户端 ----------------


class DahuaNetSdkClient:
    def __init__(
        self,
        settings: Settings,
        *,
        sdk: DahuaSdkLibrary | None = None,
        nvr: DahuaNvrConfig | None = None,
    ):
        self.settings = settings
        self.nvr = nvr or settings.dahua_nvr_list[0]
        self._injected_sdk = sdk
        self._channel_map_cache: dict[str, int] | None = None
        self._channel_map_error: str | None = None
        try:
            self._channel_map_cache = parse_channel_map(
                self.nvr.channel_map, env_name=self.nvr.channel_map_env
            )
        except ValueError as exc:
            self._channel_map_error = str(exc)

    # ---------- 状态 ----------

    @property
    def nvr_id(self) -> str:
        return self.nvr.id

    @property
    def name(self) -> str:
        return self.nvr.name

    @property
    def host(self) -> str:
        return self.nvr.host

    @property
    def port(self) -> int:
        return self.nvr.port

    @property
    def tz_offset(self) -> str:
        return self.nvr.tz_offset

    @property
    def stream_type(self) -> str:
        return self.nvr.stream_type

    @property
    def missing_environment(self) -> list[str]:
        return self.nvr.missing_environment()

    @property
    def configured(self) -> bool:
        return self.nvr.configured

    @property
    def sdk_dir(self) -> Path:
        return self.settings.dahua_netsdk_dir

    @property
    def sdk_available(self) -> bool:
        if self._injected_sdk is not None:
            return True
        return bool(
            self.sdk_dir.is_dir() and (self.sdk_dir / SDK_DLL_NAME).is_file()
        )

    @property
    def channel_map(self) -> dict[str, int]:
        if self._channel_map_error:
            raise ValueError(self._channel_map_error)
        if self._channel_map_cache is None:
            self._channel_map_cache = parse_channel_map(
                self.nvr.channel_map, env_name=self.nvr.channel_map_env
            )
        return dict(self._channel_map_cache)

    def resolve_channel(self, payload: Mapping[str, Any]) -> tuple[int, str | None]:
        if self._channel_map_error:
            raise ValueError(self._channel_map_error)
        return resolve_channel_selection(
            payload, self.channel_map, env_name=self.nvr.channel_map_env
        )

    def _display_sdk_dir(self) -> str:
        try:
            return self.sdk_dir.resolve().relative_to(
                self.settings.project_root.resolve()
            ).as_posix()
        except ValueError:
            return str(self.sdk_dir)

    def status(self) -> dict[str, Any]:
        missing = self.missing_environment
        configured = self.configured
        sdk_available = self.sdk_available
        ready = configured and sdk_available and not self._channel_map_error
        message: str | None = None
        if self._channel_map_error:
            message = self._channel_map_error
        elif missing:
            message = (
                "未配置大华 NVR 直连（"
                + " / ".join(missing)
                + "）：请在项目根目录 .env 中设置后重启服务；未配置时不影响原 NVR/本地功能"
            )
        elif not sdk_available:
            message = (
                "已配置大华 NVR 凭据，但未找到大华 NetSDK（dhnetsdk.dll）："
                f"请按 README 安装官方 General_NetSDK_*_Win64 到 {self._display_sdk_dir()}"
            )
        try:
            channel_map = self.channel_map
        except ValueError:
            channel_map = {}
        return {
            "nvr_id": self.nvr.id,
            "nvr_name": self.nvr.name,
            "configured": configured,
            "ready": ready,
            "missing": missing,
            "sdk_available": sdk_available,
            "sdk_dir": self._display_sdk_dir(),
            "host": self.nvr.host,
            "port": self.nvr.port,
            "timeout_sec": self.settings.dahua_nvr_timeout_sec,
            "download_timeout_sec": self.settings.dahua_download_timeout_sec,
            "download_max_sec": self.settings.dahua_download_max_sec,
            "download_max_mb": self.settings.dahua_download_max_mb,
            "tz_offset": self.nvr.tz_offset,
            "stream_type": self.nvr.stream_type,
            "channel_map": channel_map,
            "channel_map_env": self.nvr.channel_map_env,
            "sdk_reference": OFFICIAL_SDK_REFERENCE,
            "message": message,
        }

    def _require_ready(self) -> DahuaSdkLibrary:
        if not self.configured:
            raise DahuaNotConfiguredError(self.missing_environment)
        if self._injected_sdk is not None:
            return self._injected_sdk
        if not self.sdk_available:
            raise DahuaSdkUnavailableError(
                "未找到大华 NetSDK（dhnetsdk.dll）：请按 README 安装官方 "
                f"General_NetSDK_*_Win64 的 libs 目录到 {self._display_sdk_dir()}"
            )
        return _get_library(self.sdk_dir)

    # ---------- 登录 ----------

    @contextmanager
    def _session(self) -> Iterator[tuple[DahuaSdkLibrary, int, NET_DEVICEINFO_Ex]]:
        sdk = self._require_ready()
        sdk.init(self.settings.dahua_nvr_timeout_sec)
        device_info = NET_DEVICEINFO_Ex()
        error = ctypes.c_int(0)
        login_id = sdk.dll.CLIENT_LoginEx2(
            _ansi_bytes(self.nvr.host),
            int(self.nvr.port),
            _ansi_bytes(self.nvr.username),
            _ansi_bytes(self.nvr.password),
            0,  # EM_LOGIN_SPAC_CAP_TYPE.TCP
            None,
            ctypes.pointer(device_info),
            ctypes.pointer(error),
        )
        if not login_id:
            # 优先采用 CLIENT_GetLastError（官方 Demo 的 NetGetLastError 行为）；
            # 旧自定义结构体输出 nError 在部分版本下可能不可靠。
            code = sdk.last_error() or int(error.value)
            raise DahuaApiError(
                f"登录大华 NVR 失败（{self.nvr.host}:{self.nvr.port}）："
                f"{friendly_sdk_error(code)}",
                code=code,
            )
        try:
            yield sdk, int(login_id), device_info
        finally:
            try:
                sdk.dll.CLIENT_Logout(int(login_id))
            except Exception:
                pass

    def _set_stream_type(self, sdk: DahuaSdkLibrary, login_id: int, stream_type: str) -> None:
        value = STREAM_TYPE_VALUES.get(str(stream_type or "").strip().lower())
        if value is None:
            raise ValueError("stream_type 仅支持 main 或 sub")
        stream = ctypes.c_int(value)
        ok = sdk.dll.CLIENT_SetDeviceMode(
            login_id,
            EM_USEDEV_MODE_RECORD_STREAM_TYPE,
            ctypes.cast(ctypes.byref(stream), ctypes.c_void_p),
        )
        if not ok:
            # 官方 Demo 不检查该返回值；部分旧设备不支持时继续使用默认码流
            logger.warning(
                "大华 NetSDK 设置码流类型失败（stream=%s，error=%s），继续使用设备默认码流",
                stream_type,
                friendly_sdk_error(sdk.last_error()),
            )

    # ---------- 设备/通道 ----------

    def _channel_titles(
        self, sdk: DahuaSdkLibrary, login_id: int, count: int
    ) -> list[str]:
        """读取 NVR 中定义的通道名称；优先官方 ChannelTitle JSON，失败回退旧接口。"""
        timeout_ms = max(1000, min(10000, int(self.settings.dahua_nvr_timeout_sec * 1000)))
        dll = sdk.dll
        if hasattr(dll, "CLIENT_GetNewDevConfig"):
            buf_size = 512 * 1024
            buf = ctypes.create_string_buffer(buf_size)
            error = ctypes.c_int(0)
            try:
                ok = dll.CLIENT_GetNewDevConfig(
                    login_id,
                    b"ChannelTitle",
                    -1,
                    buf,
                    buf_size,
                    ctypes.pointer(error),
                    timeout_ms,
                    None,
                )
            except Exception as exc:  # pragma: no cover - 不同 SDK 版本缺符号时回退
                logger.warning("大华 NetSDK ChannelTitle 配置调用异常：%s", type(exc).__name__)
                ok = 0
            if ok:
                names = parse_channel_titles_json(buf.raw.split(b"\0", 1)[0])
                if names:
                    return names
                logger.warning("大华 NetSDK ChannelTitle 返回内容无法解析，尝试 CLIENT_QueryChannelName")
            else:
                logger.warning(
                    "大华 NetSDK 读取 ChannelTitle 失败（%s），尝试 CLIENT_QueryChannelName",
                    friendly_sdk_error(sdk.last_error() or int(error.value)),
                )
        if not hasattr(dll, "CLIENT_QueryChannelName"):
            return []
        slots = max(1, max(count, 256))
        buf = ctypes.create_string_buffer(32 * slots)
        returned = ctypes.c_int(0)
        try:
            ok = dll.CLIENT_QueryChannelName(
                login_id, buf, len(buf), ctypes.pointer(returned), timeout_ms
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("大华 NetSDK CLIENT_QueryChannelName 调用异常：%s", type(exc).__name__)
            return []
        if not ok:
            return []
        raw = buf.raw
        total = min(int(returned.value), count if count > 0 else int(returned.value), slots)
        names = []
        for index in range(total):
            chunk = raw[index * 32 : (index + 1) * 32].split(b"\0", 1)[0]
            names.append(decode_native_text(chunk))
        return names

    def _snapshot_channel_once(
        self,
        sdk: DahuaSdkLibrary,
        login_id: int,
        channel: int,
        timeout_ms: int,
    ) -> bytes:
        dll = sdk.dll
        if not hasattr(dll, "CLIENT_SnapPictureToFile"):
            raise DahuaApiError("当前大华 NetSDK 不支持 CLIENT_SnapPictureToFile 抓图接口")
        buf = ctypes.create_string_buffer(SNAPSHOT_MAX_BYTES)
        in_param = NET_IN_SNAP_PIC_TO_FILE_PARAM()
        in_param.dwSize = ctypes.sizeof(NET_IN_SNAP_PIC_TO_FILE_PARAM)
        in_param.stuParam.Channel = int(channel)
        in_param.stuParam.Quality = 4
        in_param.stuParam.ImageSize = 2
        in_param.stuParam.mode = 0
        in_param.szFilePath = b""
        out_param = NET_OUT_SNAP_PIC_TO_FILE_PARAM()
        out_param.dwSize = ctypes.sizeof(NET_OUT_SNAP_PIC_TO_FILE_PARAM)
        out_param.szPicBuf = ctypes.cast(buf, ctypes.c_void_p)
        out_param.dwPicBufLen = SNAPSHOT_MAX_BYTES
        out_param.dwPicBufRetLen = 0
        ok = dll.CLIENT_SnapPictureToFile(
            int(login_id),
            ctypes.byref(in_param),
            ctypes.byref(out_param),
            int(timeout_ms),
        )
        if not ok:
            code = sdk.last_error()
            raise DahuaApiError(
                f"抓图失败（通道 {channel}）：{friendly_sdk_error(code)}", code=code
            )
        size = int(out_param.dwPicBufRetLen)
        if size <= 0 or size > SNAPSHOT_MAX_BYTES:
            raise DahuaApiError(f"抓图失败（通道 {channel}）：设备未返回有效图片")
        data = buf.raw[:size]
        if not data.startswith(b"\xff\xd8"):
            raise DahuaApiError(f"抓图失败（通道 {channel}）：返回内容不是 JPEG 图片")
        return data

    def capture_channel_snapshots(
        self,
        channels: list[int] | None = None,
        *,
        stream_type: str | None = None,
        timeout_ms: int | None = None,
        on_result: Any = None,
    ) -> list[dict[str, Any]]:
        """一次登录，按顺序抓取指定通道的实时单帧（默认全部通道）。"""
        if channels is not None:
            channels = [int(ch) for ch in channels]
            if any(ch < 0 for ch in channels):
                raise ValueError("channel 不能为负数")
        stream = (stream_type or self.nvr.stream_type or "main").lower()
        if stream not in STREAM_TYPE_VALUES:
            raise ValueError("stream_type 仅支持 main 或 sub")
        # 单通道抓图超时：在线通道通常 100~300ms；离线通道按 1.5s 放弃，避免 64 路顺序截取被离线口拖到数分钟。
        wait_ms = int(
            timeout_ms
            if timeout_ms is not None
            else max(800, min(1500, int(self.settings.dahua_nvr_timeout_sec * 1000)))
        )
        results: list[dict[str, Any]] = []
        with self._session() as (sdk, login_id, info):
            selected = (
                list(channels)
                if channels is not None
                else list(range(max(0, int(info.nChanNum))))
            )
            self._set_stream_type(sdk, login_id, stream)
            for channel in selected:
                started = time.perf_counter()
                data: bytes | None = None
                error: str | None = None
                try:
                    data = self._snapshot_channel_once(
                        sdk, login_id, channel, wait_ms
                    )
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
                item: dict[str, Any] = {
                    "channel": channel,
                    "status": "ok" if data is not None else "error",
                    "data": data,
                    "error": error,
                    "elapsed_ms": elapsed_ms,
                }
                if on_result is not None:
                    on_result(item)
                results.append(
                    {
                        "channel": channel,
                        "status": item["status"],
                        "error": error,
                        "elapsed_ms": elapsed_ms,
                    }
                )
        return {
            "stream_type": stream,
            "channel_count": len(results),
            "results": results,
        }

    def list_channels(self) -> dict[str, Any]:
        started = time.perf_counter()
        with self._session() as (sdk, login_id, info):
            count = max(0, int(info.nChanNum))
            titles = self._channel_titles(sdk, login_id, count)
            reverse = {value: key for key, value in self.channel_map.items()}
            channels = []
            for index in range(count):
                mapped_id = reverse.get(index)
                title = titles[index].strip() if index < len(titles) and titles[index] else ""
                channels.append(
                    {
                        "channel": index,
                        "name": title or f"通道 {index}",
                        "channel_id": mapped_id,
                    }
                )
            return {
                "nvr_id": self.nvr.id,
                "nvr_name": self.nvr.name,
                "host": self.nvr.host,
                "port": self.nvr.port,
                "channel_count": count,
                "device_type": int(info.nDVRType),
                "disk_count": int(info.nDiskNum),
                "alarm_in": int(info.nAlarmInPortNum),
                "alarm_out": int(info.nAlarmOutPortNum),
                "serial_number": decode_native_text(info.sSerialNumber),
                "channels": channels,
                "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 1),
            }

    # ---------- 录像查询 ----------

    @staticmethod
    def _record_to_dict(
        info: NET_RECORDFILE_INFO, tz_offset: str
    ) -> dict[str, Any] | None:
        start = net_time_to_datetime(info.starttime, tz_offset)
        end = net_time_to_datetime(info.endtime, tz_offset)
        if start is None or end is None or end < start:
            return None
        duration = (end - start).total_seconds()
        return {
            "channel": int(info.ch),
            "name": decode_native_text(info.filename),
            "start_time": format_utc(start),
            "end_time": format_utc(end),
            "duration_sec": round(duration, 3),
            "file_size_kb": int(info.size),
            "file_size": int(info.size) * 1024,
            "framenum": int(info.framenum),
            "record_type": int(info.nRecordFileType),
            "important": bool(info.bImportantRecID),
            "stream_index": int(info.bRecType),
        }

    def query_records(
        self,
        channel: int,
        start: datetime,
        end: datetime,
        *,
        stream_type: str | None = None,
    ) -> dict[str, Any]:
        if channel < 0:
            raise ValueError("channel 不能为负数")
        stream = (stream_type or self.nvr.stream_type or "main").lower()
        if stream not in STREAM_TYPE_VALUES:
            raise ValueError("stream_type 仅支持 main 或 sub")
        started = time.perf_counter()
        start_nt = to_net_time(start, self.nvr.tz_offset)
        end_nt = to_net_time(end, self.nvr.tz_offset)
        with self._session() as (sdk, login_id, _info):
            self._set_stream_type(sdk, login_id, stream)
            records = (NET_RECORDFILE_INFO * _MAX_RECORDS)()
            count = ctypes.c_int(0)
            max_len = ctypes.sizeof(NET_RECORDFILE_INFO) * _MAX_RECORDS
            ok = sdk.dll.CLIENT_QueryRecordFile(
                login_id,
                int(channel),
                EM_QUERY_RECORD_TYPE_ALL,
                ctypes.pointer(start_nt),
                ctypes.pointer(end_nt),
                None,
                ctypes.cast(records, ctypes.c_void_p),
                int(max_len),
                ctypes.pointer(count),
                max(1000, self.settings.dahua_nvr_timeout_sec * 1000),
                0,  # bTime=false，与官方 Demo 一致
            )
            if not ok:
                code = sdk.last_error()
                if (int(code) & 0xFFFFFFFF) == 0x80000018:
                    return {
                        "nvr_id": self.nvr.id,
                        "nvr_name": self.nvr.name,
                        "channel": int(channel),
                        "stream_type": stream,
                        "records": [],
                        "count": 0,
                        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 1),
                    }
                raise DahuaApiError(
                    f"查询大华 NVR 录像失败：{friendly_sdk_error(code)}", code=code
                )
            total = max(0, min(int(count.value), _MAX_RECORDS))
            result: list[dict[str, Any]] = []
            for index in range(total):
                item = self._record_to_dict(
                    records[index], self.nvr.tz_offset
                )
                if item is not None:
                    result.append(item)
            result.sort(key=lambda rec: (rec["start_time"], rec["name"]))
            return {
                "nvr_id": self.nvr.id,
                "nvr_name": self.nvr.name,
                "channel": int(channel),
                "stream_type": stream,
                "records": result,
                "count": len(result),
                "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 1),
            }

    # ---------- 按时间下载 ----------

    def download_by_time(
        self,
        channel: int,
        start: datetime,
        end: datetime,
        dest_path: str | Path,
        *,
        stream_type: str | None = None,
        progress_cb: Any = None,
        cancel_event: threading.Event | None = None,
        timeout_sec: int | None = None,
        max_bytes: int | None = None,
    ) -> dict[str, Any]:
        """调用 CLIENT_DownloadByTimeEx 下载录像（SDK 输出 .dav 文件）。

        返回下载统计（不含凭据）；失败时清理残留文件并抛出可读异常。
        """
        if channel < 0:
            raise ValueError("channel 不能为负数")
        if end <= start:
            raise ValueError("结束时间必须晚于开始时间")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        stream = (stream_type or self.nvr.stream_type or "main").lower()
        if stream not in STREAM_TYPE_VALUES:
            raise ValueError("stream_type 仅支持 main 或 sub")
        timeout = int(timeout_sec or self.settings.dahua_download_timeout_sec)
        size_limit = int(max_bytes or self.settings.dahua_download_max_bytes)
        start_nt = to_net_time(start, self.nvr.tz_offset)
        end_nt = to_net_time(end, self.nvr.tz_offset)
        ctx = _DownloadContext()
        callback_key = _register_callback(ctx)
        handle = 0
        started = time.perf_counter()
        started_mono = time.monotonic()
        last_report = -1
        timed_out = False
        stopped = False
        with self._session() as (sdk, login_id, _info):
            try:
                self._set_stream_type(sdk, login_id, stream)
                handle = int(
                    sdk.dll.CLIENT_DownloadByTimeEx(
                        login_id,
                        int(channel),
                        EM_QUERY_RECORD_TYPE_ALL,
                        ctypes.pointer(start_nt),
                        ctypes.pointer(end_nt),
                        _ansi_bytes(str(dest)),
                        _download_callback,
                        ctypes.c_void_p(callback_key),
                        None,
                        None,
                        None,
                    )
                )
                if not handle:
                    code = sdk.last_error()
                    raise DahuaApiError(
                        f"启动大华 NVR 按时间下载失败：{friendly_sdk_error(code)}",
                        code=code,
                    )
                deadline = time.monotonic() + max(1, timeout)
                while not ctx.done.wait(0.1):
                    if cancel_event is not None and cancel_event.is_set():
                        raise DahuaDownloadCancelled("用户取消大华 NVR 下载")
                    total_kb = ctx.total_kb
                    down_kb = ctx.downloaded_kb
                    total = ctypes.c_int(0)
                    down = ctypes.c_int(0)
                    if sdk.dll.CLIENT_GetDownloadPos(
                        ctypes.c_int64(handle), ctypes.pointer(total), ctypes.pointer(down)
                    ):
                        if int(total.value) > 0:
                            total_kb = int(total.value)
                            ctx.total_kb = total_kb
                        if int(down.value) >= 0:
                            down_kb = int(down.value)
                            ctx.downloaded_kb = down_kb
                    if dest.is_file():
                        size = dest.stat().st_size
                        if size > size_limit:
                            raise DahuaApiError(
                                f"下载文件超过大小上限（{size_limit // (1024 * 1024)} MB）"
                            )
                    if progress_cb is not None:
                        elapsed_now = time.monotonic() - started_mono
                        pct = (
                            min(99, int(down_kb * 100 / total_kb))
                            if total_kb > 0
                            else min(90, int(elapsed_now / max(1, timeout) * 90))
                        )
                        if pct != last_report:
                            last_report = pct
                            progress_cb(pct, f"大华 NetSDK 下载中：{down_kb}/{total_kb} KB")
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                if timed_out:
                    raise DahuaSdkTimeout(
                        f"大华 NVR 下载超时（{timeout} 秒），已停止下载"
                    )
                if ctx.failed:
                    raise DahuaApiError(f"大华 NVR 下载失败：{ctx.failed}")
            finally:
                if handle:
                    try:
                        sdk.dll.CLIENT_StopDownload(ctypes.c_int64(handle))
                        stopped = True
                    except Exception:
                        pass
                _unregister_callback(callback_key)
                if sys.exc_info()[0] is not None:
                    try:
                        dest.unlink(missing_ok=True)
                    except OSError:
                        pass
        elapsed = max(0.0, time.perf_counter() - started)
        if not dest.is_file() or dest.stat().st_size <= 0:
            dest.unlink(missing_ok=True)
            raise DahuaApiError("大华 NVR 下载完成但未生成有效录像文件")
        size_bytes = dest.stat().st_size
        if size_bytes > size_limit:
            dest.unlink(missing_ok=True)
            raise DahuaApiError(
                f"下载文件超过大小上限（{size_limit // (1024 * 1024)} MB）"
            )
        media_duration = max(0.0, (end - start).total_seconds())
        return {
            "path": str(dest),
            "size_bytes": size_bytes,
            "elapsed_sec": round(elapsed, 3),
            "download_speed_bps": round(size_bytes / elapsed, 1) if elapsed > 0 else None,
            "download_speed_ratio": round(media_duration / elapsed, 2)
            if elapsed > 0
            else None,
            "media_duration_sec": round(media_duration, 3),
            "total_kb": ctx.total_kb,
            "downloaded_kb": ctx.downloaded_kb,
            "stream_type": stream,
            "stopped": stopped,
        }


class DahuaNetSdkPool:
    """多台大华 NVR：共享 SDK，按 nvr_id 路由到各自客户端/通道映射。单台时全部旧接口免 nvr_id 兼容。"""

    def __init__(self, settings: Settings, *, sdk: DahuaSdkLibrary | None = None):
        self.settings = settings
        self._sdk = sdk
        self._clients: dict[str, DahuaNetSdkClient] = {}
        for config in settings.dahua_nvr_list:
            self._clients[config.id] = DahuaNetSdkClient(
                settings, sdk=sdk, nvr=config
            )

    @classmethod
    def from_client(cls, client: DahuaNetSdkClient) -> "DahuaNetSdkPool":
        pool = cls.__new__(cls)
        pool.settings = client.settings
        pool._sdk = client._injected_sdk
        pool._clients = {client.nvr_id: client}
        return pool

    def reconfigure(self, settings: Settings) -> None:
        """热加载新的 NVR 配置（保留注入的测试 SDK；真实 SDK 由各客户端按需加载）。"""
        new_clients = {
            config.id: DahuaNetSdkClient(
                settings, sdk=self._sdk, nvr=config
            )
            for config in settings.dahua_nvr_list
        }
        self.settings = settings
        self._clients = new_clients

    @property
    def clients(self) -> list[DahuaNetSdkClient]:
        return list(self._clients.values())

    @property
    def nvr_ids(self) -> list[str]:
        return list(self._clients.keys())

    @property
    def configured(self) -> bool:
        return any(client.configured for client in self._clients.values())

    @property
    def sdk_available(self) -> bool:
        if not self._clients:
            return False
        first = next(iter(self._clients.values()))
        return first.sdk_available

    @property
    def missing_environment(self) -> list[str]:
        if len(self._clients) == 1:
            return next(iter(self._clients.values())).missing_environment
        missing: list[str] = []
        for client in self._clients.values():
            for key in client.missing_environment:
                if key not in missing:
                    missing.append(key)
        return missing

    def find_client_by_channel_id(self, channel_id: str) -> tuple[DahuaNetSdkClient, int] | None:
        """按配置顺序查找第一个映射了该 GB 通道 ID 的已配置 NVR。"""
        cid = str(channel_id or "").strip()
        if not cid:
            return None
        for client in self._clients.values():
            if not client.configured:
                continue
            try:
                channel, _ = client.resolve_channel({"channel_id": cid})
            except ValueError:
                continue
            return client, channel
        return None

    def select_client(self, nvr_id: str | None = None) -> DahuaNetSdkClient:
        key = str(nvr_id or "").strip().lower()
        if not key:
            if len(self._clients) == 1:
                return next(iter(self._clients.values()))
            raise ValueError(
                "已配置多台大华 NVR，请传入 nvr_id（可选："
                + ", ".join(self._clients.keys())
                + "）"
            )
        client = self._clients.get(key)
        if client is None:
            raise ValueError(
                f"未找到大华 NVR：{nvr_id}；可选："
                + (", ".join(self._clients.keys()) or "无")
            )
        return client

    def resolve_channel(
        self, payload: Mapping[str, Any]
    ) -> tuple[str, int, str | None]:
        client = self.select_client(payload.get("nvr_id"))
        channel, channel_id = client.resolve_channel(payload)
        return client.nvr_id, channel, channel_id

    def resolve_target(
        self, payload: Mapping[str, Any]
    ) -> tuple[DahuaNetSdkClient, int, str | None]:
        client = self.select_client(payload.get("nvr_id"))
        if not client.configured:
            raise DahuaNotConfiguredError(client.missing_environment)
        if not client.sdk_available:
            status = client.status()
            raise DahuaSdkUnavailableError(
                status.get("message")
                or "未找到大华 NetSDK（dhnetsdk.dll），请按 README 安装官方 SDK"
            )
        channel, channel_id = client.resolve_channel(payload)
        return client, channel, channel_id

    def status(self, nvr_id: str | None = None) -> dict[str, Any]:
        if str(nvr_id or "").strip():
            return self.select_client(nvr_id).status()
        statuses = [client.status() for client in self._clients.values()]
        if not statuses:
            return {
                "configured": False,
                "ready": False,
                "missing": ["DAHUA_NVR_HOST", "DAHUA_NVR_USERNAME", "DAHUA_NVR_PASSWORD"],
                "sdk_available": False,
                "nvrs": [],
                "nvr_count": 0,
                "default_nvr_id": None,
                "message": "未配置大华 NVR 直连（DAHUA_NVR_HOST / DAHUA_NVR_USERNAME / DAHUA_NVR_PASSWORD）：请在项目根目录 .env 中设置后重启服务；未配置时不影响原 NVR/本地功能",
            }
        if len(statuses) == 1:
            main = dict(statuses[0])
            main["nvrs"] = statuses
            main["nvr_count"] = 1
            main["default_nvr_id"] = statuses[0]["nvr_id"]
            return main
        primary = next(
            (
                item
                for item in statuses
                if item.get("nvr_id") == DEFAULT_DAHUA_NVR_ID
            ),
            statuses[0],
        )
        main = dict(primary)
        main["configured"] = any(item["configured"] for item in statuses)
        main["ready"] = any(item["ready"] for item in statuses)
        main["sdk_available"] = all(item["sdk_available"] for item in statuses)
        main["missing"] = [] if main["configured"] else primary["missing"]
        if not main["configured"]:
            main["message"] = (
                "未配置大华 NVR 直连（请设置 DAHUA_NVR_<ID>_HOST / _USERNAME / _PASSWORD，"
                "或旧 DAHUA_NVR_HOST / _USERNAME / _PASSWORD）：请在项目根目录 .env 中设置后重启服务"
            )
        elif not main["ready"]:
            not_ready = next((item for item in statuses if not item["ready"]), primary)
            main["message"] = not_ready.get("message")
        else:
            main["message"] = None
        main["nvrs"] = statuses
        main["nvr_count"] = len(statuses)
        main["default_nvr_id"] = None
        return main

    def list_channels(self, nvr_id: str | None = None) -> dict[str, Any]:
        return self.select_client(nvr_id).list_channels()

    def query_records(
        self,
        channel: int,
        start: datetime,
        end: datetime,
        *,
        stream_type: str | None = None,
        nvr_id: str | None = None,
    ) -> dict[str, Any]:
        return self.select_client(nvr_id).query_records(
            channel, start, end, stream_type=stream_type
        )

    def download_by_time(
        self,
        channel: int,
        start: datetime,
        end: datetime,
        dest_path: str | Path,
        *,
        stream_type: str | None = None,
        progress_cb: Any = None,
        cancel_event: threading.Event | None = None,
        timeout_sec: int | None = None,
        max_bytes: int | None = None,
        nvr_id: str | None = None,
    ) -> dict[str, Any]:
        return self.select_client(nvr_id).download_by_time(
            channel,
            start,
            end,
            dest_path,
            stream_type=stream_type,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            timeout_sec=timeout_sec,
            max_bytes=max_bytes,
        )
