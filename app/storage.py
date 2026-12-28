"""本地视频存储配额与「使用完成后删除」源视频管理。

- 统计并硬限制 `data/videos/` 下所有源视频文件总量（默认 1GB）；
- 超限时从最旧的「已完成分析」视频开始删除源视频文件，每次删除后重新核算；
- 分析成功后立即删除对应源视频文件，仅删除源文件，保留 DB 记录、缩略图、抽帧与标注图。
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .db import Database
from .security import UnsafePathError, is_within, resolve_media_path

logger = logging.getLogger("monitor_video.storage")

# Windows 上媒体文件可能被播放器、杀毒/索引服务或 FFmpeg 短暂占用；
# 重命名到暂存目录失败时按退避间隔重试。测试可 monkeypatch 此元组。
_DELETE_RETRY_DELAYS: tuple[float, ...] = (0.05, 0.15, 0.3, 0.5)


class StorageLimitError(ValueError):
    """本地视频存储达到硬上限且没有足够可清理的已完成分析视频。"""


class VideoDeleteError(RuntimeError):
    """删除视频归属媒体文件失败（数据库记录保持不变，可重试）。"""


class VideoDeleteBusyError(VideoDeleteError):
    """媒体文件被其它进程占用，删除已回滚、数据保持不变（可关闭占用后重试）。"""

    def __init__(self, message: str, *, rel_path: str = ""):
        self.rel_path = rel_path
        super().__init__(message)


def _is_file_busy_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in (5, 32, 33)


def _move_path(source: Path, destination: Path) -> None:
    """原子移动到暂存目录；Windows 文件被占用时退避重试。"""
    last_error: OSError | None = None
    for attempt in range(len(_DELETE_RETRY_DELAYS) + 1):
        try:
            os.replace(str(source), str(destination))
            return
        except OSError as exc:
            last_error = exc
            if not _is_file_busy_error(exc) or attempt >= len(_DELETE_RETRY_DELAYS):
                break
            time.sleep(_DELETE_RETRY_DELAYS[attempt])
    assert last_error is not None
    raise last_error


def _rmtree_path(path: Path) -> None:
    """删除暂存目录；失败时退避重试。"""
    last_error: OSError | None = None
    for attempt in range(len(_DELETE_RETRY_DELAYS) + 1):
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            last_error = exc
            if not _is_file_busy_error(exc) or attempt >= len(_DELETE_RETRY_DELAYS):
                break
            time.sleep(_DELETE_RETRY_DELAYS[attempt])
    if path.exists() and last_error is not None:
        raise last_error


def _unlink_with_retry(path: Path) -> None:
    last_error: OSError | None = None
    for attempt in range(len(_DELETE_RETRY_DELAYS) + 1):
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_error = exc
            if not _is_file_busy_error(exc) or attempt >= len(_DELETE_RETRY_DELAYS):
                break
            time.sleep(_DELETE_RETRY_DELAYS[attempt])
    if last_error is not None:
        raise last_error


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
                _unlink_with_retry(target)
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

    def _owned_media_file(
        self, rel_path: str | None, allowed_prefixes: tuple[str, ...]
    ) -> Path | None:
        """解析该视频归属的媒体文件：必须位于 data 下指定目录且不允许越界。"""
        rel = str(rel_path or "").strip().replace("\\", "/")
        if not rel:
            return None
        try:
            target = resolve_media_path(self.settings.data_dir, rel)
        except (UnsafePathError, OSError, ValueError):
            return None
        try:
            rel_parts = target.relative_to(self.settings.data_dir.resolve()).parts
        except ValueError:
            return None
        if not rel_parts or rel_parts[0] not in allowed_prefixes:
            return None
        if not is_within(target, self.settings.data_dir):
            return None
        return target

    def delete_video_completely(self, video_id: int) -> dict[str, Any]:
        """删除视频记录、任务记录及全部归属媒体文件（源文件/缩略图/抽帧/标注图）。

        只处理 data/videos、data/thumbnails 以及 data/frames/{video_id}、
        data/annotated/{video_id} 内属于该视频的文件；越界、指向其它视频或
        被其它视频引用的路径跳过。所有待删文件/目录先移动到 data/tmp 下的
        暂存目录（Windows 占用文件会退避重试并可整体回滚），成功后再单事务
        删除数据库记录，最后清理暂存目录。文件被永久占用时抛出
        VideoDeleteBusyError，数据库与磁盘文件保持原状。
        """
        with self._lock:
            video = self.db.get_video(int(video_id))
            if video is None:
                return {"deleted": False}
            data_root = self.settings.data_dir.resolve()
            skipped_paths: list[str] = []
            deleted_files: list[str] = []

            def rel_of(path: Path) -> str:
                try:
                    return path.relative_to(data_root).as_posix()
                except ValueError:
                    return str(path)

            # 1) 归属媒体目录（frames/{id}、annotated/{id}）
            dir_candidates: list[Path] = []
            for root, label in (
                (self.settings.frames_dir, "frames"),
                (self.settings.annotated_dir, "annotated"),
            ):
                directory = root / str(video_id)
                root_resolved = root.resolve(strict=False)
                try:
                    dir_resolved = directory.resolve(strict=False)
                except (OSError, ValueError):
                    skipped_paths.append(f"{label}/{video_id}")
                    continue
                if not is_within(dir_resolved, root_resolved):
                    skipped_paths.append(f"{label}/{video_id}")
                    continue
                if not dir_resolved.is_dir():
                    continue
                references_other = False
                for item in dir_resolved.rglob("*"):
                    if item.is_file() and self.db.is_media_path_referenced_by_other_video(
                        int(video_id), rel_of(item)
                    ):
                        references_other = True
                        break
                if references_other:
                    skipped_paths.append(f"{label}/{video_id}")
                    continue
                dir_candidates.append(dir_resolved)

            # 2) 单文件（源文件、缩略图、登记帧/标注图）
            candidates: list[tuple[str, tuple[str, ...]]] = []
            source_rel = str(video.get("stored_path") or "")
            if source_rel:
                candidates.append((source_rel, ("videos",)))
            thumb_rel = str(video.get("thumbnail_path") or "")
            if thumb_rel:
                candidates.append((thumb_rel, ("thumbnails",)))
            for frame in self.db.list_video_frame_media(int(video_id)):
                if frame.get("image_path"):
                    candidates.append((str(frame["image_path"]), ("frames",)))
                if frame.get("annotated_path"):
                    candidates.append((str(frame["annotated_path"]), ("annotated",)))

            file_candidates: list[tuple[Path, str]] = []
            seen: set[str] = set()
            for rel, prefixes in candidates:
                target = self._owned_media_file(rel, prefixes)
                if target is None:
                    skipped_paths.append(rel)
                    continue
                # 帧/标注图只允许删除该视频专属子目录内的文件
                owner_root: Path | None = None
                if prefixes == ("frames",):
                    owner_root = self.settings.frames_dir / str(video_id)
                elif prefixes == ("annotated",):
                    owner_root = self.settings.annotated_dir / str(video_id)
                if owner_root is not None and not is_within(target, owner_root):
                    skipped_paths.append(rel)
                    continue
                if self.db.is_media_path_referenced_by_other_video(video_id, rel):
                    skipped_paths.append(rel)
                    continue
                key = os.path.normcase(str(target))
                if key in seen:
                    continue
                seen.add(key)
                if any(is_within(target, directory) or target == directory for directory in dir_candidates):
                    continue
                if not target.exists():
                    continue
                if not target.is_file():
                    skipped_paths.append(rel)
                    continue
                file_candidates.append((target, rel))

            # 3) 移动到暂存目录：任一失败则全部回滚，DB 未动
            staging_root = self.settings.tmp_dir
            staging_root.mkdir(parents=True, exist_ok=True)
            staging = staging_root / f"delete_{video_id}_{os.urandom(6).hex()}"
            staging.mkdir(parents=True, exist_ok=False)
            moved: list[tuple[Path, Path]] = []
            moved_files: list[str] = []

            def rollback() -> None:
                for original, staged in reversed(moved):
                    try:
                        _move_path(staged, original)
                    except OSError as rollback_exc:
                        logger.error(
                            "回滚视频删除暂存文件失败 video=%s：%s",
                            video_id,
                            type(rollback_exc).__name__,
                        )
                try:
                    _rmtree_path(staging)
                except OSError as cleanup_exc:
                    logger.error(
                        "清理视频删除暂存目录失败 video=%s：%s",
                        video_id,
                        type(cleanup_exc).__name__,
                    )

            try:
                for index, directory in enumerate(dir_candidates):
                    listed = [
                        rel_of(item)
                        for item in directory.rglob("*")
                        if item.is_file()
                    ]
                    destination = staging / f"dir_{index}_{directory.name}"
                    try:
                        _move_path(directory, destination)
                    except OSError as exc:
                        raise VideoDeleteBusyError(
                            f"视频媒体文件正在被其它程序占用，无法删除（{rel_of(directory)}）；"
                            "未修改任何数据，请关闭占用程序后重试",
                            rel_path=rel_of(directory),
                        ) from exc
                    moved.append((directory, destination))
                    moved_files.extend(listed)
                for index, (target, rel) in enumerate(file_candidates):
                    destination = staging / f"file_{index}_{target.name}"
                    try:
                        _move_path(target, destination)
                    except OSError as exc:
                        raise VideoDeleteBusyError(
                            f"视频文件正在被其它程序占用，无法删除（{rel}）；"
                            "未修改任何数据，请关闭占用程序后重试",
                            rel_path=rel,
                        ) from exc
                    moved.append((target, destination))
                    moved_files.append(rel)
            except VideoDeleteBusyError as exc:
                logger.warning(
                    "删除视频被占用，已回滚 video=%s path=%s",
                    video_id,
                    exc.rel_path,
                )
                rollback()
                raise
            except BaseException:
                rollback()
                raise

            # 4) 单事务删除数据库记录；失败则恢复文件
            try:
                records = self.db.delete_video_records(int(video_id))
            except Exception:
                rollback()
                raise

            # 5) 清理暂存目录；残留由启动清理兜底，不影响一致性
            cleanup_pending: list[str] = []
            try:
                _rmtree_path(staging)
            except OSError as exc:
                cleanup_pending.append(rel_of(staging))
                logger.warning(
                    "视频记录已删除但暂存文件待清理 video=%s：%s",
                    video_id,
                    type(exc).__name__,
                )

            unique_deleted: list[str] = []
            for rel in moved_files:
                if rel not in unique_deleted:
                    unique_deleted.append(rel)
            logger.info(
                "已彻底删除视频 video=%s files=%s tasks=%s analyses=%s",
                video_id,
                len(unique_deleted),
                records.get("tasks"),
                records.get("analyses"),
            )
            result: dict[str, Any] = {
                "deleted": records.get("videos", 0) > 0,
                "deleted_files": unique_deleted,
                "skipped_paths": skipped_paths,
                "records": records,
            }
            if cleanup_pending:
                result["cleanup_pending"] = cleanup_pending
            return result

    def cleanup_pending_deletions(self) -> dict[str, Any]:
        """清理上次删除留下的暂存目录（data/tmp/delete_*），仅限该前缀目录。"""
        tmp_root = self.settings.tmp_dir
        removed: list[str] = []
        failed: list[str] = []
        if not tmp_root.is_dir():
            return {"removed": removed, "failed": failed}
        for entry in tmp_root.iterdir():
            if not entry.name.startswith("delete_") or not entry.is_dir():
                continue
            if not is_within(entry, tmp_root):
                continue
            try:
                _rmtree_path(entry)
                removed.append(entry.name)
            except OSError:
                failed.append(entry.name)
        return {"removed": removed, "failed": failed}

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
