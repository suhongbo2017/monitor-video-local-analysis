"""视频导入服务：上传、受控本地路径导入与 GB28181 录像下载后的登记。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config import Settings
from .db import Database
from .media import MediaError, generate_thumbnail, probe_video, resolve_ffmpeg
from .security import (
    UnsafePathError,
    relative_to_data,
    resolve_import_path,
    sanitize_original_name,
    validate_video_extension,
)
from .storage import StorageLimitError, VideoStorage


class VideoImporter:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        storage: VideoStorage | None = None,
    ):
        self.settings = settings
        self.db = db
        self.storage = storage or VideoStorage(settings, db)

    def _check_size(self, size_bytes: int) -> None:
        if size_bytes > self.settings.max_upload_bytes:
            limit_mb = self.settings.max_upload_bytes // (1024 * 1024)
            raise ValueError(f"视频文件超过大小限制（最大 {limit_mb} MB）")

    def register_existing_in_place(
        self,
        stored_path: Path,
        original_name: str,
        source: str,
        source_ref: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """登记已经位于 data/videos 下的视频：探测元数据、切缩略图、写库。

        任何一步失败都会清理该托管文件（调用方交出了文件所有权）。
        """
        stored = Path(stored_path)
        clean_name = sanitize_original_name(original_name)
        validate_video_extension(clean_name)
        thumb_abs: Path | None = None
        with self.storage.lock:
            try:
                if not stored.is_file():
                    raise MediaError("导入失败：待登记的视频文件不存在")
                self._check_size(stored.stat().st_size)
                stored_rel = relative_to_data(self.settings.data_dir, stored)
                if not stored_rel.startswith("videos/"):
                    raise UnsafePathError("内部错误：托管视频必须位于 data/videos 目录")

                exe = resolve_ffmpeg(self.settings)
                info = probe_video(stored, exe)
                thumb_rel = f"thumbnails/{stored.stem}.jpg"
                thumb_abs = self.settings.data_dir / thumb_rel
                generate_thumbnail(
                    stored,
                    thumb_abs,
                    exe,
                    source_width=info.width,
                    duration_sec=info.duration_sec,
                )
                video_id = self.db.create_video(
                    original_name=clean_name,
                    stored_path=stored_rel,
                    source=source,
                    source_ref=source_ref,
                    size_bytes=stored.stat().st_size,
                    duration_sec=info.duration_sec,
                    width=info.width,
                    height=info.height,
                    thumbnail_path=thumb_rel,
                )
                video = self.db.get_video(video_id)
                if video is None:
                    raise RuntimeError("视频记录写入后无法读取")
                enforced = self.storage.enforce_limit()
                if enforced["over_limit"]:
                    self.db.delete_video(video_id)
                    raise StorageLimitError(
                        f"本地视频存储已达上限（{self.settings.video_storage_max_mb} MB），"
                        "且没有足够的已完成分析视频可清理，已拒绝本次导入"
                    )
                return video
            except Exception:
                try:
                    if stored.exists():
                        stored.unlink()
                except OSError:
                    pass
                if thumb_abs is not None and thumb_abs.exists():
                    try:
                        thumb_abs.unlink()
                    except OSError:
                        pass
                raise

    def import_file(
        self,
        source_path: str | Path,
        original_name: str,
        source: str,
        source_ref: dict[str, Any] | None = None,
        *,
        move_source: bool = False,
    ) -> dict[str, Any]:
        """把外部/临时文件复制或移动到 data/videos 后登记。"""
        clean_name = sanitize_original_name(original_name)
        ext = validate_video_extension(clean_name)
        src = Path(source_path)
        if not src.is_file():
            raise ValueError("待导入的视频文件不存在")
        size = src.stat().st_size
        if size <= 0:
            raise ValueError("待导入的视频文件为空")
        self._check_size(size)

        self.settings.ensure_dirs()
        dest = self.settings.videos_dir / f"{uuid4().hex}{ext}"
        with self.storage.lock:
            # 先按硬上限淘汰最旧已完成分析视频并确认有足够空间，再写入新文件
            self.storage.ensure_space_for(size)
            try:
                if move_source:
                    shutil.move(str(src), str(dest))
                else:
                    shutil.copy2(str(src), str(dest))
            except OSError as exc:
                if dest.exists():
                    dest.unlink(missing_ok=True)
                raise ValueError(f"保存视频文件失败：{type(exc).__name__}") from exc
            return self.register_existing_in_place(dest, clean_name, source, source_ref)

    def import_local_path(self, raw_path: str) -> dict[str, Any]:
        """从允许的根目录导入本地路径（只读复制，不移动用户原文件）。"""
        resolved, root = resolve_import_path(
            raw_path, self.settings.import_allowed_roots
        )
        size = resolved.stat().st_size
        if size <= 0:
            raise ValueError("本地视频文件为空")
        self._check_size(size)
        rel_inside_root = resolved.relative_to(root.resolve()).as_posix()
        return self.import_file(
            resolved,
            resolved.name,
            "local_path",
            {"import_path": rel_inside_root},
            move_source=False,
        )
