"""字幕轨、字幕句、SRT 与音频锚点偏移 Schema（强类型，不含 dict/Any）。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .api import ApiWarning
from .base import BaseSchema, ID_PATTERN
from .character import COMMAND_ID_PATTERN
from .persistence import ProjectSnapshotHeader
from .time import AudioAnchor, TimeSpan


class AudioAnchorOffsetItem(BaseSchema):
    """某音频片段实例在场景时间轴上的当前绝对起点（整数微秒）；用于解析 audio_relative 字幕。"""

    audio_clip_instance_id: str = Field(min_length=1, max_length=200)
    start_us: int


class SubtitleCue(BaseSchema):
    cue_id: str = Field(pattern=ID_PATTERN)
    scene_id: str = Field(pattern=ID_PATTERN)
    text_node_id: str = Field(pattern=ID_PATTERN)
    content: str = Field(min_length=1, max_length=100_000)
    span: TimeSpan
    anchor: AudioAnchor = Field(default_factory=AudioAnchor)
    priority: int = 0
    allow_overlap: bool = False
    enabled: bool = True
    note: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def check_positive_duration(self) -> SubtitleCue:
        if self.span.mode == "microsecond" and self.span.duration_us <= 0:
            raise ValueError("字幕 duration_us 必须大于 0")
        if self.span.mode == "frame" and self.span.duration_frames <= 0:
            raise ValueError("字幕 duration_frames 必须大于 0")
        return self


class SubtitleTrackView(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    exists: bool
    revision: int = Field(ge=0)
    cues: list[SubtitleCue] = Field(default_factory=list)
    updated_at: datetime | None = None
    idempotent_replay: bool = False


class SaveSubtitleTrackRequest(BaseSchema):
    base_revision: int = Field(ge=0)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    cues: list[SubtitleCue] = Field(default_factory=list, max_length=20000)
    audio_anchor_starts_us: list[AudioAnchorOffsetItem] = Field(default_factory=list, max_length=20000)

    @field_validator("cues")
    @classmethod
    def check_unique_cue_ids(cls, value: list[SubtitleCue]) -> list[SubtitleCue]:
        ids = [c.cue_id for c in value]
        if len(ids) != len(set(ids)):
            raise ValueError("字幕 cue_id 不能重复")
        return value


class SaveSubtitleTrackResult(BaseSchema):
    committed: bool
    snapshot_synced: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    track: SubtitleTrackView
    warnings: list[ApiWarning] = Field(default_factory=list)


class SubtitleTrackSnapshotData(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    cues: list[SubtitleCue] = Field(default_factory=list, max_length=20000)


class SubtitleTrackSnapshotFile(BaseSchema):
    """scenes/<scene_id>.subtitles.json 信封；序列化使用 by_alias=True 输出 _snapshot。"""

    snapshot_info: ProjectSnapshotHeader = Field(alias="_snapshot")
    data: SubtitleTrackSnapshotData

    model_config = {
        **BaseSchema.model_config,
        "populate_by_name": True,
    }


class SubtitleTrackSnapshotStatusResponse(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    relative_path: str = ""
    db_revision: int = Field(ge=0)
    snapshot_revision: int | None = Field(default=None, ge=1)
    file_revision: int | None = Field(default=None, ge=1)
    status: Literal["pending_export", "synced", "export_failed"]
    content_sha256: str | None = None
    last_error: str | None = None


class SubtitleShiftRequest(BaseSchema):
    base_revision: int = Field(ge=1)
    timeline_base_revision: int | None = Field(default=None, ge=1)
    text_node_id: str | None = Field(default=None, pattern=ID_PATTERN)
    delta_us: int
    sync_timeline_events: bool = True
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)

    @model_validator(mode="after")
    def check_nonzero_delta(self) -> SubtitleShiftRequest:
        if self.delta_us == 0:
            raise ValueError("shift delta_us 不能为 0")
        return self


class SubtitleShiftResult(BaseSchema):
    track_revision: int = Field(ge=1)
    timeline_revision: int | None = Field(default=None, ge=1)
    shifted_cue_count: int = Field(ge=0)
    shifted_event_count: int = Field(ge=0)
    track_snapshot_synced: bool
    timeline_snapshot_synced: bool


class SrtParsedCue(BaseSchema):
    index_label: str
    content: str
    start_us: int = Field(ge=0)
    duration_us: int = Field(gt=0)


class SrtParseRequest(BaseSchema):
    srt_text: str = Field(min_length=1, max_length=5_000_000)


class SrtParseResponse(BaseSchema):
    items: list[SrtParsedCue] = Field(default_factory=list)
    count: int = Field(ge=0)


class SrtExportRequest(BaseSchema):
    audio_anchor_starts_us: list[AudioAnchorOffsetItem] = Field(default_factory=list, max_length=20000)


def subtitle_snapshot_relative_path(scene_id: str) -> str:
    from .asset import validate_project_relative_path

    return validate_project_relative_path(f"scenes/{scene_id}.subtitles.json")
