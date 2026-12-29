"""渲染中间表示（IR）纯数据模型：渲染器只读快照，不接触数据库。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.schemas.asset import ResourceRef
from app.schemas.base import BaseSchema
from app.schemas.geometry import Affine2D, GeometrySize
from app.schemas.project import ProjectMediaSettings
from app.schemas.text import ColorValue, TextHighlightSpan, TextStyle


class TextRenderPayload(BaseSchema):
    content: str
    style: TextStyle
    geometry: GeometrySize
    text_kind: Literal["subtitle", "title", "label", "dialogue"] | None = None
    box_mode: Literal["fixed", "auto"] | None = None
    visible_grapheme_count: int | None = Field(default=None, ge=0)
    highlight: TextHighlightSpan | None = None
    subtitle_active: bool = True


class RenderNode(BaseSchema):
    id: str = Field(min_length=1)
    kind: Literal["background", "image", "character_part", "text", "effect"]
    local_matrix: Affine2D
    world_matrix: Affine2D
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    layer_path: list[int] = Field(default_factory=list)
    visible: bool = True
    asset_ref: ResourceRef | None = None
    color: ColorValue | None = None
    text: TextRenderPayload | None = None
    children: list[RenderNode] = Field(default_factory=list)


RenderNode.model_rebuild()


class RenderSceneSnapshot(BaseSchema):
    scene_id: str
    time_us: int = Field(ge=0)
    frame_index: int | None = Field(default=None, ge=0)
    media: ProjectMediaSettings
    seed: int
    nodes: list[RenderNode] = Field(default_factory=list)
