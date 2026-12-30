"""外部剧本 Animation DSL 强类型 Schema（对外时间单位秒/十进制字符串或显式帧，内部整数微秒或 FrameSpan）。"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import Field, field_validator, model_validator

from .base import BaseSchema
from .text import ColorValue
from .time import OverlapConflict, Viseme
from .timeline import TimelineEventEntity
from .motion import ExpressionName, EasingName


class DslSecondsPoint(BaseSchema):
    seconds: str = Field(min_length=1, max_length=32)


class DslFramesPoint(BaseSchema):
    frames: int = Field(ge=0)


DslTime = Union[int, float, str, DslSecondsPoint, DslFramesPoint]


def _check_time_value(v):
    if isinstance(v, bool):
        raise ValueError("DSL 时间值不能是布尔值")
    if isinstance(v, str) and not v.strip():
        raise ValueError("DSL 时间字符串不能为空")
    return v


class DslAnchorSpec(BaseSchema):
    mode: Literal["absolute", "audio_relative"] = "absolute"
    clip_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def check_anchor(self) -> DslAnchorSpec:
        if self.mode == "audio_relative" and not self.clip_id:
            raise ValueError("audio_relative 锚点必须指定非空 clip_id")
        if self.mode == "absolute" and self.clip_id is not None:
            raise ValueError("absolute 锚点不应指定 clip_id")
        return self


class _DslEventCommon(BaseSchema):
    start: DslTime
    duration: DslTime
    align_to: Literal["microsecond", "frame"] = "microsecond"
    easing: EasingName = "linear"
    anchor: DslAnchorSpec = Field(default_factory=DslAnchorSpec)
    priority: int = 0
    allow_overlap: bool = False

    @field_validator("start", "duration", mode="before")
    @classmethod
    def check_times(cls, v):
        return _check_time_value(v)


class DslMotionEvent(_DslEventCommon):
    type: Literal["motion"] = "motion"
    target: str = Field(min_length=1, max_length=128)
    channel: Literal["position", "rotation", "scale", "opacity"]
    target_x: float | None = None
    target_y: float | None = None
    target_scale_x: float | None = None
    target_scale_y: float | None = None
    target_rotation: float | None = None
    target_opacity: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def require_target_field(self) -> DslMotionEvent:
        if all(v is None for v in (self.target_x, self.target_y, self.target_scale_x, self.target_scale_y, self.target_rotation, self.target_opacity)):
            raise ValueError("motion 事件至少指定一个 target_* 参数")
        return self


class DslExpressionEvent(BaseSchema):
    type: Literal["expression"] = "expression"
    target: str = Field(min_length=1, max_length=128)
    expression: ExpressionName
    start: DslTime
    duration: DslTime = "0.5"
    align_to: Literal["microsecond", "frame"] = "microsecond"
    easing: EasingName = "linear"
    anchor: DslAnchorSpec = Field(default_factory=DslAnchorSpec)
    priority: int = 0
    allow_overlap: bool = False

    @field_validator("start", "duration", mode="before")
    @classmethod
    def check_times(cls, v):
        return _check_time_value(v)


class DslCameraEvent(_DslEventCommon):
    type: Literal["camera"] = "camera"
    kind: Literal["camera_pan", "camera_zoom", "camera_shake"]
    target_x: float | None = None
    target_y: float | None = None
    target_zoom: float | None = Field(default=None, gt=0)
    seed: int | None = None


class DslLipSyncCue(BaseSchema):
    at: DslTime
    viseme: Viseme
    duration: DslTime | None = None
    align_to: Literal["microsecond", "frame"] | None = None

    @field_validator("at", mode="before")
    @classmethod
    def check_at(cls, v):
        return _check_time_value(v)


class DslLipSyncEvent(BaseSchema):
    type: Literal["lip_sync"] = "lip_sync"
    target: str = Field(min_length=1, max_length=128)
    viseme: Viseme | None = None
    start: DslTime | None = None
    duration: DslTime = "0.12"
    cues: list[DslLipSyncCue] | None = Field(default=None, min_length=1, max_length=1000)
    align_to: Literal["microsecond", "frame"] = "microsecond"
    anchor: DslAnchorSpec = Field(default_factory=DslAnchorSpec)
    priority: int = 0
    allow_overlap: bool = False

    @model_validator(mode="after")
    def check_viseme_or_cues(self) -> DslLipSyncEvent:
        if self.cues is not None:
            if self.viseme is not None:
                raise ValueError("lip_sync 不能同时指定 viseme 与 cues")
        else:
            if self.viseme is None or self.start is None:
                raise ValueError("lip_sync 必须提供 viseme + start，或提供 cues 列表")
        return self


class DslSubtitleHighlight(BaseSchema):
    from_char: int = Field(default=0, ge=0)
    to_char: int = Field(gt=0)
    color: ColorValue

    @model_validator(mode="after")
    def check_range(self) -> DslSubtitleHighlight:
        if self.to_char <= self.from_char:
            raise ValueError("highlight 要求 to_char > from_char")
        return self


class DslSubtitleEvent(_DslEventCommon):
    type: Literal["subtitle"] = "subtitle"
    target: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=10000)
    start_chars: int = Field(default=0, ge=0)
    end_chars: int | None = Field(default=None, ge=0)
    highlight: DslSubtitleHighlight | None = None

    @model_validator(mode="after")
    def check_chars(self) -> DslSubtitleEvent:
        if self.end_chars is not None and self.end_chars < self.start_chars:
            raise ValueError("subtitle end_chars 必须 >= start_chars")
        return self


DslEvent = Annotated[
    Union[DslMotionEvent, DslExpressionEvent, DslCameraEvent, DslLipSyncEvent, DslSubtitleEvent],
    Field(discriminator="type"),
]


class DslMeta(BaseSchema):
    title: str = Field(default="", max_length=200)
    source: str = Field(default="external_script", max_length=200)


class AnimationDslDocument(BaseSchema):
    schema_version: Literal["1.0"] = "1.0"
    meta: DslMeta = Field(default_factory=DslMeta)
    events: list[DslEvent] = Field(min_length=1, max_length=2000)


# ---- 外部剧本（非 LLM 确定性规则导入）----


class ExternalScriptCamera(BaseSchema):
    kind: Literal["camera_pan", "camera_zoom", "camera_shake"]
    target_x: float | None = None
    target_y: float | None = None
    target_zoom: float | None = Field(default=None, gt=0)
    seed: int | None = None


class ExternalScriptMotion(BaseSchema):
    channel: Literal["position", "rotation", "scale", "opacity"]
    target_x: float | None = None
    target_y: float | None = None
    target_scale_x: float | None = None
    target_scale_y: float | None = None
    target_rotation: float | None = None
    target_opacity: float | None = Field(default=None, ge=0.0, le=1.0)


class ExternalScriptShot(BaseSchema):
    shot_id: str | None = Field(default=None, max_length=64)
    dialogue: str = Field(default="", max_length=10000)
    start: DslTime | None = None
    duration: DslTime | None = None
    expression: ExpressionName | None = None
    character_target: str | None = Field(default=None, max_length=128)
    subtitle_target: str | None = Field(default=None, max_length=128)
    motion: ExternalScriptMotion | None = None
    camera: ExternalScriptCamera | None = None
    audio_clip_id: str | None = Field(default=None, min_length=1, max_length=128)


class ExternalScriptDocument(BaseSchema):
    schema_version: Literal["1.0"] = "1.0"
    title: str = Field(default="", max_length=200)
    default_shot_duration: DslTime = "2"
    default_character_target: str | None = Field(default=None, max_length=128)
    default_subtitle_target: str | None = Field(default=None, max_length=128)
    shots: list[ExternalScriptShot] = Field(min_length=1, max_length=500)


# ---- 纯预览 API 请求/响应 ----


class DslPreviewRequest(BaseSchema):
    dsl: AnimationDslDocument
    base_revision: int = Field(default=0, ge=0)
    duration_us: int | None = Field(default=None, ge=0)


class DslScriptPreviewRequest(BaseSchema):
    script: ExternalScriptDocument
    base_revision: int = Field(default=0, ge=0)
    duration_us: int | None = Field(default=None, ge=0)


class DslPreflightIssue(BaseSchema):
    code: str
    message: str
    severity: Literal["warning", "error"] = "error"


class DslPreviewResponse(BaseSchema):
    scene_id: str
    fps_num: int
    fps_den: int
    base_revision: int
    current_revision: int
    revision_matches: bool
    preflight_ok: bool
    duration_us: int = Field(ge=0)
    event_count: int = Field(ge=0)
    events: list[TimelineEventEntity] = Field(default_factory=list)
    dsl_document: AnimationDslDocument
    dsl_sha256: str = Field(min_length=64, max_length=64)
    issues: list[DslPreflightIssue] = Field(default_factory=list)
    soft_overlaps: list[OverlapConflict] = Field(default_factory=list)
    persisted: Literal[False] = False
