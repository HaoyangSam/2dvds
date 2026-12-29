"""文字排版预检（Preflight）请求与报告 Schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from .api import ApiWarning
from .base import BaseSchema, ID_PATTERN
from .scene import SceneDefinition
from .subtitle import AudioAnchorOffsetItem, SubtitleCue
from .timeline import TimelineEventEntity


class TextPreflightRequest(BaseSchema):
    scene: SceneDefinition | None = None
    timeline_events: list[TimelineEventEntity] | None = None
    subtitle_cues: list[SubtitleCue] | None = None
    audio_anchor_starts_us: list[AudioAnchorOffsetItem] = Field(default_factory=list)
    time_us: int = Field(default=0, ge=0)


class TextPreflightFontIssue(BaseSchema):
    font_id: str
    family_name: str = ""
    source_type: str
    text_node_ids: list[str] = Field(default_factory=list)
    cue_ids: list[str] = Field(default_factory=list)
    message: str


class TextPreflightTextIssue(BaseSchema):
    target_kind: Literal["text_node", "subtitle_cue"]
    text_node_id: str
    cue_id: str | None = None
    font_id: str = ""
    overflow_px_x: float = Field(default=0.0, ge=0.0)
    overflow_px_y: float = Field(default=0.0, ge=0.0)
    truncated_graphemes: int = Field(default=0, ge=0)
    characters: list[str] = Field(default_factory=list)
    codepoints: list[str] = Field(default_factory=list)
    features: list[str] = Field(default_factory=list)
    message: str


class TextPreflightReport(BaseSchema):
    ready: bool
    scene_id: str = Field(pattern=ID_PATTERN)
    checked_text_node_count: int = Field(ge=0)
    checked_subtitle_cue_count: int = Field(ge=0)
    missing_fonts: list[TextPreflightFontIssue] = Field(default_factory=list)
    version_mismatch_fonts: list[TextPreflightFontIssue] = Field(default_factory=list)
    overflow_items: list[TextPreflightTextIssue] = Field(default_factory=list)
    ellipsis_truncated_items: list[TextPreflightTextIssue] = Field(default_factory=list)
    unsupported_char_items: list[TextPreflightTextIssue] = Field(default_factory=list)
    unsupported_feature_items: list[TextPreflightTextIssue] = Field(default_factory=list)
    unresolved_audio_anchor_cues: list[str] = Field(default_factory=list)
    warnings: list[ApiWarning] = Field(default_factory=list)
