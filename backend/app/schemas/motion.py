"""表情映射、动作模板与场景时间轴强类型 Schema（阶段 5 起场景时间轴含 lip_sync 与音频锚点）。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Union

from pydantic import Field, field_validator, model_validator

from .api import ApiWarning
from .model_adapter import AiGenerationOrigin, AiGenerationRecord
from .base import BaseSchema, ID_PATTERN
from .character import COMMAND_ID_PATTERN
from .persistence import ProjectSnapshotHeader
from .scene import SceneDefinition
from .subtitle import AudioAnchorOffsetItem, SubtitleCue
from .time import TimeSpan
from .timeline import (
    CameraMotionParams,
    EasingName,
    ExpressionEventParams,
    ExpressionName,
    TimelineEventEntity,
    TransformMotionParams,
)

STAGE3_TIMELINE_EVENT_KINDS = ("motion", "expression", "camera", "text")


SCENE_TIMELINE_EVENT_KINDS = ("motion", "expression", "camera", "text", "lip_sync")


def _validate_stage3_timeline_event_list(events: list[TimelineEventEntity]) -> list[TimelineEventEntity]:
    """场景时间轴事件列表校验（自阶段 5 起开放 lip_sync 与 absolute/audio_relative 锚点）。"""
    ids: set[str] = set()
    for ev in events:
        if ev.event_kind not in SCENE_TIMELINE_EVENT_KINDS:
            raise ValueError(f"场景时间轴不支持 event_kind={ev.event_kind}")
        if ev.anchor.anchor_mode not in ("absolute", "audio_relative"):
            raise ValueError(f"场景时间轴事件不支持锚点模式 {ev.anchor.anchor_mode}")
        if ev.id in ids:
            raise ValueError(f"时间轴事件 id 重复：{ev.id}")
        ids.add(ev.id)
    return events


class ExpressionPartOverride(BaseSchema):
    """单部件在某表情下的覆盖参数：未给出的字段自动回落原部件属性。"""

    component_id: str = Field(pattern=ID_PATTERN)
    asset_id: str | None = Field(default=None, pattern=ID_PATTERN)
    asset_revision: int | None = Field(default=None, ge=1)
    override_x: float | None = None
    override_y: float | None = None
    override_scale_x: float | None = None
    override_scale_y: float | None = None
    override_rotation: float | None = None
    override_opacity: float | None = Field(default=None, ge=0.0, le=1.0)
    override_visible: bool | None = None

    @model_validator(mode="after")
    def check_non_empty_and_pair(self) -> ExpressionPartOverride:
        if (self.asset_id is None) != (self.asset_revision is None):
            raise ValueError("换图时 asset_id 与 asset_revision 必须同时提供或同时为空")
        override_fields = (
            self.asset_id,
            self.override_x,
            self.override_y,
            self.override_scale_x,
            self.override_scale_y,
            self.override_rotation,
            self.override_opacity,
            self.override_visible,
        )
        if all(v is None for v in override_fields):
            raise ValueError("表情覆盖行不能为空（至少提供换图版本或一项 override_*）")
        return self


class ExpressionMapping(BaseSchema):
    expression: ExpressionName
    overrides: list[ExpressionPartOverride] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def check_unique_components(self) -> ExpressionMapping:
        cids = [o.component_id for o in self.overrides]
        if len(set(cids)) != len(cids):
            raise ValueError(f"表情 {self.expression} 内存在重复的 component_id 覆盖")
        return self


class ExpressionMapPayload(BaseSchema):
    expressions: list[ExpressionMapping] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def check_unique_expressions(self) -> ExpressionMapPayload:
        names = [m.expression for m in self.expressions]
        if len(set(names)) != len(names):
            raise ValueError("表情映射中同一 expression 不能重复出现")
        return self


class SaveExpressionMapRequest(BaseSchema):
    base_revision: int = Field(ge=0)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    expressions: list[ExpressionMapping] = Field(default_factory=list, max_length=8)

    @field_validator("expressions")
    @classmethod
    def check_payload(cls, value: list[ExpressionMapping]) -> list[ExpressionMapping]:
        ExpressionMapPayload(expressions=value)
        return value


class ExpressionMapView(BaseSchema):
    character_id: str = Field(pattern=ID_PATTERN)
    exists: bool
    revision: int = Field(ge=0)
    expressions: list[ExpressionMapping] = Field(default_factory=list)
    updated_at: datetime | None = None
    idempotent_replay: bool = False


# ---- 动作模板事件（相对模板起点的局部时间偏移，无 target_instance_id / anchor） ----


class ActionPresetMotionEvent(BaseSchema):
    kind: Literal["motion"] = "motion"
    channel: Literal["position", "rotation", "scale", "opacity"]
    span: TimeSpan
    easing: EasingName = "linear"
    priority: int = 0
    allow_overlap: bool = False
    params: TransformMotionParams


class ActionPresetExpressionEvent(BaseSchema):
    kind: Literal["expression"] = "expression"
    channel: Literal["expression"] = "expression"
    span: TimeSpan
    easing: EasingName = "linear"
    priority: int = 0
    allow_overlap: bool = False
    params: ExpressionEventParams


class ActionPresetCameraEvent(BaseSchema):
    kind: Literal["camera"] = "camera"
    channel: Literal["camera"] = "camera"
    span: TimeSpan
    easing: EasingName = "linear"
    priority: int = 0
    allow_overlap: bool = False
    params: CameraMotionParams


ActionPresetEvent = Annotated[
    Union[ActionPresetMotionEvent, ActionPresetExpressionEvent, ActionPresetCameraEvent],
    Field(discriminator="kind"),
]


def _span_end_in_us_exact_num(span: TimeSpan) -> int:
    """Schema 层仅对 microsecond span 做精确整数时长边界比较；frame span 由服务层按 fps 精确校验。"""
    if span.mode == "microsecond":
        return span.end_us  # type: ignore[union-attr]
    return 0


class ActionPreset(BaseSchema):
    action_id: str = Field(pattern=ID_PATTERN)
    builtin: bool = False
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    duration_us: int = Field(gt=0)
    events: list[ActionPresetEvent] = Field(default_factory=list, max_length=500)
    schema_version: int = Field(default=1, ge=1)
    revision: int = Field(default=1, ge=1)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @model_validator(mode="after")
    def check_events_within_duration(self) -> ActionPreset:
        for ev in self.events:
            if ev.span.mode == "microsecond" and ev.span.end_us > self.duration_us:  # type: ignore[union-attr]
                raise ValueError(f"动作模板事件结束时间超出模板时长 {self.duration_us}us")
        return self


class ActionPresetListResponse(BaseSchema):
    builtin_items: list[ActionPreset] = Field(default_factory=list)
    custom_items: list[ActionPreset] = Field(default_factory=list)


class CreateActionPresetRequest(BaseSchema):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    duration_us: int = Field(gt=0)
    events: list[ActionPresetEvent] = Field(default_factory=list, max_length=500)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)


class SaveActionPresetRequest(BaseSchema):
    base_revision: int = Field(ge=1)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    duration_us: int = Field(gt=0)
    events: list[ActionPresetEvent] = Field(default_factory=list, max_length=500)


class ActionPresetDeleteResult(BaseSchema):
    deleted: bool
    action_id: str = Field(pattern=ID_PATTERN)


# ---- 场景时间轴 ----


def _validate_events_field(value: list[TimelineEventEntity]) -> list[TimelineEventEntity]:
    return _validate_stage3_timeline_event_list(value)


class SaveSceneTimelineRequest(BaseSchema):
    base_revision: int = Field(ge=0)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    duration_us: int = Field(default=0, ge=0)
    events: list[TimelineEventEntity] = Field(default_factory=list, max_length=20000)
    ai_origin: AiGenerationOrigin | None = None

    @field_validator("events")
    @classmethod
    def validate_events(cls, value: list[TimelineEventEntity]) -> list[TimelineEventEntity]:
        return _validate_events_field(value)


class SceneTimelineView(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    exists: bool
    duration_us: int = Field(default=0, ge=0)
    events: list[TimelineEventEntity] = Field(default_factory=list)
    revision: int = Field(ge=0)
    updated_at: datetime | None = None
    idempotent_replay: bool = False


class SaveSceneTimelineResult(BaseSchema):
    committed: bool
    snapshot_synced: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    timeline: SceneTimelineView
    warnings: list[ApiWarning] = Field(default_factory=list)
    ai_generation_record: AiGenerationRecord | None = None


class SceneTimelineSnapshotData(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    duration_us: int = Field(default=0, ge=0)
    events: list[TimelineEventEntity] = Field(default_factory=list, max_length=20000)

    @field_validator("events")
    @classmethod
    def validate_events(cls, value: list[TimelineEventEntity]) -> list[TimelineEventEntity]:
        return _validate_events_field(value)


class SceneTimelineSnapshotFile(BaseSchema):
    """scenes/<scene_id>.timeline.json 信封；序列化使用 by_alias=True 输出 _snapshot。"""

    snapshot_info: ProjectSnapshotHeader = Field(alias="_snapshot")
    data: SceneTimelineSnapshotData

    model_config = {
        **BaseSchema.model_config,
        "populate_by_name": True,
    }


class SceneTimelineSnapshotStatusResponse(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    relative_path: str
    db_revision: int = Field(ge=1)
    snapshot_revision: int | None = Field(default=None, ge=1)
    file_revision: int | None = Field(default=None, ge=1)
    status: Literal["pending_export", "synced", "export_failed"]
    content_sha256: str | None = None
    last_error: str | None = None


class SceneTimelinePreviewRequest(BaseSchema):
    """基于请求草稿（不写库）计算给定时刻的求值结果与场景 IR。"""

    scene: SceneDefinition
    timeline_events: list[TimelineEventEntity] = Field(default_factory=list, max_length=20000)
    subtitle_cues: list[SubtitleCue] | None = None
    audio_anchor_starts_us: list[AudioAnchorOffsetItem] = Field(default_factory=list)
    time_us: int = Field(default=0, ge=0)
    frame_index: int | None = Field(default=None, ge=0)
    seed: int = 0

    @field_validator("timeline_events")
    @classmethod
    def validate_events(cls, value: list[TimelineEventEntity]) -> list[TimelineEventEntity]:
        return _validate_events_field(value)
