"""阶段 5 音频素材与场景音频轨 REST API。"""
from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, UploadFile

from app.core.errors import DomainError
from app.schemas.asset_library import AssetImportResult
from app.schemas.audio import (
    AudioMetaView,
    AudioTrackSnapshotStatusResponse,
    AudioTrackView,
    SaveAudioTrackRequest,
    SaveAudioTrackResult,
)
from app.services import audio_service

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
            source="api.audio",
        )


def _parse_tags_form(raw: str) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


@router.post("/api/v1/projects/{project_id}/assets/import-audio", response_model=AssetImportResult)
def api_import_audio_asset(
    request: Request,
    project_id: str,
    file: UploadFile = File(...),
    tags: str = Form(default="", max_length=2000),
) -> AssetImportResult:
    _assert_project_id(request, project_id)
    return audio_service.import_audio_upload(
        _service(request), filename=file.filename, file_obj=file.file, tags=_parse_tags_form(tags)
    )


@router.get("/api/v1/projects/{project_id}/assets/{asset_id}/audio-meta", response_model=AudioMetaView)
def api_get_audio_meta(
    request: Request,
    project_id: str,
    asset_id: str,
    asset_revision: int | None = Query(default=None, ge=1),
    waveform_buckets: int = Query(default=128, ge=1, le=4096),
) -> AudioMetaView:
    _assert_project_id(request, project_id)
    return audio_service.get_audio_meta(
        _service(request), asset_id, asset_revision=asset_revision, waveform_buckets=waveform_buckets
    )


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/audio-track", response_model=AudioTrackView)
def api_get_audio_track(request: Request, project_id: str, scene_id: str) -> AudioTrackView:
    _assert_project_id(request, project_id)
    return audio_service.get_audio_track(_service(request), scene_id)


@router.put("/api/v1/projects/{project_id}/scenes/{scene_id}/audio-track", response_model=SaveAudioTrackResult)
def api_save_audio_track(request: Request, project_id: str, scene_id: str, body: SaveAudioTrackRequest) -> SaveAudioTrackResult:
    _assert_project_id(request, project_id)
    return audio_service.save_audio_track(_service(request), scene_id, body)


@router.get("/api/v1/projects/{project_id}/scenes/{scene_id}/audio-track/snapshot-status", response_model=AudioTrackSnapshotStatusResponse)
def api_get_audio_snapshot_status(request: Request, project_id: str, scene_id: str) -> AudioTrackSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return audio_service.get_audio_snapshot_status(_service(request), scene_id)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/audio-track/snapshot-retry", response_model=AudioTrackSnapshotStatusResponse)
def api_retry_audio_snapshot(request: Request, project_id: str, scene_id: str) -> AudioTrackSnapshotStatusResponse:
    _assert_project_id(request, project_id)
    return audio_service.retry_audio_snapshot(_service(request), scene_id)
