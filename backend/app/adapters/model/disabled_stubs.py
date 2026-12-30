"""外部模型禁用桩：即使 enabled=True 且配置完整，也一律拒绝并抛 503 MODEL_FEATURE_NOT_CONFIGURED。"""
from __future__ import annotations

from app.adapters.ai.base import ImageGenerationAdapter, TextModelAdapter
from app.core.errors import DomainError
from app.schemas.api import AdapterSwitchConfig


class DisabledTextModelAdapter(TextModelAdapter):
    def __init__(self, provider: str = "external") -> None:
        self._provider = provider

    def generate(self, prompt: str, config: AdapterSwitchConfig) -> str:
        _ = (prompt, config)  # 绝不使用 prompt 或密钥连接外部服务
        raise DomainError(
            "MODEL_FEATURE_NOT_CONFIGURED",
            f"外部文本模型接口（provider={self._provider}）仅为预留接口，尚未接入真实推理执行器（MODEL_FEATURE_NOT_CONFIGURED）",
            category="adapter",
            source="disabled_model_stub",
            suggestion="阶段 6 不会发起任何外部网络请求；如需体验时间轴/文本接口请使用显式标注 Mock 的适配器",
            details={"provider": self._provider, "network_contacted": False},
        )


class DisabledImageGenerationAdapter(ImageGenerationAdapter):
    def __init__(self, provider: str = "external_image") -> None:
        self._provider = provider

    def generate_image(self, prompt: str, config: AdapterSwitchConfig) -> str:
        _ = (prompt, config)
        raise DomainError(
            "MODEL_FEATURE_NOT_CONFIGURED",
            f"外部图像生成接口（provider={self._provider}）仅为预留接口，尚未接入真实推理执行器（MODEL_FEATURE_NOT_CONFIGURED）",
            category="adapter",
            source="disabled_model_stub",
            suggestion="阶段 6 不会发起任何外部生图请求；可切换 image.mock 体验纯内存确定性 Mock 预览",
            details={"provider": self._provider, "network_contacted": False},
        )
