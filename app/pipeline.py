"""后台分析流水线与 GB28181 国标录制/下载导入流水线。"""

from __future__ import annotations

import logging
import math
import re
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PIL import Image

from .config import ALLOWED_MODEL_INPUT_SIZES, Settings
from .dahua_netsdk import (
    OFFICIAL_SDK_REFERENCE,
    DahuaDownloadCancelled,
    DahuaNetSdkClient,
    DahuaNetSdkPool,
    DahuaNotConfiguredError,
    DahuaSdkUnavailableError,
    format_utc as format_dahua_utc,
    parse_dahua_time,
)
from .db import Database
from .detector import MODEL_DISPLAY_NAME, DetectorManager, annotate_image
from .media import extract_frames, remux_dav_to_mp4, resolve_ffmpeg
from .mibeenvr import (
    MiBeeNvrClient,
    MiBeeNvrNotConfiguredError,
    format_rfc3339,
    parse_rfc3339,
    validate_fetch_mode,
    validate_identifier,
)
from .redact import redact_text
from .security import relative_to_data
from .storage import StorageLimitError, VideoStorage
from .tasks import TaskManager
from .timeutil import utc_now
from .videos import VideoImporter

logger = logging.getLogger("monitor_video.pipeline")

ProgressCallback = Callable[[int, str], None]


class PipelineError(RuntimeError):
    """流水线错误（可读中文消息）。"""


class AnalysisError(PipelineError):
    """单视频分析失败。"""


class Gb28181Error(PipelineError):
    """GB28181 取流/录制/下载导入失败。"""


class DahuaPlaybackError(PipelineError):
    """大华 NetSDK 局域网直连下载/导入失败。"""


class OperationCancelled(RuntimeError):
    """用户取消当前扫描/拉取操作。"""


_HISTORY_FALLBACK_HINT = (
    "如需继续分析，请在 MiBeeNvr 管理界面或客户端导出该时段录像文件，"
    "再通过页面“导入本地视频”上传/填写本地路径（或调用 /api/videos/upload、"
    "/api/videos/import-local）并勾选自动分析。"
)


def _to_float(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必须是数字")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数字") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数字")
    return number


def _to_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必须是整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{label} 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是整数") from exc


def _parse_bool(
    value: Any, label: str = "auto_analyze", *, default: bool = True
) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n"}:
        return False
    raise ValueError(f"{label} 必须是 true/false")


def normalize_analysis_options(
    settings: Settings, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """校验并补全单次分析配置（帧率、阈值、最大帧数、模型输入尺寸）。"""
    data = dict(overrides or {})
    fps_raw = data.get("frame_fps")
    interval_raw = data.get("frame_interval_seconds")
    if fps_raw is not None and interval_raw is not None:
        raise ValueError("frame_fps 与 frame_interval_seconds 只能提供一个")
    if interval_raw is not None:
        interval = _to_float(interval_raw, "frame_interval_seconds")
        if interval <= 0:
            raise ValueError("frame_interval_seconds 必须大于 0")
        fps = 1.0 / interval
    elif fps_raw is not None:
        fps = _to_float(fps_raw, "frame_fps")
    else:
        fps = settings.frame_fps
    if not (0.05 <= fps <= 10.0):
        raise ValueError("抽帧帧率必须在 0.05 到 10 帧/秒之间（抽帧间隔 0.1 到 20 秒）")

    conf = (
        settings.confidence_threshold
        if data.get("confidence_threshold") is None
        else _to_float(data.get("confidence_threshold"), "confidence_threshold")
    )
    if not (0.0 < conf <= 1.0):
        raise ValueError("confidence_threshold 必须在 0 到 1 之间（不含 0）")

    iou = (
        settings.iou_threshold
        if data.get("iou_threshold") is None
        else _to_float(data.get("iou_threshold"), "iou_threshold")
    )
    if not (0.0 < iou <= 1.0):
        raise ValueError("iou_threshold 必须在 0 到 1 之间（不含 0）")

    max_frames = (
        settings.max_frames
        if data.get("max_frames") is None
        else _to_int(data.get("max_frames"), "max_frames")
    )
    if not (1 <= max_frames <= 10000):
        raise ValueError("max_frames 必须在 1 到 10000 之间")

    input_size = (
        settings.model_input_size
        if data.get("input_size") is None
        else _to_int(data.get("input_size"), "input_size")
    )
    if input_size not in ALLOWED_MODEL_INPUT_SIZES:
        raise ValueError(
            "input_size 仅支持 " + " / ".join(map(str, sorted(ALLOWED_MODEL_INPUT_SIZES)))
        )

    # 只保存归一化后的 frame_fps，保证任务参数再次进入本函数时仍然合法（幂等）。
    return {
        "frame_fps": round(fps, 4),
        "confidence_threshold": round(conf, 4),
        "iou_threshold": round(iou, 4),
        "max_frames": max_frames,
        "input_size": input_size,
    }


def normalize_gb_capture_options(
    settings: Settings, channel_id: str, payload: dict[str, Any] | None
) -> dict[str, Any]:
    channel = validate_identifier(channel_id, "通道 ID")
    data = dict(payload or {})
    raw_duration = data.get("duration_sec")
    duration = (
        settings.mibeenvr_record_seconds
        if raw_duration is None
        else _to_int(raw_duration, "duration_sec")
    )
    if not (1 <= duration <= settings.mibeenvr_max_record_seconds):
        raise ValueError(
            f"duration_sec 必须在 1 到 {settings.mibeenvr_max_record_seconds} 秒之间"
        )
    auto_analyze = _parse_bool(data.get("auto_analyze", data.get("analyze", True)))
    analysis_options = (
        normalize_analysis_options(settings, data) if auto_analyze else None
    )
    return {
        "channel_id": channel,
        "duration_sec": duration,
        "auto_analyze": auto_analyze,
        "analysis_options": analysis_options,
    }


def normalize_gb_import_options(
    settings: Settings,
    channel_id: str,
    recording_id: str,
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    channel = validate_identifier(channel_id, "通道 ID")
    recording = validate_identifier(recording_id, "录像 ID")
    data = dict(payload or {})
    auto_analyze = _parse_bool(data.get("auto_analyze", data.get("analyze", True)))
    analysis_options = (
        normalize_analysis_options(settings, data) if auto_analyze else None
    )
    return {
        "channel_id": channel,
        "recording_id": recording,
        "auto_analyze": auto_analyze,
        "analysis_options": analysis_options,
    }


def normalize_gb_history_options(
    settings: Settings,
    channel_id: str,
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    """校验 NVR 历史录像拉取参数，并把拉取时长截断到单次上限。"""
    channel = validate_identifier(channel_id, "通道 ID")
    data = dict(payload or {})
    mode = validate_fetch_mode(data.get("mode", "playback"))
    start_dt = parse_rfc3339(data.get("start"), "开始时间")
    end_dt = parse_rfc3339(data.get("end"), "结束时间")
    if end_dt <= start_dt:
        raise ValueError("结束时间必须晚于开始时间")
    if end_dt - start_dt > timedelta(days=7):
        raise ValueError("拉取时间范围不能超过 7 天")
    max_span = timedelta(seconds=settings.mibeenvr_history_max_fetch_sec)
    clamped = (end_dt - start_dt) > max_span
    fetch_end_dt = start_dt + max_span if clamped else end_dt
    auto_analyze = _parse_bool(data.get("auto_analyze", data.get("analyze", True)))
    analysis_options = (
        normalize_analysis_options(settings, data) if auto_analyze else None
    )
    return {
        "channel_id": channel,
        "mode": mode,
        "requested_start": format_rfc3339(start_dt),
        "requested_end": format_rfc3339(end_dt),
        "start": format_rfc3339(start_dt),
        "end": format_rfc3339(fetch_end_dt),
        "fetch_clamped": clamped,
        "max_fetch_sec": settings.mibeenvr_history_max_fetch_sec,
        "auto_analyze": auto_analyze,
        "analysis_options": analysis_options,
    }


def normalize_dahua_download_options(
    settings: Settings,
    payload: dict[str, Any] | None,
    *,
    channel: int,
    channel_id: str | None,
    tz_offset: str | None = None,
    default_stream_type: str | None = None,
) -> dict[str, Any]:
    """校验大华 NetSDK 直连下载参数（channel 已由 client.resolve_channel 解析）。"""
    data = dict(payload or {})
    start_dt = parse_dahua_time(
        data.get("start"), settings, "开始时间", tz_offset=tz_offset
    )
    end_dt = parse_dahua_time(
        data.get("end"), settings, "结束时间", tz_offset=tz_offset
    )
    if end_dt <= start_dt:
        raise ValueError("结束时间必须晚于开始时间")
    span = (end_dt - start_dt).total_seconds()
    max_sec = int(settings.dahua_download_max_sec)
    if span > max_sec:
        raise ValueError(
            f"单次大华直连下载不能超过 {max_sec} 秒（当前 {span:.0f} 秒）；"
            "请缩小时间范围或调大 DAHUA_DOWNLOAD_MAX_SEC"
        )
    stream_type = str(
        data.get("stream_type")
        or default_stream_type
        or settings.dahua_nvr_stream_type
        or "main"
    ).strip().lower()
    if stream_type not in {"main", "sub"}:
        raise ValueError("stream_type 仅支持 main 或 sub")
    auto_analyze = _parse_bool(data.get("auto_analyze", data.get("analyze", True)))
    analysis_options = (
        normalize_analysis_options(settings, data) if auto_analyze else None
    )
    return {
        "channel": int(channel),
        "channel_id": channel_id,
        "start": format_dahua_utc(start_dt),
        "end": format_dahua_utc(end_dt),
        "stream_type": stream_type,
        "auto_analyze": auto_analyze,
        "analysis_options": analysis_options,
    }


def normalize_dahua_query_options(
    settings: Settings,
    payload: dict[str, Any] | None,
    *,
    channel: int,
    channel_id: str | None,
    tz_offset: str | None = None,
    default_stream_type: str | None = None,
) -> dict[str, Any]:
    data = dict(payload or {})
    start_dt = parse_dahua_time(
        data.get("start"), settings, "开始时间", tz_offset=tz_offset
    )
    end_dt = parse_dahua_time(
        data.get("end"), settings, "结束时间", tz_offset=tz_offset
    )
    if end_dt <= start_dt:
        raise ValueError("结束时间必须晚于开始时间")
    if end_dt - start_dt > timedelta(days=31):
        raise ValueError("查询时间范围不能超过 31 天")
    stream_type = str(
        data.get("stream_type")
        or default_stream_type
        or settings.dahua_nvr_stream_type
        or "main"
    ).strip().lower()
    if stream_type not in {"main", "sub"}:
        raise ValueError("stream_type 仅支持 main 或 sub")
    return {
        "channel": int(channel),
        "channel_id": channel_id,
        "start": format_dahua_utc(start_dt),
        "end": format_dahua_utc(end_dt),
        "stream_type": stream_type,
        "start_dt": start_dt,
        "end_dt": end_dt,
    }


def resolve_history_timeout_sec(
    settings: Settings, start: Any, end: Any
) -> float:
    """计算单次 NVR 历史录像拉取/回放的等待超时（秒）。

    - `MIBEENVR_HISTORY_TIMEOUT_SEC=0`（默认）：按实际请求窗口动态计算
      `窗口时长 + MIBEENVR_HISTORY_TIMEOUT_MARGIN_SEC`，并受
      `MIBEENVR_HISTORY_TIMEOUT_MAX_SEC` 上限约束，避免整块被固定 45 秒截断；
    - `MIBEENVR_HISTORY_TIMEOUT_SEC>0`：显式固定超时（兼容旧配置，仍受 max 上限约束）。
    """
    start_dt = parse_rfc3339(start, "开始时间")
    end_dt = parse_rfc3339(end, "结束时间")
    window_sec = max(0.0, (end_dt - start_dt).total_seconds())
    cap = float(settings.mibeenvr_history_timeout_max_sec)
    configured = int(settings.mibeenvr_history_timeout_sec)
    if configured > 0:
        return float(min(float(configured), cap))
    auto = window_sec + float(settings.mibeenvr_history_timeout_margin_sec)
    return float(min(max(auto, 1.0), cap))


def _safe_name_part(value: Any, limit: int = 40) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("_.")
    return (text or "x")[:limit]


def _recording_duration(record: dict[str, Any]) -> float:
    try:
        value = float(record.get("duration") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) else 0.0


class VideoPipeline:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        task_manager: TaskManager,
        mibee_client: MiBeeNvrClient,
        *,
        detector_manager: DetectorManager | None = None,
        detector_factory: Callable[[dict[str, Any]], Any] | None = None,
        importer: VideoImporter | None = None,
        storage: VideoStorage | None = None,
        dahua_client: DahuaNetSdkClient | DahuaNetSdkPool | None = None,
    ):
        self.settings = settings
        self.db = db
        self.tasks = task_manager
        self.mibee = mibee_client
        if dahua_client is None:
            self.dahua: DahuaNetSdkPool = DahuaNetSdkPool(settings)
        elif isinstance(dahua_client, DahuaNetSdkPool):
            self.dahua = dahua_client
        else:
            self.dahua = DahuaNetSdkPool.from_client(dahua_client)
        self.detector_manager = detector_manager or DetectorManager(settings)
        self.detector_factory = detector_factory
        self.storage = storage or VideoStorage(settings, db)
        self.importer = importer or VideoImporter(settings, db, storage=self.storage)
        # 全局串行锁：同一时刻只允许 1 路 NVR 拉流/扫描/播放/下载（避免多路并发压垮 VPS）
        self.operation_lock = threading.RLock()
        # 大华局域网直连下载独立串行，避免同时多条 SDK 下载互相争用/回调资源
        self.dahua_lock = threading.RLock()
        self._secrets = tuple(
            secret
            for secret in (
                settings.mibeenvr_password,
                *settings.dahua_nvr_secrets,
            )
            if secret
        )

    # ---------------- 辅助 ----------------

    def error_text(self, exc: BaseException | str) -> str:
        raw = str(exc) if not isinstance(exc, str) else exc
        if not raw:
            raw = type(exc).__name__ if isinstance(exc, BaseException) else "未知错误"
        return redact_text(raw, secrets=self._secrets, limit=600)

    def _get_detector(self, options: dict[str, Any]) -> Any:
        if self.detector_factory is not None:
            return self.detector_factory(options)
        return self.detector_manager.get_detector(input_size=options["input_size"])

    @staticmethod
    def _normalize_detections(raw: Any) -> list[dict[str, Any]]:
        if raw is None:
            return []
        if not isinstance(raw, (list, tuple)):
            raise AnalysisError("检测器返回格式异常（期望检测列表）")
        normalized: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                raise AnalysisError("检测器返回的检测项格式异常")
            try:
                confidence = float(item["confidence"])
                x1 = float(item["x1"])
                y1 = float(item["y1"])
                x2 = float(item["x2"])
                y2 = float(item["y2"])
                class_id = int(item.get("class_id", 0))
                class_name = str(item.get("class_name") or "person")
            except (KeyError, TypeError, ValueError) as exc:
                raise AnalysisError("检测器返回的检测项缺少有效字段") from exc
            values = (confidence, x1, y1, x2, y2)
            if not all(math.isfinite(v) for v in values):
                raise AnalysisError("检测结果包含非有限数值")
            if not (0.0 <= confidence <= 1.0):
                raise AnalysisError("检测置信度超出 0 到 1 范围")
            normalized.append(
                {
                    "class_id": class_id,
                    "class_name": class_name,
                    "confidence": round(confidence, 4),
                    "x1": round(x1, 2),
                    "y1": round(y1, 2),
                    "x2": round(x2, 2),
                    "y2": round(y2, 2),
                }
            )
        return normalized

    # ---------------- 单视频分析 ----------------

    def submit_analysis(
        self, video_id: int, options: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        # 与删除接口共用存储锁：避免“删除检查通过后又创建分析任务”的竞态
        with self.storage.lock:
            video = self.db.get_video(int(video_id))
            if video is None:
                raise LookupError("视频不存在")
            if not self.storage.video_file_available(video):
                raise ValueError(
                    "源视频已删除（分析完成后自动清理或超过存储上限已淘汰），无法重新分析；请重新导入视频"
                )
            normalized = normalize_analysis_options(self.settings, options or {})
            task_id = uuid4().hex
            self.db.create_task(
                task_id=task_id,
                task_type="analysis",
                params=normalized,
                video_id=int(video_id),
                message="排队中",
            )
            self.tasks.submit(task_id, lambda: self.run_analysis_task(task_id))
            task = self.db.get_task(task_id)
            assert task is not None
            return task

    def run_analysis_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        video_id = task.get("video_id")
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始分析",
        )
        try:
            if video_id is None:
                raise AnalysisError("分析任务缺少 video_id")
            result = self._execute_analysis(
                int(video_id),
                task_id,
                task.get("params") or {},
                progress_cb=lambda p, m: self.db.update_task(
                    task_id, progress=max(1, min(99, int(p))), message=m
                ),
            )
            self.db.update_task(
                task_id,
                status="succeeded",
                progress=100,
                message="分析完成",
                result=result,
                error=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            message = self.error_text(exc)
            logger.error("analysis task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_analysis(
        self,
        video_id: int,
        task_id: str,
        options: dict[str, Any] | None,
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        video = self.db.get_video(int(video_id))
        if video is None:
            raise AnalysisError("视频不存在")
        opts = normalize_analysis_options(self.settings, options or {})

        report(2, "加载本地人形检测模型...")
        detector = self._get_detector(opts)
        model_name = str(getattr(detector, "model_name", MODEL_DISPLAY_NAME))

        analysis = self.db.create_analysis(
            video_id=int(video_id),
            task_id=task_id,
            frame_fps=opts["frame_fps"],
            confidence_threshold=opts["confidence_threshold"],
            iou_threshold=opts["iou_threshold"],
            input_size=opts["input_size"],
            max_frames=opts["max_frames"],
            model_name=model_name,
        )
        analysis_id = int(analysis["id"])
        self.db.update_video_status(int(video_id), "analyzing")

        frames_dir = self.settings.frames_dir / str(video_id) / f"analysis_{analysis_id}"
        annotated_dir = (
            self.settings.annotated_dir / str(video_id) / f"analysis_{analysis_id}"
        )
        started = time.perf_counter()
        try:
            video_abs = self.settings.data_dir / str(video["stored_path"])
            if not video_abs.is_file():
                raise AnalysisError("视频文件不存在，可能已被移动或删除")
            exe = resolve_ffmpeg(self.settings)

            report(5, "正在按配置抽帧...")
            extracted = extract_frames(
                video_abs,
                frames_dir,
                exe,
                fps=opts["frame_fps"],
                max_frames=opts["max_frames"],
                max_width=self.settings.frame_max_width,
                source_width=int(video.get("width") or 0) or None,
                timeout_sec=self.settings.ffmpeg_extract_timeout_sec,
            )
            frames_total = len(extracted)
            report(10, f"已抽取 {frames_total} 帧，开始人形检测...")

            frames_payload: list[dict[str, Any]] = []
            frames_with_person = 0
            total_detections = 0
            max_persons = 0
            max_persons_sec: float | None = None
            first_seen: float | None = None
            last_seen: float | None = None
            inference_times: list[float] = []
            progress_step = max(1, frames_total // 10)

            for pos, frame in enumerate(extracted):
                try:
                    with Image.open(frame.path) as image_file:
                        image: Image.Image = image_file.convert("RGB")
                except Exception as exc:
                    raise AnalysisError(
                        f"读取抽帧图像失败（第 {pos + 1} 帧）：{type(exc).__name__}"
                    ) from exc
                detections_raw, inference_ms = detector.detect(
                    image,
                    confidence_threshold=opts["confidence_threshold"],
                    iou_threshold=opts["iou_threshold"],
                )
                detections = self._normalize_detections(detections_raw)
                inference_value = _to_float(inference_ms, "inference_ms")
                if inference_value < 0:
                    raise AnalysisError("推理耗时不能为负数")
                inference_times.append(inference_value)

                person_count = len(detections)
                annotated_rel: str | None = None
                if person_count > 0:
                    frames_with_person += 1
                    total_detections += person_count
                    if first_seen is None:
                        first_seen = frame.timestamp_sec
                    last_seen = frame.timestamp_sec
                    if person_count > max_persons:
                        max_persons = person_count
                        max_persons_sec = frame.timestamp_sec
                    ann_abs = annotated_dir / f"frame_{frame.frame_index:06d}.jpg"
                    try:
                        annotate_image(
                            image,
                            detections,
                            ann_abs,
                            max_width=self.settings.frame_max_width,
                        )
                    except Exception as exc:
                        raise AnalysisError(
                            f"生成标注图失败（{frame.timestamp_sec:.2f}s）：{type(exc).__name__}"
                        ) from exc
                    annotated_rel = relative_to_data(self.settings.data_dir, ann_abs)

                width, height = image.size
                frames_payload.append(
                    {
                        "video_id": int(video_id),
                        "frame_index": frame.frame_index,
                        "timestamp_sec": frame.timestamp_sec,
                        "image_path": relative_to_data(
                            self.settings.data_dir, frame.path
                        ),
                        "annotated_path": annotated_rel,
                        "width": width,
                        "height": height,
                        "person_count": person_count,
                        "inference_ms": round(inference_value, 2),
                        "detections": detections,
                    }
                )
                if (
                    pos == 0
                    or pos == frames_total - 1
                    or (pos + 1) % progress_step == 0
                ):
                    report(
                        10 + int(85 * (pos + 1) / frames_total),
                        f"人形检测 {pos + 1}/{frames_total} 帧"
                        + (f"，当前帧 {person_count} 人" if person_count else ""),
                    )

            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            avg_inference = (
                round(sum(inference_times) / len(inference_times), 2)
                if inference_times
                else 0.0
            )
            summary = {
                "frames_total": frames_total,
                "frames_with_person": frames_with_person,
                "total_detections": total_detections,
                "max_persons": max_persons,
                "first_seen_sec": first_seen,
                "last_seen_sec": last_seen,
                "max_persons_sec": max_persons_sec,
                "avg_inference_ms": avg_inference,
                "total_elapsed_ms": elapsed_ms,
                "frame_fps": opts["frame_fps"],
                "confidence_threshold": opts["confidence_threshold"],
                "iou_threshold": opts["iou_threshold"],
                "max_frames": opts["max_frames"],
                "input_size": opts["input_size"],
                "model_name": model_name,
            }
            report(96, "正在保存检测结果...")
            self.db.save_analysis_result(analysis_id, frames_payload, summary)
            self.db.update_video_status(int(video_id), "analyzed")
            source_deleted = self.storage.delete_source_video(
                int(video_id), reason="analysis_completed"
            )
            if not source_deleted:
                logger.error(
                    "分析完成但删除源视频失败 video=%s analysis=%s",
                    video_id,
                    analysis_id,
                )
            report(
                99,
                f"分析完成：{frames_with_person}/{frames_total} 帧检测到人形，"
                f"单帧最多 {max_persons} 人"
                + ("，源视频已删除" if source_deleted else "，源视频清理失败"),
            )
            return {
                "analysis_id": analysis_id,
                "video_id": int(video_id),
                "summary": summary,
                "source_video_deleted": source_deleted,
            }
        except Exception as exc:
            shutil.rmtree(frames_dir, ignore_errors=True)
            shutil.rmtree(annotated_dir, ignore_errors=True)
            readable = self.error_text(exc)
            self.db.fail_analysis(analysis_id, readable)
            self.db.update_video_status(int(video_id), "failed")
            if isinstance(exc, AnalysisError):
                raise
            raise AnalysisError(readable) from exc

    # ---------------- GB28181 国标取流 / 录制 / 下载导入 ----------------

    def resolve_gb_channel(self, channel_id: str) -> dict[str, Any]:
        """读取并校验 MiBeeNvr 通道信息（单路操作前调用）。"""
        channel = validate_identifier(channel_id, "通道 ID")
        client = self.mibee
        if not client.configured:
            raise MiBeeNvrNotConfiguredError(client.missing_environment())
        try:
            info = client.get_channel(channel)
        except Exception as exc:
            raise Gb28181Error(
                f"读取 MiBeeNvr 通道信息失败：{self.error_text(exc)}"
            ) from exc
        if info is None:
            raise Gb28181Error(
                f"MiBeeNvr 中未找到通道 {channel}（请刷新通道列表并确认设备在线）"
            )
        return info

    def fetch_nvr_window(
        self,
        channel_id: str,
        start: Any,
        end: Any,
        *,
        mode: str = "playback",
        channel: dict[str, Any] | None = None,
        dest_dir: str | Path | None = None,
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        max_bytes: int | None = None,
        fail_on_vps_delete_error: bool = True,
    ) -> dict[str, Any]:
        """按通道+起止时间经 MiBeeNvr 单路回放/下载拉取原始录像到本地临时目录。

        两阶段组合：先 `fetch_nvr_window_records`（占用单路 fetch 端口拿到新录制列表），
        再 `download_nvr_recordings`（HTTP 下载 + 立即删除 VPS 录像 + 批量 SSH 复核）。
        活动扫描流水线会分别调用这两个阶段，使下一块 fetch 与上一块下载/后处理重叠。
        """
        fetch = self.fetch_nvr_window_records(
            channel_id,
            start,
            end,
            mode=mode,
            channel=channel,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        dest = Path(dest_dir) if dest_dir is not None else (
            self.settings.tmp_dir / f"nvr_{uuid4().hex}"
        )
        download = self.download_nvr_recordings(
            fetch["selected"],
            dest,
            camera_id=fetch["camera_id"],
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            max_bytes=max_bytes,
            fail_on_vps_delete_error=fail_on_vps_delete_error,
        )
        if progress_cb is not None:
            progress_cb(96, "录像拉取完成")
        return {
            "channel_id": fetch["channel_id"],
            "channel_name": fetch["channel_name"],
            "device_id": fetch["device_id"],
            "camera_id": fetch["camera_id"],
            "mode": fetch["mode"],
            "start": fetch["start"],
            "end": fetch["end"],
            "timeout_sec": fetch["timeout_sec"],
            "frames_seen": fetch["frames_seen"],
            "recordings_found": fetch["recordings_found"],
            "recordings": download["recordings"],
            "files": download["files"],
            "warnings": list(fetch["warnings"]) + list(download["warnings"]),
            "dest_dir": str(dest),
        }

    def _cleanup_vps_recordings(
        self,
        records: list[dict[str, Any]],
        cleanup_errors: list[str] | None = None,
    ) -> list[str]:
        """批量清理本次拉取产生的 VPS 录像：逐个 API 删除 + 一次 SSH 批量复核。"""
        errors = cleanup_errors if cleanup_errors is not None else []
        client = self.mibee
        deferred: list[str] = []
        for record in records:
            rec_id = str(record.get("id") or record.get("recording_id") or "").strip()
            if not rec_id:
                continue
            try:
                result = client.delete_recording(rec_id, verify_remote_files=False)
                deferred.extend(
                    str(path) for path in result.get("remote_paths") or [] if path
                )
            except Exception as exc:
                errors.append(
                    f"清理 MiBeeNvr 录像 {rec_id} 失败：{self.error_text(exc)}"
                )
        if deferred:
            try:
                client.verify_remote_files_deleted(deferred)
            except Exception as exc:
                errors.append(
                    "确认 MiBeeNvr 服务端录像文件删除失败："
                    f"{self.error_text(exc)}"
                )
        return errors

    def _cleanup_discovered_recordings(
        self,
        camera_id: str,
        baseline_ids: set[str],
        cleanup_errors: list[str],
    ) -> None:
        """失败/取消时清理本次 fetch 新建的 VPS 录像（基线之外的新录制 ID）。"""
        try:
            listing = self.mibee.list_recordings(camera_id, limit=100)
        except Exception as exc:
            cleanup_errors.append(
                f"查询待清理 VPS 录像列表失败：{self.error_text(exc)}"
            )
            return
        leftovers = [
            rec
            for rec in listing.get("recordings", [])
            if rec.get("id")
            and str(rec["id"]) not in baseline_ids
            and int(rec.get("file_size") or 0) > 0
        ]
        if leftovers:
            self._cleanup_vps_recordings(leftovers, cleanup_errors)

    def cleanup_nvr_recordings(self, records: list[dict[str, Any]]) -> list[str]:
        """清理指定录制（取消/中止时由活动扫描流水线调用）：返回清理错误列表。"""
        return self._cleanup_vps_recordings(records)

    def fetch_nvr_window_records(
        self,
        channel_id: str,
        start: Any,
        end: Any,
        *,
        mode: str = "playback",
        channel: dict[str, Any] | None = None,
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """单路 fetch 阶段：启动 MiBeeNvr 回放/下载并等待新录制落盘，返回待下载录制列表。

        不下载/不删除新录制（由 `download_nvr_recordings` 在释放 fetch 锁后执行）；
        失败/取消/超时时停止活动会话并清理本次新建的 VPS 录像，避免服务端残留 mp4。
        """

        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        def check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelled("用户取消")

        client = self.mibee
        if not client.configured:
            raise MiBeeNvrNotConfiguredError(client.missing_environment())
        channel_id = validate_identifier(channel_id, "通道 ID")
        fetch_mode = validate_fetch_mode(mode)
        start_dt = parse_rfc3339(start, "开始时间")
        end_dt = parse_rfc3339(end, "结束时间")
        if end_dt <= start_dt:
            raise ValueError("结束时间必须晚于开始时间")
        fetch_start = format_rfc3339(start_dt)
        fetch_end = format_rfc3339(end_dt)
        mode_label = "回放" if fetch_mode == "playback" else "下载"

        if channel is None:
            report(2, f"读取通道信息：{channel_id}")
            channel = self.resolve_gb_channel(channel_id)
        camera_id = str(channel.get("camera_id") or f"gb-{channel_id}")
        display = str(channel.get("name") or channel_id)

        cleanup_errors: list[str] = []
        baseline_ids: set[str] = set()
        baseline_ready = False
        active = False
        timeout_sec = resolve_history_timeout_sec(self.settings, start_dt, end_dt)
        max_frames = 0

        try:
            check_cancel()
            report(4, f"查询拉取前已有录制列表：{display}")
            try:
                baseline = client.list_recordings(camera_id, limit=100)
            except Exception as exc:
                raise Gb28181Error(
                    f"查询 MiBeeNvr 录制列表失败：{self.error_text(exc)}"
                ) from exc
            baseline_ids = {
                str(rec.get("id"))
                for rec in baseline.get("recordings", [])
                if rec.get("id")
            }
            baseline_ready = True

            check_cancel()
            report(
                8,
                f"请求 NVR 录像{mode_label}：{display}（{fetch_start} ~ {fetch_end}）...",
            )
            try:
                client.start_channel_fetch(
                    channel_id, fetch_start, fetch_end, mode=fetch_mode
                )
            except Exception as exc:
                raise Gb28181Error(
                    f"启动 NVR 录像{mode_label}失败：{self.error_text(exc)}"
                ) from exc
            active = True

            poll = max(0.05, min(2.0, float(self.settings.mibeenvr_poll_interval_sec)))
            started_at = time.monotonic()
            deadline = started_at + timeout_sec
            timed_out = False
            status_error: Exception | None = None
            last_percent = -1

            try:
                while True:
                    check_cancel()
                    try:
                        status = client.get_channel_fetch_status(
                            channel_id, mode=fetch_mode
                        )
                    except Exception as exc:
                        status_error = exc
                        break
                    frames = max(0, int(status.get("frames") or 0))
                    if frames > max_frames:
                        max_frames = frames
                    active = bool(status.get("active"))
                    if not active:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    elapsed = time.monotonic() - started_at
                    percent = 10 + int(
                        45 * min(1.0, elapsed / max(timeout_sec, 0.001))
                    )
                    if percent != last_percent:
                        report(
                            percent,
                            f"NVR 录像{mode_label}中：{display}，已收到 {frames} 帧，"
                            f"已等待 {int(elapsed)} 秒...",
                        )
                        last_percent = percent
                    time.sleep(min(poll, remaining))
            finally:
                if active:
                    try:
                        client.stop_channel_fetch(channel_id, mode=fetch_mode)
                    except Exception as exc:
                        cleanup_errors.append(
                            f"停止拉取失败：{self.error_text(exc)}"
                        )
                    active = False

            if status_error is not None:
                raise Gb28181Error(
                    f"查询 NVR 录像{mode_label}状态失败："
                    f"{self.error_text(status_error)}"
                )
            if timed_out and max_frames <= 0:
                raise Gb28181Error(
                    f"NVR 录像{mode_label}失败：等待 {timeout_sec:g} 秒后仍为 0 帧，"
                    "已停止拉取（设备未推流，或 MiBeeNvr 因无媒体回收/BYE）"
                )
            if max_frames <= 0:
                raise Gb28181Error(
                    f"NVR 录像{mode_label}失败：拉取会话在产生任何媒体前已结束"
                    "（0 帧，可能设备 200 OK 后立即 BYE，或 MiBeeNvr 无媒体回收）"
                )
            check_cancel()
            if timed_out:
                report(
                    58,
                    f"等待超时但已收到 {max_frames} 帧，已停止拉取并等待录像落盘...",
                )
            else:
                report(58, f"拉取会话已结束（共 {max_frames} 帧），等待录像文件落盘...")

            wait_sec = float(self.settings.mibeenvr_recording_wait_sec)
            finalize_deadline = time.monotonic() + wait_sec
            new_records: list[dict[str, Any]] = []
            last_percent = -1
            while True:
                check_cancel()
                listing = client.list_recordings(camera_id, limit=100)
                new_records = [
                    rec
                    for rec in listing.get("recordings", [])
                    if rec.get("id")
                    and str(rec["id"]) not in baseline_ids
                    and int(rec.get("file_size") or 0) > 0
                ]
                if new_records:
                    break
                remaining = finalize_deadline - time.monotonic()
                if remaining <= 0:
                    break
                elapsed_wait = wait_sec - max(0.0, remaining)
                percent = 58 + int(
                    12 * min(1.0, elapsed_wait / max(wait_sec, 0.001))
                )
                if percent != last_percent:
                    report(
                        percent,
                        f"等待录像文件落盘：{display}（最多再等 "
                        f"{max(0, math.ceil(remaining))} 秒）...",
                    )
                    last_percent = percent
                time.sleep(min(poll, remaining))

            if not new_records:
                raise Gb28181Error(
                    f"NVR 录像{mode_label}已结束（观测到 {max_frames} 帧），但 "
                    f"{self.settings.mibeenvr_recording_wait_sec} 秒内未在 MiBeeNvr "
                    "录制列表中发现新的可下载片段"
                )

            new_records.sort(
                key=lambda rec: (
                    str(rec.get("started_at") or ""),
                    str(rec.get("id") or ""),
                )
            )
            usable = [rec for rec in new_records if _recording_duration(rec) >= 1.0]
            selected = usable or [
                max(new_records, key=lambda rec: int(rec.get("file_size") or 0))
            ]
            report(
                72,
                f"发现 {len(new_records)} 个新录制片段，准备下载（{len(selected)} 个）...",
            )
            return {
                "channel": channel,
                "channel_id": channel_id,
                "channel_name": display,
                "device_id": str(channel.get("device_id") or ""),
                "camera_id": camera_id,
                "mode": fetch_mode,
                "start": fetch_start,
                "end": fetch_end,
                "timeout_sec": timeout_sec,
                "frames_seen": max_frames,
                "recordings_found": len(new_records),
                "selected": selected,
                "warnings": cleanup_errors,
            }
        except BaseException as exc:
            if active:
                try:
                    client.stop_channel_fetch(channel_id, mode=fetch_mode)
                except Exception as stop_exc:
                    cleanup_errors.append(f"停止拉取失败：{self.error_text(stop_exc)}")
            if baseline_ready:
                self._cleanup_discovered_recordings(
                    camera_id, baseline_ids, cleanup_errors
                )
            if isinstance(exc, OperationCancelled):
                if cleanup_errors:
                    raise Gb28181Error(
                        "取消拉取后清理 VPS 录像失败：" + "；".join(cleanup_errors)
                    ) from exc
                raise
            if isinstance(exc, Gb28181Error) and cleanup_errors:
                raise Gb28181Error(
                    f"{exc}；清理步骤异常：" + "；".join(cleanup_errors)
                ) from exc
            raise

    def download_nvr_recordings(
        self,
        records: list[dict[str, Any]],
        dest_dir: str | Path,
        *,
        camera_id: str | None = None,
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        max_bytes: int | None = None,
        fail_on_vps_delete_error: bool = True,
    ) -> dict[str, Any]:
        """下载阶段（不占用单路 fetch 端口）：下载原始片段→立即 API 删除 VPS 录像→批量 SSH 复核。

        任一片段下载/删除失败或取消时：清理本次全部待下载录像（含尚未下载的后续片段）、
        批量 SSH 复核并删除本地已下载文件，保证 VPS 不留 mp4、本地不残留。
        """

        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        def check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelled("用户取消")

        client = self.mibee
        if not client.configured:
            raise MiBeeNvrNotConfiguredError(client.missing_environment())
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        cleanup_errors: list[str] = []
        downloaded: list[Path] = []
        record_files: list[dict[str, Any]] = []
        deferred_remote_paths: list[str] = []
        delete_attempted: set[str] = set()
        verified = False
        timings: dict[str, Any] = {
            "download_sec": 0.0,
            "delete_sec": 0.0,
            "ssh_verify_sec": 0.0,
            "records": {},
        }

        def remove_downloaded() -> None:
            for path in downloaded:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

        total = len(records)
        try:
            for index, record in enumerate(records):
                check_cancel()
                rec_id = str(record.get("id") or "")
                if not rec_id:
                    continue
                size_bytes = max(0, int(record.get("file_size") or 0))
                base_percent = 74 + int(20 * index / max(1, total))
                report(
                    base_percent,
                    f"下载录像片段 {index + 1}/{total}（{rec_id}，{size_bytes} 字节）...",
                )
                if max_bytes is not None and max_bytes > 0 and size_bytes > int(max_bytes):
                    limit_mb = max(1, int(max_bytes) // (1024 * 1024))
                    delete_attempted.add(rec_id)
                    try:
                        client.delete_recording(rec_id)
                    except Exception as exc:
                        cleanup_errors.append(
                            f"删除超限录像 {rec_id} 失败：{self.error_text(exc)}"
                        )
                    note = (
                        "；清理异常：" + "；".join(cleanup_errors)
                        if cleanup_errors
                        else ""
                    )
                    raise Gb28181Error(
                        f"录像片段 {rec_id} 大小 {size_bytes} 字节超过上限"
                        f"（{limit_mb} MB），已拒绝下载并清理服务端录像{note}"
                    )
                dest_file = dest / f"rec_{_safe_name_part(rec_id)}.mp4"
                download_started = time.monotonic()
                try:
                    client.download_recording(rec_id, dest_file, max_bytes=max_bytes)
                except Exception as exc:
                    try:
                        dest_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    delete_attempted.add(rec_id)
                    try:
                        del_result = client.delete_recording(
                            rec_id, verify_remote_files=False
                        )
                        deferred_remote_paths.extend(
                            str(path)
                            for path in del_result.get("remote_paths") or []
                            if path
                        )
                    except Exception as del_exc:
                        cleanup_errors.append(
                            f"下载失败后删除录像 {rec_id} 失败：{self.error_text(del_exc)}"
                        )
                    note = (
                        "；清理异常：" + "；".join(cleanup_errors)
                        if cleanup_errors
                        else ""
                    )
                    raise Gb28181Error(
                        f"下载录像片段 {rec_id} 失败：{self.error_text(exc)}{note}"
                    ) from exc
                download_elapsed = time.monotonic() - download_started
                timings["download_sec"] += download_elapsed
                downloaded.append(dest_file)

                vps_deleted = False
                vps_delete_error: str | None = None
                report(
                    base_percent + 1,
                    f"删除 MiBeeNvr 上录像 {rec_id} 并复核文件已移除...",
                )
                delete_started = time.monotonic()
                delete_attempted.add(rec_id)
                try:
                    delete_result = client.delete_recording(
                        rec_id, verify_remote_files=False
                    )
                    deferred_remote_paths.extend(
                        str(path)
                        for path in delete_result.get("remote_paths") or []
                        if path
                    )
                    vps_deleted = True
                except Exception as exc:
                    vps_delete_error = self.error_text(exc)
                    cleanup_errors.append(
                        f"删除 MiBeeNvr 录像 {rec_id} 失败：{vps_delete_error}"
                    )
                    logger.error(
                        "删除 MiBeeNvr 录像 %s 失败：%s", rec_id, vps_delete_error
                    )
                    if fail_on_vps_delete_error:
                        raise Gb28181Error(
                            f"录像已下载，但删除 MiBeeNvr 服务端录像 {rec_id} 失败："
                            f"{vps_delete_error}"
                        ) from exc
                delete_elapsed = time.monotonic() - delete_started
                timings["delete_sec"] += delete_elapsed
                timings["records"][rec_id] = {
                    "download_sec": round(download_elapsed, 3),
                    "delete_sec": round(delete_elapsed, 3),
                    "size_bytes": size_bytes,
                }
                record_files.append(
                    {
                        "recording_id": rec_id,
                        "recording_started_at": str(record.get("started_at") or ""),
                        "recording_ended_at": str(record.get("ended_at") or ""),
                        "duration_sec": record.get("duration"),
                        "file_size": record.get("file_size"),
                        "local_file": str(dest_file),
                        "vps_deleted": vps_deleted,
                        "vps_delete_error": vps_delete_error,
                    }
                )

            if deferred_remote_paths:
                verify_started = time.monotonic()
                verified = True
                try:
                    client.verify_remote_files_deleted(deferred_remote_paths)
                except Exception as exc:
                    verified = False
                    message = (
                        "确认 MiBeeNvr 服务端录像文件删除失败："
                        f"{self.error_text(exc)}"
                    )
                    cleanup_errors.append(message)
                    if fail_on_vps_delete_error:
                        raise Gb28181Error(message) from exc
                finally:
                    timings["ssh_verify_sec"] += time.monotonic() - verify_started

            return {
                "camera_id": camera_id,
                "files": list(downloaded),
                "recordings": record_files,
                "warnings": cleanup_errors,
                "dest_dir": str(dest),
                "timings": timings,
            }
        except BaseException as exc:
            remaining = [
                record
                for record in records
                if str(record.get("id") or "")
                and str(record.get("id") or "") not in delete_attempted
            ]
            if remaining:
                self._cleanup_vps_recordings(remaining, cleanup_errors)
            if deferred_remote_paths and not verified:
                verify_started = time.monotonic()
                try:
                    client.verify_remote_files_deleted(deferred_remote_paths)
                except Exception as verify_exc:
                    cleanup_errors.append(
                        "确认 MiBeeNvr 服务端录像文件删除失败："
                        f"{self.error_text(verify_exc)}"
                    )
                finally:
                    timings["ssh_verify_sec"] += time.monotonic() - verify_started
            remove_downloaded()
            if isinstance(exc, OperationCancelled):
                if cleanup_errors:
                    raise Gb28181Error(
                        "取消下载后清理 VPS 录像失败：" + "；".join(cleanup_errors)
                    ) from exc
                raise
            if isinstance(exc, Gb28181Error) and cleanup_errors:
                message = str(exc)
                if "清理异常：" not in message:
                    raise Gb28181Error(
                        f"{message}；清理异常：" + "；".join(cleanup_errors)
                    ) from exc
            raise

    def submit_gb_capture(
        self, payload: dict[str, Any] | None, *, channel_id: str
    ) -> dict[str, Any]:
        if not self.mibee.configured:
            raise MiBeeNvrNotConfiguredError(self.mibee.missing_environment())
        normalized = normalize_gb_capture_options(
            self.settings, channel_id, payload or {}
        )
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="gb28181_capture",
            params=normalized,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_gb_capture_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def submit_gb_import(
        self,
        payload: dict[str, Any] | None,
        *,
        channel_id: str,
        recording_id: str,
    ) -> dict[str, Any]:
        if not self.mibee.configured:
            raise MiBeeNvrNotConfiguredError(self.mibee.missing_environment())
        normalized = normalize_gb_import_options(
            self.settings, channel_id, recording_id, payload or {}
        )
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="gb28181_import",
            params=normalized,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_gb_import_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def submit_gb_history(
        self, payload: dict[str, Any] | None, *, channel_id: str
    ) -> dict[str, Any]:
        if not self.mibee.configured:
            raise MiBeeNvrNotConfiguredError(self.mibee.missing_environment())
        normalized = normalize_gb_history_options(
            self.settings, channel_id, payload or {}
        )
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="gb28181_history",
            params=normalized,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_gb_history_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def run_gb_history_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始拉取 NVR 历史录像...",
        )
        try:
            with self.operation_lock:
                result = self._execute_gb_history(
                    task_id,
                    params,
                    progress_cb=lambda p, m: self.db.update_task(
                        task_id, progress=max(1, min(99, int(p))), message=m
                    ),
                )
            videos = result.get("videos") or []
            errors = result.get("errors") or []
            message = (
                "NVR 历史录像拉取并人形分析完成"
                if any(v.get("analysis_id") for v in videos)
                else "NVR 历史录像拉取并导入完成（未自动分析）"
            )
            if errors:
                message += f"，{len(errors)} 项失败"
            self.db.update_task(
                task_id,
                status="succeeded",
                progress=100,
                message=message,
                result=result,
                error=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            message = self.error_text(exc)
            logger.error("gb28181 history task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_gb_history(
        self,
        task_id: str,
        params: dict[str, Any],
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        client = self.mibee
        if not client.configured:
            raise MiBeeNvrNotConfiguredError(client.missing_environment())
        channel_id = validate_identifier(params.get("channel_id"), "通道 ID")
        mode = validate_fetch_mode(params.get("mode", "playback"))
        start_dt = parse_rfc3339(params.get("start"), "开始时间")
        fetch_end_dt = parse_rfc3339(params.get("end"), "结束时间")
        if fetch_end_dt <= start_dt:
            raise Gb28181Error("结束时间必须晚于开始时间")
        fetch_start = format_rfc3339(start_dt)
        fetch_end = format_rfc3339(fetch_end_dt)
        requested_start = str(params.get("requested_start") or fetch_start)
        requested_end = str(params.get("requested_end") or fetch_end)
        fetch_clamped = bool(params.get("fetch_clamped"))
        mode_label = "回放" if mode == "playback" else "下载"

        report(2, f"读取通道信息：{channel_id}")
        try:
            channel = client.get_channel(channel_id)
        except Exception as exc:
            raise Gb28181Error(
                f"读取 MiBeeNvr 通道信息失败：{self.error_text(exc)}。"
                f"{_HISTORY_FALLBACK_HINT}"
            ) from exc
        if channel is None:
            raise Gb28181Error(
                f"MiBeeNvr 中未找到通道 {channel_id}（请刷新通道列表并确认设备在线）"
            )
        camera_id = str(channel.get("camera_id") or f"gb-{channel_id}")
        display = str(channel.get("name") or channel_id)
        preflight_warnings: list[str] = []

        report(3, f"检查 NVR 录像索引：{display}（{fetch_start} ~ {fetch_end}）...")
        try:
            indexed = client.list_channel_records(channel_id, fetch_start, fetch_end)
        except Exception as exc:
            raise Gb28181Error(
                f"查询 NVR 录像索引失败：{self.error_text(exc)}。"
                f"{_HISTORY_FALLBACK_HINT}"
            ) from exc
        if not indexed:
            raise Gb28181Error(
                f"所选时间段内 NVR 没有已保存录像（{fetch_start} ~ {fetch_end}），"
                "已取消拉取，未启动设备回放/下载；请先点击「查询 NVR 录像」"
                f"并选择有记录的时段后重试。{_HISTORY_FALLBACK_HINT}"
            )

        # 若上一个进程异常退出留下活动拉取会话，先停止它，避免新拉取被上游拒绝/串流
        try:
            active_status = client.get_channel_fetch_status(channel_id, mode=mode)
        except Exception:
            active_status = {"active": False}
        if active_status.get("active"):
            try:
                client.stop_channel_fetch(channel_id, mode=mode)
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    time.sleep(0.1)
                    check = client.get_channel_fetch_status(channel_id, mode=mode)
                    if not check.get("active"):
                        preflight_warnings.append(
                            f"已停止通道 {channel_id} 残留的 NVR {mode_label}会话"
                        )
                        break
                else:
                    preflight_warnings.append(
                        f"通道 {channel_id} 仍有残留的 NVR {mode_label}会话，未能确认停止"
                    )
            except Exception as exc:
                preflight_warnings.append(
                    f"停止残留 NVR {mode_label}会话失败：{self.error_text(exc)}"
                )

        report(5, f"查询拉取前已有录制列表：{display}")
        try:
            baseline = client.list_recordings(camera_id, limit=100)
        except Exception as exc:
            raise Gb28181Error(
                f"查询 MiBeeNvr 录制列表失败：{self.error_text(exc)}。"
                f"{_HISTORY_FALLBACK_HINT}"
            ) from exc
        baseline_ids = {
            str(rec.get("id"))
            for rec in baseline.get("recordings", [])
            if rec.get("id")
        }

        report(
            8,
            f"请求 NVR 历史录像{mode_label}：{display}（{fetch_start} ~ {fetch_end}）...",
        )
        try:
            client.start_channel_fetch(channel_id, fetch_start, fetch_end, mode=mode)
        except Exception as exc:
            raise Gb28181Error(
                f"启动 NVR 历史录像{mode_label}失败：{self.error_text(exc)}。"
                f"{_HISTORY_FALLBACK_HINT}"
            ) from exc

        timeout_sec = resolve_history_timeout_sec(self.settings, start_dt, fetch_end_dt)
        poll = max(
            0.05,
            min(2.0, float(self.settings.mibeenvr_poll_interval_sec)),
        )
        started_at = time.monotonic()
        deadline = started_at + timeout_sec
        active = True
        timed_out = False
        max_frames = 0
        last_status: dict[str, Any] = {}
        status_error: Exception | None = None
        cleanup_errors: list[str] = []
        last_percent = -1

        try:
            while True:
                try:
                    status = client.get_channel_fetch_status(channel_id, mode=mode)
                except Exception as exc:
                    status_error = exc
                    break
                last_status = status
                frames = max(0, int(status.get("frames") or 0))
                if frames > max_frames:
                    max_frames = frames
                active = bool(status.get("active"))
                if not active:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                elapsed = time.monotonic() - started_at
                percent = 10 + int(
                    55 * min(1.0, elapsed / max(timeout_sec, 0.001))
                )
                if percent != last_percent:
                    report(
                        percent,
                        f"NVR 历史录像{mode_label}中：{display}，已收到 {frames} 帧，"
                        f"已等待 {int(elapsed)} 秒...",
                    )
                    last_percent = percent
                time.sleep(min(poll, remaining))
        finally:
            if active:
                try:
                    client.stop_channel_fetch(channel_id, mode=mode)
                except Exception as exc:
                    cleanup_errors.append(f"停止拉取失败：{self.error_text(exc)}")
                active = False

        if status_error is not None:
            suffix = (
                "；清理步骤异常：" + "；".join(cleanup_errors)
                if cleanup_errors
                else ""
            )
            raise Gb28181Error(
                f"查询 NVR 历史录像{mode_label}状态失败："
                f"{self.error_text(status_error)}{suffix}。{_HISTORY_FALLBACK_HINT}"
            )

        if timed_out and max_frames <= 0:
            suffix = (
                "；清理步骤异常：" + "；".join(cleanup_errors)
                if cleanup_errors
                else ""
            )
            raise Gb28181Error(
                f"NVR 历史录像{mode_label}失败：等待 {timeout_sec:g} 秒后仍为 0 帧，"
                "已停止拉取（设备未推流，或 MiBeeNvr 因无媒体回收/BYE）。"
                f"{_HISTORY_FALLBACK_HINT}{suffix}"
            )
        if max_frames <= 0:
            raise Gb28181Error(
                f"NVR 历史录像{mode_label}失败：拉取会话在产生任何媒体前已结束"
                "（0 帧，可能设备 200 OK 后立即 BYE，或 MiBeeNvr 无媒体回收）。"
                f"{_HISTORY_FALLBACK_HINT}"
            )

        if timed_out:
            report(
                67,
                f"等待超时但已收到 {max_frames} 帧，已停止拉取并等待录像落盘...",
            )
        else:
            report(67, f"拉取会话已结束（共 {max_frames} 帧），等待录像文件落盘...")

        wait_sec = float(self.settings.mibeenvr_recording_wait_sec)
        finalize_deadline = time.monotonic() + wait_sec
        new_records: list[dict[str, Any]] = []
        last_percent = -1
        while True:
            listing = client.list_recordings(camera_id, limit=100)
            new_records = [
                rec
                for rec in listing.get("recordings", [])
                if rec.get("id")
                and str(rec["id"]) not in baseline_ids
                and int(rec.get("file_size") or 0) > 0
            ]
            if new_records:
                break
            remaining = finalize_deadline - time.monotonic()
            if remaining <= 0:
                break
            elapsed_wait = wait_sec - max(0.0, remaining)
            percent = 67 + int(8 * min(1.0, elapsed_wait / max(wait_sec, 0.001)))
            if percent != last_percent:
                report(
                    percent,
                    f"等待录像文件落盘：{display}（最多再等 {max(0, math.ceil(remaining))} 秒）...",
                )
                last_percent = percent
            time.sleep(min(poll, remaining))

        if not new_records:
            suffix = (
                "；清理步骤异常：" + "；".join(cleanup_errors)
                if cleanup_errors
                else ""
            )
            raise Gb28181Error(
                f"NVR 历史录像{mode_label}已结束（观测到 {max_frames} 帧），但 "
                f"{self.settings.mibeenvr_recording_wait_sec} 秒内未在 MiBeeNvr "
                f"录制列表中发现新的可下载片段。{_HISTORY_FALLBACK_HINT}{suffix}"
            )

        new_records.sort(
            key=lambda rec: (
                str(rec.get("started_at") or ""),
                str(rec.get("id") or ""),
            )
        )
        usable = [rec for rec in new_records if _recording_duration(rec) >= 1.0]
        selected = usable or [
            max(new_records, key=lambda rec: int(rec.get("file_size") or 0))
        ]
        report(
            75,
            f"发现 {len(new_records)} 个新录制片段，准备下载并导入（{len(selected)} 个）...",
        )
        source_extra = {
            "origin": "nvr_history",
            "fetch_mode": mode,
            "requested_start": requested_start,
            "requested_end": requested_end,
            "fetch_start": fetch_start,
            "fetch_end": fetch_end,
            "fetch_clamped": fetch_clamped,
            "timeout_sec": timeout_sec,
            "frames_seen": max_frames,
        }
        processed = self._process_gb_recordings(
            task_id,
            params,
            channel,
            selected,
            progress_cb=progress_cb,
            start_percent=75,
            source_extra=source_extra,
        )
        result: dict[str, Any] = {
            "channel_id": channel_id,
            "channel_name": display,
            "device_id": str(channel.get("device_id") or ""),
            "camera_id": camera_id,
            "mode": mode,
            "requested_start": requested_start,
            "requested_end": requested_end,
            "fetch_start": fetch_start,
            "fetch_end": fetch_end,
            "fetch_clamped": fetch_clamped,
            "timeout_sec": timeout_sec,
            "frames_seen": max_frames,
            "recordings_found": len(new_records),
            "videos": processed["videos"],
            "errors": processed["errors"],
        }
        if cleanup_errors or preflight_warnings:
            result["warnings"] = cleanup_errors + preflight_warnings
        return result

    def run_gb_capture_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始 GB28181 单路录制取流...",
        )
        try:
            with self.operation_lock:
                result = self._execute_gb_capture(
                    task_id,
                    params,
                    progress_cb=lambda p, m: self.db.update_task(
                        task_id, progress=max(1, min(99, int(p))), message=m
                    ),
                )
            videos = result.get("videos") or []
            errors = result.get("errors") or []
            message = f"国标录制完成：{len(videos)} 个视频片段"
            if errors:
                message += f"，{len(errors)} 项失败"
            self.db.update_task(
                task_id,
                status="succeeded",
                progress=100,
                message=message,
                result=result,
                error=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            message = self.error_text(exc)
            logger.error("gb28181 capture task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_gb_capture(
        self,
        task_id: str,
        params: dict[str, Any],
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        client = self.mibee
        if not client.configured:
            raise MiBeeNvrNotConfiguredError(client.missing_environment())
        channel_id = validate_identifier(params.get("channel_id"), "通道 ID")
        duration = _to_int(
            params.get("duration_sec", self.settings.mibeenvr_record_seconds),
            "duration_sec",
        )
        if not (1 <= duration <= self.settings.mibeenvr_max_record_seconds):
            raise Gb28181Error(
                f"录制时长必须在 1 到 {self.settings.mibeenvr_max_record_seconds} 秒之间"
            )
        auto_analyze = bool(params.get("auto_analyze", True))
        analysis_options = params.get("analysis_options") or {}

        report(2, f"读取通道信息：{channel_id}")
        channel = client.get_channel(channel_id)
        if channel is None:
            raise Gb28181Error(
                f"MiBeeNvr 中未找到通道 {channel_id}（请先刷新通道列表并确认设备在线）"
            )
        camera_id = str(channel.get("camera_id") or f"gb-{channel_id}")
        display = str(channel.get("name") or channel_id)

        report(5, f"查询已有录制列表：{display}")
        pre = client.list_recordings(camera_id, limit=100)
        existing_ids = {
            str(rec.get("id"))
            for rec in pre.get("recordings", [])
            if rec.get("id")
        }

        camera = client.get_camera(camera_id)
        original_recording = camera.get("recording_enabled")
        original_enabled = (
            original_recording if isinstance(original_recording, bool) else False
        )
        already_enabled = original_enabled
        enable_attempted = False
        invite_attempted = False
        cleanup_errors: list[str] = []
        primary_error: Exception | None = None

        try:
            if not already_enabled:
                report(8, f"临时开启录制开关（仅 {display}）...")
                # 即使 PUT 报错/超时也可能已在服务端生效，标记后由 finally 恢复原值并校验
                enable_attempted = True
                try:
                    client.set_recording_enabled(camera_id, True)
                except Exception as exc:
                    raise Gb28181Error(
                        f"开启录制开关失败：{self.error_text(exc)}"
                    ) from exc

            report(12, f"发送 INVITE（通道 {channel_id}，单路）...")
            invite_attempted = True
            try:
                client.invite_channel(channel_id)
            except Exception as exc:
                raise Gb28181Error(f"发送 INVITE 失败：{self.error_text(exc)}") from exc

            report(15, f"录制中：{display}（目标 {duration} 秒）...")
            started_at = time.monotonic()
            tick = max(
                0.05, min(2.0, float(self.settings.mibeenvr_poll_interval_sec))
            )
            last_percent = -1
            while True:
                elapsed = time.monotonic() - started_at
                remaining = duration - elapsed
                if remaining <= 0:
                    break
                percent = 15 + int(35 * min(1.0, elapsed / max(1, duration)))
                if percent != last_percent:
                    report(
                        percent,
                        f"录制中：{display}，剩余约 {max(0, math.ceil(remaining))} 秒...",
                    )
                    last_percent = percent
                time.sleep(min(tick, remaining))
        except Exception as exc:
            primary_error = exc
        finally:
            if invite_attempted:
                try:
                    client.bye_channel(channel_id)
                except Exception as exc:
                    cleanup_errors.append(f"BYE 失败：{self.error_text(exc)}")
            if enable_attempted:
                try:
                    client.set_recording_enabled(camera_id, original_enabled)
                    restored = client.get_camera(camera_id).get("recording_enabled")
                    if isinstance(restored, bool) and restored != original_enabled:
                        cleanup_errors.append(
                            f"录制开关恢复校验失败：期望 {original_enabled}，当前 {restored}"
                        )
                except Exception as exc:
                    cleanup_errors.append(
                        f"恢复录制开关失败：{self.error_text(exc)}"
                    )

        if primary_error is not None and cleanup_errors:
            raise Gb28181Error(
                f"{self.error_text(primary_error)}；清理步骤异常："
                + "；".join(cleanup_errors)
            ) from primary_error
        if primary_error is not None:
            raise primary_error
        if cleanup_errors:
            raise Gb28181Error("停止取流或恢复配置失败：" + "；".join(cleanup_errors))

        report(52, f"已发送 BYE，等待录制文件落盘（最多 {self.settings.mibeenvr_recording_wait_sec} 秒）...")
        wait_sec = float(self.settings.mibeenvr_recording_wait_sec)
        poll = max(0.05, min(5.0, float(self.settings.mibeenvr_poll_interval_sec)))
        deadline = time.monotonic() + wait_sec
        new_records: list[dict[str, Any]] = []
        last_percent = -1
        while True:
            listing = client.list_recordings(camera_id, limit=100)
            new_records = [
                rec
                for rec in listing.get("recordings", [])
                if rec.get("id")
                and str(rec["id"]) not in existing_ids
                and int(rec.get("file_size") or 0) > 0
            ]
            if new_records:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            fraction = 1.0 - max(0.0, remaining) / max(wait_sec, 0.001)
            percent = 52 + int(12 * min(1.0, max(0.0, fraction)))
            if percent != last_percent:
                report(
                    percent,
                    f"等待录制文件落盘：{display}（最多再等 {max(0, math.ceil(remaining))} 秒）...",
                )
                last_percent = percent
            time.sleep(min(poll, remaining))

        if not new_records:
            raise Gb28181Error(
                f"已 BYE，但 {self.settings.mibeenvr_recording_wait_sec} 秒内未在 MiBeeNvr 录制列表中发现新的可下载片段；"
                "请稍后刷新录制列表手动下载导入，或等设备/链路恢复后重试"
            )

        new_records.sort(
            key=lambda rec: (
                str(rec.get("started_at") or ""),
                str(rec.get("id") or ""),
            )
        )
        usable = [rec for rec in new_records if _recording_duration(rec) >= 1.0]
        selected = usable or [
            max(new_records, key=lambda rec: int(rec.get("file_size") or 0))
        ]
        report(
            65,
            f"发现 {len(new_records)} 个新录制片段，准备下载并导入（{len(selected)} 个）...",
        )
        processed = self._process_gb_recordings(
            task_id,
            params,
            channel,
            selected,
            progress_cb=progress_cb,
            start_percent=65,
        )
        return {
            "channel_id": channel_id,
            "channel_name": display,
            "device_id": str(channel.get("device_id") or ""),
            "camera_id": camera_id,
            "duration_sec": duration,
            "recordings_found": len(new_records),
            "videos": processed["videos"],
            "errors": processed["errors"],
        }

    def run_gb_import_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始下载 GB28181 录制片段...",
        )
        try:
            with self.operation_lock:
                result = self._execute_gb_import(
                    task_id,
                    params,
                    progress_cb=lambda p, m: self.db.update_task(
                        task_id, progress=max(1, min(99, int(p))), message=m
                    ),
                )
            videos = result.get("videos") or []
            message = (
                "国标录像下载并人形分析完成"
                if any(v.get("analysis_id") for v in videos)
                else "国标录像下载并导入完成（未自动分析）"
            )
            errors = result.get("errors") or []
            if errors:
                message += f"，{len(errors)} 项失败"
            self.db.update_task(
                task_id,
                status="succeeded",
                progress=100,
                message=message,
                result=result,
                error=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            message = self.error_text(exc)
            logger.error("gb28181 import task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_gb_import(
        self,
        task_id: str,
        params: dict[str, Any],
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        client = self.mibee
        if not client.configured:
            raise MiBeeNvrNotConfiguredError(client.missing_environment())
        channel_id = validate_identifier(params.get("channel_id"), "通道 ID")
        recording_id = validate_identifier(params.get("recording_id"), "录像 ID")

        report(3, f"读取通道信息：{channel_id}")
        channel = client.get_channel(channel_id)
        if channel is None:
            channel = {
                "id": channel_id,
                "name": "",
                "device_id": "",
                "camera_id": f"gb-{channel_id}",
            }
        camera_id = str(channel.get("camera_id") or f"gb-{channel_id}")

        report(8, f"查询录制列表：{channel.get('name') or channel_id}")
        listing = client.list_recordings(camera_id, limit=100)
        record = next(
            (
                rec
                for rec in listing.get("recordings", [])
                if str(rec.get("id")) == recording_id
            ),
            None,
        )
        if record is None:
            raise Gb28181Error(
                f"MiBeeNvr 中未找到录制片段 {recording_id}（请刷新录制列表，确认片段已落盘）"
            )
        if int(record.get("file_size") or 0) <= 0:
            raise Gb28181Error(f"录制片段 {recording_id} 尚未生成有效文件，请稍后重试")

        processed = self._process_gb_recordings(
            task_id,
            params,
            channel,
            [record],
            progress_cb=progress_cb,
            start_percent=12,
        )
        return {
            "channel_id": channel_id,
            "channel_name": str(channel.get("name") or ""),
            "camera_id": camera_id,
            "recording_id": recording_id,
            "recordings_found": 1,
            "videos": processed["videos"],
            "errors": processed["errors"],
        }

    def _process_gb_recordings(
        self,
        task_id: str,
        params: dict[str, Any],
        channel: dict[str, Any],
        records: list[dict[str, Any]],
        *,
        progress_cb: ProgressCallback | None = None,
        start_percent: int = 65,
        source_extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        if not records:
            raise Gb28181Error("没有可下载的录像片段")
        auto_analyze = bool(params.get("auto_analyze", True))
        analysis_options = params.get("analysis_options") or {}
        channel_id = str(channel.get("id") or params.get("channel_id") or "")
        channel_name = str(channel.get("name") or "")
        videos: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        total = len(records)
        span = (98.0 - start_percent) / total
        for index, record in enumerate(records):
            rec_id = str(record.get("id") or "")
            rec_base = start_percent + span * index
            rec_end = rec_base + span
            label = f"片段 {index + 1}/{total}（{rec_id}）"
            report(
                int(rec_base),
                f"下载录制{label}：{record.get('file_size') or 0} 字节，"
                f"{_recording_duration(record):.1f} 秒...",
            )
            stored_abs = self.settings.videos_dir / f"gb_{uuid4().hex}.mp4"
            try:
                self.storage.ensure_space_for(int(record.get("file_size") or 0))
            except StorageLimitError as exc:
                errors.append(
                    {
                        "stage": "storage_limit",
                        "recording_id": rec_id,
                        "message": self.error_text(exc),
                    }
                )
                continue
            try:
                self.mibee.download_recording(rec_id, stored_abs)
                report(
                    int(rec_base + span * 0.22),
                    f"导入录制{label}：探测元数据并生成缩略图...",
                )
                original_name = (
                    f"gb_{_safe_name_part(channel_id)}_{_safe_name_part(rec_id)}.mp4"
                )
                source_ref = {
                    "kind": "gb28181",
                    "device_id": str(channel.get("device_id") or ""),
                    "channel_id": channel_id,
                    "channel_name": channel_name,
                    "recording_id": rec_id,
                    "recording_started_at": str(record.get("started_at") or ""),
                    "recording_ended_at": str(record.get("ended_at") or ""),
                    "duration_sec": record.get("duration"),
                    "file_size": record.get("file_size"),
                }
                if source_extra:
                    source_ref.update(source_extra)
                video = self.importer.register_existing_in_place(
                    stored_abs, original_name, "gb28181", source_ref
                )
            except Exception as exc:
                try:
                    stored_abs.unlink(missing_ok=True)
                except OSError:
                    pass
                errors.append(
                    {
                        "stage": "download_or_import",
                        "recording_id": rec_id,
                        "message": self.error_text(exc),
                    }
                )
                continue

            video_id = int(video["id"])
            if not videos:
                self.db.update_task(task_id, video_id=video_id)

            # VPS 不保存录像：本地下载并登记成功后立即删除 MiBeeNvr 上该录像并复核文件消失
            vps_deleted = False
            vps_delete_error: str | None = None
            report(
                int(rec_base + span * 0.24),
                f"删除 VPS 上录制{label}并确认文件已移除...",
            )
            try:
                self.mibee.delete_recording(rec_id)
                vps_deleted = True
                logger.info(
                    "录像已下载到本地 video=%s，已删除 MiBeeNvr 录像 %s 并复核 VPS 文件不存在",
                    video_id,
                    rec_id,
                )
            except Exception as exc:
                vps_delete_error = self.error_text(exc)
                logger.error(
                    "删除 MiBeeNvr 录像 %s 失败（本地已下载视频 #%s）：%s",
                    rec_id,
                    video_id,
                    vps_delete_error,
                )
                errors.append(
                    {
                        "stage": "vps_delete",
                        "recording_id": rec_id,
                        "video_id": video_id,
                        "message": (
                            "录像已下载到本地，但删除并校验 MiBeeNvr 上的录像失败："
                            + vps_delete_error
                        ),
                    }
                )

            entry: dict[str, Any] = {
                "video_id": video_id,
                "analysis_id": None,
                "summary": None,
                "recording_id": rec_id,
                "recording_started_at": record.get("started_at"),
                "recording_ended_at": record.get("ended_at"),
                "duration_sec": record.get("duration"),
                "file_size": record.get("file_size"),
                "vps_deleted": vps_deleted,
                "vps_delete_error": vps_delete_error,
            }
            if not auto_analyze:
                videos.append(entry)
                continue

            def child_progress(
                percent: int,
                message: str,
                *,
                _base: float = rec_base + span * 0.3,
                _end: float = rec_end,
                _index: int = index,
                _video_id: int = video_id,
            ) -> None:
                overall = _base + (_end - _base) * max(0.0, min(100.0, percent)) / 100.0
                report(
                    min(98, max(int(_base), int(overall))),
                    f"片段 {_index + 1}/{total} 人形分析（视频 #{_video_id}）：{message}",
                )

            try:
                analysis_result = self._execute_analysis(
                    video_id,
                    task_id,
                    analysis_options,
                    progress_cb=child_progress,
                )
            except Exception as exc:
                errors.append(
                    {
                        "stage": "analysis",
                        "recording_id": rec_id,
                        "video_id": video_id,
                        "message": self.error_text(exc),
                    }
                )
                videos.append(entry)
                continue
            entry["analysis_id"] = int(analysis_result["analysis_id"])
            entry["summary"] = analysis_result["summary"]
            videos.append(entry)

        if not videos:
            first = errors[0]["message"] if errors else "所有片段均未成功"
            raise Gb28181Error(f"下载/导入录制片段失败：{first}")
        if auto_analyze and not any(entry.get("analysis_id") for entry in videos):
            first = next(
                (
                    err["message"]
                    for err in errors
                    if err.get("stage") == "analysis"
                ),
                "分析未成功",
            )
            ids = "、".join(f"#{entry['video_id']}" for entry in videos)
            raise Gb28181Error(f"视频已导入（{ids}），但人形分析失败：{first}")
        report(98, f"处理完成：{len(videos)} 个视频片段")
        return {"videos": videos, "errors": errors}

    # ---------------- 大华 NetSDK 局域网直连 ----------------

    def submit_dahua_download(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        data = dict(payload or {})
        client = self.dahua.select_client(data.get("nvr_id"))
        if not client.configured:
            raise DahuaNotConfiguredError(client.missing_environment)
        if not client.sdk_available:
            status = client.status()
            raise DahuaSdkUnavailableError(
                status.get("message")
                or "未找到大华 NetSDK（dhnetsdk.dll），请按 README 安装官方 SDK"
            )
        channel, channel_id = client.resolve_channel(data)
        if channel_id is None:
            try:
                mapping = client.channel_map
            except ValueError:
                mapping = {}
            channel_id = next((cid for cid, idx in mapping.items() if idx == channel), None)
        normalized = normalize_dahua_download_options(
            self.settings,
            data,
            channel=channel,
            channel_id=channel_id,
            tz_offset=client.tz_offset,
            default_stream_type=client.stream_type,
        )
        normalized["nvr_id"] = client.nvr_id
        normalized["nvr_name"] = client.name
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="dahua_download",
            params=normalized,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_dahua_download_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def run_dahua_download_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始大华 NetSDK 直连下载...",
        )
        try:
            with self.dahua_lock:
                result = self._execute_dahua_download(
                    task_id,
                    params,
                    progress_cb=lambda p, m: self.db.update_task(
                        task_id, progress=max(1, min(99, int(p))), message=m
                    ),
                )
            message = "大华 NetSDK 直连下载并人形分析完成" if result.get("analysis_id") else "大华 NetSDK 直连下载并导入完成（未自动分析）"
            self.db.update_task(
                task_id,
                status="succeeded",
                progress=100,
                message=message,
                result=result,
                error=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            message = self.error_text(exc)
            logger.error("dahua download task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_dahua_download(
        self,
        task_id: str,
        params: dict[str, Any],
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        channel = _to_int(params.get("channel"), "channel")
        channel_id = params.get("channel_id")
        stream_type = str(params.get("stream_type") or "main").lower()
        nvr_id = str(params.get("nvr_id") or "").strip() or None
        client = self.dahua.select_client(nvr_id)
        auto_analyze = bool(params.get("auto_analyze", True))
        analysis_options = params.get("analysis_options") or {}
        start_dt = parse_rfc3339(params.get("start"), "开始时间")
        end_dt = parse_rfc3339(params.get("end"), "结束时间")
        if end_dt <= start_dt:
            raise DahuaPlaybackError("结束时间必须晚于开始时间")
        duration_sec = max(0.0, (end_dt - start_dt).total_seconds())
        temp_dir = self.settings.tmp_dir / f"dahua_{task_id[:8]}_{uuid4().hex[:8]}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        dav_path = temp_dir / "source.dav"
        mp4_path = temp_dir / "video.mp4"
        try:
            report(
                3,
                f"大华 NetSDK 直连下载（{client.name}）：通道 {channel}（{format_dahua_utc(start_dt)} ~ "
                f"{format_dahua_utc(end_dt)}，{stream_type} 码流）...",
            )

            def download_progress(percent: int, message: str) -> None:
                report(5 + int(max(0, min(100, int(percent))) * 0.55), message)

            download = client.download_by_time(
                channel,
                start_dt,
                end_dt,
                dav_path,
                stream_type=stream_type,
                progress_cb=download_progress,
                timeout_sec=self.settings.dahua_download_timeout_sec,
                max_bytes=self.settings.dahua_download_max_bytes,
            )
            elapsed = float(download.get("elapsed_sec") or 0.0)
            size_bytes = int(download.get("size_bytes") or 0)
            speed_ratio = download.get("download_speed_ratio")
            speed_text = f"，约 {speed_ratio}× 实时" if speed_ratio is not None else ""
            report(
                61,
                f"大华 NetSDK 下载完成：{size_bytes / (1024 * 1024):.1f} MB，"
                f"耗时 {elapsed:.2f} 秒{speed_text}；ffmpeg 无损转封装 MP4...",
            )
            exe = resolve_ffmpeg(self.settings)
            remux_started = time.perf_counter()
            remux_dav_to_mp4(
                dav_path,
                mp4_path,
                exe,
                timeout_sec=self.settings.ffmpeg_extract_timeout_sec,
            )
            remux_elapsed = round(max(0.0, time.perf_counter() - remux_started), 3)
            report(72, "转封装完成，导入视频库并生成缩略图...")

            stored_abs = self.settings.videos_dir / f"dahua_{uuid4().hex}.mp4"
            self.storage.ensure_space_for(mp4_path.stat().st_size)
            shutil.move(str(mp4_path), str(stored_abs))
            original_name = (
                f"dahua_ch{channel}_{start_dt.strftime('%Y%m%d_%H%M%S')}_"
                f"{int(max(1, round(duration_sec)))}s.mp4"
            )
            source_ref = {
                "kind": "dahua_netsdk",
                "nvr_id": client.nvr_id,
                "nvr_name": client.name,
                "channel": channel,
                "channel_id": channel_id,
                "start": format_dahua_utc(start_dt),
                "end": format_dahua_utc(end_dt),
                "duration_sec": round(duration_sec, 3),
                "stream_type": stream_type,
                "dav_size_bytes": size_bytes,
                "download_elapsed_sec": elapsed,
                "download_speed_bps": download.get("download_speed_bps"),
                "download_speed_ratio": speed_ratio,
                "remux_elapsed_sec": remux_elapsed,
                "sdk_reference": OFFICIAL_SDK_REFERENCE,
            }
            video = self.importer.register_existing_in_place(
                stored_abs, original_name, "dahua_netsdk", source_ref
            )
            video_id = int(video["id"])
            self.db.update_task(task_id, video_id=video_id)
            report(78, f"视频 #{video_id} 已导入；开始人形分析..." if auto_analyze else f"视频 #{video_id} 已导入视频库")

            entry: dict[str, Any] = {
                "video_id": video_id,
                "nvr_id": client.nvr_id,
                "nvr_name": client.name,
                "channel": channel,
                "channel_id": channel_id,
                "start": format_dahua_utc(start_dt),
                "end": format_dahua_utc(end_dt),
                "duration_sec": round(duration_sec, 3),
                "stream_type": stream_type,
                "auto_analyze": auto_analyze,
                "analysis_id": None,
                "summary": None,
                "download": {
                    "size_bytes": size_bytes,
                    "elapsed_sec": elapsed,
                    "speed_bps": download.get("download_speed_bps"),
                    "speed_ratio": speed_ratio,
                    "media_duration_sec": duration_sec,
                },
                "remux_elapsed_sec": remux_elapsed,
                "sdk_reference": OFFICIAL_SDK_REFERENCE,
            }
            if not auto_analyze:
                report(99, f"大华直连下载完成：视频 #{video_id}")
                return entry

            def child_progress(percent: int, message: str) -> None:
                overall = 78 + 20 * max(0.0, min(100.0, float(percent))) / 100.0
                report(min(98, max(78, int(overall))), f"人形分析（视频 #{video_id}）：{message}")

            try:
                analysis_result = self._execute_analysis(
                    video_id,
                    task_id,
                    analysis_options,
                    progress_cb=child_progress,
                )
            except Exception as exc:
                raise DahuaPlaybackError(
                    f"视频 #{video_id} 已导入，但人形分析失败：{self.error_text(exc)}"
                ) from exc
            entry["analysis_id"] = int(analysis_result["analysis_id"])
            entry["summary"] = analysis_result["summary"]
            report(99, f"大华直连下载并分析完成：视频 #{video_id}")
            return entry
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
