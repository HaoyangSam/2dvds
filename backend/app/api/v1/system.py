"""1B 系统级 API：硬件画像、机器级加速偏好、全局运行设置、最近项目与项目健康检查。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.schemas.management import (
    AppRuntimeSettings,
    AppRuntimeSettingsPatch,
    ProjectHealthCheckResult,
    RecentProjectListResponse,
)
from app.schemas.system import HardwareAccelerationSettings, HardwareProfile
from app.services.health_check_service import check_project_health
from app.services.system_service import get_hardware_profile

router = APIRouter()


@router.get("/api/v1/system/hardware", response_model=HardwareProfile)
def api_hardware_profile() -> HardwareProfile:
    return get_hardware_profile()


@router.get("/api/v1/system/hardware-settings", response_model=HardwareAccelerationSettings)
def api_get_hardware_settings(request: Request) -> HardwareAccelerationSettings:
    return request.app.state.project_service.app_db.get_hardware_settings()


@router.put("/api/v1/system/hardware-settings", response_model=HardwareAccelerationSettings)
def api_put_hardware_settings(request: Request, body: HardwareAccelerationSettings) -> HardwareAccelerationSettings:
    return request.app.state.project_service.app_db.save_hardware_settings(body)


@router.get("/api/v1/system/settings", response_model=AppRuntimeSettings)
def api_get_runtime_settings(request: Request) -> AppRuntimeSettings:
    return request.app.state.project_service.app_db.get_runtime_settings()


@router.put("/api/v1/system/settings", response_model=AppRuntimeSettings)
def api_put_runtime_settings(request: Request, body: AppRuntimeSettingsPatch) -> AppRuntimeSettings:
    return request.app.state.project_service.app_db.update_runtime_settings(body)


@router.get("/api/v1/system/recent-projects", response_model=RecentProjectListResponse)
def api_recent_projects(request: Request, limit: int = Query(20, ge=1, le=200)) -> RecentProjectListResponse:
    return request.app.state.project_service.app_db.list_recent_projects(limit=limit)


@router.get("/api/v1/projects/health-check", response_model=ProjectHealthCheckResult)
def api_project_health_check(request: Request) -> ProjectHealthCheckResult:
    return check_project_health(request.app.state.project_service)
