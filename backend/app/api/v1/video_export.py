"""阶段 7 视频制作 REST API：FFmpeg 机器配置与自检、分镜、导出预检、导出任务、取消与核验。"""
from __future__ import annotations

from fastapi import APIRouter, Body, Query, Request

from app.core.errors import DomainError
from app.schemas.video_export import (
    ExportJobListResponse,
    ExportJobView,
    ExportOptions,
    ExportPreflightReport,
    ExportVerifyResult,
    FfmpegCandidatesResponse,
    FfmpegCapabilityReport,
    FfmpegMachineConfig,
    FfmpegProbeRequest,
    SaveStoryboardRequest,
    SaveStoryboardResult,
    StoryboardView,
)
from app.services import export_runner, ffmpeg_runtime, storyboard_service
from app.services.export_preflight import run_export_preflight

router = APIRouter()


def _service(request: Request):
    return request.app.state.project_service


def _app_db(request: Request):
    return _service(request).app_db


def _assert_project_id(request: Request, project_id: str) -> None:
    svc = _service(request)
    cur = svc.get_current()  # 未打开项目时抛 PROJECT_NOT_OPEN（409）
    if cur.project.id != project_id:
        raise DomainError(
            "PROJECT_ID_MISMATCH",
            f"请求 project_id={project_id} 与当前打开项目 {cur.project.id} 不一致",
            category="conflict",
            source="api.video_export",
        )


# ---------------- 1. 机器级 FFmpeg 配置与自检（无需打开项目） ----------------

@router.get("/api/v1/system/ffmpeg-config", response_model=FfmpegMachineConfig)
def api_get_ffmpeg_config(request: Request) -> FfmpegMachineConfig:
    return _app_db(request).get_ffmpeg_machine_config()


@router.put("/api/v1/system/ffmpeg-config", response_model=FfmpegMachineConfig)
def api_put_ffmpeg_config(request: Request, body: FfmpegMachineConfig) -> FfmpegMachineConfig:
    if body.ffmpeg_path and body.ffmpeg_path.strip():
        ffmpeg_runtime.validate_ffmpeg_executable(body.ffmpeg_path)
    saved = _app_db(request).save_ffmpeg_machine_config(body)
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    return saved


@router.get("/api/v1/system/ffmpeg-candidates", response_model=FfmpegCandidatesResponse)
def api_ffmpeg_candidates(request: Request, dir: str | None = Query(default=None, max_length=900)) -> FfmpegCandidatesResponse:
    # 仅返回候选路径，绝不自动执行或写配置
    return FfmpegCandidatesResponse(candidates=ffmpeg_runtime.list_ffmpeg_candidates(_app_db(request), extra_dir=dir))


@router.post("/api/v1/system/ffmpeg-probe", response_model=FfmpegCapabilityReport)
def api_ffmpeg_probe(request: Request, body: FfmpegProbeRequest | None = Body(default=None)) -> FfmpegCapabilityReport:
    app_db = _app_db(request)
    hw = app_db.get_hardware_settings()
    explicit: str | None = None
    if body is not None:
        explicit = body.ffmpeg_path
        upd = {}
        if body.video_encoder_mode is not None:
            upd["video_encoder_mode"] = body.video_encoder_mode
        if body.preferred_encoder is not None:
            upd["preferred_encoder"] = body.preferred_encoder
        if upd:
            hw = hw.model_copy(update=upd)
    # 显式触发「运行自检」时不读 30 秒缓存，确保每次都真实执行 4 编码器试编码
    return ffmpeg_runtime.probe_ffmpeg(app_db, explicit_path=explicit, hw_settings=hw, use_cache=False)


# ---------------- 2. 项目级分镜 ----------------

@router.get("/api/v1/projects/{project_id}/storyboard", response_model=StoryboardView)
def api_get_storyboard(request: Request, project_id: str) -> StoryboardView:
    _assert_project_id(request, project_id)
    return storyboard_service.get_storyboard(_service(request))


@router.post("/api/v1/projects/{project_id}/storyboard/save", response_model=SaveStoryboardResult)
def api_save_storyboard(request: Request, project_id: str, body: SaveStoryboardRequest) -> SaveStoryboardResult:
    _assert_project_id(request, project_id)
    return storyboard_service.save_storyboard(_service(request), body)


# ---------------- 3. 导出预检与导出任务 ----------------

@router.post("/api/v1/projects/{project_id}/export/preflight", response_model=ExportPreflightReport)
def api_export_preflight(request: Request, project_id: str, body: ExportOptions) -> ExportPreflightReport:
    _assert_project_id(request, project_id)
    # 预检只读不写业务库；问题以 200 + can_export=false + issues 返回
    return run_export_preflight(_service(request), body, probe_capability=True)


@router.post("/api/v1/projects/{project_id}/exports", response_model=ExportJobView)
def api_start_export(request: Request, project_id: str, body: ExportOptions) -> ExportJobView:
    _assert_project_id(request, project_id)
    return export_runner.start_export(_service(request), body)


@router.get("/api/v1/projects/{project_id}/exports", response_model=ExportJobListResponse)
def api_list_exports(
    request: Request,
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> ExportJobListResponse:
    _assert_project_id(request, project_id)
    return export_runner.list_export_jobs(_service(request), limit=limit, offset=offset)


@router.get("/api/v1/projects/{project_id}/exports/{export_id}", response_model=ExportJobView)
def api_get_export(request: Request, project_id: str, export_id: str) -> ExportJobView:
    _assert_project_id(request, project_id)
    return export_runner.get_export_job(_service(request), export_id)


@router.post("/api/v1/projects/{project_id}/exports/{export_id}/cancel", response_model=ExportJobView)
def api_cancel_export(request: Request, project_id: str, export_id: str) -> ExportJobView:
    _assert_project_id(request, project_id)
    return export_runner.cancel_export(_service(request), export_id)


@router.post("/api/v1/projects/{project_id}/exports/{export_id}/verify", response_model=ExportVerifyResult)
def api_verify_export(request: Request, project_id: str, export_id: str) -> ExportVerifyResult:
    _assert_project_id(request, project_id)
    return export_runner.run_verify_export_job(_service(request), export_id)


__all__ = ["router"]
