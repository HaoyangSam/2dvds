"""1B 字体管理 REST API（系统字体扫描缓存走 /system/fonts*，项目字体走 /projects/{project_id}/fonts*）。"""
from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse

from app.core.errors import DomainError
from app.schemas.font import FontDependencyReport
from app.schemas.management import (
    AssetReferenceItem,
    FontImportResult,
    FontLicenseUpdateRequest,
    FontReferencesResponse,
    FontRegisterSystemRequest,
    FontRemoveResult,
    ProjectFontItem,
    ProjectFontPage,
    SetDefaultFontRequest,
    SystemFontItem,
    SystemFontPage,
    SystemFontScanSummary,
)
from app.schemas.persistence import SaveProjectResult
from app.services import font_service
from app.services.asset_index_service import get_font_references, remove_project_font_record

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
            source="api.fonts",
        )


# ---- 系统字体扫描与系统字体库分页（CSS family 预览由前端执行，后端不返回系统文件流） ----

@router.post("/api/v1/system/fonts/scan", response_model=SystemFontScanSummary)
def api_scan_system_fonts(request: Request) -> SystemFontScanSummary:
    app_db = _service(request).app_db
    return font_service.scan_system_fonts(app_db)


@router.get("/api/v1/system/fonts", response_model=SystemFontPage)
def api_list_system_fonts(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    q: str | None = Query(None, max_length=100),
    include_unsupported: bool = False,
) -> SystemFontPage:
    return font_service.list_system_fonts(
        _service(request).app_db,
        offset=offset,
        limit=limit,
        q=q,
        include_unsupported=include_unsupported,
    )


# ---- 项目字体库 ----

@router.get("/api/v1/projects/{project_id}/fonts", response_model=ProjectFontPage)
def api_list_project_fonts(
    request: Request,
    project_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    q: str | None = Query(None, max_length=100),
    source_type: str | None = Query(None),
) -> ProjectFontPage:
    _assert_project_id(request, project_id)
    return font_service.list_project_fonts(
        _service(request), offset=offset, limit=limit, q=q, source_type=source_type
    )


@router.post("/api/v1/projects/{project_id}/fonts/register-system", response_model=list[ProjectFontItem])
def api_register_system_fonts(request: Request, project_id: str, req: FontRegisterSystemRequest) -> list[ProjectFontItem]:
    _assert_project_id(request, project_id)
    return font_service.register_system_fonts_to_project(_service(request), req)


@router.post("/api/v1/projects/{project_id}/fonts/import", response_model=FontImportResult)
def api_import_font(
    request: Request,
    project_id: str,
    file: UploadFile = File(...),
    user_license_note: str = Form(default="", max_length=2000),
    confirm_license_reviewed: bool = Form(default=False),
) -> FontImportResult:
    _assert_project_id(request, project_id)
    # Content-Length 预检（留出 multipart 表单封装开销 128KB），流式实际字节数在 service 中精确限制
    max_mb = _service(request).app_db.get_runtime_settings().max_font_upload_mb
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit():
        if int(content_length) > max_mb * 1024 * 1024 + 128 * 1024:
            raise DomainError(
                "FONT_FILE_TOO_LARGE",
                f"上传请求体超过字体大小限制 {max_mb}MB",
                source="api.fonts",
            )
    return font_service.import_font_upload(
        _service(request),
        filename=file.filename,
        file_obj=file.file,
        user_license_note=user_license_note,
        confirm_license_reviewed=confirm_license_reviewed,
        expected_project_id=project_id,
    )


@router.get("/api/v1/projects/{project_id}/fonts/missing-check", response_model=FontDependencyReport)
def api_font_missing_check(request: Request, project_id: str) -> FontDependencyReport:
    _assert_project_id(request, project_id)
    return font_service.check_font_dependencies(_service(request))


@router.put("/api/v1/projects/{project_id}/fonts/default", response_model=SaveProjectResult)
def api_set_default_font(request: Request, project_id: str, req: SetDefaultFontRequest) -> SaveProjectResult:
    _assert_project_id(request, project_id)
    return font_service.set_default_font(_service(request), req.font_id, req.base_revision)


@router.get("/api/v1/projects/{project_id}/fonts/{font_id}", response_model=ProjectFontItem)
def api_get_project_font(request: Request, project_id: str, font_id: str) -> ProjectFontItem:
    _assert_project_id(request, project_id)
    return font_service.get_project_font(_service(request), font_id)


@router.get("/api/v1/projects/{project_id}/fonts/{font_id}/file")
def api_get_imported_font_file(request: Request, project_id: str, font_id: str) -> FileResponse:
    _assert_project_id(request, project_id)
    path, mime, sha = font_service.get_imported_font_file_for_preview(_service(request), font_id)
    return FileResponse(
        path,
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
            "ETag": f'"{sha}"',
            "Content-Disposition": f"inline; filename*=UTF-8''{font_id}",
        },
    )


@router.get("/api/v1/projects/{project_id}/fonts/{font_id}/references", response_model=FontReferencesResponse)
def api_get_font_references(request: Request, project_id: str, font_id: str) -> FontReferencesResponse:
    _assert_project_id(request, project_id)
    return get_font_references(_service(request), font_id)


@router.patch("/api/v1/projects/{project_id}/fonts/{font_id}/license", response_model=ProjectFontItem)
def api_update_font_license(
    request: Request, project_id: str, font_id: str, req: FontLicenseUpdateRequest
) -> ProjectFontItem:
    _assert_project_id(request, project_id)
    return font_service.update_font_license(_service(request), font_id, req)


@router.delete("/api/v1/projects/{project_id}/fonts/{font_id}", response_model=FontRemoveResult)
def api_remove_project_font(request: Request, project_id: str, font_id: str) -> FontRemoveResult:
    _assert_project_id(request, project_id)
    remove_project_font_record(_service(request), font_id)
    return FontRemoveResult(
        removed=True,
        font_id=font_id,
        message="已从项目字体列表移除登记记录；磁盘上的字体文件与历史资产记录均保留未删除",
    )
