"""阶段 6-T2/T3 时间轴 AI 提案、外部 DSL 编译纯预览与生成记录查询/核验 API。"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.v1.motion import _assert_project_id, _service
from app.schemas.dsl import CompileDslRequest, DslPreviewResponse
from app.schemas.model_adapter import (
    AiGenerationRecordListResponse,
    AiGenerationVerifyResult,
    AiTimelineProposalRequest,
    AiTimelineProposalResponse,
)
from app.services import ai_timeline_service

router = APIRouter()


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/ai-timeline/propose", response_model=AiTimelineProposalResponse)
def api_ai_timeline_propose(request: Request, project_id: str, scene_id: str, body: AiTimelineProposalRequest) -> AiTimelineProposalResponse:
    service = _service(request)
    _assert_project_id(request, project_id)
    return ai_timeline_service.propose_ai_timeline(service, scene_id, body)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/dsl/compile", response_model=DslPreviewResponse)
def api_scene_dsl_compile_preview(request: Request, project_id: str, scene_id: str, body: CompileDslRequest) -> DslPreviewResponse:
    service = _service(request)
    _assert_project_id(request, project_id)
    return ai_timeline_service.compile_scene_dsl_preview(service, scene_id, body)


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/ai-generations", response_model=AiGenerationRecordListResponse)
def api_list_ai_generations(request: Request, project_id: str, scene_id: str, limit: int = 50, offset: int = 0) -> AiGenerationRecordListResponse:
    service = _service(request)
    _assert_project_id(request, project_id)
    return ai_timeline_service.list_ai_generations(service, scene_id, limit=limit, offset=offset)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/ai-generations/{record_id}/verify", response_model=AiGenerationVerifyResult)
def api_verify_ai_generation(request: Request, project_id: str, scene_id: str, record_id: str) -> AiGenerationVerifyResult:
    service = _service(request)
    _assert_project_id(request, project_id)
    return ai_timeline_service.verify_ai_generation(service, scene_id, record_id)
