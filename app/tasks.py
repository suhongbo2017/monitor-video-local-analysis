"""后台任务执行器：线程池 + 统一失败兜底，避免阻塞 HTTP 请求。"""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Sequence

from .db import Database
from .redact import redact_text
from .timeutil import utc_now

logger = logging.getLogger("monitor_video.tasks")


class TaskManager:
    def __init__(
        self,
        db: Database,
        *,
        max_workers: int = 2,
        secrets: Sequence[str] = (),
    ):
        self.db = db
        self._secrets = tuple(s for s in secrets if s)
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)), thread_name_prefix="monitor-task"
        )
        self._shutdown = False

    def submit(self, task_id: str, func: Callable[[], None]) -> None:
        if self._shutdown:
            raise RuntimeError("任务执行器已关闭")

        def runner() -> None:
            try:
                func()
            except Exception as exc:  # 最后一道兜底：保证任务不会永远停在 running
                message = redact_text(
                    str(exc) or type(exc).__name__, secrets=self._secrets, limit=500
                )
                logger.error("task %s failed unexpectedly: %s", task_id, message)
                try:
                    self.db.update_task(
                        task_id,
                        status="failed",
                        error=f"任务执行失败：{message}",
                        message=f"任务执行失败：{message}",
                        finished_at=utc_now(),
                    )
                except Exception:
                    logger.error("failed to persist failure for task %s", task_id)

        future: Future[None] = self._executor.submit(runner)
        future.add_done_callback(self._discard_future)

    @staticmethod
    def _discard_future(future: Future[None]) -> None:
        try:
            future.result()
        except Exception:
            pass

    def update_secrets(self, secrets: Sequence[str]) -> None:
        self._secrets = tuple(s for s in secrets if s)

    def shutdown(self, *, wait: bool = False) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._executor.shutdown(wait=wait, cancel_futures=True)
