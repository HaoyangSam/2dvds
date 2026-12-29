"""外部模型/工具统一适配器接口：默认关闭，第一阶段不做任何真实网络或推理调用。"""
from __future__ import annotations

from abc import ABC, abstractmethod

from app.core.errors import DomainError
from app.schemas.api import AdapterSwitchConfig


def ensure_adapter_enabled(config: AdapterSwitchConfig) -> None:
    """所有外部调用入口的强制守卫：未启用时明确报错，绝不尝试连接外部服务。"""
    if not config.enabled:
        raise DomainError(
            "MODEL_NOT_ENABLED",
            f"模型功能尚未配置或未启用（provider={config.provider or '未指定'}，enabled=False）",
            category="adapter",
            source="adapter_guard",
            suggestion="请在配置中显式启用并填写提供方参数后再调用；Mock 模式必须显式开启并标注 Mock",
        )
    # 即使在后续阶段允许真实调用，本阶段也不提供任何真实实现。


class TextModelAdapter(ABC):
    @abstractmethod
    def generate(self, prompt: str, config: AdapterSwitchConfig) -> str:
        raise NotImplementedError


class MultimodalAdapter(ABC):
    @abstractmethod
    def analyze_image(self, image_path: str, prompt: str, config: AdapterSwitchConfig) -> str:
        raise NotImplementedError


class ImageGenerationAdapter(ABC):
    @abstractmethod
    def generate_image(self, prompt: str, config: AdapterSwitchConfig) -> str:
        raise NotImplementedError
