"""后台分析流水线与乐橙录像（云录像/设备本地录像）拉取流水线。"""

from __future__ import annotations

import logging
import math
import re
import shutil
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote
from uuid import uuid4

from PIL import Image

from .config import ALLOWED_MODEL_INPUT_SIZES, Settings
from .db import Database
from .detector import MODEL_DISPLAY_NAME, DetectorManager, annotate_image
from .imou import (
    CLOUD_RECORD_METHODS,
    LOCAL_RECORD_QUERY_METHOD,
    ImouClient,
    ImouNotConfiguredError,
    normalize_record_type,
)
from .media import download_playback_stream, extract_frames, resolve_ffmpeg
from .nvr import (
    NvrNotConfiguredError,
    NvrPullError,
    build_dahua_playback_url,
    download_nvr_clip,
    parse_nvr_time_range,
)
from .redact import redact_text
from .security import relative_to_data
from .tasks import TaskManager
from .timeutil import (
    format_cloud_time,
    parse_cloud_time_range,
    split_time_range_24h,
    utc_now,
)
from .videos import VideoImporter

logger = logging.getLogger("imou_video.pipeline")

ProgressCallback = Callable[[int, str], None]

MAX_CLOUD_PULL_SEGMENTS = 12

class PipelineError(RuntimeError):
    """流水线错误（可读中文消息）。"""


class AnalysisError(PipelineError):
    """单视频分析失败。"""


class CloudPullError(PipelineError):
    """云录像拉取失败。"""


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


def normalize_cloud_pull_options(
    settings: Settings, payload: dict[str, Any] | None
) -> dict[str, Any]:
    data = dict(payload or {})
    device_id = str(data.get("device_id") or "").strip()
    channel_id = str(
        data.get("channel_id") if data.get("channel_id") is not None else "0"
    ).strip()
    if not device_id:
        raise ValueError("device_id 不能为空")
    if not channel_id:
        raise ValueError("channel_id 不能为空")
    if not data.get("begin_time") or not data.get("end_time"):
        raise ValueError("begin_time 与 end_time 不能为空")
    begin_dt, end_dt = parse_cloud_time_range(data["begin_time"], data["end_time"])
    max_days = settings.cloud_max_query_days
    if end_dt - begin_dt > timedelta(days=max_days):
        raise ValueError(f"拉取时间段不能超过 {max_days} 天，请缩小范围")
    record_type = normalize_record_type(data.get("record_type"))
    if record_type == "local":
        # 设备本地录像固定走 queryLocalRecords；method 仅云录像生效。
        method = LOCAL_RECORD_QUERY_METHOD
    else:
        method = str(data.get("method") or "queryCloudRecords").strip()
        if method not in CLOUD_RECORD_METHODS:
            raise ValueError("method 只能是 queryCloudRecords 或 getCloudRecords")
    max_records = (
        settings.cloud_pull_max_records
        if data.get("max_records") is None
        else _to_int(data.get("max_records"), "max_records")
    )
    if not (1 <= max_records <= settings.cloud_pull_max_records):
        raise ValueError(
            f"max_records 必须在 1 到 {settings.cloud_pull_max_records} 之间"
        )
    analyze = data.get("analyze", True)
    if not isinstance(analyze, bool):
        analyze = str(analyze).strip().lower() in {"1", "true", "yes", "on"}
    analysis_options = normalize_analysis_options(settings, data) if analyze else None
    return {
        "device_id": device_id,
        "channel_id": channel_id,
        "begin_time": format_cloud_time(begin_dt),
        "end_time": format_cloud_time(end_dt),
        "record_type": record_type,
        "method": method,
        "max_records": max_records,
        "analyze": analyze,
        "analysis_options": analysis_options,
    }


def normalize_nvr_pull_options(
    settings: Settings, payload: dict[str, Any] | None
) -> dict[str, Any]:
    data = dict(payload or {})
    channel_raw = data.get("channel")
    if channel_raw is None or (
        isinstance(channel_raw, str) and not channel_raw.strip()
    ):
        channel = settings.nvr_default_channel
    else:
        channel = _to_int(channel_raw, "channel")
    if not (1 <= channel <= 256):
        raise ValueError("channel 必须在 1 到 256 之间（NVR 通道号从 1 开始）")
    if not data.get("begin_time") or not data.get("end_time"):
        raise ValueError("begin_time 与 end_time 不能为空")
    begin_dt, end_dt = parse_nvr_time_range(
        settings, data["begin_time"], data["end_time"]
    )
    raw_analyze = data.get("auto_analyze", data.get("analyze", True))
    if isinstance(raw_analyze, bool):
        auto_analyze = raw_analyze
    elif raw_analyze is None:
        auto_analyze = True
    else:
        text_value = str(raw_analyze).strip().lower()
        if text_value in {"1", "true", "yes", "on", "y"}:
            auto_analyze = True
        elif text_value in {"0", "false", "no", "off", "n"}:
            auto_analyze = False
        else:
            raise ValueError("auto_analyze 必须是 true/false")
    analysis_options = (
        normalize_analysis_options(settings, data) if auto_analyze else None
    )
    return {
        "channel": channel,
        "begin_time": format_cloud_time(begin_dt),
        "end_time": format_cloud_time(end_dt),
        "auto_analyze": auto_analyze,
        "analysis_options": analysis_options,
    }


def _safe_name_part(value: Any, limit: int = 40) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("_.")
    return (text or "x")[:limit]


class VideoPipeline:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        task_manager: TaskManager,
        imou_client: ImouClient,
        *,
        detector_manager: DetectorManager | None = None,
        detector_factory: Callable[[dict[str, Any]], Any] | None = None,
        importer: VideoImporter | None = None,
    ):
        self.settings = settings
        self.db = db
        self.tasks = task_manager
        self.imou = imou_client
        self.detector_manager = detector_manager or DetectorManager(settings)
        self.detector_factory = detector_factory
        self.importer = importer or VideoImporter(settings, db)
        self._secrets = tuple(
            secret
            for secret in (settings.imou_app_secret, settings.nvr_password)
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
        video = self.db.get_video(int(video_id))
        if video is None:
            raise LookupError("视频不存在")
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
            report(
                99,
                f"分析完成：{frames_with_person}/{frames_total} 帧检测到人形，"
                f"单帧最多 {max_persons} 人",
            )
            return {
                "analysis_id": analysis_id,
                "video_id": int(video_id),
                "summary": summary,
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

    # ---------------- 云录像拉取 ----------------

    def submit_cloud_pull(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.imou.configured:
            raise ImouNotConfiguredError(self.imou.missing_environment())
        normalized = normalize_cloud_pull_options(self.settings, payload)
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="cloud_pull",
            params=normalized,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_cloud_pull_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def run_cloud_pull_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        label = (
            "设备本地录像"
            if str(params.get("record_type") or "cloud") == "local"
            else "云录像"
        )
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message=f"开始查询{label}...",
        )
        try:
            result = self._execute_cloud_pull(
                task_id,
                params,
                progress_cb=lambda p, m: self.db.update_task(
                    task_id, progress=max(1, min(99, int(p))), message=m
                ),
            )
            if not result.get("videos"):
                raise CloudPullError(f"{label}拉取失败：没有成功导入任何视频")
            suffix = (
                f"，失败 {len(result['errors'])} 项" if result.get("errors") else ""
            )
            message = f"拉取完成：成功 {len(result['videos'])} 个片段{suffix}"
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
            logger.error("cloud pull task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_cloud_pull(
        self,
        task_id: str,
        params: dict[str, Any],
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        client = self.imou
        if not client.configured:
            raise ImouNotConfiguredError(client.missing_environment())
        device_id = str(params["device_id"])
        channel_id = str(params["channel_id"])
        begin_dt, end_dt = parse_cloud_time_range(
            params["begin_time"], params["end_time"]
        )
        try:
            record_type = normalize_record_type(params.get("record_type"))
        except ValueError as exc:
            raise CloudPullError(str(exc)) from exc
        is_local = record_type == "local"
        label = "设备本地录像" if is_local else "云录像"
        if is_local:
            method = LOCAL_RECORD_QUERY_METHOD
        else:
            method = str(params.get("method") or "queryCloudRecords")
            if method not in CLOUD_RECORD_METHODS:
                raise CloudPullError("method 只能是 queryCloudRecords 或 getCloudRecords")
        analyze = bool(params.get("analyze", True))
        analysis_options = params.get("analysis_options") or {}

        chunks = split_time_range_24h(begin_dt, end_dt)
        all_records: list[dict[str, Any]] = []
        seen: set[str] = set()
        for chunk_index, (chunk_begin, chunk_end) in enumerate(chunks):
            report(
                3 + int(12 * chunk_index / max(1, len(chunks))),
                f"查询{label} {chunk_index + 1}/{len(chunks)}："
                f"{format_cloud_time(chunk_begin)} ~ {format_cloud_time(chunk_end)}",
            )
            try:
                if is_local:
                    records = client.query_local_records(
                        device_id,
                        channel_id,
                        chunk_begin,
                        chunk_end,
                        page_size=self.settings.cloud_query_page_size,
                    )
                else:
                    records = client.query_cloud_records(
                        device_id,
                        channel_id,
                        chunk_begin,
                        chunk_end,
                        method=method,
                        page_size=self.settings.cloud_query_page_size,
                    )
            except Exception as exc:
                code = getattr(exc, "code", None)
                if code == "OP1019":
                    records = []
                else:
                    raise
            if records:
                self.db.upsert_cloud_records(records)
            for record in records:
                record_id = str(record["record_id"])
                if record_id not in seen:
                    seen.add(record_id)
                    all_records.append(record)

        if not all_records:
            if is_local:
                raise CloudPullError(
                    "所选时间段内未查询到设备本地录像片段"
                    "（请确认设备在线、本地存储有录像且该时段已写入）"
                )
            raise CloudPullError(
                "所选时间段内未查询到云录像片段（请确认设备已开通云存储且该时段有录像）"
            )

        all_records.sort(
            key=lambda rec: (rec["begin_time"], rec["end_time"], rec["record_id"])
        )
        selected = all_records[: int(params.get("max_records") or 1)]

        errors: list[dict[str, Any]] = []
        work: list[dict[str, Any]] = []
        truncated = False
        for record in selected:
            try:
                rec_begin, rec_end = parse_cloud_time_range(
                    record["begin_time"], record["end_time"]
                )
            except ValueError as exc:
                errors.append(
                    {
                        "stage": "record",
                        "record_id": record["record_id"],
                        "message": self.error_text(exc),
                    }
                )
                continue
            if is_local:
                # 本地录像通常为整小时/整段文件，裁剪到请求窗口，避免拉取整个小时。
                rec_begin = max(rec_begin, begin_dt)
                rec_end = min(rec_end, end_dt)
                if rec_begin >= rec_end:
                    errors.append(
                        {
                            "stage": "record",
                            "record_id": record["record_id"],
                            "message": "录像片段不在请求时间段内",
                        }
                    )
                    continue
            rec_segments = split_time_range_24h(rec_begin, rec_end)
            for part, (seg_begin, seg_end) in enumerate(rec_segments, start=1):
                if len(work) >= MAX_CLOUD_PULL_SEGMENTS:
                    truncated = True
                    break
                work.append(
                    {
                        "record": record,
                        "part": part,
                        "parts_total": len(rec_segments),
                        "begin": seg_begin,
                        "end": seg_end,
                    }
                )
            if truncated:
                break
        if truncated:
            errors.append(
                {
                    "stage": "limit",
                    "message": f"{label}分段总数超过单次上限 {MAX_CLOUD_PULL_SEGMENTS}，其余分段未拉取；请缩小时间段",
                }
            )
        if not work:
            first = errors[0]["message"] if errors else f"没有可拉取的有效{label}分段"
            raise CloudPullError(f"{label}拉取失败：{first}")

        exe = resolve_ffmpeg(self.settings)
        total_work = len(work)
        videos: list[dict[str, Any]] = []
        for index, item in enumerate(work):
            record = item["record"]
            seg_begin = item["begin"]
            seg_end = item["end"]
            base = 18 + int(76 * index / total_work)
            end_base = 18 + int(76 * (index + 1) / total_work)
            segment_label = (
                f"{format_cloud_time(seg_begin)} ~ {format_cloud_time(seg_end)}"
            )
            report(base, f"拉取{label}片段 {index + 1}/{total_work}：{segment_label}")

            file_prefix = "local" if is_local else "cloud"
            source_kind = "local_record" if is_local else "cloud_record"
            stored_abs = self.settings.videos_dir / f"{file_prefix}_{uuid4().hex}.mkv"
            try:
                playback = client.create_playback_url(
                    device_id,
                    channel_id,
                    seg_begin,
                    seg_end,
                    allow_hls_fallback=True,
                    record_type=record_type,
                )
                report(
                    min(99, base + 2),
                    f"下载回放流（{playback['protocol'].upper()}）{index + 1}/{total_work}...",
                )
                download_playback_stream(
                    playback["url"],
                    stored_abs,
                    exe,
                    timeout_sec=self.settings.cloud_download_timeout_sec,
                )
                part_suffix = (
                    f"_p{item['part']}of{item['parts_total']}"
                    if item["parts_total"] > 1
                    else ""
                )
                original_name = (
                    f"{file_prefix}_{_safe_name_part(device_id)}_"
                    f"{_safe_name_part(channel_id)}_{_safe_name_part(record['record_id'])}"
                    f"{part_suffix}.mkv"
                )
                source_ref = {
                    "kind": source_kind,
                    "record_type": record_type,
                    "device_id": device_id,
                    "channel_id": channel_id,
                    "record_id": record["record_id"],
                    "record_begin_time": record["begin_time"],
                    "record_end_time": record["end_time"],
                    "segment_begin_time": format_cloud_time(seg_begin),
                    "segment_end_time": format_cloud_time(seg_end),
                    "part": item["part"],
                    "parts_total": item["parts_total"],
                    "query_method": method,
                    "playback_protocol": playback["protocol"],
                    "playback_method": playback["method"],
                }
                video = self.importer.register_existing_in_place(
                    stored_abs, original_name, source_kind, source_ref
                )
            except Exception as exc:
                if stored_abs.exists():
                    try:
                        stored_abs.unlink()
                    except OSError:
                        pass
                errors.append(
                    {
                        "stage": "playback_or_download",
                        "record_id": record["record_id"],
                        "record_begin_time": record["begin_time"],
                        "record_end_time": record["end_time"],
                        "segment_begin_time": format_cloud_time(seg_begin),
                        "segment_end_time": format_cloud_time(seg_end),
                        "message": self.error_text(exc),
                    }
                )
                continue

            if not analyze:
                videos.append(
                    {
                        "video_id": video["id"],
                        "analysis_id": None,
                        "summary": None,
                        "record_id": record["record_id"],
                        "segment_begin_time": format_cloud_time(seg_begin),
                        "segment_end_time": format_cloud_time(seg_end),
                        "playback_protocol": playback["protocol"],
                        "playback_method": playback["method"],
                    }
                )
                continue

            def child_progress(
                percent: int,
                message: str,
                *,
                _base: int = base,
                _end_base: int = end_base,
                _index: int = index,
            ) -> None:
                span = max(1, _end_base - _base)
                overall = _base + int(span * max(0, min(100, percent)) / 100.0)
                report(
                    min(98, max(_base, overall)),
                    f"片段 {_index + 1}/{total_work}：{message}",
                )

            try:
                analysis_result = self._execute_analysis(
                    int(video["id"]),
                    task_id,
                    analysis_options,
                    progress_cb=child_progress,
                )
            except Exception as exc:
                errors.append(
                    {
                        "stage": "analysis",
                        "record_id": record["record_id"],
                        "video_id": video["id"],
                        "segment_begin_time": format_cloud_time(seg_begin),
                        "segment_end_time": format_cloud_time(seg_end),
                        "message": self.error_text(exc),
                    }
                )
                continue
            videos.append(
                {
                    "video_id": video["id"],
                    "analysis_id": analysis_result["analysis_id"],
                    "summary": analysis_result["summary"],
                    "record_id": record["record_id"],
                    "segment_begin_time": format_cloud_time(seg_begin),
                    "segment_end_time": format_cloud_time(seg_end),
                    "playback_protocol": playback["protocol"],
                    "playback_method": playback["method"],
                }
            )

        if not videos:
            first_messages = "；".join(
                str(err.get("message") or "") for err in errors[:3] if err.get("message")
            )
            raise CloudPullError(
                f"{label}拉取失败：" + (first_messages or "所有片段均未成功")
            )

        return {
            "device_id": device_id,
            "channel_id": channel_id,
            "record_type": record_type,
            "query_method": method,
            "records_found": len(all_records),
            "records_selected": len(selected),
            "query_chunks": len(chunks),
            "videos": videos,
            "errors": errors,
        }

    # ---------------- NVR 直连拉取（免乐橙云带宽） ----------------

    def submit_nvr_pull(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.settings.nvr_configured:
            raise NvrNotConfiguredError(self.settings.missing_nvr_env())
        normalized = normalize_nvr_pull_options(self.settings, payload)
        task_id = uuid4().hex
        self.db.create_task(
            task_id=task_id,
            task_type="nvr_pull",
            params=normalized,
            message="排队中",
        )
        self.tasks.submit(task_id, lambda: self.run_nvr_pull_task(task_id))
        task = self.db.get_task(task_id)
        assert task is not None
        return task

    def run_nvr_pull_task(self, task_id: str) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        params = task.get("params") or {}
        self.db.update_task(
            task_id,
            status="running",
            started_at=utc_now(),
            progress=1,
            message="开始直连 NVR 拉取录像...",
        )
        try:
            result = self._execute_nvr_pull(
                task_id,
                params,
                progress_cb=lambda p, m: self.db.update_task(
                    task_id, progress=max(1, min(99, int(p))), message=m
                ),
            )
            if result.get("analysis_id"):
                message = "NVR 直连拉取并人形分析完成"
            else:
                message = "NVR 直连拉取完成（未自动分析）"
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
            logger.error("nvr pull task %s failed: %s", task_id, message)
            self.db.update_task(
                task_id,
                status="failed",
                error=message,
                message=message,
                finished_at=utc_now(),
            )

    def _execute_nvr_pull(
        self,
        task_id: str,
        params: dict[str, Any],
        *,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def report(percent: int, message: str) -> None:
            if progress_cb is not None:
                progress_cb(max(0, min(100, int(percent))), message)

        if not self.settings.nvr_configured:
            raise NvrNotConfiguredError(self.settings.missing_nvr_env())
        channel = _to_int(params.get("channel", self.settings.nvr_default_channel), "channel")
        if not (1 <= channel <= 256):
            raise NvrPullError("channel 必须在 1 到 256 之间（NVR 通道号从 1 开始）")
        begin_dt, end_dt = parse_nvr_time_range(
            self.settings, params["begin_time"], params["end_time"]
        )
        auto_analyze = bool(params.get("auto_analyze", True))
        analysis_options = params.get("analysis_options") or {}
        begin_text = format_cloud_time(begin_dt)
        end_text = format_cloud_time(end_dt)
        clip_seconds = (end_dt - begin_dt).total_seconds()

        report(3, f"准备直连 NVR：通道 {channel}，{begin_text} ~ {end_text}")
        exe = resolve_ffmpeg(self.settings)
        url = build_dahua_playback_url(
            self.settings, channel=channel, begin=begin_dt, end=end_dt
        )
        stored_abs = self.settings.videos_dir / f"nvr_{uuid4().hex}.mkv"
        original_name = (
            f"nvr_ch{channel}_{begin_dt:%Y%m%d_%H%M%S}_{end_dt:%H%M%S}.mkv"
        )
        password = self.settings.nvr_password
        secrets = tuple(
            s for s in (password, quote(password, safe="")) if s
        )
        report(
            8,
            f"连接大华 NVR 拉取回放流（RTSP/TCP，通道 {channel}，"
            f"时长 {clip_seconds:.0f} 秒）...",
        )
        try:
            download_nvr_clip(
                url,
                stored_abs,
                exe,
                timeout_sec=self.settings.nvr_timeout_sec,
                clip_seconds=clip_seconds,
                secrets=secrets,
            )
            report(62, "录像已下载，正在登记视频...")
            source_ref = {
                "kind": "nvr_direct",
                "host": self.settings.nvr_host,
                "rtsp_port": self.settings.nvr_rtsp_port,
                "channel": channel,
                "begin_time": begin_text,
                "end_time": end_text,
                "playback_protocol": "rtsp",
                "transport": "tcp",
            }
            video = self.importer.register_existing_in_place(
                stored_abs, original_name, "nvr_direct", source_ref
            )
        except Exception:
            try:
                stored_abs.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        video_id = int(video["id"])
        self.db.update_task(task_id, video_id=video_id)

        analysis_id: int | None = None
        summary: dict[str, Any] | None = None
        if auto_analyze:
            def child_progress(percent: int, message: str) -> None:
                overall = 65 + int(33 * max(0, min(100, int(percent))) / 100.0)
                report(min(98, max(65, overall)), f"人形分析：{message}")

            try:
                analysis_result = self._execute_analysis(
                    video_id,
                    task_id,
                    analysis_options,
                    progress_cb=child_progress,
                )
            except Exception as exc:
                raise NvrPullError(
                    f"NVR 录像已拉取并登记为视频 #{video_id}，但人形分析失败："
                    f"{self.error_text(exc)}"
                ) from exc
            analysis_id = int(analysis_result["analysis_id"])
            summary = analysis_result["summary"]

        return {
            "channel": channel,
            "begin_time": begin_text,
            "end_time": end_text,
            "video_id": video_id,
            "analysis_id": analysis_id,
            "summary": summary,
            "videos": [
                {
                    "video_id": video_id,
                    "analysis_id": analysis_id,
                    "summary": summary,
                    "channel": channel,
                    "begin_time": begin_text,
                    "end_time": end_text,
                }
            ],
            "errors": [],
        }
