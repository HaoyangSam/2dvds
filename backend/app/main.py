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
from app.services.project_service import ProjectService

_ERROR_STATUS_MAP: dict[str, int] = {
    "DB_NOT_FOUND": 404,
    "PROJECT_NOT_OPEN": 409,
    "PROJECT_ALREADY_OPEN": 409,
    "PROJECT_DIR_NOT_EMPTY": 409,
    "REVISION_CONFLICT": 409,
    "COMMAND_CONFLICT": 409,
    "UNSUPPORTED_PROJECT_VERSION": 409,
    "UNSUPPORTED_PROJECT_SCHEMA": 409,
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
        return service.open_project(req.directory)

    @app.get("/api/v1/projects/current", response_model=CurrentProjectResponse)
    def get_current_project() -> CurrentProjectResponse:
        return service.get_current()

    @app.put("/api/v1/projects/current", response_model=SaveProjectResult)
    def save_project(req: SaveProjectRequest) -> SaveProjectResult:
        return service.save_project(req)

    @app.post("/api/v1/projects/close", response_model=CloseProjectResponse)
    def close_project() -> CloseProjectResponse:
        return service.close_project()

    return app


app = create_app()
