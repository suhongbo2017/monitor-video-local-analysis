#!/usr/bin/env python3
"""查看/设置局域网访问模式（仅更新 .env 的 APP_HOST，不启动/重启服务）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.network import access_config_payload, save_access_mode  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="监控视频分析：查看或保存内网访问模式（写入 .env 的 APP_HOST）"
    )
    parser.add_argument(
        "--mode",
        choices=("local", "lan"),
        default="",
        help="local=仅本机 127.0.0.1；lan=局域网 0.0.0.0",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出 ASCII 安全 JSON（便于 PowerShell 解析）",
    )
    args = parser.parse_args()
    # CLI 只读写 .env 的 APP_HOST；忽略父进程残留的 APP_HOST/APP_PORT 环境变量
    for key in ("APP_HOST", "APP_PORT"):
        os.environ.pop(key, None)
    settings = Settings.from_env(project_root=ROOT)
    try:
        if args.mode:
            payload = save_access_mode(settings, args.mode)
            payload["saved"] = True
        else:
            payload = access_config_payload(settings)
    except ValueError as exc:
        print(f"设置失败：{exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, ensure_ascii=True))
    else:
        print(f"当前监听：{payload['active_host']}:{payload['port']}（{payload['active_mode']}）")
        print(f"已保存配置：{payload['configured_host']}（{payload['configured_mode']}）")
        for url in payload.get("urls", []):
            print(f"访问地址：{url}")
        if payload.get("restart_required"):
            print("提示：监听地址修改需要重启服务后生效（start.cmd -Stop 后重新 start.cmd）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
