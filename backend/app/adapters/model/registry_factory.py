"""通过既有 PluginRegistry 注册阶段 6 模型适配器插件（category='ai_adapter'）。"""
from __future__ import annotations

from typing import Any

from app.adapters.model.common import (
    DisabledModelParams,
    MockImageParams,
    MockTextParams,
    ModelPluginSpec,
)
from app.adapters.model.disabled_stubs import DisabledImageGenerationAdapter, DisabledTextModelAdapter
from app.adapters.model.mock_adapters import MockImageGenerationAdapter, MockTextModelAdapter
from app.plugins.registry import CORE_PLUGIN_API_VERSION, PluginRegistration, PluginRegistry
from app.schemas.model_adapter import ModelPluginInfo

PLUGIN_SPECS: dict[str, ModelPluginSpec] = {
    "mock.dsl_text": ModelPluginSpec("mock.dsl_text", "text_model", "mock", "mock_local", "mock-dsl-v1", False, "确定性 Mock 剧本 DSL 文本适配器（纯本地规则解析，标注 Mock）"),
    "mock.general_text": ModelPluginSpec("mock.general_text", "text_model", "mock", "mock_local", "mock-text-v1", False, "确定性 Mock 通用文本适配器（纯内存返回，不联网）"),
    "mock.image": ModelPluginSpec("mock.image", "image_generation", "mock", "mock_local", "mock-image-v1", False, "确定性 Mock 生图适配器（内存 PNG 预览，不落盘、不入素材库）"),
    "deepseek.text": ModelPluginSpec("deepseek.text", "text_model", "disabled_stub", "deepseek", "deepseek-chat", True, "DeepSeek 文本模型预留接口（禁用桩，即使启用也不联网）"),
    "openai_compat.text": ModelPluginSpec("openai_compat.text", "text_model", "disabled_stub", "openai_compatible", "custom-chat", True, "OpenAI 兼容文本模型预留接口（禁用桩）"),
    "kimi.text": ModelPluginSpec("kimi.text", "text_model", "disabled_stub", "kimi", "moonshot-v1-8k", True, "Kimi 文本模型预留接口（禁用桩）"),
    "gemini.text": ModelPluginSpec("gemini.text", "text_model", "disabled_stub", "gemini", "gemini-1.5-pro", True, "Gemini 文本模型预留接口（禁用桩）"),
    "sdxl.image": ModelPluginSpec("sdxl.image", "image_generation", "disabled_stub", "sd_compatible", "sdxl-base", False, "SD 兼容图像生成预留接口（禁用桩）"),
    "flux.image": ModelPluginSpec("flux.image", "image_generation", "disabled_stub", "flux_compatible", "flux-dev", False, "FLUX 图像生成预留接口（禁用桩）"),
}

ORDERED_PLUGIN_NAMES: tuple[str, ...] = tuple(PLUGIN_SPECS.keys())


def _text_factory(spec: ModelPluginSpec):
    def _build(params: Any):
        if spec.runtime_kind == "mock":
            return MockTextModelAdapter(MockTextParams.model_validate(params.model_dump()))
        return DisabledTextModelAdapter(provider=spec.provider)

    return _build


def _image_factory(spec: ModelPluginSpec):
    def _build(params: Any):
        if spec.runtime_kind == "mock":
            return MockImageGenerationAdapter(MockImageParams.model_validate(params.model_dump()))
        return DisabledImageGenerationAdapter(provider=spec.provider)

    return _build


def build_model_plugin_registry() -> PluginRegistry:
    registry = PluginRegistry()
    for name in ORDERED_PLUGIN_NAMES:
        spec = PLUGIN_SPECS[name]
        is_text = spec.capability == "text_model"
        params_model = (MockTextParams if is_text else MockImageParams) if spec.runtime_kind == "mock" else DisabledModelParams
        factory = (_text_factory(spec) if is_text else _image_factory(spec))
        registry.register(
            PluginRegistration(
                category="ai_adapter",
                name=spec.name,
                plugin_version="1.0.0",
                api_version=CORE_PLUGIN_API_VERSION,
                params_model=params_model,
                factory=factory,
            )
        )
    return registry


_REGISTRY: PluginRegistry | None = None


def get_model_plugin_registry() -> PluginRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = build_model_plugin_registry()
    return _REGISTRY


def list_model_plugin_infos(registry: PluginRegistry | None = None) -> list[ModelPluginInfo]:
    reg = registry or get_model_plugin_registry()
    out: list[ModelPluginInfo] = []
    for info in reg.list_plugins("ai_adapter"):
        spec = PLUGIN_SPECS[info.name]
        out.append(
            ModelPluginInfo(
                category="ai_adapter",
                name=info.name,
                plugin_version=info.plugin_version,
                api_version=info.api_version,
                runtime_kind=spec.runtime_kind,
                capability=spec.capability,
                provider=spec.provider,
                default_model=spec.default_model,
                requires_api_key=spec.requires_api_key,
                description=spec.description,
            )
        )
    return out
