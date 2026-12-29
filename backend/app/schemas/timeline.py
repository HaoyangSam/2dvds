"""时间轴事件 Schema：单一 event_kind 判别联合 + 防御性跨字段校验。"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import Field, model_validator

from .base import BaseSchema, ID_PATTERN
from .text import ColorValue
from .time import AudioAnchor, TimeSpan

ExpressionName = Literal[
    "normal", "happy", "sad", "angry",
    "surprised", "hesitant", "afraid", "embarrassed",
]
EasingName = Literal["linear", "ease_in_out", "ease_out"]
Viseme = Literal["A", "E", "I", "O", "U", "MBP", "FV", "REST"]


class TransformMotionParams(BaseSchema):
    kind: Literal["transform"] = "transform"
    target_x: float | None = None
    target_y: float | None = None
    target_scale_x: float | None = None
    target_scale_y: float | None = None
    target_rotation: float | None = None
    target_opacity: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def require_target(self) -> TransformMotionParams:
        if all(
            v is None
            for v in (
                self.target_x, self.target_y, self.target_scale_x, self.target_scale_y,
                self.target_rotation, self.target_opacity,
            )
        ):
            raise ValueError("TransformMotionParams 至少指定一个目标变换字段")
        return self


class ExpressionEventParams(BaseSchema):
    kind: Literal["expression"] = "expression"
    expression: ExpressionName


class CameraMotionParams(BaseSchema):
    kind: Literal["camera_pan", "camera_zoom", "camera_shake"]
    target_x: float | None = None
    target_y: float | None = None
    target_zoom: float | None = Field(default=None, gt=0)
    seed: int | None = None

    @model_validator(mode="after")
    def check_camera_kind(self) -> CameraMotionParams:
        if self.kind == "camera_pan" and self.target_x is None and self.target_y is None:
            raise ValueError("camera_pan 必须指定 target_x 或 target_y")
        if self.kind == "camera_zoom" and self.target_zoom is None:
            raise ValueError("camera_zoom 必须指定大于 0 的 target_zoom")
        if self.kind == "camera_shake" and self.seed is None:
            raise ValueError("camera_shake 必须显式提供固定随机种子 seed")
        return self


class LipSyncParams(BaseSchema):
    kind: Literal["lip_sync"] = "lip_sync"
    viseme: Viseme


class EventCommonFields(BaseSchema):
    id: str = Field(pattern=ID_PATTERN)
    target_instance_id: str = Field(min_length=1)
    track_id: str = Field(min_length=1)
    channel: str = Field(min_length=1)
    span: TimeSpan
    anchor: AudioAnchor = Field(default_factory=AudioAnchor)
    priority: int = 0
    allow_overlap: bool = False
    easing: EasingName = "linear"

    def _allowed_param_kinds(self) -> frozenset[str]:
        raise NotImplementedError

    def _expected_channels(self) -> frozenset[str]:
        raise NotImplementedError

    @model_validator(mode="after")
    def validate_event_consistency(self):
        params = getattr(self, "params", None)
        actual_param_kind = getattr(params, "kind", None)
        allowed_kinds = self._allowed_param_kinds()
        if actual_param_kind not in allowed_kinds:
            raise ValueError(
                f"事件 {self.event_kind} 不允许 params.kind={actual_param_kind}，允许值：{sorted(allowed_kinds)}"
            )
        expected_channels = self._expected_channels()
        if self.channel not in expected_channels:
            raise ValueError(f"事件 {self.event_kind} 的 channel 不允许为 {self.channel}，允许值：{sorted(expected_channels)}")
        return self


class TransformMotionEvent(EventCommonFields):
    event_kind: Literal["motion"] = "motion"
    params: TransformMotionParams

    def _allowed_param_kinds(self) -> frozenset[str]:
        return frozenset({"transform"})

    def _expected_channels(self) -> frozenset[str]:
        return frozenset({"position", "rotation", "scale", "opacity"})


class ExpressionTimelineEvent(EventCommonFields):
    event_kind: Literal["expression"] = "expression"
    params: ExpressionEventParams

    def _allowed_param_kinds(self) -> frozenset[str]:
        return frozenset({"expression"})

    def _expected_channels(self) -> frozenset[str]:
        return frozenset({"expression"})


class CameraTimelineEvent(EventCommonFields):
    event_kind: Literal["camera"] = "camera"
    params: CameraMotionParams

    def _allowed_param_kinds(self) -> frozenset[str]:
        return frozenset({"camera_pan", "camera_zoom", "camera_shake"})

    def _expected_channels(self) -> frozenset[str]:
        return frozenset({"camera"})


class LipSyncTimelineEvent(EventCommonFields):
    event_kind: Literal["lip_sync"] = "lip_sync"
    params: LipSyncParams

    def _allowed_param_kinds(self) -> frozenset[str]:
        return frozenset({"lip_sync"})

    def _expected_channels(self) -> frozenset[str]:
        return frozenset({"lip_sync"})


class TextTypewriterParams(BaseSchema):
    kind: Literal["typewriter"] = "typewriter"
    start_chars: int = Field(default=0, ge=0)
    end_chars: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_char_range(self) -> TextTypewriterParams:
        if self.end_chars is not None and self.end_chars < self.start_chars:
            raise ValueError("typewriter 的 end_chars 必须大于等于 start_chars（或 None 表示全文长度）")
        return self


class TextHighlightParams(BaseSchema):
    kind: Literal["subtitle_highlight"] = "subtitle_highlight"
    from_char: int = Field(default=0, ge=0)
    to_char: int = Field(gt=0)
    color: ColorValue

    @model_validator(mode="after")
    def check_range(self) -> TextHighlightParams:
        if self.to_char <= self.from_char:
            raise ValueError("subtitle_highlight 要求 to_char > from_char")
        return self


class TextTimelineEvent(EventCommonFields):
    event_kind: Literal["text"] = "text"
    params: TextTypewriterParams | TextHighlightParams

    def _allowed_param_kinds(self) -> frozenset[str]:
        return frozenset({"typewriter", "subtitle_highlight"})

    def _expected_channels(self) -> frozenset[str]:
        return frozenset({"typewriter", "highlight"})

    @model_validator(mode="after")
    def validate_text_channel(self) -> TextTimelineEvent:
        if self.channel == "typewriter" and self.params.kind != "typewriter":
            raise ValueError("channel='typewriter' 必须搭配 params.kind='typewriter'")
        if self.channel == "highlight" and self.params.kind != "subtitle_highlight":
            raise ValueError("channel='highlight' 必须搭配 params.kind='subtitle_highlight'")
        return self


TimelineEventEntity = Annotated[
    Union[
        TransformMotionEvent,
        ExpressionTimelineEvent,
        CameraTimelineEvent,
        LipSyncTimelineEvent,
        TextTimelineEvent,
    ],
    Field(discriminator="event_kind"),
]

TIMELINE_EVENT_MODELS: dict[str, type[EventCommonFields]] = {
    "motion": TransformMotionEvent,
    "expression": ExpressionTimelineEvent,
    "camera": CameraTimelineEvent,
    "lip_sync": LipSyncTimelineEvent,
    "text": TextTimelineEvent,
}
