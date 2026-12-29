"""安装官方大华设备网络 SDK（NetSDK，Windows x64）到本机缓存目录。

SDK 二进制属于厂商分发包，不提交 Git；脚本只从本机已有的官方 zip 解压
`libs/` 与官方 `Demos/PlayBackAndDownloadDemo` 开发示例到 `.cache/dahua_sdk/sdk/`。

官方获取入口（需要大华技术支持账号登录/扫码）：
    https://support.dahuatech.com/sdkindex/sdkExploit
    -> 设备网络SDK -> 设备网络SDK_C_Win64_*（或 CSharp Win64 包）

用法：
    .venv\\Scripts\\python.exe scripts\\install_dahua_sdk.py --zip D:\\downloads\\General_NetSDK_*_Win64_*.zip
    # 或显式指定可访问的官方/镜像 zip URL（需自行确认来源）：
    set DAHUA_SDK_URL=https://.../General_NetSDK_*.zip
    .venv\\Scripts\\python.exe scripts\\install_dahua_sdk.py
    # 强制覆盖 / 指定目标目录：
    .venv\\Scripts\\python.exe scripts\\install_dahua_sdk.py --zip ... --force --dest .cache\\dahua_sdk\\sdk
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = PROJECT_ROOT / ".cache" / "dahua_sdk" / "sdk"
OFFICIAL_PAGE = "https://support.dahuatech.com/sdkindex/sdkExploit"
REQUIRED_FILES = (
    "dhnetsdk.dll",
    "dhconfigsdk.dll",
    "Infra.dll",
    "StreamConvertor.dll",
)
MAX_TOTAL_BYTES = 1024 * 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, dest: Path) -> Path:
    if not url.lower().startswith(("http://", "https://")):
        raise SystemExit("DAHUA_SDK_URL 必须是 http:// 或 https:// 地址")
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"下载官方 SDK 包：{url}")
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (imou-video sdk installer)"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
            total = 0
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_TOTAL_BYTES:
                    raise SystemExit("下载包超过 1 GB 上限，已中止")
                out.write(chunk)
    except SystemExit:
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise SystemExit(f"下载 SDK 失败：{type(exc).__name__}: {exc}") from exc
    return dest


def _extract_members(zf: zipfile.ZipFile, dest: Path, *, force: bool) -> list[str]:
    """只解压官方包的 libs/ 与 Demos/PlayBackAndDownloadDemo/，避免路径穿越。"""
    infos = zf.infolist()
    total = 0
    extracted: list[str] = []
    for info in infos:
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        parts = PurePosixPath(name).parts
        if not parts or any(part in {"..", ""} for part in parts):
            continue
        if "libs" in parts:
            idx = parts.index("libs")
            rel = Path(*parts[idx:])
        elif "Demos" in parts and "PlayBackAndDownloadDemo" in parts:
            idx = parts.index("Demos")
            rel = Path(*parts[idx:])
        else:
            continue
        target = (dest / rel).resolve()
        try:
            target.relative_to(dest.resolve())
        except ValueError:
            continue
        if target.exists() and not force:
            continue
        total += int(info.file_size)
        if total > MAX_TOTAL_BYTES:
            raise SystemExit("SDK 压缩包解压体积超过 1 GB 上限，已中止")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, open(target, "wb") as out:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        extracted.append(str(rel).replace("\\", "/"))
    return extracted


def _copy_sdk_tree(root: Path, dest: Path, *, force: bool) -> list[str]:
    """从已解压目录复制 libs 与官方 Demo（路径安全、大小上限）。"""
    root = root.resolve()
    total = 0
    extracted: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            parts = path.resolve().relative_to(root).parts
        except ValueError:
            continue
        if "libs" in parts:
            idx = parts.index("libs")
            rel = Path(*parts[idx:])
        elif "Demos" in parts and "PlayBackAndDownloadDemo" in parts:
            idx = parts.index("Demos")
            rel = Path(*parts[idx:])
        else:
            continue
        target = (dest / rel).resolve()
        try:
            target.relative_to(dest.resolve())
        except ValueError:
            continue
        if target.exists() and not force:
            continue
        size = path.stat().st_size
        total += size
        if total > MAX_TOTAL_BYTES:
            raise SystemExit("SDK 解压体积超过 1 GB 上限，已中止")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        extracted.append(str(rel).replace("\\", "/"))
    return extracted


def _extract_7z(archive: Path, dest: Path, *, force: bool) -> list[str]:
    """尝试使用 7z/7zz 或 bsdtar（Windows tar）解压 .7z 官方包。"""
    with tempfile.TemporaryDirectory(prefix="dahua_sdk_7z_") as tmp_name:
        tmp = Path(tmp_name)
        commands = (
            ["7z", "x", "-y", f"-o{tmp}", str(archive)],
            ["7zz", "x", "-y", f"-o{tmp}", str(archive)],
            ["tar", "-xf", str(archive), "-C", str(tmp)],
        )
        last_error = ""
        for command in commands:
            if shutil.which(command[0]) is None:
                continue
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
            except Exception as exc:
                last_error = f"{command[0]}: {type(exc).__name__}"
                continue
            if result.returncode == 0:
                return _copy_sdk_tree(tmp, dest, force=force)
            last_error = f"{command[0]}: {result.stderr.strip()[:200]}"
        raise SystemExit(
            "无法解压 .7z 官方 SDK 包（需要 7-Zip 或支持 7z 的 tar）："
            + (last_error or "未找到可用解压工具")
            + "。也可先用 7-Zip 解压后重新打包为 zip 再安装。"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="安装大华官方 NetSDK（Windows x64）")
    parser.add_argument("--zip", default=os.environ.get("DAHUA_SDK_ZIP", ""), help="官方 SDK zip 文件路径")
    parser.add_argument("--url", default=os.environ.get("DAHUA_SDK_URL", ""), help="可选的 SDK zip 下载地址")
    parser.add_argument("--dest", default=str(DEFAULT_DEST), help="解压目标目录（默认 .cache/dahua_sdk/sdk）")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    args = parser.parse_args(argv)

    dest = Path(args.dest)
    if not dest.is_absolute():
        dest = PROJECT_ROOT / dest
    dest = dest.resolve()

    zip_path: Path | None = Path(args.zip).expanduser() if args.zip else None
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    try:
        if zip_path is None and args.url:
            temp_dir = tempfile.TemporaryDirectory(prefix="dahua_sdk_")
            zip_path = _download(args.url, Path(temp_dir.name) / "dahua_sdk.zip")
        if zip_path is None:
            print("未提供官方 SDK 压缩包。", file=sys.stderr)
            print("请从大华官网下载 Win64 包装（需要登录/扫码）：", file=sys.stderr)
            print(f"  {OFFICIAL_PAGE}", file=sys.stderr)
            print("  设备网络SDK -> 设备网络SDK_C_Win64_* / CSharp_Win64_*（.7z/.zip）", file=sys.stderr)
            print("若拿到的是 .7z，请先解压再打包成 zip，或用系统 7z 解出 libs/ 到 dest:", file=sys.stderr)
            print(f"  {dest / 'libs'}", file=sys.stderr)
            print("然后把压缩包路径传给 --zip 或设置 DAHUA_SDK_ZIP / DAHUA_SDK_URL。", file=sys.stderr)
            return 2
        zip_path = zip_path.resolve()
        if not zip_path.is_file():
            print(f"SDK 压缩包不存在：{zip_path}", file=sys.stderr)
            return 2
        print(f"SDK 包：{zip_path}（{zip_path.stat().st_size} 字节，SHA-256 {_sha256(zip_path)}）")
        if zip_path.suffix.lower() == ".7z":
            extracted = _extract_7z(zip_path, dest, force=args.force)
        else:
            try:
                zf = zipfile.ZipFile(zip_path)
            except zipfile.BadZipFile:
                print(
                    "该文件不是 zip。官方包可能是 .7z：请用 7-Zip/WinRAR 解压后重新打包为 zip，"
                    "或安装 7-Zip 后直接传 --zip xxx.7z。",
                    file=sys.stderr,
                )
                return 2
            with zf:
                extracted = _extract_members(zf, dest, force=args.force)
        libs_dir = dest / "libs"
        missing = [name for name in REQUIRED_FILES if not (libs_dir / name).is_file()]
        if missing:
            print(f"警告：解压完成但 {libs_dir} 缺少：{', '.join(missing)}", file=sys.stderr)
            print("请确认压缩包包含 libs/（建议使用官方 CSharp_Win64 包）。", file=sys.stderr)
            return 1
        demo_dir = dest / "Demos" / "PlayBackAndDownloadDemo"
        print(f"已安装：{libs_dir}（本次解压 {len(extracted)} 个文件）")
        if demo_dir.is_dir():
            print(f"官方示例源码：{demo_dir}")
        print("配置 .env（可选，默认目录即此路径）：")
        print(f"  DAHUA_NETSDK_DIR={libs_dir}")
        print("并设置 DAHUA_NVR_HOST / DAHUA_NVR_PORT / DAHUA_NVR_USERNAME / DAHUA_NVR_PASSWORD（凭据只放本机 .env）。")
        return 0
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
