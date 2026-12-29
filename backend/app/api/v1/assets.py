"""阶段 2 素材库 REST API（浏览器 multipart 上传、不可变版本替换、引用保护与 ETag 预览）。"""
from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse

from app.core.errors import DomainError
from app.schemas.asset_library import (
    AssetImportResult,
    AssetIntegrityReport,
    AssetLibraryItem,
    AssetLibraryPage,
    AssetReferencesResponse,
    AssetVersionListResponse,
    RemoveAssetResult,
    ReplaceAssetVersionResult,
    UpdateAssetMetaRequest,
)
from app.services import asset_service, audio_service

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
            source="api.assets",
        )


def _parse_tags_form(raw: str) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


# 固定子路径路由先注册，避免与 /{asset_id} 冲突

@router.get("/api/v1/projects/{project_id}/assets", response_model=AssetLibraryPage)
def api_list_assets(
    request: Request,
    project_id: str,
    asset_type: str | None = Query(default=None, max_length=20),
    q: str | None = Query(default=None, max_length=200),
    tag: str | None = Query(default=None, max_length=40),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> AssetLibraryPage:
    _assert_project_id(request, project_id)
    return asset_service.list_library_assets(
        _service(request), asset_type=asset_type, q=q, tag=tag, offset=offset, limit=limit
    )


@router.post("/api/v1/projects/{project_id}/assets/import", response_model=AssetImportResult)
def api_import_image_asset(
    request: Request,
    project_id: str,
    file: UploadFile = File(...),
    tags: str = Form(default="", max_length=2000),
    contains_text: bool | None = Form(default=None),
) -> AssetImportResult:
    _assert_project_id(request, project_id)
    return asset_service.import_image_upload(
        _service(request),
        filename=file.filename,
        file_obj=file.file,
        tags=_parse_tags_form(tags),
        contains_text=contains_text,
    )


@router.get("/api/v1/projects/{project_id}/assets/integrity", response_model=AssetIntegrityReport)
def api_check_assets_integrity(
    request: Request,
    project_id: str,
    asset_id: str | None = Query(default=None, max_length=64),
) -> AssetIntegrityReport:
    _assert_project_id(request, project_id)
    return asset_service.check_assets_integrity(_service(request), asset_id=asset_id)


@router.get("/api/v1/projects/{project_id}/assets/{asset_id}", response_model=AssetLibraryItem)
def api_get_asset(request: Request, project_id: str, asset_id: str) -> AssetLibraryItem:
    _assert_project_id(request, project_id)
    return asset_service.get_library_asset(_service(request), asset_id)


@router.get("/api/v1/projects/{project_id}/assets/{asset_id}/versions", response_model=AssetVersionListResponse)
def api_list_asset_versions(request: Request, project_id: str, asset_id: str) -> AssetVersionListResponse:
    _assert_project_id(request, project_id)
    return asset_service.list_asset_versions(_service(request), asset_id)


@router.post("/api/v1/projects/{project_id}/assets/{asset_id}/replace", response_model=ReplaceAssetVersionResult)
def api_replace_asset_file(
    request: Request,
    project_id: str,
    asset_id: str,
    file: UploadFile = File(...),
    expected_asset_revision: int | None = Form(default=None, ge=1),
) -> ReplaceAssetVersionResult:
    _assert_project_id(request, project_id)
    if asset_service.get_library_asset(_service(request), asset_id).asset_type == "audio":
        return audio_service.replace_audio_file(
            _service(request),
            asset_id,
            filename=file.filename,
            file_obj=file.file,
            expected_asset_revision=expected_asset_revision,
        )
    return asset_service.replace_asset_file(
        _service(request),
        asset_id,
        filename=file.filename,
        file_obj=file.file,
        expected_asset_revision=expected_asset_revision,
    )


@router.patch("/api/v1/projects/{project_id}/assets/{asset_id}", response_model=AssetLibraryItem)
def api_update_asset_meta(request: Request, project_id: str, asset_id: str, req: UpdateAssetMetaRequest) -> AssetLibraryItem:
    _assert_project_id(request, project_id)
    return asset_service.update_asset_metadata(_service(request), asset_id, req)


@router.delete("/api/v1/projects/{project_id}/assets/{asset_id}", response_model=RemoveAssetResult)
def api_remove_asset_record(request: Request, project_id: str, asset_id: str) -> RemoveAssetResult:
    _assert_project_id(request, project_id)
    return asset_service.remove_asset_record(_service(request), asset_id)


@router.get("/api/v1/projects/{project_id}/assets/{asset_id}/references", response_model=AssetReferencesResponse)
def api_get_asset_references(request: Request, project_id: str, asset_id: str) -> AssetReferencesResponse:
    _assert_project_id(request, project_id)
    return asset_service.get_asset_references(_service(request), asset_id)


@router.get("/api/v1/projects/{project_id}/assets/{asset_id}/content")
def api_get_asset_content(
    request: Request,
    project_id: str,
    asset_id: str,
    asset_revision: int | None = Query(default=None, ge=1),
) -> Response:
    _assert_project_id(request, project_id)
    path, sha, mime, _size = asset_service.get_asset_version_content(_service(request), asset_id, asset_revision)
    if str(path.suffix).lower() == ".wav":
        mime = "audio/wav"
    elif str(path.suffix).lower() == ".mp3":
        mime = "audio/mpeg"
    etag = f'"{sha}"'
    inm = request.headers.get("if-none-match", "")
    cache_headers = {"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate", "X-Content-Type-Options": "nosniff"}
    candidates = [part.strip() for part in inm.split(",")]
    normalized = [c[2:] if c.startswith("W/") else c for c in candidates]
    if etag in normalized or "*" in normalized:
        return Response(status_code=304, headers=cache_headers)
    headers = {
        **cache_headers,
        "Content-Disposition": f'inline; filename="{asset_id}_v{asset_revision or "cur"}"',
    }
    return FileResponse(path, media_type=mime, headers=headers)
