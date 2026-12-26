#!/usr/bin/env python3
"""下载并校验 YOLO11n COCO ONNX 人形检测模型（默认保存到 .cache/models/）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.detector import (  # noqa: E402
    ModelError,
    download_model,
    file_sha256,
    model_status,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="下载 YOLO11n ONNX 模型到本地缓存（不提交到 Git）"
    )
    parser.add_argument("--force", action="store_true", help="忽略本地已有文件重新下载")
    parser.add_argument("--url", default=None, help="覆盖 MODEL_URL")
    parser.add_argument("--dest", default=None, help="覆盖模型保存路径")
    parser.add_argument(
        "--sha256",
        default=None,
        help="期望的 SHA-256；使用自定义 URL 时未提供则跳过校验（传空字符串同样跳过）",
    )
    args = parser.parse_args()

    overrides: dict[str, object] = {}
    if args.url:
        overrides["MODEL_URL"] = args.url
        if args.sha256 is None:
            overrides["MODEL_SHA256"] = ""
    if args.dest:
        overrides["MODEL_PATH"] = args.dest
    if args.sha256 is not None:
        overrides["MODEL_SHA256"] = args.sha256

    try:
        settings = Settings.from_env(project_root=ROOT, overrides=overrides)
    except Exception as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    print(f"模型来源：{settings.model_url}")
    print(f"保存位置：{settings.model_path}")
    status = model_status(settings)
    if status["exists"] and not args.force:
        print(f"本地已存在模型：{status['size_bytes']} 字节")

    last_percent = -1

    def progress(downloaded: int, total: int) -> None:
        nonlocal last_percent
        if total > 0:
            percent = int(downloaded * 100 / total)
            if percent >= last_percent + 10 or percent == 100:
                last_percent = percent
                print(f"下载进度：{percent}%（{downloaded // 1024} KB / {total // 1024} KB）")
        elif downloaded % (2 * 1024 * 1024) < 1024 * 1024:
            print(f"已下载：{downloaded // 1024} KB")

    try:
        path = download_model(settings, force=args.force, progress=progress)
    except ModelError as exc:
        print(f"下载失败：{exc}", file=sys.stderr)
        return 1
    digest = file_sha256(path)
    expected = settings.model_sha256
    print(f"模型已就绪：{path}")
    print(f"大小：{path.stat().st_size} 字节")
    print(f"SHA-256：{digest}")
    if expected:
        print(f"校验：{'通过' if digest == expected else '失败（请检查 MODEL_SHA256）'}")
        if digest != expected:
            return 1
    else:
        print("校验：未配置 MODEL_SHA256，已跳过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
