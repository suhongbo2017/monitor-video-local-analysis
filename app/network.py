"""内网访问辅助：监听模式判断、局域网地址与 .env 中 APP_HOST 持久化。"""

from __future__ import annotations

import ipaddress
import os
import socket
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from .config import Settings
from .dahua_config_store import update_env_file

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
LAN_BIND_HOST = "0.0.0.0"
LOCAL_BIND_HOST = "127.0.0.1"


def normalize_host(value: str | None) -> str:
    return str(value or "").strip().lower().strip("[]")


def is_loopback_host(host: str | None) -> bool:
    text = normalize_host(host)
    if not text:
        return False
    if text in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def is_lan_bind(host: str | None) -> bool:
    """监听在非回环地址（0.0.0.0 / :: / 指定局域网 IP / 主机名）时为 True。"""
    text = normalize_host(host)
    if not text:
        return False
    return not is_loopback_host(text)


def local_ipv4_addresses() -> list[str]:
    """枚举本机非回环 IPv4（用于显示局域网访问地址，不发起真实流量）。"""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM
        ):
            addr = str(info[4][0])
            ip = ipaddress.ip_address(addr)
            if not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified:
                found.add(addr)
    except OSError:
        pass
    # 默认路由接口（connect UDP 不会发送数据包），补全多网卡环境
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.2)
            sock.connect(("10.255.255.255", 1))
            addr = sock.getsockname()[0]
        ip = ipaddress.ip_address(addr)
        if not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified:
            found.add(addr)
    except (OSError, ValueError):
        pass
    return sorted(found, key=lambda ip: tuple(int(part) for part in ip.split(".")))


def server_urls(host: str | None, port: int) -> dict[str, Any]:
    """返回指定监听地址对应的本机/局域网 URL 列表。"""
    bind_host = normalize_host(host) or LOCAL_BIND_HOST
    lan_mode = is_lan_bind(bind_host)
    local_url = f"http://127.0.0.1:{port}/"
    lan_urls: list[str] = []
    if lan_mode:
        if bind_host in {"0.0.0.0", "::"}:
            ips = local_ipv4_addresses()
        else:
            ips = [bind_host] if not is_loopback_host(bind_host) else []
        lan_urls = [f"http://{ip}:{port}/" for ip in ips]
    return {
        "mode": "lan" if lan_mode else "local",
        "bind_host": bind_host,
        "port": int(port),
        "local_url": local_url,
        "lan_urls": lan_urls,
        "urls": [local_url, *lan_urls],
    }


def configured_host(settings: Settings) -> str:
    """读取 .env 中保存的 APP_HOST（不包含进程环境变量覆盖）。"""
    try:
        values = dotenv_values(settings.env_file, interpolate=False)
    except Exception:
        values = {}
    raw = values.get("APP_HOST")
    if raw is None or not str(raw).strip():
        return LOCAL_BIND_HOST
    return str(raw).strip()


def env_host_override() -> str | None:
    raw = os.environ.get("APP_HOST")
    if raw is None or not str(raw).strip():
        return None
    return str(raw).strip()


def access_config_payload(settings: Settings) -> dict[str, Any]:
    """当前生效监听、已保存配置与局域网地址（安全信息，不含凭据）。"""
    active_urls = server_urls(settings.host, settings.port)
    saved_host = configured_host(settings)
    saved_urls = server_urls(saved_host, settings.port)
    active_mode = "lan" if is_lan_bind(settings.host) else "local"
    saved_mode = "lan" if is_lan_bind(saved_host) else "local"
    override = env_host_override()
    return {
        "active_host": settings.host,
        "active_mode": active_mode,
        "configured_host": override or saved_host,
        "configured_mode": "lan" if is_lan_bind(override or saved_host) else "local",
        "port": settings.port,
        "env_file": _env_file_display(settings),
        "local_url": active_urls["local_url"],
        "lan_urls": active_urls["lan_urls"],
        "urls": active_urls["urls"],
        "saved_lan_urls": saved_urls["lan_urls"],
        "saved_urls": saved_urls["urls"],
        "restart_required": (override or saved_host) != settings.host,
        "env_override": override is not None,
    }


def _env_file_display(settings: Settings) -> str:
    try:
        return settings.env_file.resolve().relative_to(
            settings.project_root.resolve()
        ).as_posix()
    except ValueError:
        return str(settings.env_file)


def save_access_mode(settings: Settings, mode: str) -> dict[str, Any]:
    """把访问模式写入 .env 的 APP_HOST（仅保存，不热切换当前监听地址）。"""
    normalized = str(mode or "").strip().lower()
    if normalized in {"local", "local_only", "loopback"}:
        host = LOCAL_BIND_HOST
    elif normalized in {"lan", "network"}:
        host = LAN_BIND_HOST
    else:
        raise ValueError("访问模式仅支持 local（仅本机）或 lan（局域网）")
    update_env_file(settings.env_file, {"APP_HOST": host})
    payload = access_config_payload(settings)
    saved_mode = "local" if host == LOCAL_BIND_HOST else "lan"
    saved_urls = server_urls(host, settings.port)
    payload["configured_host"] = host
    payload["configured_mode"] = saved_mode
    payload["saved_host"] = host
    payload["saved_mode"] = saved_mode
    payload["saved_urls"] = saved_urls["urls"]
    payload["saved_lan_urls"] = saved_urls["lan_urls"]
    payload["restart_required"] = host != settings.host
    return payload
