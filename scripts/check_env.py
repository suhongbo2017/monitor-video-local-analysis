#!/usr/bin/env python3
"""安装环境诊断：检查 Python/依赖/配置/模型/SDK，不输出任何凭据。"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")
    required = (
        "fastapi",
        "uvicorn",
        "httpx",
        "dotenv",
        "multipart",
        "imageio_ffmpeg",
        "onnxruntime",
        "numpy",
        "PIL",
        "pydantic",
    )
    missing: list[str] = []
    for name in required:
        try:
            importlib.import_module(name)
        except Exception:
            missing.append(name)
    if missing:
        print(f"依赖: 缺失 {', '.join(missing)}")
    else:
        print("依赖: 全部已安装")

    env_file = ROOT / ".env"
    print(f".env: {'存在' if env_file.is_file() else '缺失（可运行 install.cmd 自动创建）'}")

    try:
        from app.config import Settings

        env_app_host = os.environ.pop("APP_HOST", None)
        env_app_port = os.environ.pop("APP_PORT", None)
        settings = Settings.from_env(project_root=ROOT)
        if env_app_host or env_app_port:
            print(
                "提示: 检测到进程环境变量 "
                + ", ".join(
                    part
                    for part in (
                        f"APP_HOST={env_app_host}" if env_app_host else "",
                        f"APP_PORT={env_app_port}" if env_app_port else "",
                    )
                    if part
                )
                + "；start.ps1 启动服务时会以 .env 为准"
            )
        print(f"配置: 可读取；隐藏模块 = {', '.join(settings.ui_hidden_views) or '无'}")
        from app.network import access_config_payload

        access = access_config_payload(settings)
        mode_label = "局域网（0.0.0.0）" if access["active_mode"] == "lan" else "仅本机（127.0.0.1）"
        print(f"访问方式: {mode_label}；端口 {access['port']}")
        for url in access.get("urls", []):
            print(f"访问地址: {url}")
        if access.get("restart_required"):
            print(
                f"提示: .env 已保存 APP_HOST={access['configured_host']}，重启服务后生效"
            )
        auth_file = settings.data_dir / "auth.json"
        if auth_file.is_file():
            print("管理员密码: 已设置（登录保护已启用）")
        else:
            print("管理员密码: 未设置（请先在服务器本机打开页面设置）")
            if access["active_mode"] == "lan":
                print("提示: 局域网模式下未设置密码前，其它电脑访问会被锁定")
        print(
            "防火墙提示: 局域网访问需放行专用网络 TCP "
            f"{access['port']}（可直接以管理员身份运行 install.cmd 自动添加规则）"
        )
        configured_nvrs = [
            nvr for nvr in settings.dahua_nvr_list if nvr.configured
        ]
        print(
            "大华 NVR 配置: "
            + (
                f"{len(configured_nvrs)} 台已配置"
                if configured_nvrs
                else "未配置（可在页面「配置」页新增）"
            )
        )
        model_path = settings.model_path
        print(
            f"模型: {model_path}（{'已存在' if model_path.is_file() else '缺失，首次分析自动下载'}）"
        )
        sdk_dll = settings.dahua_netsdk_dir / "dhnetsdk.dll"
        print(f"大华 SDK: {sdk_dll}（{'已存在' if sdk_dll.is_file() else '缺失（本地视频分析可用）'}）")
    except Exception as exc:
        print(f"配置/模型检查失败: {type(exc).__name__}: {exc}")
        return 1

    try:
        from app.media import MediaError, ffmpeg_version, resolve_ffmpeg

        ffmpeg_exe = resolve_ffmpeg(settings)
        print(f"ffmpeg: 可用 · {ffmpeg_version(ffmpeg_exe)}")
    except (MediaError, Exception) as exc:
        print(f"ffmpeg 检查失败: {type(exc).__name__}: {exc}")
        return 1

    if missing:
        return 1
    print("环境检查通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
