"""语音对齐适配器接口（默认关闭，不执行本地/云端模型）。"""
from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import Field

from app.schemas.api import AdapterSwitchConfig
from app.schemas.base import BaseSchema


class AlignedSegment(BaseSchema):
    text: str
    start_us: int = Field(ge=0)
    end_us: int = Field(ge=0)


class AlignmentResult(BaseSchema):
    segments: list[AlignedSegment] = Field(default_factory=list)


class AlignmentAdapter(ABC):
    @abstractmethod
    def align(self, audio_path: str, text: str, config: AdapterSwitchConfig) -> AlignmentResult:
        raise NotImplementedError
