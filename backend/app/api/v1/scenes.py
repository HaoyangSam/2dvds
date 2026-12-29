"""阶段 3 场景定义 REST API（列表/详情/创建/保存/删除/快照状态与重试/IR 预览）。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.core.errors import DomainError
from app.renderers.ir import RenderSceneSnapshot
from app.schemas.scene import (
    CreateSceneRequest,
    SceneDefinition,
    SceneDeleteResult,
    ScenePage,
    SceneSnapshotStatusResponse,
    SaveSceneRequest,
    SaveSceneResult,
)
from app.schemas.motion import SceneTimelinePreviewRequest, SceneTimelineSnapshotStatusResponse
from app.services import scene_service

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
            source="api.scenes",
        )


@router.get("/api/v1/projects/{project_id}/scenes", response_model=ScenePage)
def api_list_scenes(
    request: Request,
    project_id: str,
    q: str | None = Query(default=None, max_length=200),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> ScenePage:
    _assert_project_id(request, project_id)
    return scene_service.list_scenes(_service(request), q=q, offset=offset, limit=limit)


@router.post("/api/v1/projects/{project_id}/scenes", response_model=SaveSceneResult)
def api_create_scene(request: Request, project_id: str, req: CreateSceneRequest) -> SaveSceneResult:
    _assert_project_id(request, project_id)
    return scene_service.create_scene(_service(request), req)


@router.get("/api/v1/projects/{project_id}/scenes/snapshots/status", response_model=list[SceneSnapshotStatusResponse])
def api_list_scene_snapshots_status(request: Request, project_id: str) -> list[SceneSnapshotStatusResponse]:
    _assert_project_id(request, project_id)
    return scene_service.list_scene_snapshot_statuses(_service(request))


@router.post("/api/v1/projects/{project_id}/scenes/preview-ir", response_model=RenderSceneSnapshot)
def api_preview_ir_draft(request: Request, project_id: str, req: SceneTimelinePreviewRequest) -> RenderSceneSnapshot:
    _assert_project_id(request, project_id)
    return scene_service.preview_ir_draft(_service(request), req)


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}", response_model=SceneDefinition)
def api_get_scene(request: Request, project_id: str, scene_id: str) -> SceneDefinition:
    _assert_project_id(request, project_id)
    return scene_service.get_scene(_service(request), scene_id)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/save", response_model=SaveSceneResult)
def api_save_scene(request: Request, project_id: str, scene_id: str, req: SaveSceneRequest) -> SaveSceneResult:
    _assert_project_id(request, project_id)
    return scene_service.save_scene(_service(request), scene_id, req)


@router.delete("/api/v1/projects/{project_id}/scenes/{scene_id}", response_model=SceneDeleteResult)
def api_delete_scene(request: Request, project_id: str, scene_id: str) -> SceneDeleteResult:
    _assert_project_id(request, project_id)
    return scene_service.delete_scene(_service(request), scene_id)


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/preview-ir", response_model=RenderSceneSnapshot)
def api_preview_ir_saved(
    request: Request,
    project_id: str,
    scene_id: str,
    time_us: int = Query(default=0, ge=0),
    frame_index: int | None = Query(default=None, ge=0),
    seed: int = 0,
) -> RenderSceneSnapshot:
    _assert_project_id(request, project_id)
    return scene_service.preview_ir_saved(_service(request), scene_id, time_us=time_us, frame_index=frame_index, seed=seed)


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/snapshot-status", response_model=SceneSnapshotStatusResponse)
def api_get_scene_snapshot_status(request: Request, project_id: str, scene_id: str) -> SceneSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return scene_service.get_scene_snapshot_status(_service(request), scene_id)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/snapshot-retry", response_model=SaveSceneResult)
def api_retry_scene_snapshot(request: Request, project_id: str, scene_id: str) -> SaveSceneResult:
    _assert_project_id(request, project_id)
    return scene_service.retry_scene_snapshot(_service(request), scene_id)


@router.get(
    "/api/v1/projects/{project_id}/scenes/{scene_id}/timeline/snapshot-status",
    response_model=SceneTimelineSnapshotStatusResponse,
)
def api_get_timeline_snapshot_status(request: Request, project_id: str, scene_id: str) -> SceneTimelineSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return scene_service.get_timeline_snapshot_status(_service(request), scene_id)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/timeline/snapshot-retry", response_model=SaveSceneResult)
def api_retry_timeline_snapshot(request: Request, project_id: str, scene_id: str) -> SaveSceneResult:
    _assert_project_id(request, project_id)
    return scene_service.retry_timeline_snapshot(_service(request), scene_id)
