"""阶段 4 字幕轨 REST API：独立 revision 乐观锁、快照重试、联动平移、SRT 导入预览与导出。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.errors import DomainError
from app.schemas.subtitle import (
    SaveSubtitleTrackRequest,
    SaveSubtitleTrackResult,
    SrtExportRequest,
    SrtParseRequest,
    SrtParseResponse,
    SubtitleShiftRequest,
    SubtitleShiftResult,
    SubtitleTrackSnapshotStatusResponse,
    SubtitleTrackView,
)
from app.services import subtitle_service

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
            source="api.subtitles",
        )


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles", response_model=SubtitleTrackView)
def api_get_subtitles(request: Request, project_id: str, scene_id: str) -> SubtitleTrackView:
    _assert_project_id(request, project_id)
    return subtitle_service.get_subtitle_track(_service(request), scene_id)


@router.put("/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles", response_model=SaveSubtitleTrackResult)
def api_save_subtitles(request: Request, project_id: str, scene_id: str, body: SaveSubtitleTrackRequest) -> SaveSubtitleTrackResult:
    _assert_project_id(request, project_id)
    return subtitle_service.save_subtitle_track(_service(request), scene_id, body)


@router.get(
    "/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles/snapshot-status",
    response_model=SubtitleTrackSnapshotStatusResponse,
)
def api_subtitle_snapshot_status(request: Request, project_id: str, scene_id: str) -> SubtitleTrackSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return subtitle_service.get_subtitle_snapshot_status(_service(request), scene_id)


@router.post(
    "/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles/snapshot-retry",
    response_model=SubtitleTrackSnapshotStatusResponse,
)
def api_subtitle_snapshot_retry(request: Request, project_id: str, scene_id: str) -> SubtitleTrackSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return subtitle_service.retry_subtitle_snapshot(_service(request), scene_id)


@router.post(
    "/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles/shift",
    response_model=SubtitleShiftResult,
)
def api_subtitle_shift(request: Request, project_id: str, scene_id: str, body: SubtitleShiftRequest) -> SubtitleShiftResult:
    _assert_project_id(request, project_id)
    return subtitle_service.shift_subtitle_track(_service(request), scene_id, body)


@router.post(
    "/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles/parse-srt",
    response_model=SrtParseResponse,
)
def api_subtitle_parse_srt(request: Request, project_id: str, scene_id: str, body: SrtParseRequest) -> SrtParseResponse:
    _assert_project_id(request, project_id)
    return subtitle_service.parse_srt_text(body.srt_text)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/subtitles/export-srt")
def api_subtitle_export_srt(request: Request, project_id: str, scene_id: str, body: SrtExportRequest | None = None) -> Response:
    _assert_project_id(request, project_id)
    amap = {it.audio_clip_instance_id: int(it.start_us) for it in (body.audio_anchor_starts_us if body else [])}
    srt_text = subtitle_service.export_subtitle_track_srt(_service(request), scene_id, audio_anchor_starts_us=amap)
    return Response(
        content=srt_text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{scene_id}.srt"',
            "Cache-Control": "no-store",
        },
    )
