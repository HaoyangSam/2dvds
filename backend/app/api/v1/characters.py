"""阶段 2 角色装配 REST API（列表/详情/创建/保存/LOD 派生/删除/快照状态与重试/IR 预览）。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.core.errors import DomainError
from app.renderers.ir import RenderSceneSnapshot
from app.schemas.character import (
    CharacterDefinition,
    CharacterDeleteResult,
    CharacterPage,
    CharacterPreviewRequest,
    CharacterSnapshotStatusResponse,
    CreateCharacterRequest,
    DeriveLodRequest,
    SaveCharacterRequest,
    SaveCharacterResult,
)
from app.services import character_service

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
            source="api.characters",
        )


@router.get("/api/v1/projects/{project_id}/characters", response_model=CharacterPage)
def api_list_characters(
    request: Request,
    project_id: str,
    family_id: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=200),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> CharacterPage:
    _assert_project_id(request, project_id)
    return character_service.list_characters(_service(request), family_id=family_id, q=q, offset=offset, limit=limit)


@router.post("/api/v1/projects/{project_id}/characters", response_model=SaveCharacterResult)
def api_create_character(request: Request, project_id: str, req: CreateCharacterRequest) -> SaveCharacterResult:
    _assert_project_id(request, project_id)
    return character_service.create_character(_service(request), req)


@router.get("/api/v1/projects/{project_id}/characters/snapshots/status", response_model=list[CharacterSnapshotStatusResponse])
def api_list_character_snapshots_status(request: Request, project_id: str) -> list[CharacterSnapshotStatusResponse]:
    _assert_project_id(request, project_id)
    return character_service.list_character_snapshot_statuses(_service(request))


@router.post("/api/v1/projects/{project_id}/characters/preview-ir", response_model=RenderSceneSnapshot)
def api_preview_ir_draft(request: Request, project_id: str, req: CharacterPreviewRequest) -> RenderSceneSnapshot:
    _assert_project_id(request, project_id)
    return character_service.preview_ir_from_draft(_service(request), req)


@router.get("/api/v1/projects/{project_id}/characters/{character_id}", response_model=CharacterDefinition)
def api_get_character(request: Request, project_id: str, character_id: str) -> CharacterDefinition:
    _assert_project_id(request, project_id)
    return character_service.get_character(_service(request), character_id)


@router.post("/api/v1/projects/{project_id}/characters/{character_id}/save", response_model=SaveCharacterResult)
def api_save_character(request: Request, project_id: str, character_id: str, req: SaveCharacterRequest) -> SaveCharacterResult:
    _assert_project_id(request, project_id)
    return character_service.save_character(_service(request), character_id, req)


@router.post("/api/v1/projects/{project_id}/characters/{character_id}/derive-lod", response_model=SaveCharacterResult)
def api_derive_lod(request: Request, project_id: str, character_id: str, req: DeriveLodRequest) -> SaveCharacterResult:
    _assert_project_id(request, project_id)
    return character_service.derive_lod_variant(_service(request), character_id, req)


@router.delete("/api/v1/projects/{project_id}/characters/{character_id}", response_model=CharacterDeleteResult)
def api_delete_character(request: Request, project_id: str, character_id: str) -> CharacterDeleteResult:
    _assert_project_id(request, project_id)
    return character_service.delete_character(_service(request), character_id)


@router.get("/api/v1/projects/{project_id}/characters/{character_id}/preview-ir", response_model=RenderSceneSnapshot)
def api_preview_ir_saved(
    request: Request,
    project_id: str,
    character_id: str,
    time_us: int = Query(default=0, ge=0),
    seed: int = 0,
) -> RenderSceneSnapshot:
    _assert_project_id(request, project_id)
    return character_service.preview_ir_saved(_service(request), character_id, time_us=time_us, seed=seed)


@router.get("/api/v1/projects/{project_id}/characters/{character_id}/snapshot-status", response_model=CharacterSnapshotStatusResponse)
def api_get_character_snapshot_status(request: Request, project_id: str, character_id: str) -> CharacterSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return character_service.get_character_snapshot_status(_service(request), character_id)


@router.post("/api/v1/projects/{project_id}/characters/{character_id}/snapshot-retry", response_model=SaveCharacterResult)
def api_retry_character_snapshot(request: Request, project_id: str, character_id: str) -> SaveCharacterResult:
    _assert_project_id(request, project_id)
    return character_service.retry_character_snapshot(_service(request), character_id)
