"""本地视频存储配额与「使用完成后删除」源视频管理。

- 统计并硬限制 `data/videos/` 下所有源视频文件总量（默认 1GB）；
- 超限时从最旧的「已完成分析」视频开始删除源视频文件，每次删除后重新核算；
- 分析成功后立即删除对应源视频文件，仅删除源文件，保留 DB 记录、缩略图、抽帧与标注图。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from .config import Settings
from .db import Database

logger = logging.getLogger("monitor_video.storage")


class StorageLimitError(ValueError):
    """本地视频存储达到硬上限且没有足够可清理的已完成分析视频。"""


class VideoStorage:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self._lock = threading.RLock()

    @property
    def limit_bytes(self) -> int:
        return int(self.settings.video_storage_max_bytes)

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def video_file_abs(self, video: dict[str, Any] | str) -> Path | None:
        rel = (
            str(video.get("stored_path") or "")
            if isinstance(video, dict)
            else str(video or "")
        ).strip()
        if not rel:
            return None
        try:
            root = self.settings.videos_dir.resolve()
            target = (self.settings.data_dir / rel).resolve()
            if target == root or root not in target.parents:
                return None
        except (OSError, ValueError):
            return None
        return target

    def video_file_available(self, video: dict[str, Any]) -> bool:
        if video.get("file_deleted_at"):
            return False
        target = self.video_file_abs(video)
        return bool(target is not None and target.is_file())

    def used_bytes(self) -> int:
        root = self.settings.videos_dir
        if not root.is_dir():
            return 0
        total = 0
        try:
            entries = list(root.rglob("*"))
        except OSError:
            return 0
        for path in entries:
            try:
                if path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
        return total

    def file_count(self) -> int:
        root = self.settings.videos_dir
        if not root.is_dir():
            return 0
        count = 0
        try:
            for path in root.rglob("*"):
                if path.is_file():
                    count += 1
        except OSError:
            return count
        return count

    def summary(self) -> dict[str, Any]:
        used = self.used_bytes()
        limit = self.limit_bytes
        percent = round((used / limit) * 100.0, 1) if limit > 0 else 0.0
        return {
            "used_bytes": used,
            "limit_bytes": limit,
            "limit_mb": int(self.settings.video_storage_max_mb),
            "remaining_bytes": max(0, limit - used),
            "usage_percent": percent,
            "over_limit": used > limit,
            "video_files": self.file_count(),
        }

    def _delete_file_and_mark(self, video: dict[str, Any], reason: str) -> bool:
        video_id = int(video["id"])
        target = self.video_file_abs(video)
        if target is not None and target.exists():
            try:
                target.unlink()
            except OSError as exc:
                logger.error(
                    "删除本地视频源文件失败 video=%s：%s", video_id, type(exc).__name__
                )
                return False
        self.db.mark_video_file_deleted(video_id, reason)
        return True

    def delete_source_video(self, video_id: int, *, reason: str) -> bool:
        """删除单个视频的源文件并记录删除原因；缩略图/帧/标注/DB 结果保留。"""
        with self._lock:
            video = self.db.get_video(int(video_id))
            if video is None:
                return False
            if video.get("file_deleted_at"):
                return True
            if not self._delete_file_and_mark(video, reason):
                return False
            logger.info("已删除本地源视频 video=%s reason=%s", video_id, reason)
            return True

    def _evict_until(self, target_bytes: int, exclude: set[int]) -> list[int]:
        deleted: list[int] = []
        while self.used_bytes() > target_bytes:
            picked: dict[str, Any] | None = None
            for video in self.db.list_storage_eviction_candidates():
                if int(video["id"]) in exclude:
                    continue
                picked = video
                break
            if picked is None:
                break
            if not self._delete_file_and_mark(picked, "storage_limit"):
                # 文件被占用/删除失败：跳过该视频，避免死循环；继续尝试下一个候选。
                exclude.add(int(picked["id"]))
                continue
            video_id = int(picked["id"])
            deleted.append(video_id)
            logger.info(
                "存储上限清理：已删除最旧已完成分析视频源文件 video=%s used=%s target=%s",
                video_id,
                self.used_bytes(),
                target_bytes,
            )
        return deleted

    def enforce_limit(self, *, exclude_video_ids: set[int] | None = None) -> dict[str, Any]:
        """超过总量上限时循环删除最旧已完成分析源视频，直到不超限或无可删候选。"""
        exclude = {int(v) for v in (exclude_video_ids or set())}
        with self._lock:
            limit = self.limit_bytes
            deleted = self._evict_until(limit, exclude)
            used = self.used_bytes()
            over_limit = used > limit
            if over_limit:
                logger.warning(
                    "本地视频存储仍超过上限：used=%s limit=%s（已无更多可清理的已完成分析视频）",
                    used,
                    limit,
                )
            return {
                "used_bytes": used,
                "limit_bytes": limit,
                "deleted_video_ids": deleted,
                "over_limit": over_limit,
            }

    def ensure_space_for(
        self,
        incoming_bytes: int,
        *,
        exclude_video_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        """为新写入的视频预留空间：必要时先淘汰最旧已完成分析视频；仍不足则报错。"""
        size = max(0, int(incoming_bytes))
        limit = self.limit_bytes
        if size > limit:
            raise StorageLimitError(
                f"单个视频超过本地视频存储上限（{self.settings.video_storage_max_mb} MB）"
            )
        with self._lock:
            deleted = self._evict_until(limit - size, {int(v) for v in (exclude_video_ids or set())})
            used = self.used_bytes()
            if used + size > limit:
                raise StorageLimitError(
                    f"本地视频存储已达上限（{self.settings.video_storage_max_mb} MB，当前已用 "
                    f"{used} 字节），且没有足够的已完成分析视频可清理；"
                    "请等待正在分析/录制/下载的任务完成或手动清理后重试"
                )
            return {
                "used_bytes": used,
                "limit_bytes": limit,
                "incoming_bytes": size,
                "deleted_video_ids": deleted,
            }
