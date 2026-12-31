"""FastAPI 应用：本地视频导入、GB28181 国标取流/录制、NVR 历史录像拉取、分析任务、结果导出与中文 Web 页面。"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import __version__
from .activity import ActivityConflictError, ActivityService, ResourceNotFoundError
from .auth import AuthError, AuthManager, SESSION_COOKIE
from .config import ALLOWED_MODEL_INPUT_SIZES, Settings
from .dahua_config_store import (
    build_dahua_config_payload,
    env_file_display,
    save_dahua_channel_map,
    save_dahua_config,
)
from .dahua_netsdk import (
    DahuaNetSdkClient,
    DahuaNetSdkError,
    DahuaNetSdkPool,
    DahuaNotConfiguredError,
    DahuaSdkUnavailableError,
    mapping_view,
    match_channel_mapping,
)
from .dahua_preview import (
    DahuaPreviewBusyError,
    DahuaPreviewNotFoundError,
    DahuaPreviewService,
)
from .db import Database
from .detector import DetectorManager, model_status
from .media import MediaError, ffmpeg_version, resolve_ffmpeg
from .network import access_config_payload, is_loopback_host, save_access_mode
from .mibeenvr import (
    MiBeeNvrApiError,
    MiBeeNvrClient,
    MiBeeNvrError,
    MiBeeNvrNotConfiguredError,
    format_rfc3339,
    parse_rfc3339,
    validate_identifier,
)
from .pipeline import VideoPipeline, normalize_dahua_query_options
from .redact import redact_text
from .schemas import (
    ActivityPlayRequest,
    ActivityScanRequest,
    AnalyzeRequest,
    AuthChangePasswordRequest,
    AuthPasswordRequest,
    DahuaConfigUpdateRequest,
    DahuaMappingAutoRequest,
    DahuaMappingUpdateRequest,
    DahuaDownloadRequest,
    DahuaPreviewCaptureRequest,
    GbCaptureRequest,
    GbHistoryFetchRequest,
    GbImportRequest,
    LocalImportRequest,
    NetworkConfigRequest,
    NvrDownloadRequest,
    VideoRenameRequest,
    dump_model,
)
from .security import (
    UnsafePathError,
    resolve_media_path,
    sanitize_original_name,
    validate_video_extension,
)
from .storage import VideoDeleteBusyError, VideoDeleteError
from .tasks import TaskManager
from .timeutil import utc_now
from .tunnel import MiBeeNvrTunnel, TunnelConfig
from .videos import VideoImporter

STATIC_DIR = Path(__file__).resolve().parent / "static"
logger = logging.getLogger("monitor_video.api")


def _static_asset_version() -> str:
    """静态资源版本号：随 app.js / app.css 修改时间变化，用于缓存破坏。"""
    mtimes = [
        int((STATIC_DIR / name).stat().st_mtime)
        for name in ("app.js", "app.css")
        if (STATIC_DIR / name).is_file()
    ]
    return str(max(mtimes)) if mtimes else __version__

_RENAME_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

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
    *,
    data_dir: Path | None = None,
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
    stored_rel = str(item.get("stored_path") or "")
    deleted_at = item.get("file_deleted_at")
    file_available = bool(stored_rel and not deleted_at)
    if file_available and data_dir is not None:
        file_available = (data_dir / stored_rel).is_file()
    item["file_available"] = file_available
    item["file_url"] = _media_url(stored_rel) if file_available else None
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
    mibee_client: MiBeeNvrClient | None = None,
    dahua_client: DahuaNetSdkClient | DahuaNetSdkPool | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    auth = AuthManager(settings)
    mibee_client = mibee_client or MiBeeNvrClient(settings)
    if dahua_client is None:
        dahua_client = DahuaNetSdkPool(settings)
    elif not isinstance(dahua_client, DahuaNetSdkPool):
        dahua_client = DahuaNetSdkPool.from_client(dahua_client)
    detector_manager = detector_manager or DetectorManager(settings)
    stats_secrets = [
        secret
        for secret in (settings.mibeenvr_password, *settings.dahua_nvr_secrets)
        if secret
    ]
    task_manager = TaskManager(
        db, max_workers=settings.task_workers, secrets=stats_secrets
    )
    pipeline = VideoPipeline(
        settings,
        db,
        task_manager,
        mibee_client,
        detector_manager=detector_manager,
        detector_factory=detector_factory,
        dahua_client=dahua_client,
    )
    importer: VideoImporter = pipeline.importer
    activity = ActivityService(pipeline)
    preview = DahuaPreviewService(settings, dahua_client)
    tunnel: MiBeeNvrTunnel | None = None
    if settings.mibeenvr_tunnel_enabled:
        tunnel = MiBeeNvrTunnel(
            TunnelConfig(
                host=settings.mibeenvr_tunnel_host,
                user=settings.mibeenvr_tunnel_user,
                port=settings.mibeenvr_tunnel_local_port,
                remote_port=settings.mibeenvr_tunnel_remote_port,
                ssh_binary=settings.mibeenvr_tunnel_ssh_binary,
            )
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        recovered = db.recover_interrupted_tasks()
        if recovered["tasks"]:
            logger.info(
                "服务启动：已将 %s 个中断任务标记为失败", recovered["tasks"]
            )
        storage_cleanup = pipeline.storage.enforce_limit()
        if storage_cleanup["deleted_video_ids"]:
            logger.info(
                "服务启动：本地视频存储超限，已删除 %s 个最旧已完成分析视频的源文件：%s",
                len(storage_cleanup["deleted_video_ids"]),
                storage_cleanup["deleted_video_ids"],
            )
        try:
            expired = activity.cleanup_expired()
            if expired["removed"]:
                logger.info(
                    "服务启动：已清理 %s 个过期临时播放/下载文件", expired["removed"]
                )
        except Exception as exc:
            logger.error("服务启动清理过期临时文件失败：%s", type(exc).__name__)
        try:
            stale = pipeline.storage.cleanup_pending_deletions()
            if stale["removed"] or stale["failed"]:
                logger.info(
                    "服务启动：清理删除暂存目录 removed=%s failed=%s",
                    len(stale["removed"]),
                    len(stale["failed"]),
                )
        except Exception as exc:
            logger.error("服务启动清理删除暂存目录失败：%s", type(exc).__name__)
        activity.start_cleanup_thread()
        if tunnel is not None:
            tunnel.start()
        try:
            yield
        finally:
            activity.stop_cleanup_thread()
            task_manager.shutdown(wait=False)
            if tunnel is not None:
                tunnel.stop()
            mibee_client.close()

    app = FastAPI(
        title="监控视频分析",
        description="本地视频导入、GB28181 国标取流/录制、NVR 已保存录像拉取导入与人形检测",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.auth = auth
    app.state.pipeline = pipeline
    app.state.activity = activity
    app.state.mibee_client = mibee_client
    app.state.dahua_client = dahua_client
    app.state.preview = preview
    app.state.detector_manager = detector_manager
    app.state.task_manager = task_manager
    app.state.storage = pipeline.storage
    app.state.tunnel = tunnel

    def request_client_host(request: Request) -> str:
        return str(request.client.host) if request.client else ""

    def request_session_token(request: Request) -> str | None:
        return request.cookies.get(SESSION_COOKIE)

    def public_auth_status(request: Request) -> dict[str, Any]:
        payload = auth.access_status(
            client_host=request_client_host(request),
            token=request_session_token(request),
        )
        payload["local_url"] = f"http://127.0.0.1:{settings.port}/"
        return payload

    def set_session_cookie(response: Response, token: str, request: Request) -> None:
        secure = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        response.set_cookie(
            key=SESSION_COOKIE,
            value=token,
            max_age=auth.session_ttl_seconds,
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
        )

    def same_origin_request(request: Request) -> bool:
        """对非 GET 请求校验 Origin/Referer 与 Host 一致（非浏览器请求无 Origin 时放行）。"""
        if request.method.upper() in {"GET", "HEAD", "OPTIONS"}:
            return True
        source = request.headers.get("origin") or request.headers.get("referer") or ""
        if not source:
            return True
        if source == "null":
            return False
        try:
            parts = urlsplit(source)
        except ValueError:
            return False
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return False
        host = request.headers.get("host", "").strip().lower()
        if not host:
            return False
        if parts.netloc.lower() == host:
            return True

        def default_port(scheme: str) -> int | None:
            if scheme == "https":
                return 443
            if scheme == "http":
                return 80
            return None

        try:
            req = urlsplit("//" + host)
            req_host = (req.hostname or "").lower()
            req_port = req.port
        except ValueError:
            return False
        src_host = (parts.hostname or "").lower()
        if not req_host or src_host != req_host:
            return False
        src_port = parts.port or default_port(parts.scheme)
        if req_port is None:
            req_port = default_port(request.url.scheme)
        return src_port == req_port

    public_api_paths = {
        "/api/auth/status",
        "/api/auth/login",
        "/api/auth/setup",
        "/api/auth/logout",
    }
    protected_exact_paths = {"/docs", "/redoc", "/openapi.json"}

    @app.middleware("http")
    async def security_and_cache(request: Request, call_next):
        path = request.url.path
        method = request.method.upper()
        if (
            path.startswith("/api/")
            and method not in {"GET", "HEAD", "OPTIONS"}
            and not same_origin_request(request)
        ):
            return JSONResponse(
                {"detail": "跨站请求被拒绝（Origin 校验失败）"},
                status_code=403,
                headers={"Cache-Control": "no-store"},
            )

        client_host = request_client_host(request)
        public = (
            path in {"/", "/favicon.ico"}
            or path.startswith("/static/")
            or path in public_api_paths
            or (path == "/api/health" and is_loopback_host(client_host))
        )
        protected = (
            path.startswith("/api/")
            or path.startswith("/media/")
            or path in protected_exact_paths
        )
        if not public and protected:
            status = auth.access_status(
                client_host=client_host,
                token=request_session_token(request),
            )
            if not status["access_granted"]:
                if status["login_required"]:
                    return JSONResponse(
                        {"detail": "请先登录管理员账号"},
                        status_code=401,
                        headers={"Cache-Control": "no-store"},
                    )
                if status["locked_reason"] == "setup_on_host_required":
                    return JSONResponse(
                        {
                            "detail": "服务器尚未设置管理员访问密码，请先在服务器本机打开页面完成初始化"
                        },
                        status_code=403,
                        headers={"Cache-Control": "no-store"},
                    )
                return JSONResponse(
                    {"detail": "当前访问被拒绝"},
                    status_code=403,
                    headers={"Cache-Control": "no-store"},
                )

        response = await call_next(request)
        if path == "/" or path.startswith("/static/"):
            # 页面与静态资源每次重新校验（配合 ETag/Last-Modified），避免浏览器长期使用旧 app.js / 旧 HTML。
            response.headers["Cache-Control"] = "no-cache"
        elif path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    # ---------------- 通用工具 ----------------

    def dahua_status() -> dict[str, Any]:
        return dahua_client.status()

    def apply_dahua_settings(new_settings: Settings) -> None:
        nonlocal settings
        settings = new_settings
        auth.update_settings(settings)
        dahua_client.reconfigure(settings)
        pipeline.settings = settings
        pipeline._secrets = tuple(
            secret
            for secret in (settings.mibeenvr_password, *settings.dahua_nvr_secrets)
            if secret
        )
        activity.settings = settings
        preview.settings = settings
        task_manager.update_secrets(
            [
                secret
                for secret in (settings.mibeenvr_password, *settings.dahua_nvr_secrets)
                if secret
            ]
        )
        stats_secrets[:] = [
            secret
            for secret in (settings.mibeenvr_password, *settings.dahua_nvr_secrets)
            if secret
        ]
        app.state.settings = settings
        app.state.dahua_client = dahua_client
        app.state.preview = preview

    def dahua_http_error(exc: BaseException) -> HTTPException | None:
        message = redact_text(str(exc), secrets=stats_secrets, limit=500)
        if isinstance(exc, (DahuaNotConfiguredError, DahuaSdkUnavailableError)):
            return HTTPException(status_code=503, detail=message)
        if isinstance(exc, DahuaNetSdkError):
            return HTTPException(status_code=502, detail=message)
        if isinstance(exc, ValueError):
            return HTTPException(status_code=400, detail=message)
        return None

    def raise_dahua_error(exc: BaseException) -> NoReturn:
        http_exc = dahua_http_error(exc)
        if http_exc is not None:
            raise http_exc from exc
        raise HTTPException(status_code=500, detail="大华 NetSDK 直连处理失败") from exc

    def _gb_mapping_channels() -> list[dict[str, Any]]:
        devices = mibee_client.list_devices()
        channels: list[dict[str, Any]] = []
        for device in devices:
            for channel in mibee_client.list_channels(device["id"]):
                if channel["id"] == device["id"]:
                    continue
                channels.append(
                    {
                        "id": channel["id"],
                        "name": channel.get("name") or "",
                    }
                )
        return channels

    def _build_dahua_mapping(
        nvr_id: str, *, auto: bool = False, overwrite: bool = False
    ) -> dict[str, Any]:
        client = dahua_client.select_client(nvr_id or None)
        if not client.configured:
            raise DahuaNotConfiguredError(client.missing_environment)
        gb_channels = _gb_mapping_channels()
        data = client.list_channels()
        nvr_channels = [
            {"channel": item["channel"], "name": item["name"]}
            for item in data.get("channels") or []
        ]
        current = client.channel_map
        if auto:
            result = match_channel_mapping(
                gb_channels,
                nvr_channels,
                existing_map={} if overwrite else current,
            )
        else:
            result = mapping_view(gb_channels, nvr_channels, current)
        result.update(
            {
                "nvr_id": client.nvr_id,
                "nvr_name": client.name,
                "channel_map_env": client.nvr.channel_map_env,
                "nvr_channel_count": data.get("channel_count"),
            }
        )
        return result

    def raise_mapping_error(exc: BaseException) -> NoReturn:
        if isinstance(exc, (MiBeeNvrNotConfiguredError, MiBeeNvrError)):
            raise_gb_error(exc)
        raise_dahua_error(exc)

    def gb28181_status() -> dict[str, Any]:
        configured = mibee_client.configured
        missing = mibee_client.missing_environment()
        return {
            "configured": configured,
            "base_url": settings.mibeenvr_base_url,
            "default_record_seconds": settings.mibeenvr_record_seconds,
            "max_record_seconds": settings.mibeenvr_max_record_seconds,
            "recording_wait_sec": settings.mibeenvr_recording_wait_sec,
            "timeout_sec": settings.mibeenvr_timeout_sec,
            "history_timeout_sec": settings.mibeenvr_history_timeout_sec,
            "history_timeout_margin_sec": settings.mibeenvr_history_timeout_margin_sec,
            "history_timeout_max_sec": settings.mibeenvr_history_timeout_max_sec,
            "history_max_fetch_sec": settings.mibeenvr_history_max_fetch_sec,
            "missing": missing,
            "message": None
            if configured
            else (
                "未配置 MiBeeNvr 接口（"
                + " / ".join(missing)
                + "）：请在项目根目录 .env 中设置 MIBEENVR_BASE_URL / "
                "MIBEENVR_USERNAME / MIBEENVR_PASSWORD 后重启服务"
            ),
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

    def gb28181_http_error(exc: BaseException) -> HTTPException | None:
        message = redact_text(str(exc), secrets=stats_secrets, limit=500)
        if isinstance(exc, MiBeeNvrNotConfiguredError):
            return HTTPException(status_code=503, detail=message)
        if isinstance(exc, (MiBeeNvrApiError, MiBeeNvrError)):
            return HTTPException(status_code=502, detail=message)
        if isinstance(exc, ValueError):
            return HTTPException(status_code=400, detail=message)
        return None

    def raise_gb_error(exc: BaseException) -> NoReturn:
        http_exc = gb28181_http_error(exc)
        if http_exc is not None:
            raise http_exc from exc
        raise HTTPException(status_code=500, detail="MiBeeNvr 接口处理失败") from exc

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
            "video": _video_public(video, analysis, data_dir=settings.data_dir),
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
        hidden_views = json.dumps(list(settings.ui_hidden_views), ensure_ascii=False)
        html = (
            index_path.read_text(encoding="utf-8")
            .replace("__ASSET_VERSION__", _static_asset_version())
            .replace("__UI_HIDDEN_VIEWS_JSON__", hidden_views)
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/api/storage")
    def storage_status() -> dict[str, Any]:
        return pipeline.storage.summary()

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
            "storage": pipeline.storage.summary(),
            "gb28181": gb28181_status(),
            "dahua": dahua_status(),
        }

    # ---------------- 管理员认证与局域网访问 ----------------

    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        return public_auth_status(request)

    @app.post("/api/auth/setup")
    def auth_setup(payload: AuthPasswordRequest, request: Request) -> JSONResponse:
        if auth.initialized:
            raise HTTPException(
                status_code=409, detail="管理员密码已设置，请直接登录"
            )
        if not is_loopback_host(request_client_host(request)):
            raise HTTPException(
                status_code=403,
                detail="请先在服务器本机打开页面设置管理员访问密码",
            )
        try:
            auth.set_password(payload.password)
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        token = auth.create_session()
        response = JSONResponse({"ok": True, "authenticated": True})
        set_session_cookie(response, token, request)
        return response

    @app.post("/api/auth/login")
    def auth_login(payload: AuthPasswordRequest, request: Request) -> JSONResponse:
        if not auth.initialized:
            raise HTTPException(
                status_code=409,
                detail="尚未设置管理员访问密码，请在服务器本机打开页面完成初始化",
            )
        key = request_client_host(request) or "unknown"
        retry_after = auth.login_retry_after(key)
        if retry_after > 0:
            seconds = max(1, int(math.ceil(retry_after)))
            raise HTTPException(
                status_code=429,
                detail=f"登录失败次数过多，请 {seconds} 秒后重试",
                headers={"Retry-After": str(seconds)},
            )
        if not auth.verify_password(payload.password):
            auth.record_login_failure(key)
            raise HTTPException(status_code=401, detail="管理员密码错误")
        auth.clear_login_failures(key)
        token = auth.create_session()
        response = JSONResponse({"ok": True, "authenticated": True})
        set_session_cookie(response, token, request)
        return response

    @app.post("/api/auth/logout")
    def auth_logout(request: Request) -> JSONResponse:
        auth.revoke_session(request_session_token(request))
        response = JSONResponse({"ok": True})
        response.delete_cookie(
            SESSION_COOKIE,
            path="/",
            httponly=True,
            samesite="lax",
            secure=(
                request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto", "").lower() == "https"
            ),
        )
        return response

    @app.post("/api/auth/change-password")
    def auth_change_password(
        payload: AuthChangePasswordRequest, request: Request
    ) -> JSONResponse:
        token = request_session_token(request)
        if not auth.session_valid(token):
            raise HTTPException(status_code=401, detail="请先登录管理员账号")
        try:
            AuthManager.validate_password(payload.new_password)
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not auth.verify_password(payload.current_password):
            raise HTTPException(status_code=400, detail="当前密码错误")
        auth.set_password(payload.new_password)
        new_token = auth.create_session()
        response = JSONResponse({"ok": True})
        set_session_cookie(response, new_token, request)
        return response

    @app.get("/api/network/config")
    def network_config_get() -> dict[str, Any]:
        return access_config_payload(settings)

    @app.put("/api/network/config")
    def network_config_put(payload: NetworkConfigRequest) -> dict[str, Any]:
        try:
            result = save_access_mode(settings, payload.mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result["saved"] = True
        return result

    @app.get("/api/config")
    def public_config() -> dict[str, Any]:
        return {
            "version": __version__,
            "ui": {"hidden_views": list(settings.ui_hidden_views)},
            "defaults": {
                "frame_fps": settings.frame_fps,
                "frame_interval_seconds": round(1.0 / settings.frame_fps, 4),
                "frame_max_width": settings.frame_max_width,
                "max_frames": settings.max_frames,
                "confidence_threshold": settings.confidence_threshold,
                "iou_threshold": settings.iou_threshold,
                "model_input_size": settings.model_input_size,
                "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
                "video_storage_max_mb": settings.video_storage_max_mb,
                "video_storage_max_bytes": settings.video_storage_max_bytes,
                "task_workers": settings.task_workers,
            },
            "allowed_model_input_sizes": sorted(ALLOWED_MODEL_INPUT_SIZES),
            "import_allowed_roots": [
                _display_path(settings, root) for root in settings.import_allowed_roots
            ],
            "model": model_status(settings, verify=False),
            "gb28181": gb28181_status(),
            "dahua": dahua_status(),
            **activity.limits(),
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
                "video": _video_public(
                    video,
                    db.get_latest_analysis(int(video["id"])),
                    data_dir=settings.data_dir,
                ),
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
                "video": _video_public(
                    video,
                    db.get_latest_analysis(int(video["id"])),
                    data_dir=settings.data_dir,
                ),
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
            "items": [
                _video_public(item, data_dir=settings.data_dir) for item in items
            ],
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
            "video": _video_public(video, analysis, data_dir=settings.data_dir),
            "latest_analysis": _analysis_public(analysis),
            "latest_task": _task_public(task),
        }

    @app.patch("/api/videos/{video_id}")
    def rename_video(
        video_id: int,
        req: VideoRenameRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        """只修改展示名称 original_name；不移动/重命名磁盘文件，不改路径/哈希/分析结果。"""
        get_video_or_404(video_id)
        raw = req.name if req is not None else ""
        if not isinstance(raw, str):
            raise HTTPException(status_code=400, detail="视频名称必须是字符串")
        if _RENAME_CONTROL_RE.search(raw):
            raise HTTPException(status_code=400, detail="视频名称不能包含控制字符")
        name = raw.strip()
        if not name:
            raise HTTPException(status_code=400, detail="视频名称不能为空")
        if len(name) > 120:
            raise HTTPException(status_code=400, detail="视频名称长度不能超过 120 个字符")
        updated = db.rename_video(video_id, name)
        if updated is None:
            raise HTTPException(status_code=404, detail="视频不存在")
        analysis = db.get_latest_analysis(video_id)
        return {
            "video": _video_public(updated, analysis, data_dir=settings.data_dir),
        }

    @app.delete("/api/videos/{video_id}")
    def delete_video(video_id: int) -> dict[str, Any]:
        """删除视频记录、任务记录与全部归属媒体文件（源文件/缩略图/抽帧/标注图）。"""
        video = get_video_or_404(video_id)

        def active_conflict(current: dict[str, Any]) -> HTTPException | None:
            active_tasks = db.list_active_video_tasks(video_id)
            if active_tasks:
                task_id = str(active_tasks[0].get("id") or "")
                return HTTPException(
                    status_code=409,
                    detail=(
                        f"视频正在分析或有进行中的任务（任务 {task_id[:8]}），"
                        "请等待任务结束后再删除"
                    ),
                )
            if db.has_running_analysis(video_id) or current.get("status") == "analyzing":
                return HTTPException(
                    status_code=409,
                    detail="视频正在分析中，请等待分析结束后再删除",
                )
            return None

        conflict = active_conflict(video)
        if conflict is not None:
            raise conflict
        with pipeline.storage.lock:
            video = get_video_or_404(video_id)
            conflict = active_conflict(video)
            if conflict is not None:
                raise conflict
            try:
                result = pipeline.storage.delete_video_completely(video_id)
            except VideoDeleteBusyError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except VideoDeleteError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not result.get("deleted"):
            raise HTTPException(status_code=404, detail="视频不存在")
        return {
            "deleted": True,
            "video_id": video_id,
            "deleted_files": result.get("deleted_files", []),
            "skipped_paths": result.get("skipped_paths", []),
            "records": result.get("records", {}),
            "storage": pipeline.storage.summary(),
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
        if type is not None and type not in {
            "analysis",
            "gb28181_capture",
            "gb28181_import",
            "gb28181_history",
            "activity_scan",
            "activity_playback",
            "nvr_download",
        }:
            raise HTTPException(
                status_code=400,
                detail=(
                    "type 仅支持 analysis、gb28181_capture、gb28181_import、"
                    "gb28181_history、activity_scan、activity_playback 或 nvr_download"
                ),
            )
        return {"items": [_task_public(t) for t in db.list_tasks(limit, type)]}

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: str) -> dict[str, Any]:
        task = db.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return _task_public(task) or {}

    # ---------------- GB28181 国标取流 / 录制 / 下载导入 ----------------

    @app.get("/api/gb28181/status")
    def gb28181_status_route() -> dict[str, Any]:
        return gb28181_status()

    @app.get("/api/gb28181/channels")
    def gb28181_channels() -> dict[str, Any]:
        try:
            devices = mibee_client.list_devices()
            channels: list[dict[str, Any]] = []
            for device in devices:
                for channel in mibee_client.list_channels(device["id"]):
                    # 设备自身伪通道（通道 ID == 设备 ID、无摄像头）不能用于单路 INVITE
                    if channel["id"] == device["id"]:
                        continue
                    channels.append(
                        {
                            "id": channel["id"],
                            "name": channel.get("name") or "",
                            "device_id": channel.get("device_id") or device["id"],
                            "device_name": device.get("name") or "",
                            "status": channel.get("status") or "",
                            "camera_id": channel.get("camera_id")
                            or f"gb-{channel['id']}",
                        }
                    )
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return {
            "configured": True,
            "devices": devices,
            "channels": channels,
            "count": len(channels),
        }

    @app.post("/api/gb28181/channels/{channel_id}/invite")
    def gb28181_invite(channel_id: str) -> dict[str, Any]:
        try:
            channel = validate_identifier(channel_id, "通道 ID")
            result = mibee_client.invite_channel(channel)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return result

    @app.post("/api/gb28181/channels/{channel_id}/bye")
    def gb28181_bye(channel_id: str) -> dict[str, Any]:
        try:
            channel = validate_identifier(channel_id, "通道 ID")
            result = mibee_client.bye_channel(channel)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return result

    @app.get("/api/gb28181/channels/{channel_id}/recordings")
    def gb28181_recordings(
        channel_id: str,
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        try:
            channel = validate_identifier(channel_id, "通道 ID")
            info = mibee_client.get_channel(channel)
            camera_id = (
                str(info.get("camera_id")) if info and info.get("camera_id") else f"gb-{channel}"
            )
            data = mibee_client.list_recordings(camera_id, limit=limit)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return {
            "channel_id": channel,
            "channel_name": (info or {}).get("name") or "",
            "camera_id": camera_id,
            "count": len(data["recordings"]),
            "total": data["total"],
            "recordings": data["recordings"],
        }

    @app.post("/api/gb28181/channels/{channel_id}/capture", status_code=202)
    def gb28181_capture(
        channel_id: str,
        req: GbCaptureRequest | None = Body(default=None),
    ) -> JSONResponse:
        try:
            payload = dump_model(req) if req is not None else {}
            task = pipeline.submit_gb_capture(payload, channel_id=channel_id)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        public = _task_public(task)
        return JSONResponse(
            status_code=202,
            content={
                "task": public,
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    @app.get("/api/gb28181/channels/{channel_id}/records")
    def gb28181_channel_records(
        channel_id: str,
        start: str = Query(""),
        end: str = Query(""),
    ) -> dict[str, Any]:
        try:
            channel = validate_identifier(channel_id, "通道 ID")
            start_dt = parse_rfc3339(start, "开始时间")
            end_dt = parse_rfc3339(end, "结束时间")
            if end_dt <= start_dt:
                raise ValueError("结束时间必须晚于开始时间")
            if (end_dt - start_dt).total_seconds() > 7 * 24 * 3600:
                raise ValueError("查询时间范围不能超过 7 天")
            info = mibee_client.get_channel(channel)
            records = mibee_client.list_channel_records(
                channel, format_rfc3339(start_dt), format_rfc3339(end_dt)
            )
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return {
            "channel_id": channel,
            "channel_name": (info or {}).get("name") or "",
            "start": format_rfc3339(start_dt),
            "end": format_rfc3339(end_dt),
            "count": len(records),
            "records": records,
        }

    @app.post(
        "/api/gb28181/channels/{channel_id}/records/fetch",
        status_code=202,
    )
    def gb28181_fetch_history(
        channel_id: str,
        req: GbHistoryFetchRequest | None = Body(default=None),
    ) -> JSONResponse:
        try:
            payload = dump_model(req) if req is not None else {}
            task = pipeline.submit_gb_history(payload, channel_id=channel_id)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        public = _task_public(task)
        return JSONResponse(
            status_code=202,
            content={
                "task": public,
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    @app.post(
        "/api/gb28181/channels/{channel_id}/recordings/{recording_id}/import",
        status_code=202,
    )
    def gb28181_import_recording(
        channel_id: str,
        recording_id: str,
        req: GbImportRequest | None = Body(default=None),
    ) -> JSONResponse:
        try:
            payload = dump_model(req) if req is not None else {}
            task = pipeline.submit_gb_import(
                payload,
                channel_id=channel_id,
                recording_id=recording_id,
            )
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        public = _task_public(task)
        return JSONResponse(
            status_code=202,
            content={
                "task": public,
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    # ---------------- 大华 NetSDK 局域网直连（快速回放/下载/通道预览） ----------------

    @app.post("/api/dahua/preview/capture", status_code=202)
    def dahua_preview_capture(
        req: DahuaPreviewCaptureRequest | None = Body(default=None),
    ) -> JSONResponse:
        payload = dump_model(req) if req is not None else {}
        try:
            job = preview.start_capture(
                str(payload.get("nvr_id") or ""),
                str(payload.get("stream_type") or ""),
            )
        except DahuaPreviewBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_dahua_error(exc)
        return JSONResponse(
            status_code=202,
            content={"job_id": job["job_id"], "status": job["status"], "job": job},
        )

    @app.get("/api/dahua/preview/jobs/{job_id}")
    def dahua_preview_job(job_id: str) -> dict[str, Any]:
        try:
            job = preview.get_job(job_id)
        except DahuaPreviewNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"job": job}

    @app.get("/api/dahua/preview/latest")
    def dahua_preview_latest(nvr_id: str = Query("")) -> dict[str, Any]:
        try:
            return preview.latest(nvr_id)
        except (DahuaNetSdkError, ValueError) as exc:
            raise_dahua_error(exc)
            raise

    @app.get("/api/dahua/preview/image/{nvr_id}/{channel}")
    def dahua_preview_image(nvr_id: str, channel: int) -> FileResponse:
        if channel < 0 or channel > 1023:
            raise HTTPException(status_code=404, detail="预览图片不存在")
        try:
            target = preview.image_path(nvr_id, channel)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="预览图片不存在")
        return FileResponse(
            target,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/dahua/status")
    def dahua_status_route() -> dict[str, Any]:
        return dahua_status()

    @app.get("/api/dahua/config")
    def dahua_config_get() -> dict[str, Any]:
        return build_dahua_config_payload(settings, dahua_client.status())

    @app.put("/api/dahua/config")
    def dahua_config_save(req: DahuaConfigUpdateRequest) -> dict[str, Any]:
        try:
            new_settings = save_dahua_config(
                settings, [item.model_dump() for item in req.nvrs]
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=400),
            ) from exc
        except OSError as exc:
            logger.error("save dahua config to .env failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=500,
                detail=f"写入 .env 失败（{env_file_display(settings)}）：{type(exc).__name__}",
            ) from exc
        apply_dahua_settings(new_settings)
        payload = build_dahua_config_payload(settings, dahua_client.status())
        payload["saved"] = True
        return payload

    @app.get("/api/dahua/channels")
    def dahua_channels(nvr_id: str = Query("")) -> dict[str, Any]:
        try:
            data = dahua_client.list_channels(nvr_id or None)
        except (DahuaNotConfiguredError, DahuaSdkUnavailableError, DahuaNetSdkError, ValueError) as exc:
            raise_dahua_error(exc)
        return {"configured": True, **data}

    @app.get("/api/dahua/mappings")
    def dahua_mappings_get(nvr_id: str = Query("")) -> dict[str, Any]:
        try:
            return _build_dahua_mapping(nvr_id)
        except (
            MiBeeNvrNotConfiguredError,
            MiBeeNvrError,
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_mapping_error(exc)

    @app.post("/api/dahua/mappings/auto")
    def dahua_mappings_auto(req: DahuaMappingAutoRequest) -> dict[str, Any]:
        try:
            result = _build_dahua_mapping(
                req.nvr_id, auto=True, overwrite=bool(req.overwrite)
            )
            new_settings = save_dahua_channel_map(
                settings, str(result["nvr_id"]), str(result.get("channel_map_text") or "")
            )
        except (
            MiBeeNvrNotConfiguredError,
            MiBeeNvrError,
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_mapping_error(exc)
        except OSError as exc:
            logger.error("save dahua channel map to .env failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=500,
                detail=f"写入 .env 失败（{env_file_display(settings)}）：{type(exc).__name__}",
            ) from exc
        apply_dahua_settings(new_settings)
        return {**result, "saved": True}

    @app.put("/api/dahua/mappings")
    def dahua_mappings_update(req: DahuaMappingUpdateRequest) -> dict[str, Any]:
        try:
            client = dahua_client.select_client(req.nvr_id or None)
            new_settings = save_dahua_channel_map(
                settings, client.nvr_id, req.channel_map
            )
        except (
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_dahua_error(exc)
        except OSError as exc:
            logger.error("save dahua channel map to .env failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=500,
                detail=f"写入 .env 失败（{env_file_display(settings)}）：{type(exc).__name__}",
            ) from exc
        apply_dahua_settings(new_settings)
        try:
            result = _build_dahua_mapping(client.nvr_id)
        except (
            MiBeeNvrNotConfiguredError,
            MiBeeNvrError,
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_mapping_error(exc)
        return {**result, "saved": True}

    @app.get("/api/dahua/records")
    def dahua_records(
        channel: int | None = Query(None, ge=0, le=1023),
        channel_id: str = Query(""),
        nvr_id: str = Query(""),
        start: str = Query(""),
        end: str = Query(""),
        stream_type: str = Query(""),
    ) -> dict[str, Any]:
        payload = {
            "nvr_id": nvr_id,
            "channel": channel,
            "channel_id": channel_id,
            "start": start,
            "end": end,
            "stream_type": stream_type,
        }
        try:
            client = dahua_client.select_client(nvr_id or None)
            if not client.configured:
                raise DahuaNotConfiguredError(client.missing_environment)
            channel_num, mapped_id = client.resolve_channel(payload)
            opts = normalize_dahua_query_options(
                settings,
                payload,
                channel=channel_num,
                channel_id=mapped_id,
                tz_offset=client.tz_offset,
                default_stream_type=client.stream_type,
            )
            data = client.query_records(
                opts["channel"],
                opts["start_dt"],
                opts["end_dt"],
                stream_type=opts["stream_type"],
            )
            data = {
                **data,
                "nvr_id": client.nvr_id,
                "nvr_name": client.name,
                "channel_id": opts["channel_id"],
                "start": opts["start"],
                "end": opts["end"],
            }
        except (
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_dahua_error(exc)
        return data

    @app.post("/api/dahua/download", status_code=202)
    def dahua_download(
        req: DahuaDownloadRequest | None = Body(default=None),
    ) -> JSONResponse:
        payload = dump_model(req) if req is not None else {}
        try:
            task = pipeline.submit_dahua_download(payload)
        except (
            DahuaNotConfiguredError,
            DahuaSdkUnavailableError,
            DahuaNetSdkError,
            ValueError,
        ) as exc:
            raise_dahua_error(exc)
        return JSONResponse(
            status_code=202,
            content={
                "task": _task_public(task),
                "task_id": task["id"],
                "status": task["status"],
            },
        )

    # ---------------- 人形活动索引 / 片段播放 / 任意时间段下载 ----------------

    def _media_filename(row: dict[str, Any], fallback: str) -> str:
        name = str(row.get("filename") or fallback)
        name = name.replace('"', "").replace("\r", "").replace("\n", "")
        return name or fallback

    @app.get("/api/activity/config")
    def activity_config() -> dict[str, Any]:
        return activity.limits()

    @app.post("/api/activity/scans", status_code=202)
    def activity_scan_start(
        req: ActivityScanRequest | None = Body(default=None),
    ) -> JSONResponse:
        payload = dump_model(req) if req is not None else {}
        try:
            task = activity.submit_scan(payload)
        except ActivityConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (DahuaNotConfiguredError, DahuaSdkUnavailableError, DahuaNetSdkError) as exc:
            raise_dahua_error(exc)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return JSONResponse(
            status_code=202,
            content={
                "task": _task_public(task),
                "task_id": task["id"],
                "status": task["status"],
                "params": task.get("params"),
            },
        )

    @app.get("/api/activity/scans")
    def activity_scan_list(
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        return {
            "items": [_task_public(t) for t in activity.list_scans(limit=limit)]
        }

    @app.get("/api/activity/scans/{task_id}")
    def activity_scan_status(task_id: str) -> dict[str, Any]:
        try:
            status = activity.get_scan_status(task_id)
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        task = status["task"]
        return {
            "task": _task_public(task),
            "chunks": status["chunks"],
            "coverage": status["coverage"],
            "progress": task.get("progress"),
            "message": task.get("message"),
            "error": task.get("error"),
        }

    @app.post("/api/activity/scans/{task_id}/cancel")
    def activity_scan_cancel(task_id: str) -> dict[str, Any]:
        try:
            return activity.cancel_scan(task_id)
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/activity/segments")
    def activity_segments(
        channel_id: str = Query(""),
        start: str = Query(""),
        end: str = Query(""),
        date: str = Query(""),
        start_date: str = Query(""),
        end_date: str = Query(""),
        tz_offset: str = Query(""),
    ) -> dict[str, Any]:
        try:
            return activity.query_segments(
                channel_id=channel_id,
                start=start,
                end=end,
                date_value=date,
                start_date=start_date,
                end_date=end_date,
                tz_offset=tz_offset,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=redact_text(str(exc), secrets=stats_secrets, limit=400),
            ) from exc

    @app.post("/api/activity/play", status_code=202)
    def activity_play_start(
        req: ActivityPlayRequest | None = Body(default=None),
    ) -> JSONResponse:
        payload = dump_model(req) if req is not None else {}
        try:
            task, notice = activity.submit_playback(payload)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        params = task.get("params") or {}
        return JSONResponse(
            status_code=202,
            content={
                "task": _task_public(task),
                "task_id": task["id"],
                "status": task["status"],
                "playback_sec": params.get("duration_sec"),
                "clamped": bool(params.get("clamped")),
                "notice": notice,
                "params": params,
            },
        )

    @app.get("/api/activity/play/{playback_id}/file", include_in_schema=False)
    def activity_play_file(playback_id: str) -> FileResponse:
        try:
            row, target = activity.resolve_media(playback_id, "playback")
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        filename = _media_filename(row, f"{playback_id}.mp4")
        return FileResponse(
            target,
            media_type="video/mp4",
            headers={
                "Content-Disposition": f'inline; filename="{filename}"',
                "Accept-Ranges": "bytes",
            },
        )

    @app.get("/api/activity/play/{playback_id}/download")
    def activity_play_download(playback_id: str) -> FileResponse:
        try:
            row, target = activity.resolve_media(playback_id, "playback")
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        filename = _media_filename(row, f"{playback_id}.mp4")
        return FileResponse(
            target,
            media_type="video/mp4",
            filename=filename,
            headers={"Accept-Ranges": "bytes"},
        )

    @app.delete("/api/activity/play/{playback_id}")
    def activity_play_delete(playback_id: str) -> dict[str, Any]:
        try:
            return activity.delete_media(playback_id, "playback", reason="ended")
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/gb28181/channels/{channel_id}/download", status_code=202)
    def gb28181_download_start(
        channel_id: str,
        req: NvrDownloadRequest | None = Body(default=None),
    ) -> JSONResponse:
        payload = dump_model(req) if req is not None else {}
        try:
            task = activity.submit_download(channel_id, payload)
        except (MiBeeNvrNotConfiguredError, MiBeeNvrError, ValueError) as exc:
            raise_gb_error(exc)
        return JSONResponse(
            status_code=202,
            content={
                "task": _task_public(task),
                "task_id": task["id"],
                "status": task["status"],
                "max_download_sec": settings.download_max_sec,
                "max_download_mb": settings.download_max_mb,
                "params": task.get("params"),
            },
        )

    @app.get("/api/gb28181/downloads/{download_id}/file")
    def gb28181_download_file(
        download_id: str, request: Request
    ) -> FileResponse:
        try:
            row, target = activity.resolve_media(download_id, "download")
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        filename = _media_filename(row, f"{download_id}.mp4")
        # 完整下载（非 Range 分段）响应发送完成后立即清理本地临时文件；
        # Range/失败/取消场景由 TTL 清理线程或 DELETE 接口清理。
        background = None
        if request.method == "GET" and not request.headers.get("range"):
            background = BackgroundTask(
                activity.delete_media, download_id, "download", "download_completed"
            )
        return FileResponse(
            target,
            media_type="video/mp4",
            filename=filename,
            headers={"Accept-Ranges": "bytes"},
            background=background,
        )

    @app.delete("/api/gb28181/downloads/{download_id}")
    def gb28181_download_delete(download_id: str) -> dict[str, Any]:
        try:
            return activity.delete_media(download_id, "download", reason="cancelled")
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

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
