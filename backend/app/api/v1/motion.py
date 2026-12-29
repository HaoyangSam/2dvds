"""阶段 3-T3 动作与表情 REST API（场景时间轴、角色表情映射、内置与自定义动作模板）。"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.core.errors import DomainError
from app.schemas.motion import (
    ActionPreset,
    ActionPresetDeleteResult,
    ActionPresetListResponse,
    CreateActionPresetRequest,
    ExpressionMapView,
    SaveActionPresetRequest,
    SaveExpressionMapRequest,
    SaveSceneTimelineRequest,
    SaveSceneTimelineResult,
    SceneTimelineView,
)
from app.services import motion_service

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
            source="api.motion",
        )


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/timeline", response_model=SceneTimelineView)
def api_get_scene_timeline(request: Request, project_id: str, scene_id: str) -> SceneTimelineView:
    _assert_project_id(request, project_id)
    return motion_service.get_scene_timeline(_service(request), scene_id)


@router.put("/api/v1/projects/{project_id}/scenes/{scene_id}/timeline", response_model=SaveSceneTimelineResult)
def api_save_scene_timeline(request: Request, project_id: str, scene_id: str, req: SaveSceneTimelineRequest) -> SaveSceneTimelineResult:
    _assert_project_id(request, project_id)
    return motion_service.save_scene_timeline(_service(request), scene_id, req)


@router.get("/api/v1/projects/{project_id}/characters/{character_id}/expression-map", response_model=ExpressionMapView)
def api_get_expression_map(request: Request, project_id: str, character_id: str) -> ExpressionMapView:
    _assert_project_id(request, project_id)
    return motion_service.get_expression_map(_service(request), character_id)


@router.put("/api/v1/projects/{project_id}/characters/{character_id}/expression-map", response_model=ExpressionMapView)
def api_save_expression_map(request: Request, project_id: str, character_id: str, req: SaveExpressionMapRequest) -> ExpressionMapView:
    _assert_project_id(request, project_id)
    return motion_service.save_expression_map(_service(request), character_id, req)


@router.get("/api/v1/projects/{project_id}/action-presets", response_model=ActionPresetListResponse)
def api_list_action_presets(request: Request, project_id: str) -> ActionPresetListResponse:
    _assert_project_id(request, project_id)
    return motion_service.list_action_presets(_service(request))


@router.post("/api/v1/projects/{project_id}/action-presets", response_model=ActionPreset)
def api_create_action_preset(request: Request, project_id: str, req: CreateActionPresetRequest) -> ActionPreset:
    _assert_project_id(request, project_id)
    return motion_service.create_action_preset(_service(request), req)


@router.get("/api/v1/projects/{project_id}/action-presets/{action_id}", response_model=ActionPreset)
def api_get_action_preset(request: Request, project_id: str, action_id: str) -> ActionPreset:
    _assert_project_id(request, project_id)
    return motion_service.get_action_preset(_service(request), action_id)


@router.put("/api/v1/projects/{project_id}/action-presets/{action_id}", response_model=ActionPreset)
def api_save_action_preset(request: Request, project_id: str, action_id: str, req: SaveActionPresetRequest) -> ActionPreset:
    _assert_project_id(request, project_id)
    return motion_service.save_action_preset(_service(request), action_id, req)


@router.delete("/api/v1/projects/{project_id}/action-presets/{action_id}", response_model=ActionPresetDeleteResult)
def api_delete_action_preset(request: Request, project_id: str, action_id: str) -> ActionPresetDeleteResult:
    _assert_project_id(request, project_id)
    return motion_service.delete_action_preset(_service(request), action_id)
