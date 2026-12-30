"""外部剧本 Animation DSL 强类型契约（锁定版：对外秒十进制字符串或整数帧，内部整数微秒/FrameSpan）。"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import Field, field_validator, model_validator

from .api import ApiWarning
from .base import BaseSchema, ID_PATTERN
from .time import RationalValue
from .timeline import (
    EasingName,
    ExpressionEventParams,
    LipSyncParams,
    TextHighlightParams,
    TextTypewriterParams,
    TransformMotionParams,
)
from .timeline import TimelineEventEntity


class DslCameraMotionParams(BaseSchema):
    """相机参数输入：camera_shake 允许省略 seed，由编译器注入文档 seed 后转严格 CameraMotionParams。"""

    kind: Literal["camera_pan", "camera_zoom", "camera_shake"]
    target_x: float | None = None
    target_y: float | None = None
    target_zoom: float | None = Field(default=None, gt=0)
    seed: int | None = Field(default=None, ge=0, le=2147483647)

    @model_validator(mode="after")
    def check_kind_fields(self) -> DslCameraMotionParams:
        if self.kind == "camera_pan" and self.target_x is None and self.target_y is None:
            raise ValueError("camera_pan 必须指定 target_x 或 target_y")
        if self.kind == "camera_zoom" and self.target_zoom is None:
            raise ValueError("camera_zoom 必须指定大于 0 的 target_zoom")
        return self


DslParams = Annotated[
    Union[
        TransformMotionParams,
        ExpressionEventParams,
        DslCameraMotionParams,
        LipSyncParams,
        TextTypewriterParams,
        TextHighlightParams,
    ],
    Field(discriminator="kind"),
]


class DslAnchor(BaseSchema):
    mode: Literal["absolute", "audio_relative"] = "absolute"
    audio_clip_instance_id: str | None = Field(default=None, min_length=1, max_length=128)
    offset: str | None = Field(default=None, min_length=1, max_length=32)
    offset_us: int | None = None

    @field_validator("offset", mode="before")
    @classmethod
    def check_offset_str(cls, v):
        if v is not None and (isinstance(v, bool) or not isinstance(v, str) or not v.strip()):
            raise ValueError("anchor.offset 必须是非空十进制秒字符串")
        return v

    @model_validator(mode="after")
    def check_anchor_shape(self) -> DslAnchor:
        if self.mode == "audio_relative" and not self.audio_clip_instance_id:
            raise ValueError("audio_relative 锚点必须指定非空 audio_clip_instance_id")
        if self.mode == "absolute" and self.audio_clip_instance_id is not None:
            raise ValueError("absolute 锚点不能指定 audio_clip_instance_id")
        return self


class DslTimelineItem(BaseSchema):
    kind: Literal["motion", "expression", "camera", "lip_sync", "text"]
    id: str | None = Field(default=None, pattern=ID_PATTERN)
    target: str = Field(min_length=1, max_length=128)
    time_mode: Literal["seconds", "frames"] = "seconds"
    start: str = Field(default="0", min_length=1, max_length=32)
    duration: str = Field(default="0", min_length=1, max_length=32)
    align_to: Literal["microsecond", "frame"] = "microsecond"
    rounding: Literal["half_even", "half_up", "floor", "ceil"] | None = None
    frame_rounding: Literal["floor", "ceil", "half_even"] = "floor"
    start_frame: int | None = Field(default=None, ge=0)
    duration_frames: int | None = Field(default=None, ge=0)
    track_id: str | None = Field(default=None, min_length=1, max_length=80)
    channel: str | None = Field(default=None, min_length=1, max_length=40)
    params: DslParams
    anchor: DslAnchor = Field(default_factory=DslAnchor)
    priority: int = 0
    allow_overlap: bool = False
    easing: EasingName = "linear"

    @field_validator("start", "duration", mode="before")
    @classmethod
    def check_plain_time_strings(cls, v):
        if isinstance(v, bool) or not isinstance(v, str) or not v.strip():
            raise ValueError("DSL start/duration 必须是十进制秒字符串（如 '0.5'）")
        return v

    @model_validator(mode="after")
    def check_item_params_kind(self) -> DslTimelineItem:
        pk = self.params.kind
        ok = (
            (self.kind == "motion" and pk == "transform")
            or (self.kind == "expression" and pk == "expression")
            or (self.kind == "camera" and pk in ("camera_pan", "camera_zoom", "camera_shake"))
            or (self.kind == "lip_sync" and pk == "lip_sync")
            or (self.kind == "text" and pk in ("typewriter", "subtitle_highlight"))
        )
        if not ok:
            raise ValueError(f"item.kind={self.kind} 与 params.kind={pk} 不匹配")
        return self


class AnimationDslDocument(BaseSchema):
    version: Literal[1] = 1
    name: str = Field(default="未命名剧本", min_length=1, max_length=200)
    seed: int = Field(default=42, ge=0, le=2147483647)
    duration: str | None = Field(default=None, min_length=1, max_length=32)
    rounding: Literal["half_even", "half_up", "floor", "ceil"] | None = None
    items: list[DslTimelineItem] = Field(min_length=1, max_length=2000)

    @field_validator("duration", mode="before")
    @classmethod
    def check_duration_str(cls, v):
        if v is not None and (isinstance(v, bool) or not isinstance(v, str) or not v.strip()):
            raise ValueError("duration 必须是非空十进制秒字符串或 null")
        return v


class DslResolvedItemInfo(BaseSchema):
    index: int = Field(ge=0)
    event_id: str
    target_input: str
    resolved_target_instance_id: str
    time_mode_resolved: Literal["microsecond", "frame"]
    start_us_rational: RationalValue
    end_us_rational: RationalValue
    anchor_resolved_start_us_rational: RationalValue | None = None


class DslCompileResult(BaseSchema):
    events: list[TimelineEventEntity] = Field(default_factory=list)
    duration_us: int = Field(ge=0)
    items: list[DslResolvedItemInfo] = Field(default_factory=list)
    warnings: list[ApiWarning] = Field(default_factory=list)
    source_sha256: str = Field(min_length=64, max_length=64)
    fps_num: int = Field(ge=1)
    fps_den: int = Field(ge=1)


class HardConflictInfo(BaseSchema):
    code: str
    message: str
    target_instance_id: str = ""
    channel: str = ""
    event_ids: list[str] = Field(default_factory=list)


class DslPreflightIssue(BaseSchema):
    code: str
    message: str
    severity: Literal["warning", "error"] = "error"


class CompileDslRequest(BaseSchema):
    dsl_text: str | None = Field(default=None, max_length=1_000_000)
    document: AnimationDslDocument | None = None
    merge_with_existing: bool = True
    semantic_check: bool = True

    @model_validator(mode="after")
    def check_one_of_source(self) -> CompileDslRequest:
        if (self.dsl_text is None) == (self.document is None):
            raise ValueError("dsl_text 与 document 必须二选一提供")
        return self


class DslPreviewResponse(BaseSchema):
    compile: DslCompileResult | None = None
    hard_conflicts: list[HardConflictInfo] = Field(default_factory=list)
    can_merge_cleanly: bool
    base_timeline_revision: int = Field(ge=0)
    current_event_count: int = Field(ge=0)
    preview_event_count: int = Field(ge=0)
    issues: list[DslPreflightIssue] = Field(default_factory=list)
    persisted: Literal[False] = False
