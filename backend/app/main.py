"""FastAPI 最小应用工厂（1A-2）：健康检查与项目 CRUD，统一错误模型与 request_id。"""
from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager, closing
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.config import APP_VERSION, CORE_SCHEMA_VERSION, AppConfig, load_config_from_env
from app.core.errors import DomainError
from app.core.logging import request_id_var, setup_logging
from app.schemas.api import ApiErrorPayload, ErrorDetailItem, ErrorResponse
from app.schemas.persistence import (
    CloseProjectResponse,
    CreateProjectRequest,
    CurrentProjectResponse,
    HealthResponse,
    OpenProjectRequest,
    OpenProjectResult,
    SaveProjectRequest,
    SaveProjectResult,
)
from app.schemas.management import ProjectInspectRequest, ProjectInspectResult, ProjectSnapshotStatusResponse
from app.db.connection import open_connection
from app.schemas.reliability import (
    AutosaveDraftRequest,
    BackupListResponse,
    BackupResult,
    ExportDraftCopyResult,
    HeartbeatRequest,
    OrphanResolveRequest,
    OrphanResolveResult,
    OrphanScanResponse,
    RecoveryDraftInfo,
    RecoveryDraftListResponse,
    RecoveryMergePreviewRequest,
    RecoveryMergePreviewResult,
    RestoreBackupRequest,
    RestoreBackupResult,
    SaveAsRequest,
    SaveAsResult,
    SessionStatusResponse,
    SessionTakeoverRequest,
)
from app.services.backup_service import create_backup, list_backups, restore_backup, save_as_project
from app.services.file_journal_service import resolve_orphan_file, scan_orphan_files
from app.services.project_service import ProjectService
from app.services.recovery_service import (
    discard_recovery_draft,
    export_recovery_draft_copy,
    list_recovery_candidates,
    preview_recovery_merge,
    session_heartbeat,
    takeover_session,
    write_autosave_draft,
)

_ERROR_STATUS_MAP: dict[str, int] = {
    "DB_NOT_FOUND": 404,
    "BACKUP_NOT_FOUND": 404,
    "RECOVERY_DRAFT_NOT_FOUND": 404,
    "SESSION_NOT_FOUND": 404,
    "FILE_OPERATION_NOT_FOUND": 404,
    "PROJECT_NOT_OPEN": 409,
    "PROJECT_ALREADY_OPEN": 409,
    "PROJECT_DIR_NOT_EMPTY": 409,
    "REVISION_CONFLICT": 409,
    "COMMAND_CONFLICT": 409,
    "UNSUPPORTED_PROJECT_VERSION": 409,
    "UNSUPPORTED_PROJECT_SCHEMA": 409,
    "PROJECT_MIGRATION_REQUIRED": 409,
    "FONT_NOT_IN_PROJECT": 409,
    "PROJECT_ID_MISMATCH": 409,
    "FONT_IN_USE": 409,
    "FONT_FILE_HASH_MISMATCH": 409,
    "FONT_NOT_FOUND": 404,
    "SYSTEM_FONT_NOT_FOUND": 404,
    "FONT_ASSET_MISSING": 404,
    "FONT_FILE_MISSING": 404,
    "SYSTEM_FONT_NO_FILE": 400,
    "FONT_FILE_TOO_LARGE": 413,
    "FONT_FILE_INVALID": 422,
    "FONT_EXTENSION_UNSUPPORTED": 422,
    "FONT_COLLECTION_IMPORT_UNSUPPORTED": 422,
    "FONT_FILENAME_INVALID": 422,
    "LICENSE_REVIEW_CONFIRMATION_REQUIRED": 422,
    "RESTORE_CONFIRMATION_REQUIRED": 409,
    "BACKUP_INTEGRITY_MISMATCH": 409,
    "BACKUP_INTEGRITY_FAILED": 409,
    "BACKUP_PROJECT_MISMATCH": 409,
    "RECOVERY_DRAFT_NOT_ACTIVE": 409,
    "SESSION_NOT_ACTIVE": 409,
    "FILE_OPERATION_INVALID_STATE": 409,
    "FILE_OPERATION_HASH_MISMATCH": 409,
    "ORPHAN_LEDGER_ENTRY_NOT_FOUND": 409,
    "ORPHAN_TARGET_NOT_RECOVERABLE": 409,
    "SAVE_AS_PATH_OVERLAP": 409,
    "PATH_ESCAPE_FORBIDDEN": 403,
    "PATH_TRAVERSAL_FORBIDDEN": 403,
    "ASSET_NOT_FOUND": 404,
    "ASSET_VERSION_NOT_FOUND": 404,
    "ASSET_FILE_MISSING": 404,
    "ASSET_IN_USE": 409,
    "ASSET_TYPE_MISMATCH": 409,
    "ASSET_SCHEMA_NOT_READY": 409,
    "ASSET_FILE_TOO_LARGE": 413,
    "IMAGE_FILE_INVALID": 422,
    "IMAGE_EXTENSION_UNSUPPORTED": 422,
    "IMAGE_FILENAME_INVALID": 422,
    "IMAGE_DIMENSIONS_TOO_LARGE": 422,
    "CHARACTER_NOT_FOUND": 404,
    "CHARACTER_VARIANT_EXISTS": 409,
    "CHARACTER_SCHEMA_NOT_READY": 409,
    "ASSET_TYPE_NOT_IMAGE": 422,
    "CHARACTER_IN_USE": 409,
    "SCENE_NOT_FOUND": 404,
    "SCENE_SCHEMA_NOT_READY": 409,
    "SCENE_NODE_REFERENCED_BY_TIMELINE": 409,
    "SCENE_NODE_REFERENCED_BY_SUBTITLE": 409,
    "FONT_REF_SOURCE_MISMATCH": 422,
    "SUBTITLE_TARGET_NOT_SUBTITLE": 422,
    "SCENE_ID_MISMATCH": 422,
    "SUBTITLE_OVERLAP_CONFLICT": 409,
    "SUBTITLE_SHIFT_SPAN_MODE_UNSUPPORTED": 422,
    "SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED": 422,
    "SUBTITLE_TRACK_NOT_FOUND": 404,
    "AUDIO_ANCHOR_UNRESOLVED": 409,
    "SRT_INVALID": 422,
    "TEXT_FONT_MISSING": 409,
    "TEXT_FONT_FILE_NOT_FOUND": 409,
    "TIMELINE_NOT_FOUND": 404,
    "TIMELINE_EVENT_KIND_UNSUPPORTED": 422,
    "TIMELINE_TARGET_NOT_FOUND": 422,
    "TIMELINE_TARGET_TYPE_MISMATCH": 422,
    "TIMELINE_OVERLAP_CONFLICT": 409,
    "UNSUPPORTED_EASING": 422,
    "ACTION_PRESET_EVENT_OUT_OF_RANGE": 422,
    "INVALID_ACTION_PRESET": 422,
    "INVALID_TIME_SPAN": 422,
    "INVALID_FRAME_RATE": 422,
    "EMPTY_ACTION_PRESET_SELECTION": 422,
    "UNALIGNED_FRAME_SPAN": 422,
    "ACTION_PRESET_NOT_FOUND": 404,
    "BUILTIN_PRESET_READONLY": 409,
    "EXPRESSION_COMPONENT_NOT_FOUND": 422,
    # 阶段 5 音频与模型接口预留状态码
    "AUDIO_EXTENSION_UNSUPPORTED": 422,
    "AUDIO_FORMAT_MISMATCH": 422,
    "AUDIO_FORMAT_UNSUPPORTED": 422,
    "AUDIO_FILE_CORRUPT": 422,
    "AUDIO_CLIP_RANGE_INVALID": 422,
    "AUDIO_CLIP_SAMPLE_RATE_MISMATCH": 422,
    "AUDIO_CLIP_DURATION_MISMATCH": 422,
    "AUDIO_CLIP_OVERLAP_CONFLICT": 409,
    "AUDIO_CLIP_IN_USE": 409,
    "AUDIO_TRACK_NOT_FOUND": 404,
    "AUDIO_TRACK_SCHEMA_NOT_READY": 409,
    "MODEL_FEATURE_NOT_CONFIGURED": 503,
    "MODEL_NOT_ENABLED": 503,
    "DSL_SCHEMA_INVALID": 422,
    "DSL_TIME_INVALID": 422,
    "DSL_LIMIT_EXCEEDED": 422,
    "DSL_SCRIPT_INVALID": 422,
    "TIME_PRECISION_OVERFLOW": 422,
    "TIME_NEGATIVE": 422,
    "DSL_DOCUMENT_INVALID": 422,
    "DSL_TARGET_AMBIGUOUS": 422,
    "DSL_DUPLICATE_EVENT_ID": 422,
    "DSL_FIELD_CONFLICT": 422,
    "TIME_INVALID_DECIMAL": 422,
    "AI_DSL_UNPARSEABLE": 422,
    "AI_PROPOSAL_INTEGRITY_MISMATCH": 422,
    "AI_PROPOSAL_EVENT_MISMATCH": 422,
    "AI_GENERATION_NOT_FOUND": 404,
    "MODEL_DEVICE_UNAVAILABLE": 422,
    "MODEL_SECRET_STORE_UNSUPPORTED": 422,
    "MODEL_SECRET_ENCRYPT_FAILED": 500,
    "MODEL_SECRET_DECRYPT_FAILED": 500,
    "MODEL_SECRET_STORE_CORRUPT": 500,
    "MODEL_PROFILE_UNKNOWN": 404,
    "MODEL_CAPABILITY_MISMATCH": 422,
    "MODEL_PLUGIN_MISMATCH": 422,
    "MODEL_API_KEY_INVALID": 422,
    "MODEL_OUTPUT_INVALID": 502,
    # 阶段 7：视频制作 / 分镜 / FFmpeg 自检 / 导出任务与生命周期保护
    "STORYBOARD_REVISION_CONFLICT": 409,
    "EXPORT_JOB_RUNNING": 409,
    "EXPORT_NOT_RUNNING": 409,
    "STORYBOARD_SHOT_INVALID": 422,
    "STORYBOARD_FADE_INVALID": 422,
    "FFMPEG_PATH_INVALID": 422,
    "FFMPEG_UNAVAILABLE": 422,
    "FFMPEG_AAC_MISSING": 422,
    "EXPORT_MP3_DECODER_MISSING": 422,
    "EXPORT_PREFLIGHT_FAILED": 422,
    "EXPORT_OUTPUT_EXISTS": 422,
    "EXPORT_DIR_FORBIDDEN": 422,
    "EXPORT_FILENAME_INVALID": 422,
    "EXPORT_DIMENSIONS_INVALID": 422,
    "EXPORT_FONT_MISSING": 422,
    "EXPORT_ANCHOR_UNRESOLVED": 422,
    "EXPORT_ASSET_FILE_MISSING": 422,
    "EXPORT_IMAGE_DECODE_FAILED": 422,
    "DB_VERSION_UNSUPPORTED": 422,
    "EXPORT_JOB_NOT_FOUND": 404,
    "EXPORT_ENCODE_FAILED": 500,
}


def _detail_value(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


def _domain_error_response(err: DomainError, request_id: str | None) -> JSONResponse:
    status_code = _ERROR_STATUS_MAP.get(err.code, 400 if err.category != "database" else 500)
    details = [ErrorDetailItem(key=str(k), value=_detail_value(v)[:1000]) for k, v in err.details.items()]
    payload = ErrorResponse(
        error=ApiErrorPayload(
            code=err.code,
            category=err.category,
            message=err.message,
            source=err.source,
            suggestion=err.suggestion,
            request_id=request_id,
            details=details,
        )
    )
    return JSONResponse(status_code=status_code, content=payload.model_dump(mode="json"))


def create_app(config: AppConfig | None = None, project_service: ProjectService | None = None) -> FastAPI:
    cfg = config or load_config_from_env()
    service = project_service or ProjectService(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 仅在服务实际启动时创建运行目录；测试传入 tmp_path 下的 DVDS_HOME，绝不触碰真实用户目录
        cfg.ensure_runtime_dirs()
        setup_logging(cfg.home_path / "logs", level=cfg.log_level)
        yield
        try:
            service.close_project()
        except Exception:
            logging.getLogger("dvds").exception("关闭应用时关闭项目出现异常")

    app = FastAPI(title="2dvds API", version=APP_VERSION, lifespan=lifespan)
    app.state.project_service = service
    app.state.config = cfg
    logger = logging.getLogger("dvds")

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        incoming = request.headers.get("X-Request-ID", "")
        req_id = incoming if (8 <= len(incoming) <= 64 and incoming.isalnum()) else uuid.uuid4().hex
        token = request_id_var.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_var.reset(token)

    @app.exception_handler(DomainError)
    async def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        req_id = request.headers.get("X-Request-ID") or request_id_var.get()
        return _domain_error_response(exc, req_id)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        req_id = request.headers.get("X-Request-ID") or request_id_var.get()
        items = [
            ErrorDetailItem(
                key=".".join(str(p) for p in e.get("loc", ())),
                value=str(e.get("msg", "字段校验失败"))[:500],
            )
            for e in exc.errors()[:20]
        ]
        payload = ErrorResponse(
            error=ApiErrorPayload(
                code="REQUEST_VALIDATION_ERROR",
                category="validation",
                message="请求参数校验未通过",
                source="api_validation",
                suggestion="请根据 details 字段检查请求体类型、范围及多余字段",
                request_id=req_id,
                details=items,
            )
        )
        return JSONResponse(status_code=422, content=payload.model_dump(mode="json"))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = request.headers.get("X-Request-ID") or request_id_var.get()
        logger.error("未处理的服务器异常：%s", type(exc).__name__, extra={"request_id": req_id}, exc_info=True)
        payload = ErrorResponse(
            error=ApiErrorPayload(
                code="INTERNAL_ERROR",
                category="internal",
                message="服务器内部处理异常，事务已回滚或未执行写入",
                source="api_internal",
                suggestion="请根据 request_id 查询后端日志定位问题",
                request_id=req_id,
                details=[],
            )
        )
        return JSONResponse(status_code=500, content=payload.model_dump(mode="json"))

    @app.get("/api/v1/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(status="ok", app_version=APP_VERSION, core_schema_version=CORE_SCHEMA_VERSION)

    @app.post("/api/v1/projects", response_model=OpenProjectResult)
    def create_project(req: CreateProjectRequest) -> OpenProjectResult:
        return service.create_project(req)

    @app.post("/api/v1/projects/open", response_model=OpenProjectResult)
    def open_project(req: OpenProjectRequest) -> OpenProjectResult:
        return service.open_project(req.directory, allow_migration=req.confirm_migration)

    @app.post("/api/v1/projects/inspect", response_model=ProjectInspectResult)
    def inspect_project(req: ProjectInspectRequest) -> ProjectInspectResult:
        return service.inspect_project(req.directory)

    @app.get("/api/v1/projects/current", response_model=CurrentProjectResponse)
    def get_current_project() -> CurrentProjectResponse:
        return service.get_current()

    @app.put("/api/v1/projects/current", response_model=SaveProjectResult)
    def save_project(req: SaveProjectRequest) -> SaveProjectResult:
        return service.save_project(req)

    @app.post("/api/v1/projects/close", response_model=CloseProjectResponse)
    def close_project() -> CloseProjectResponse:
        # 阶段 7 生命周期保护：存在运行中/排队中导出任务时拒绝关闭项目（409 EXPORT_JOB_RUNNING）
        from app.services import export_runner

        if service.get_current().project is not None:
            try:
                export_runner.recover_interrupted_jobs(service)
                lst = export_runner.list_export_jobs(service, limit=5, recover_stale=False)
                active_jobs = [j for j in lst.items if j.status in ("pending", "running")]
            except DomainError:
                active_jobs = []
            if active_jobs or export_runner.has_running_export_for_project(service):
                raise DomainError(
                    "EXPORT_JOB_RUNNING",
                    "当前项目有正在运行的导出任务，请先在「视频制作 → 导出」取消或等待导出完成后再关闭项目",
                    category="conflict",
                    source="main.close_project",
                )
        return service.close_project()

    def _read_snapshot_status() -> ProjectSnapshotStatusResponse:
        _, db_path = service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            entity, _ = service._read_entity_locked(conn)
            row = conn.execute(
                "SELECT status, revision, content_sha256, updated_at FROM json_snapshots WHERE object_type='project' AND object_id=?",
                (entity.id,),
            ).fetchone()
        return ProjectSnapshotStatusResponse(
            status=row["status"] if row else "pending_export",
            revision=int(row["revision"]) if row else 0,
            expected_revision=entity.revision,
            content_sha256=row["content_sha256"] if row else None,
            updated_at=row["updated_at"] if row else None,
        )

    @app.post("/api/v1/projects/snapshot/retry", response_model=ProjectSnapshotStatusResponse)
    def api_retry_snapshot() -> ProjectSnapshotStatusResponse:
        service.sync_snapshot_now()
        return _read_snapshot_status()

    @app.get("/api/v1/projects/snapshot/status", response_model=ProjectSnapshotStatusResponse)
    def api_snapshot_status() -> ProjectSnapshotStatusResponse:
        return _read_snapshot_status()

    @app.post("/api/v1/projects/backup", response_model=BackupResult)
    def api_create_backup() -> BackupResult:
        return create_backup(service)

    @app.get("/api/v1/projects/backups", response_model=BackupListResponse)
    def api_list_backups() -> BackupListResponse:
        return list_backups(service)

    @app.post("/api/v1/projects/restore", response_model=RestoreBackupResult)
    def api_restore_backup(req: RestoreBackupRequest) -> RestoreBackupResult:
        return restore_backup(service, req)

    @app.post("/api/v1/projects/save-as", response_model=SaveAsResult)
    def api_save_as(req: SaveAsRequest) -> SaveAsResult:
        return save_as_project(service, req)

    @app.post("/api/v1/projects/autosave", response_model=RecoveryDraftInfo)
    def api_autosave(req: AutosaveDraftRequest) -> RecoveryDraftInfo:
        return write_autosave_draft(service, req)

    @app.get("/api/v1/projects/recovery/drafts", response_model=RecoveryDraftListResponse)
    def api_recovery_drafts(include_superseded: bool = False) -> RecoveryDraftListResponse:
        return list_recovery_candidates(service, include_superseded=include_superseded)

    @app.post("/api/v1/projects/recovery/drafts/{snapshot_id}/preview", response_model=RecoveryMergePreviewResult)
    def api_recovery_preview(snapshot_id: str, req: RecoveryMergePreviewRequest) -> RecoveryMergePreviewResult:
        return preview_recovery_merge(service, snapshot_id, req)

    @app.post("/api/v1/projects/recovery/drafts/{snapshot_id}/export", response_model=ExportDraftCopyResult)
    def api_recovery_export(snapshot_id: str) -> ExportDraftCopyResult:
        return export_recovery_draft_copy(service, snapshot_id)

    @app.post("/api/v1/projects/recovery/drafts/{snapshot_id}/discard", response_model=RecoveryDraftInfo)
    def api_recovery_discard(snapshot_id: str) -> RecoveryDraftInfo:
        return discard_recovery_draft(service, snapshot_id)

    @app.post("/api/v1/sessions/heartbeat", response_model=SessionStatusResponse)
    def api_heartbeat(req: HeartbeatRequest) -> SessionStatusResponse:
        return session_heartbeat(service, req)

    @app.post("/api/v1/sessions/takeover", response_model=SessionStatusResponse)
    def api_takeover(req: SessionTakeoverRequest) -> SessionStatusResponse:
        return takeover_session(service, req)

    @app.post("/api/v1/files/scan-orphans", response_model=OrphanScanResponse)
    def api_scan_orphans() -> OrphanScanResponse:
        return scan_orphan_files(service)

    @app.post("/api/v1/files/resolve-orphan", response_model=OrphanResolveResult)
    def api_resolve_orphan(req: OrphanResolveRequest) -> OrphanResolveResult:
        return resolve_orphan_file(service, req)

    from app.api.v1 import audio as audio_routes
    from app.api.v1 import audio_adapters as audio_adapter_routes
    from app.api.v1 import assets as assets_routes
    from app.api.v1 import characters as characters_routes
    from app.api.v1 import fonts as fonts_routes
    from app.api.v1 import motion as motion_routes
    from app.api.v1 import model_adapters as model_adapter_routes
    from app.api.v1 import ai_timeline as ai_timeline_routes
    from app.api.v1 import scenes as scenes_routes
    from app.api.v1 import subtitles as subtitles_routes
    from app.api.v1 import system as system_routes
    from app.api.v1 import text as text_routes
    from app.api.v1 import video_export as video_export_routes

    app.include_router(video_export_routes.router)
    app.include_router(fonts_routes.router)
    app.include_router(system_routes.router)
    app.include_router(assets_routes.router)
    app.include_router(audio_routes.router)
    app.include_router(audio_adapter_routes.router)
    app.include_router(model_adapter_routes.router)
    app.include_router(ai_timeline_routes.router)
    app.include_router(characters_routes.router)
    app.include_router(scenes_routes.router)
    app.include_router(motion_routes.router)
    app.include_router(text_routes.router)
    app.include_router(subtitles_routes.router)

    # 1B 单端口生产部署：若前端已 npm run build 生成 frontend/dist，则由同一 Uvicorn 进程同时服务静态文件与 /api
    # 仅在 dist 目录已存在时挂载（绝不 mkdir、绝不产生文件系统副作用）；未打包 dist 时后端仍纯 API 模式独立可用
    import os
    from pathlib import Path

    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    default_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    dist_dir = Path(os.environ.get("DVDS_FRONTEND_DIST", str(default_dist))).resolve()
    index_html = dist_dir / "index.html"
    if dist_dir.is_dir() and index_html.is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend_assets")

        @app.get("/{full_path:path}")
        def serve_spa_or_file(full_path: str) -> Any:
            # 未匹配的 API 路径必须返回 JSON 404，绝不能返回 index.html 造成假成功
            if full_path.startswith("api/") or full_path == "api" or full_path.startswith("openapi.json"):
                return JSONResponse(
                    status_code=404,
                    content={
                        "error": {
                            "code": "API_NOT_FOUND",
                            "category": "not_found",
                            "message": f"接口不存在：/{full_path}",
                            "source": "http",
                            "suggestion": None,
                            "request_id": request_id_var.get() if "request_id_var" in globals() else None,
                            "details": [],
                        }
                    },
                )
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_relative_to(dist_dir) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_html)

    return app


app = create_app()
