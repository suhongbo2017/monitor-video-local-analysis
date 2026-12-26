"""路径与文件名安全工具。"""

from __future__ import annotations

import os
import re
from pathlib import Path, PureWindowsPath
from typing import Iterable, Sequence

ALLOWED_VIDEO_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".mov",
        ".avi",
        ".mkv",
        ".webm",
        ".flv",
        ".ts",
        ".m4v",
        ".wmv",
        ".mpeg",
        ".mpg",
    }
)

ALLOWED_MEDIA_PREFIXES = frozenset({"videos", "frames", "annotated", "thumbnails"})

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class UnsafePathError(ValueError):
    """路径越界、格式非法或不允许访问。"""


def sanitize_original_name(filename: str) -> str:
    """只保留基础文件名用于展示与元数据，绝不参与磁盘路径拼接。"""
    value = _CONTROL_CHARS.sub("", str(filename or "")).strip()
    value = value.replace("\\", "/").split("/")[-1].strip()
    if not value:
        raise UnsafePathError("文件名不能为空")
    if len(value) > 200:
        stem, dot, suffix = value.rpartition(".")
        if dot and len(suffix) <= 16:
            value = stem[: 200 - len(suffix) - 1] + "." + suffix
        else:
            value = value[:200]
    return value


def get_video_extension(filename: str) -> str:
    return Path(str(filename)).suffix.lower()


def validate_video_extension(filename: str) -> str:
    name = sanitize_original_name(filename)
    ext = get_video_extension(name)
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        allowed = " / ".join(sorted(e.lstrip(".") for e in ALLOWED_VIDEO_EXTENSIONS))
        raise UnsafePathError(f"不支持的视频格式 {ext or '(无扩展名)'}，支持：{allowed}")
    return ext


def is_within(path: Path, root: Path) -> bool:
    """大小写不敏感（Windows）地判断 path 是否严格位于 root 之内。"""
    try:
        p = os.path.normcase(str(path.resolve(strict=False)))
        r = os.path.normcase(str(root.resolve(strict=False)))
        return os.path.commonpath([p, r]) == r and p != r
    except ValueError:
        # 不同盘符
        return False


def resolve_import_path(
    raw_path: str,
    allowed_roots: Sequence[Path],
    allowed_extensions: Iterable[str] = ALLOWED_VIDEO_EXTENSIONS,
) -> tuple[Path, Path]:
    """把用户提供的本地路径解析为允许根目录内的真实文件。

    返回 (文件真实路径, 命中的根目录)。只允许已存在文件，拒绝目录、越界、
    .. 穿越和指向根目录之外的符号链接。
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise UnsafePathError("本地文件路径不能为空")
    raw_path = raw_path.strip()
    if "\x00" in raw_path:
        raise UnsafePathError("本地文件路径包含非法字符")
    if not allowed_roots:
        raise UnsafePathError("未配置允许导入的目录")

    candidate = Path(raw_path).expanduser()
    allowed_exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in allowed_extensions}

    def check_found(resolved: Path, root: Path) -> tuple[Path, Path]:
        if not is_within(resolved, root):
            raise UnsafePathError("路径越界：文件不在允许的导入目录内")
        if not resolved.exists():
            raise FileNotFoundError(raw_path)
        if not resolved.is_file():
            raise UnsafePathError("导入路径必须是文件，不能是目录")
        ext = resolved.suffix.lower()
        if ext not in allowed_exts:
            allowed = " / ".join(sorted(e.lstrip(".") for e in allowed_exts))
            raise UnsafePathError(f"不支持的视频格式 {ext or '(无扩展名)'}，支持：{allowed}")
        return resolved, root

    if candidate.is_absolute() or PureWindowsPath(raw_path).is_absolute():
        resolved = candidate.resolve(strict=False)
        matched_root = None
        for root in allowed_roots:
            if is_within(resolved, root):
                matched_root = root
                break
        if matched_root is None:
            raise UnsafePathError("路径越界：只允许导入导入目录内的本地文件")
        try:
            resolved = resolved.resolve(strict=True)
        except FileNotFoundError as exc:
            raise FileNotFoundError(raw_path) from exc
        return check_found(resolved, matched_root)

    # 相对路径：依次在允许根目录下解析；若某根目录下解析后越界，直接拒绝。
    for root in allowed_roots:
        root_resolved = root.resolve(strict=False)
        joined = (root_resolved / candidate).resolve(strict=False)
        if not is_within(joined, root_resolved):
            raise UnsafePathError("路径越界：本地路径包含非法的上级目录引用")
        try:
            resolved = joined.resolve(strict=True)
        except FileNotFoundError:
            continue
        if not is_within(resolved, root_resolved):
            raise UnsafePathError("路径越界：符号链接指向允许目录之外")
        return check_found(resolved, root_resolved)
    raise FileNotFoundError(raw_path)


def resolve_media_path(data_dir: Path, rel_path: str) -> Path:
    """把 /media/ 下的相对路径解析为 data 目录中允许公开的媒体文件。

    只允许 videos / frames / annotated / thumbnails 四个前缀，拒绝 ..、绝对路径、
    盘符、Windows ADS、空段和解析后越界的符号链接。
    """
    if not isinstance(rel_path, str) or not rel_path:
        raise UnsafePathError("媒体路径不能为空")
    if "\x00" in rel_path:
        raise UnsafePathError("媒体路径包含非法字符")
    if rel_path.startswith(("/", "\\")):
        raise UnsafePathError("媒体路径不允许使用绝对路径")
    if ":" in rel_path:
        raise UnsafePathError("媒体路径包含非法字符")
    normalized = rel_path.replace("\\", "/")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise UnsafePathError("媒体路径包含非法片段")
    if parts[0] not in ALLOWED_MEDIA_PREFIXES:
        raise UnsafePathError("媒体路径不在允许的目录中")
    base = data_dir.resolve(strict=False)
    target = base.joinpath(*parts).resolve(strict=False)
    if not is_within(target, base):
        raise UnsafePathError("媒体路径越界")
    return target


def relative_to_data(data_dir: Path, path: Path) -> str:
    """转为相对 data 目录的 POSIX 风格路径（用于入库与 URL）。"""
    rel = path.resolve().relative_to(data_dir.resolve())
    return rel.as_posix()
