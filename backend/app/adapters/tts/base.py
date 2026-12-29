"""TTS 适配器统一接口（默认关闭；预留 device: cpu/cuda/auto）。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal

from pydantic import Field

from app.schemas.api import AdapterSwitchConfig
from app.schemas.base import BaseSchema


class VoiceConfig(BaseSchema):
    voice: str = ""
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    speed: float = Field(default=1.0, gt=0.1, le=5.0)


class TTSAdapter(ABC):
    @abstractmethod
    def generate_audio(self, text: str, voice_config: VoiceConfig, config: AdapterSwitchConfig) -> str:
        raise NotImplementedError
