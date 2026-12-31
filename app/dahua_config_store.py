"""大华 NVR 配置持久化：网页配置读写项目根目录 .env（保留其它配置/注释，原子写入）。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from .config import DEFAULT_DAHUA_NVR_ID, DahuaNvrConfig, Settings

_ENV_WRITE_LOCK = threading.Lock()
_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
_SIMPLE_ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9_./:@+-]+$")
_NVR_ID_RE = re.compile(r"^[a-z0-9]{1,32}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_TZ_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
_MAX_NVRS = 32
_INDEXED_SUFFIXES = (
    "HOST",
    "PORT",
    "USERNAME",
    "PASSWORD",
    "NAME",
    "CHANNEL_MAP",
    "TZ_OFFSET",
    "STREAM_TYPE",
)
_LEGACY_DELETE_KEYS = (
    "DAHUA_NVR_HOST",
    "DAHUA_NVR_PORT",
    "DAHUA_NVR_USERNAME",
    "DAHUA_NVR_PASSWORD",
    "DAHUA_NVR_NAME",
    "DAHUA_NVR_CHANNEL_MAP",
)


def format_env_value(value: Any) -> str:
    text = "" if value is None else str(value)
    if text == "":
        return ""
    if _SIMPLE_ENV_VALUE_RE.fullmatch(text):
        return text
    # JSON 双引号转义与 dotenv 的双引号解析兼容（密码/地图/中文名安全）。
    return json.dumps(text, ensure_ascii=False)


def update_env_file(path: str | Path, updates: Mapping[str, str | None]) -> None:
    """原子更新 .env 中指定键；值为 None 表示删除该键；其余行原样保留。"""
    env_path = Path(path)
    with _ENV_WRITE_LOCK:
        existed = env_path.is_file()
        if existed:
            with env_path.open("r", encoding="utf-8", newline="") as handle:
                existing = handle.read()
        else:
            existing = ""
        newline = "\r\n" if "\r\n" in existing else "\n"
        lines = existing.splitlines()
        out: list[str] = []
        seen: set[str] = set()
        for line in lines:
            match = _ENV_LINE_RE.match(line)
            if match and match.group(1) in updates:
                key = match.group(1)
                if key in seen:
                    continue
                seen.add(key)
                value = updates[key]
                if value is not None:
                    out.append(f"{key}={format_env_value(value)}")
            else:
                out.append(line)
        missing = [
            key for key, value in updates.items() if value is not None and key not in seen
        ]
        if missing:
            if out and out[-1].strip():
                out.append("")
            if not existed or not existing.strip():
                out.append("# 大华 NVR 配置（由网页配置页面保存，自动写入）")
            for key in missing:
                out.append(f"{key}={format_env_value(updates[key])}")
        if not existed and not out and not any(v is not None for v in updates.values()):
            return
        env_path.parent.mkdir(parents=True, exist_ok=True)
        content = newline.join(out) + (newline if out else "")
        fd, tmp_name = tempfile.mkstemp(
            prefix=".env.", suffix=".tmp", dir=str(env_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, env_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise


def env_file_display(settings: Settings) -> str:
    try:
        return settings.env_file.resolve().relative_to(
            settings.project_root.resolve()
        ).as_posix()
    except ValueError:
        return str(settings.env_file)


def build_dahua_config_payload(
    settings: Settings, status: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """返回可安全给前端的配置（永不包含密码）。"""
    statuses: dict[str, dict[str, Any]] = {}
    for item in (status or {}).get("nvrs") or []:
        if item.get("nvr_id"):
            statuses[str(item["nvr_id"])] = item
    if not statuses and (status or {}).get("nvr_id"):
        statuses[str(status["nvr_id"])] = dict(status or {})
    entries: list[dict[str, Any]] = []
    for cfg in settings.dahua_nvr_list:
        item = statuses.get(cfg.id, {})
        entries.append(
            {
                "nvr_id": cfg.id,
                "legacy": cfg.id == DEFAULT_DAHUA_NVR_ID and not cfg.env_id,
                "name": cfg.name,
                "host": cfg.host,
                "port": cfg.port,
                "username": cfg.username,
                "password_set": bool(cfg.password),
                "channel_map": cfg.channel_map,
                "tz_offset": cfg.tz_offset,
                "stream_type": cfg.stream_type,
                "configured": bool(item.get("configured", cfg.configured)),
                "ready": bool(item.get("ready", False)),
                "missing": list(item.get("missing") or cfg.missing_environment()),
                "message": item.get("message"),
            }
        )
    return {"env_file": env_file_display(settings), "nvrs": entries}


def _validate_tz(value: str, nvr_id: str) -> str:
    match = _TZ_RE.fullmatch(value)
    if not match:
        raise ValueError(f"NVR {nvr_id} 的时区格式必须为 +08:00 或 -05:00")
    if int(match.group(2)) > 14 or int(match.group(3)) > 59:
        raise ValueError(f"NVR {nvr_id} 的时区超出有效范围（-14:00 ~ +14:00）")
    return value


def save_dahua_channel_map(
    settings: Settings, nvr_id: str, channel_map: str
) -> Settings:
    """只更新某台 NVR 的 CHANNEL_MAP（写入 .env，保留其他配置），返回新 Settings。"""
    from .dahua_netsdk import format_channel_map, parse_channel_map

    key = str(nvr_id or "").strip().lower()
    cfg = next((item for item in settings.dahua_nvr_list if item.id == key), None)
    if cfg is None:
        raise ValueError(
            f"未找到大华 NVR：{nvr_id}；可选："
            + (", ".join(item.id for item in settings.dahua_nvr_list) or "无")
        )
    parsed = parse_channel_map(channel_map, env_name=cfg.channel_map_env)
    normalized = format_channel_map(parsed)
    update_env_file(settings.env_file, {cfg.channel_map_env: normalized})
    new_cfg = replace(cfg, channel_map=normalized)
    configs = tuple(new_cfg if item.id == key else item for item in settings.dahua_nvr_list)
    if key == DEFAULT_DAHUA_NVR_ID:
        return replace(
            settings, dahua_nvr_channel_map=normalized, dahua_nvrs=configs
        )
    return replace(settings, dahua_nvrs=configs)


def save_dahua_config(settings: Settings, entries: list[dict[str, Any]]) -> Settings:
    """校验网页提交的 NVR 列表，写入 .env 并返回新的 Settings（尚未热加载）。"""
    if not isinstance(entries, list):
        raise ValueError("nvrs 必须是数组")
    if len(entries) > _MAX_NVRS:
        raise ValueError(f"最多支持 {_MAX_NVRS} 台大华 NVR")
    from .dahua_netsdk import parse_channel_map

    existing = {cfg.id: cfg for cfg in settings.dahua_nvr_list}
    parsed: dict[str, DahuaNvrConfig] = {}
    for raw in entries:
        if not isinstance(raw, dict):
            raise ValueError("nvrs 每项必须是对象")
        nvr_id = str(raw.get("nvr_id") or raw.get("id") or "").strip().lower()
        if not _NVR_ID_RE.fullmatch(nvr_id):
            raise ValueError("NVR ID 只能包含 1-32 位字母或数字（如 NVR1）")
        if nvr_id in parsed:
            raise ValueError(f"NVR ID 重复：{nvr_id}")
        old = existing.get(nvr_id)
        host = str(raw.get("host") or "").strip()
        if not host or not _HOST_RE.fullmatch(host) or "://" in host or "@" in host:
            raise ValueError(
                f"NVR {nvr_id} 主机地址无效：只能是 IP 或主机名（不能包含协议、用户名、路径或空白）"
            )
        try:
            port = int(raw.get("port", 37777))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"NVR {nvr_id} 端口必须是 1 到 65535 的整数") from exc
        if not (1 <= port <= 65535):
            raise ValueError(f"NVR {nvr_id} 端口必须在 1 到 65535 之间")
        username = str(raw.get("username") or "").strip()
        if not username:
            raise ValueError(f"NVR {nvr_id} 用户名不能为空")
        submitted_password = raw.get("password")
        password = "" if submitted_password is None else str(submitted_password)
        if password == "" and old is not None:
            password = old.password
        if password == "":
            raise ValueError(f"NVR {nvr_id} 缺少密码：新增录像机必须填写密码")
        name = str(raw.get("name") or "").strip()
        if not name:
            if old is not None:
                name = old.name
            elif nvr_id == DEFAULT_DAHUA_NVR_ID:
                name = "大华 NVR"
            else:
                name = f"大华 NVR {nvr_id.upper()}"
        if len(name) > 80:
            raise ValueError(f"NVR {nvr_id} 名称不能超过 80 个字符")
        channel_map = str(raw.get("channel_map") or "").strip()
        map_env = (
            "DAHUA_NVR_CHANNEL_MAP"
            if nvr_id == DEFAULT_DAHUA_NVR_ID
            else f"DAHUA_NVR_{nvr_id.upper()}_CHANNEL_MAP"
        )
        try:
            parse_channel_map(channel_map, env_name=map_env)
        except ValueError as exc:
            raise ValueError(f"NVR {nvr_id} 通道映射无效：{exc}") from exc
        tz_offset = _validate_tz(
            str(raw.get("tz_offset") or settings.dahua_nvr_tz_offset or "+08:00").strip(),
            nvr_id,
        )
        stream_type = str(raw.get("stream_type") or "main").strip().lower()
        if stream_type not in {"main", "sub"}:
            raise ValueError(f"NVR {nvr_id} 码流仅支持 main 或 sub")
        parsed[nvr_id] = DahuaNvrConfig(
            id=nvr_id,
            name=name,
            host=host,
            port=port,
            username=username,
            password=password,
            channel_map=channel_map,
            tz_offset=tz_offset,
            stream_type=stream_type,
            env_id="" if nvr_id == DEFAULT_DAHUA_NVR_ID else nvr_id.upper(),
        )

    default_cfg = parsed.get(DEFAULT_DAHUA_NVR_ID)
    indexed_cfgs = [parsed[key] for key in sorted(parsed) if key != DEFAULT_DAHUA_NVR_ID]
    all_configs = ([default_cfg] if default_cfg else []) + indexed_cfgs
    updates: dict[str, str | None] = {}
    if default_cfg is not None:
        updates.update(
            {
                "DAHUA_NVR_HOST": default_cfg.host,
                "DAHUA_NVR_PORT": str(default_cfg.port),
                "DAHUA_NVR_USERNAME": default_cfg.username,
                "DAHUA_NVR_PASSWORD": default_cfg.password,
                "DAHUA_NVR_NAME": default_cfg.name,
                "DAHUA_NVR_CHANNEL_MAP": default_cfg.channel_map,
                "DAHUA_NVR_TZ_OFFSET": default_cfg.tz_offset,
                "DAHUA_NVR_STREAM_TYPE": default_cfg.stream_type,
            }
        )
    else:
        for key in _LEGACY_DELETE_KEYS:
            updates[key] = None
    new_indexed_ids = {cfg.id for cfg in indexed_cfgs}
    for old_id in (cfg.id for cfg in settings.dahua_nvr_list if cfg.id != DEFAULT_DAHUA_NVR_ID):
        if old_id not in new_indexed_ids:
            prefix = f"DAHUA_NVR_{old_id.upper()}_"
            for suffix in _INDEXED_SUFFIXES:
                updates[prefix + suffix] = None
    for cfg in indexed_cfgs:
        prefix = f"DAHUA_NVR_{cfg.id.upper()}_"
        updates.update(
            {
                prefix + "HOST": cfg.host,
                prefix + "PORT": str(cfg.port),
                prefix + "USERNAME": cfg.username,
                prefix + "PASSWORD": cfg.password,
                prefix + "NAME": cfg.name,
                prefix + "CHANNEL_MAP": cfg.channel_map,
                prefix + "TZ_OFFSET": cfg.tz_offset,
                prefix + "STREAM_TYPE": cfg.stream_type,
            }
        )
    update_env_file(settings.env_file, updates)
    if default_cfg is not None:
        return replace(
            settings,
            dahua_nvr_host=default_cfg.host,
            dahua_nvr_port=default_cfg.port,
            dahua_nvr_username=default_cfg.username,
            dahua_nvr_password=default_cfg.password,
            dahua_nvr_name=default_cfg.name,
            dahua_nvr_channel_map=default_cfg.channel_map,
            dahua_nvr_tz_offset=default_cfg.tz_offset,
            dahua_nvr_stream_type=default_cfg.stream_type,
            dahua_nvrs=tuple(all_configs),
        )
    return replace(
        settings,
        dahua_nvr_host="",
        dahua_nvr_port=37777,
        dahua_nvr_username="",
        dahua_nvr_password="",
        dahua_nvr_name="大华 NVR",
        dahua_nvr_channel_map="",
        dahua_nvrs=tuple(all_configs),
    )
