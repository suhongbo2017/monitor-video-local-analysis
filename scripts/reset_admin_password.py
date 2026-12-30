#!/usr/bin/env python3
"""重置/设置管理员访问密码（写入 data/auth.json，不写入 .env，不输出密码）。"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.auth import AuthError, AuthManager  # noqa: E402
from app.config import Settings  # noqa: E402


def read_password(from_stdin: bool) -> str:
    if from_stdin:
        first = sys.stdin.readline().rstrip("\r\n")
        second = sys.stdin.readline().rstrip("\r\n")
        if second and second != first:
            raise AuthError("两次输入的新密码不一致")
        return first
    first = getpass.getpass("请输入新的管理员访问密码（至少 8 位）：")
    second = getpass.getpass("请再次输入新密码：")
    if first != second:
        raise AuthError("两次输入的新密码不一致")
    return first


def main() -> int:
    parser = argparse.ArgumentParser(
        description="重置监控视频分析的管理员访问密码（不输出密码）"
    )
    parser.add_argument(
        "--data-dir",
        default="",
        help="数据目录（默认读取 .env 的 DATA_DIR 或项目 data/）",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="从标准输入读取密码（可两行：新密码 + 确认密码），便于自动化",
    )
    args = parser.parse_args()
    overrides = {"DATA_DIR": args.data_dir} if args.data_dir else None
    try:
        settings = Settings.from_env(project_root=ROOT, overrides=overrides)
        settings.ensure_dirs()
        password = read_password(args.password_stdin)
        manager = AuthManager(settings)
        manager.set_password(password)
    except AuthError as exc:
        print(f"重置失败：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"重置失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(
        "管理员访问密码已设置/重置成功；已写入 data/auth.json（仅保存哈希）。"
        "旧登录会话已立即失效，请重新登录。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
