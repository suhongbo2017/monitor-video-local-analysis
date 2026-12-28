"""FastAPI 应用：视频导入、分析任务、结果导出、乐橙云录像接入与中文 Web 页面。"""

from __future__ import annotations

import csv
import io
import json
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__
from .config import ALLOWED_MODEL_INPUT_SIZES, Settings
from .db import Database
from .detector import DetectorManager, model_status
from .imou import (
    LOCAL_RECORD_QUERY_METHOD,
    ImouApiError,
    ImouClient,
    ImouNotConfiguredError,
    normalize_record_type,
)
from .media import MediaError, ffmpeg_version, resolve_ffmpeg
from .nvr import NvrNotConfiguredError
from .pipeline import VideoPipeline
from .redact import redact_text
from .schemas import (
    AnalyzeRequest,
    CloudPullRequest,
    LocalImportRequest,
    NvrPullRequest,
    PlaybackUrlRequest,
    dump_model,
)
from .security import (
    UnsafePathError,
    resolve_media_path,
    sanitize_original_name,
    validate_video_extension,
)
from .tasks import TaskManager
from .timeutil import (
    format_cloud_time,
    parse_cloud_time_range,
    split_time_range_24h,
    utc_now,
)
from .videos import VideoImporter

STATIC_DIR = Path(__file__).resolve().parent / "static"
logger = logging.getLogger("imou_video.api")


def _static_asset_version() -> str:
    """静态资源版本号：随 app.js / app.css 修改时间变化，用于缓存破坏。"""
    mtimes = [
        int((STATIC_DIR / name).stat().st_mtime)
        for name in ("app.js", "app.css")
        if (STATIC_DIR / name).is_file()
    ]
    return str(max(mtimes)) if mtimes else __version__

_ANALYSIS_FIELDS = (
    "id",
    "video_id",
    "task_id",
    "status",
    "frame_fps",
    "confidence_threshold",
    "iou_threshold",
    "input_size",
    "max_frames",
    "model_name",
    "frames_total",
    "frames_with_person",
    "total_detections",
    "max_persons",
    "first_seen_sec",
    "last_seen_sec",
    "max_persons_sec",
    "avg_inference_ms",
    "total_elapsed_ms",
    "error",
    "created_at",
    "started_at",
    "finished_at",
)

_LIST_ANALYSIS_MAP = {
    "analysis_id": "id",
    "analysis_status": "status",
    "analysis_frames_total": "frames_total",
    "analysis_frames_with_person": "frames_with_person",
    "analysis_total_detections": "total_detections",
    "analysis_max_persons": "max_persons",
    "analysis_first_seen_sec": "first_seen_sec",
    "analysis_last_seen_sec": "last_seen_sec",
    "analysis_avg_inference_ms": "avg_inference_ms",
    "analysis_total_elapsed_ms": "total_elapsed_ms",
    "analysis_error": "error",
}


def _media_url(rel_path: str | None) -> str | None:
    if not rel_path:
        return None
    return "/media/" + quote(str(rel_path).replace("\\", "/").lstrip("/"), safe="/")


def _display_path(settings: Settings, path: Path) -> str:
    try:
        return path.resolve().relative_to(settings.project_root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _analysis_public(analysis: dict[str, Any] | None) -> dict[str, Any] | None:
    if analysis is None:
        return None
    return {key: analysis.get(key) for key in _ANALYSIS_FIELDS}


def _video_public(
    video: dict[str, Any],
    latest_analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    item = dict(video)
    list_analysis: dict[str, Any] | None = None
    if "analysis_id" in item:
        if item.get("analysis_id") is not None:
            list_analysis = {}
            for source_key, target_key in _LIST_ANALYSIS_MAP.items():
                if target_key == "id":
                    list_analysis[target_key] = item.get(source_key)
                elif source_key in item:
                    list_analysis[target_key] = item.get(source_key)
        for key in _LIST_ANALYSIS_MAP:
            item.pop(key, None)
    item["thumbnail_url"] = _media_url(item.get("thumbnail_path"))
    item["file_url"] = _media_url(item.get("stored_path"))
    if latest_analysis is not None:
        item["latest_analysis"] = _analysis_public(latest_analysis)
    elif list_analysis is not None:
        item["latest_analysis"] = list_analysis
    else:
        item["latest_analysis"] = None
    return item


def _task_public(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if task is None:
        return None
    return {
        "id": task.get("id"),
        "type": task.get("type"),
        "status": task.get("status"),
        "progress": task.get("progress"),
        "message": task.get("message"),
        "video_id": task.get("video_id"),
        "params": task.get("params"),
        "result": task.get("result"),
        "error": task.get("error"),
        "created_at": task.get("created_at"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
    }


def create_app(
    settings: Settings | None = None,
    *,
    detector_manager: DetectorManager | None = None,
    detector_factory: Any = None,
    imou_client: ImouClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    imou_client = imou_client or ImouClient(settings)
    detector_manager = detector_manager or DetectorManager(settings)
    stats_secrets = [
        secret
        for secret in (settings.imou_app_secret, settings.nvr_password)
        if secret
    ]
    task_manager = TaskManager(
        db, max_workers=settings.task_workers, secrets=stats_secrets
    )
    pipeline = VideoPipeline(
        settings,
        db,
        task_manager,
        imou_client,
        detector_manager=detector_manager,
        detector_factory=detector_factory,
    )
    importer: VideoImporter = pipeline.importer

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        recovered = db.recover_interrupted_tasks()
        if recovered["tasks"]:
            logger.info(
                "服务启动：已将 %s 个中断任务标记为失败", recovered["tasks"]
            )
        try:
            yield
        finally:
            task_manager.shutdown(wait=False)
            imou_client.close()

    app = FastAPI(
        title="乐橙视频分析",
        description="本地视频导入、乐橙录像（云录像/设备本地录像）拉取与本地人形检测",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.pipeline = pipeline
    app.state.imou_client = imou_client
    app.state.detector_manager = detector_manager
    app.state.task_manager = task_manager

    @app.middleware("http")
    async def cache_headers(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/"):
            # 页面与静态资源每次重新校验（配合 ETag/Last-Modified），避免浏览器长期使用旧 app.js / 旧 HTML。
            response.headers["Cache-Control"] = "no-cache"
        elif path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # ---------------- 通用工具 ----------------

    def imou_status() -> dict[str, Any]:
        configured = imou_client.configured
        missing = imou_client.missing_environment()
        return {
            "configured": configured,
            "missing": missing,
            "api_base": settings.imou_api_base,
            "message": None
            if configured
            else f"未配置乐橙凭据（{' / '.join(missing)}）：请在 .env 中设置后重启服务",
        }

    def ffmpeg_status() -> dict[str, Any]:
        try:
            exe = resolve_ffmpeg(settings)
            return {
                "available": True,
                "version": ffmpeg_version(exe),
                "source": "configured"
                if settings.ffmpeg_binary
                else "imageio-ffmpeg / PATH",
            }
        except MediaError as exc:
            return {
                "available": False,
                "version": None,
                "error": redact_text(str(exc), secrets=stats_secrets, limit=400),
            }

    def require_cloud() -> None:
        if not imou_client.configured:
            raise ImouNotConfiguredError(imou_client.missing_environment())

    def nvr_status() -> dict[str, Any]:
        configured = settings.nvr_configured
        missing = settings.missing_nvr_env()
        return {
            "configured": configured,
            "host": settings.nvr_host,
            "http_port": settings.nvr_http_port,
            "rtsp_port": settings.nvr_rtsp_port,
            "default_channel": settings.nvr_default_channel,
            "missing": missing,
            "message": None
            if configured
            else (
                "未配置 NVR 直连凭据（"
                + " / ".join(missing)
                + "）：请在项目根目录 .env 中设置 NVR_HOST（NVR 局域网 IP，"
                "或现场转发电脑的 WireGuard 地址）、NVR_USERNAME、NVR_PASSWORD，"
                "确保本机已通过 WireGuard/VPN 或局域网可访问 NVR 后重启服务"
            ),
        }

    def cloud_http_error(exc: BaseException) -> HTTPException | None:
        message = redact_text(str(exc), secrets=stats_secrets, limit=500)
        if isinstance(exc, ImouNotConfiguredError):
            return HTTPException(status_code=503, detail=message)
        if isinstance(exc, ImouApiError):
            return HTTPException(status_code=502, detail=message)
        if isinstance(exc, ValueError):
            return HTTPException(status_code=400, detail=message)
        return None

    def get_video_or_404(video_id: int) -> dict[str, Any]:
        video = db.get_video(video_id)
        if video is None:
            raise HTTPException(status_code=404, detail="视频不存在")
        return video

    def build_result_bundle(
        video_id: int,
        *,
        analysis_id: int | None = None,
        only_with_person: bool = False,
    ) -> dict[str, Any]:
        video = get_video_or_404(video_id)
        if analysis_id is None:
            analysis = db.get_latest_analysis(video_id)
            if analysis is None:
                raise HTTPException(status_code=404, detail="该视频尚未分析，请先触发分析")
        else:
            analysis = db.get_analysis(int(analysis_id))
            if analysis is None or int(analysis.get("video_id", -1)) != int(video_id):
                raise HTTPException(status_code=404, detail="分析结果不存在")
        frames = db.list_analysis_frames(int(analysis["id"]), only_with_person)
        detections = db.list_analysis_detections(int(analysis["id"]))
        by_frame: dict[int, list[dict[str, Any]]] = {}
        for det in detections:
            by_frame.setdefault(int(det["frame_id"]), []).append(det)

        public_frames: list[dict[str, Any]] = []
        for frame in frames:
            frame_dets = by_frame.get(int(frame["id"]), [])
            public_frames.append(
                {
                    "id": frame["id"],
                    "frame_index": frame["frame_index"],
                    "timestamp_sec": frame["timestamp_sec"],
                    "width": frame["width"],
                    "height": frame["height"],
                    "person_count": frame["person_count"],
                    "inference_ms": frame["inference_ms"],
                    "image_url": _media_url(frame["image_path"]),
                    "annotated_url": _media_url(frame.get("annotated_path")),
                    "detections": [
                        {
                            "class_id": det["class_id"],
                            "class_name": det["class_name"],
                            "confidence": det["confidence"],
                            "x1": det["x1"],
                            "y1": det["y1"],
                            "x2": det["x2"],
                            "y2": det["y2"],
                        }
                        for det in frame_dets
                    ],
                }
            )
        return {
            "video": _video_public(video, analysis),
            "analysis": _analysis_public(analysis),
            "frames": public_frames,
            "counts": {
                "frames": len(public_frames),
                "detections": sum(len(f["detections"]) for f in public_frames),
            },
        }

    # ---------------- 页面与静态资源 ----------------

    @app.get("/", include_in_schema=False)
    def index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="Web 页面文件不存在")
        html = index_path.read_text(encoding="utf-8").replace("__ASSET_VERSION__", _static_asset_version())
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/media/{rel_path:path}", include_in_schema=False)
    def media_file(rel_path: str) -> FileResponse:
        try:
            target = resolve_media_path(settings.data_dir, rel_path)
        except UnsafePathError as exc:
            raise HTTPException(status_code=404, detail="文件不存在") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        return FileResponse(target)

    app.mount(
        "/static",
        StaticFiles(directory=str(STATIC_DIR), check_dir=False),
        name="static",
    )

    # ---------------- 健康检查与配置 ----------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        ffmpeg_info = ffmpeg_status()
        try:
            db.count_videos()
            database_ok = True
        except Exception:
            database_ok = False
        return {
            "status": "ok"
            if ffmpeg_info.get("available") and database_ok
            else "degraded",
            "version": __version__,
            "time": utc_now(),
            "database": {"ok": database_ok},
            "ffmpeg": ffmpeg_info,
            "model": model_status(settings, verify=False),
            "imou": imou_status(),
            "nvr": nvr_status(),
        }

    @app.get("/api/config")
    def public_config() -> dict[str, Any]:
        return {
            "version": __version__,
            "defaults": {
                "frame_fps": settings.frame_fps,
                "frame_interval_seconds": round(1.0 / settings.frame_fps, 4),
                "frame_max_width": settings.frame_max_width,
                "max_frames": settings.max_frames,
                "confidence_threshold": settings.confidence_threshold,
                "iou_threshold": settings.iou_threshold,
                "model_input_size": settings.model_input_size,
                "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
                "task_workers": settings.task_workers,
            },
            "allowed_model_input_sizes": sorted(ALLOWED_MODEL_INPUT_SIZES),
            "import_allowed_roots": [
                _display_path(settings, root) for root in settings.import_allowed_roots
            ],
            "cloud": {
                "record_types": ["cloud", "local"],
                "query_page_size": settings.cloud_query_page_size,
                "max_query_days": settings.cloud_max_query_days,
                "pull_max_records": settings.cloud_pull_max_records,
                "download_timeout_sec": settings.cloud_download_timeout_sec,
            },
            "model": model_status(settings, verify=False),
            "imou": imou_status(),
            "nvr": {
                "configured": settings.nvr_configured,
                "host": settings.nvr_host,
                "http_port": settings.nvr_http_port,
                "rtsp_port": settings.nvr_rtsp_port,
                "default_channel": settings.nvr_default_channel,
                "max_clip_minutes": settings.nvr_max_clip_minutes,
                "timeout_sec": settings.nvr_timeout_sec,
                "missing": settings.missing_nvr_env(),
            },
        }

    # ---------------- 视频导入 ----------------

    def start_auto_analysis(video_id: int, auto_analyze: bool) -> dict[str, Any] | None:
        if not auto_analyze:
            return None
        try:
            return _task_public(pipeline.submit_analysis(video_id, None))
        except Exception as exc:
            logger.error("auto analysis submit failed: %s", pipeline.error_text(exc))
            return None

    @app.post("/api/videos/upload", status_code=201)
    async def upload_video(
        file: UploadFile = File(...),
        auto_analyze: bool = Form(False),
    ) -> JSONResponse:
        try:
            clean_name = sanitize_original_name(file.filename or "")
            validate_video_extension(clean_name)
        except UnsafePathError as exc:
            await file.close()
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=400),
            ) from exc

        settings.tmp_dir.mkdir(parents=True, exist_ok=True)
        temp_path = settings.tmp_dir / f"upload_{uuid4().hex}.part"
        total = 0
        try:
            with open(temp_path, "wb") as handle:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > settings.max_upload_bytes:
                        limit_mb = settings.max_upload_bytes // (1024 * 1024)
                        raise HTTPException(
                            status_code=413,
                            detail=f"上传文件超过大小限制（最大 {limit_mb} MB）",
                        )
                    handle.write(chunk)
        except HTTPException:
            temp_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            temp_path.unlink(missing_ok=True)
            logger.error("upload receive failed: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="接收上传文件失败") from exc
        finally:
            await file.close()

        if total == 0:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="上传文件为空")

        try:
            video = await run_in_threadpool(
                importer.import_file,
                temp_path,
                clean_name,
                "upload",
                None,
                move_source=True,
            )
        except (UnsafePathError, MediaError, ValueError) as exc:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=500),
            ) from exc
        except Exception as exc:
            temp_path.unlink(missing_ok=True)
            logger.error("video import failed: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="导入视频失败，请查看服务日志") from exc

        task = await run_in_threadpool(start_auto_analysis, int(video["id"]), auto_analyze)
        return JSONResponse(
            status_code=201,
            content={
                "video": _video_public(video, db.get_latest_analysis(int(video["id"]))),
                "task": task,
            },
        )

    @app.post("/api/videos/import-local", status_code=201)
    def import_local_video(req: LocalImportRequest) -> JSONResponse:
        try:
            video = importer.import_local_path(req.path)
        except FileNotFoundError as exc:
            roots = "、".join(
                _display_path(settings, root) for root in settings.import_allowed_roots
            )
            raise HTTPException(
                status_code=400,
                detail=f"找不到本地视频文件。请确认文件已放入允许的导入目录：{roots}",
            ) from exc
        except (UnsafePathError, MediaError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=500),
            ) from exc
        except Exception as exc:
            logger.error("local import failed: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="导入本地视频失败，请查看服务日志") from exc

        task = start_auto_analysis(int(video["id"]), req.auto_analyze)
        return JSONResponse(
            status_code=201,
            content={
                "video": _video_public(video, db.get_latest_analysis(int(video["id"]))),
                "task": task,
            },
        )

    # ---------------- 视频查询 / 分析 / 导出 ----------------

    @app.get("/api/videos")
    def list_videos(
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        items = db.list_videos(limit=limit, offset=offset)
        return {
            "items": [_video_public(item) for item in items],
            "total": db.count_videos(),
            "limit": limit,
            "offset": offset,
        }

    @app.get("/api/videos/{video_id}")
    def get_video(video_id: int) -> dict[str, Any]:
        video = get_video_or_404(video_id)
        analysis = db.get_latest_analysis(video_id)
        task = db.get_task(analysis["task_id"]) if analysis and analysis.get("task_id") else None
        return {
            "video": _video_public(video, analysis),
            "latest_analysis": _analysis_public(analysis),
            "latest_task": _task_public(task),
        }

    @app.post("/api/videos/{video_id}/analyze", status_code=202)
    def analyze_video(
        video_id: int,
        req: AnalyzeRequest | None = Body(default=None),
    ) -> JSONResponse:
        options = dump_model(req) if req is not None else {}
        try:
            task = pipeline.submit_analysis(video_id, options)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=400),
            ) from exc
        public = _task_public(task)
        return JSONResponse(
            status_code=202,
            content={
                "task": public,
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    @app.get("/api/videos/{video_id}/results")
    def video_results(
        video_id: int,
        analysis_id: int | None = Query(None),
        only_with_person: bool = Query(False),
    ) -> dict[str, Any]:
        return build_result_bundle(
            video_id,
            analysis_id=analysis_id,
            only_with_person=only_with_person,
        )

    @app.get("/api/videos/{video_id}/export")
    def export_video_results(
        video_id: int,
        format: str = Query("json"),
        analysis_id: int | None = Query(None),
        only_with_person: bool = Query(False),
    ) -> Response:
        fmt = format.strip().lower()
        if fmt not in {"json", "csv"}:
            raise HTTPException(status_code=400, detail="format 仅支持 json 或 csv")
        bundle = build_result_bundle(
            video_id,
            analysis_id=analysis_id,
            only_with_person=only_with_person,
        )
        analysis = bundle["analysis"] or {}
        filename = f"video_{video_id}_analysis_{analysis.get('id', 'x')}.{fmt}"
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

        if fmt == "json":
            content = json.dumps(bundle, ensure_ascii=False, indent=2)
            return Response(
                content=content.encode("utf-8"),
                media_type="application/json; charset=utf-8",
                headers=headers,
            )

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "frame_index",
                "timestamp_sec",
                "person_count",
                "class_id",
                "class_name",
                "confidence",
                "x1",
                "y1",
                "x2",
                "y2",
                "annotated_image",
            ]
        )
        for frame in bundle["frames"]:
            dets = frame["detections"]
            if not dets:
                writer.writerow(
                    [
                        frame["frame_index"],
                        frame["timestamp_sec"],
                        frame["person_count"],
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        frame.get("annotated_url") or "",
                    ]
                )
                continue
            for det in dets:
                writer.writerow(
                    [
                        frame["frame_index"],
                        frame["timestamp_sec"],
                        frame["person_count"],
                        det["class_id"],
                        det["class_name"],
                        det["confidence"],
                        det["x1"],
                        det["y1"],
                        det["x2"],
                        det["y2"],
                        frame.get("annotated_url") or "",
                    ]
                )
        return Response(
            content=("\ufeff" + buffer.getvalue()).encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    # ---------------- 任务状态 ----------------

    @app.get("/api/tasks")
    def get_tasks(
        limit: int = Query(50, ge=1, le=200),
        type: str | None = Query(None),
    ) -> dict[str, Any]:
        if type is not None and type not in {"analysis", "cloud_pull", "nvr_pull"}:
            raise HTTPException(
                status_code=400,
                detail="type 仅支持 analysis、cloud_pull 或 nvr_pull",
            )
        return {"items": [_task_public(t) for t in db.list_tasks(limit, type)]}

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: str) -> dict[str, Any]:
        task = db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return _task_public(task) or {}

    # ---------------- 乐橙云录像 ----------------

    @app.get("/api/cloud/status")
    def cloud_status() -> dict[str, Any]:
        return imou_status()

    @app.get("/api/cloud/devices")
    def cloud_devices(
        source: str = Query("bindAndShare"),
        page_size: int = Query(50, ge=1, le=50),
        fetch_all: bool = Query(True),
    ) -> dict[str, Any]:
        try:
            require_cloud()
            result = imou_client.list_devices(
                source=source,
                page_size=page_size,
                fetch_all=fetch_all,
                max_pages=10,
            )
        except (ImouNotConfiguredError, ImouApiError, ValueError) as exc:
            http_exc = cloud_http_error(exc)
            if http_exc is not None:
                raise http_exc from exc
            raise
        return {"configured": True, **result}

    @app.get("/api/cloud/records")
    def cloud_records(
        device_id: str = Query(...),
        channel_id: str = Query("0"),
        begin_time: str = Query(...),
        end_time: str = Query(...),
        record_type: str = Query("cloud"),
        method: str = Query("queryCloudRecords"),
        page_size: int | None = Query(None, ge=1, le=100),
    ) -> dict[str, Any]:
        try:
            require_cloud()
            normalized_type = normalize_record_type(record_type)
            begin_dt, end_dt = parse_cloud_time_range(begin_time, end_time)
            if end_dt - begin_dt > timedelta(days=settings.cloud_max_query_days):
                raise ValueError(
                    f"查询时间段不能超过 {settings.cloud_max_query_days} 天，请缩小范围"
                )
            if normalized_type == "local":
                method = LOCAL_RECORD_QUERY_METHOD
                records = imou_client.query_local_records(
                    device_id,
                    channel_id,
                    begin_dt,
                    end_dt,
                    page_size=page_size,
                )
            else:
                records = imou_client.query_cloud_records(
                    device_id,
                    channel_id,
                    begin_dt,
                    end_dt,
                    method=method,
                    page_size=page_size,
                )
            db.upsert_cloud_records(records)
        except (ImouNotConfiguredError, ImouApiError, ValueError) as exc:
            http_exc = cloud_http_error(exc)
            if http_exc is not None:
                raise http_exc from exc
            raise
        public_records = [
            {key: value for key, value in rec.items() if key != "raw"}
            for rec in records
        ]
        return {
            "configured": True,
            "record_type": normalized_type,
            "method": method,
            "device_id": device_id,
            "channel_id": channel_id,
            "begin_time": format_cloud_time(begin_dt),
            "end_time": format_cloud_time(end_dt),
            "count": len(public_records),
            "records": public_records,
        }

    @app.post("/api/cloud/pull", status_code=202)
    def cloud_pull(req: CloudPullRequest) -> JSONResponse:
        try:
            require_cloud()
            task = pipeline.submit_cloud_pull(dump_model(req))
        except (ImouNotConfiguredError, ValueError) as exc:
            http_exc = cloud_http_error(exc)
            if http_exc is not None:
                raise http_exc from exc
            raise
        public = _task_public(task)
        return JSONResponse(
            status_code=202,
            content={
                "task": public,
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    @app.post("/api/cloud/playback-url")
    def cloud_playback_url(req: PlaybackUrlRequest) -> dict[str, Any]:
        try:
            require_cloud()
            device_id = req.device_id.strip()
            channel_id = req.channel_id.strip()
            if not device_id:
                raise ValueError("device_id 不能为空")
            if not channel_id:
                raise ValueError("channel_id 不能为空")
            record_type = normalize_record_type(req.record_type)
            begin_dt, end_dt = parse_cloud_time_range(req.begin_time, req.end_time)
            if end_dt - begin_dt > timedelta(days=settings.cloud_max_query_days):
                raise ValueError(
                    f"回放时间段不能超过 {settings.cloud_max_query_days} 天，请缩小范围"
                )
            segments: list[dict[str, Any]] = []
            for seg_begin, seg_end in split_time_range_24h(begin_dt, end_dt):
                playback = imou_client.create_playback_url(
                    device_id,
                    channel_id,
                    seg_begin,
                    seg_end,
                    allow_hls_fallback=req.allow_hls_fallback,
                    record_type=record_type,
                )
                segments.append(
                    {
                        "begin_time": format_cloud_time(seg_begin),
                        "end_time": format_cloud_time(seg_end),
                        "url": playback["url"],
                        "protocol": playback["protocol"],
                        "method": playback["method"],
                        "quality": playback.get("quality"),
                    }
                )
        except (ImouNotConfiguredError, ImouApiError, ValueError) as exc:
            http_exc = cloud_http_error(exc)
            if http_exc is not None:
                raise http_exc from exc
            raise
        return {
            "record_type": record_type,
            "count": len(segments),
            "segments": segments,
        }

    # ---------------- NVR 直连（局域网/VPN，免云带宽） ----------------

    @app.get("/api/nvr/status")
    def nvr_status_route() -> dict[str, Any]:
        return nvr_status()

    @app.post("/api/nvr/pull", status_code=202)
    def nvr_pull(req: NvrPullRequest) -> JSONResponse:
        try:
            task = pipeline.submit_nvr_pull(dump_model(req))
        except NvrNotConfiguredError as exc:
            raise HTTPException(
                status_code=503,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=500),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=500),
            ) from exc
        public = _task_public(task)
        return JSONResponse(
            status_code=202,
            content={
                "task": public,
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    return app


def get_app() -> FastAPI:
    """延迟创建默认应用，避免仅导入模块时读取 .env / 建库。"""
    global _default_app
    if _default_app is None:
        _default_app = create_app()
    return _default_app


_default_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    if name == "app":
        return get_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
