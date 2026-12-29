"""阶段 4 文字排版测量、后端真实字体 PNG 样张与导出前预检 REST API。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.errors import DomainError
from app.schemas.text import (
    TextLayoutBatchRequest,
    TextNodeLayoutBatchResponse,
    TextRenderPreviewRequest,
)
from app.schemas.text_api import TextPreflightReport, TextPreflightRequest
from app.services import text_render_service

router = APIRouter()


def _service(request: Request):
    return request.app.state.project_service


def _assert_project_id(request: Request, project_id: str) -> None:
    cur = _service(request).get_current()
    if cur.project.id != project_id:
        raise DomainError(
            "PROJECT_ID_MISMATCH",
            f"请求 project_id={project_id} 与当前打开项目 {cur.project.id} 不一致",
            category="conflict",
            source="api.text",
        )


@router.post("/api/v1/projects/{project_id}/text-layout/batch", response_model=TextNodeLayoutBatchResponse)
def api_text_layout_batch(request: Request, project_id: str, body: TextLayoutBatchRequest) -> TextNodeLayoutBatchResponse:
    _assert_project_id(request, project_id)
    return text_render_service.layout_batch(_service(request), body)


@router.post("/api/v1/projects/{project_id}/text-render/preview-png")
def api_text_render_preview_png(request: Request, project_id: str, body: TextRenderPreviewRequest) -> Response:
    _assert_project_id(request, project_id)
    png, font_status, line_count = text_render_service.render_preview_png(_service(request), body)
    return Response(
        content=png,
        media_type="image/png",
        headers={
            "X-Font-Status": font_status,
            "X-Text-Layout-Lines": str(line_count),
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/api/v1/projects/{project_id}/scenes/{scene_id}/text-preflight",
    response_model=TextPreflightReport,
)
def api_text_preflight(
    request: Request, project_id: str, scene_id: str, body: TextPreflightRequest
) -> TextPreflightReport:
    _assert_project_id(request, project_id)
    return text_render_service.run_text_preflight(_service(request), scene_id, body)
