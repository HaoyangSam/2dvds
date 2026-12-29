"""时间跨度、采样区间、音频锚定与重叠诊断 Schema。"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Annotated, Literal, Union

from pydantic import Field, model_validator

from .base import BaseSchema


class MicrosecondSpan(BaseSchema):
    """普通任意时间事件：整数微秒存储。"""

    mode: Literal["microsecond"] = "microsecond"
    start_us: int = Field(ge=0)
    duration_us: int = Field(ge=0)

    @property
    def end_us(self) -> int:
        return self.start_us + self.duration_us


class FrameSpan(BaseSchema):
    """帧对齐事件：整数帧号存储，不预先转换为有损整数微秒。"""

    mode: Literal["frame"] = "frame"
    start_frame: int = Field(ge=0)
    duration_frames: int = Field(ge=0)

    @property
    def end_frame(self) -> int:
        return self.start_frame + self.duration_frames


Viseme = Literal["A", "E", "I", "O", "U", "MBP", "FV", "REST"]


TimeSpan = Annotated[Union[MicrosecondSpan, FrameSpan], Field(discriminator="mode")]


class SampleSpan(BaseSchema):
    """音频素材内部裁剪区间：整数 sample_index 为事实数据。"""

    sample_start: int = Field(ge=0)
    sample_count: int = Field(ge=0)
    sample_rate: int = Field(gt=0)

    @property
    def sample_end(self) -> int:
        return self.sample_start + self.sample_count


class AudioAnchor(BaseSchema):
    anchor_mode: Literal["absolute", "audio_relative"] = "absolute"
    audio_clip_instance_id: str | None = None
    offset_us: int = 0

    @model_validator(mode="after")
    def validate_anchor(self) -> AudioAnchor:
        if self.anchor_mode == "audio_relative":
            if not self.audio_clip_instance_id or not self.audio_clip_instance_id.strip():
                raise ValueError("audio_relative 模式必须提供非空 audio_clip_instance_id")
        elif self.audio_clip_instance_id is not None:
            raise ValueError("absolute 模式下 audio_clip_instance_id 必须为 null")
        return self


class RationalValue(BaseSchema):
    """可 JSON 序列化的最简分数（分母恒为正）。"""

    numerator: int
    denominator: int = Field(gt=0)

    @model_validator(mode="after")
    def ensure_reduced(self) -> RationalValue:
        if math.gcd(abs(self.numerator), self.denominator) != 1:
            raise ValueError("RationalValue 必须是最简分数")
        return self

    @classmethod
    def from_fraction(cls, value: Fraction) -> RationalValue:
        return cls(numerator=value.numerator, denominator=value.denominator)

    def to_fraction(self) -> Fraction:
        return Fraction(self.numerator, self.denominator)


class TimelineOverlapItem(BaseSchema):
    event_id: str = Field(min_length=1)
    target_instance_id: str = Field(min_length=1)
    channel: str = Field(min_length=1)
    span: TimeSpan
    allow_overlap: bool = False
    priority: int = 0


class OverlapConflict(BaseSchema):
    target_instance_id: str
    channel: str
    event_a_id: str
    event_b_id: str
    overlap_start_us: RationalValue
    overlap_end_us: RationalValue
    warning_only: bool
