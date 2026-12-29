"""FastAPI 最小应用工厂（1A-2）：健康检查与项目 CRUD，统一错误模型与 request_id。"""
from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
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
from app.schemas.management import ProjectInspectRequest, ProjectInspectResult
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
        return service.close_project()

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

    from app.api.v1 import fonts as fonts_routes
    from app.api.v1 import system as system_routes

    app.include_router(fonts_routes.router)
    app.include_router(system_routes.router)

    return app


app = create_app()
