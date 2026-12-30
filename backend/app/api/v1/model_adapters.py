"""阶段 6 通用模型适配器机器级配置与 Mock/禁用守卫 API（不要求打开项目）。"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.adapters.model.registry_factory import get_model_plugin_registry
from app.schemas.model_adapter import (
    ImageGenerationRequest,
    ImageGenerationResponse,
    ModelAdapterProfilePublic,
    ModelAdapterProfilePutRequest,
    ModelConnectionTestResult,
    ModelProfileListResponse,
    TextGenerationRequest,
    TextGenerationResponse,
)
from app.services import model_config_service
from app.services.app_db_service import AppDbService
from app.services.system_service import get_hardware_profile

router = APIRouter()


def _app_db(request: Request) -> AppDbService:
    return request.app.state.project_service.app_db


@router.get("/api/v1/model-adapters/overview", response_model=ModelProfileListResponse)
def api_model_adapters_overview(request: Request) -> ModelProfileListResponse:
    return model_config_service.build_overview(_app_db(request), get_hardware_profile(), get_model_plugin_registry())


@router.put("/api/v1/model-adapters/profiles/{profile_key}", response_model=ModelAdapterProfilePublic)
def api_put_model_adapter_profile(request: Request, profile_key: str, body: ModelAdapterProfilePutRequest) -> ModelAdapterProfilePublic:
    return model_config_service.put_profile(_app_db(request), profile_key, body, get_hardware_profile(), get_model_plugin_registry())


@router.post("/api/v1/model-adapters/profiles/{profile_key}/test", response_model=ModelConnectionTestResult)
def api_test_model_adapter_profile(request: Request, profile_key: str) -> ModelConnectionTestResult:
    return model_config_service.test_profile_local(_app_db(request), profile_key, get_hardware_profile(), get_model_plugin_registry())


@router.post("/api/v1/model-adapters/text-generate", response_model=TextGenerationResponse)
def api_model_text_generate(request: Request, body: TextGenerationRequest) -> TextGenerationResponse:
    return model_config_service.run_text_generation(_app_db(request), body, get_hardware_profile(), get_model_plugin_registry())


@router.post("/api/v1/model-adapters/image-generate", response_model=ImageGenerationResponse)
def api_model_image_generate(request: Request, body: ImageGenerationRequest) -> ImageGenerationResponse:
    return model_config_service.run_image_generation(_app_db(request), body, get_hardware_profile(), get_model_plugin_registry())
