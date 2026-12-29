"""文字对象与文字样式 Schema（仅数据结构，阶段 4 才实现排版绘制）。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from .base import BaseSchema, EntityMeta
from .font import FontRef
from .geometry import GeometrySize, LayerState, Transform2D


class ColorValue(BaseSchema):
    r: float = Field(ge=0.0, le=1.0)
    g: float = Field(ge=0.0, le=1.0)
    b: float = Field(ge=0.0, le=1.0)
    a: float = Field(default=1.0, ge=0.0, le=1.0)


class StrokeStyle(BaseSchema):
    color: ColorValue
    width_px: float = Field(gt=0)


class ShadowStyle(BaseSchema):
    color: ColorValue
    offset_x_px: float = 0.0
    offset_y_px: float = 0.0
    blur_px: float = Field(default=0.0, ge=0.0)


class TextStyle(BaseSchema):
    """排版样式参数。文本框基础尺寸统一放在 TextEntity.geometry，避免重复字段。"""

    font: FontRef
    font_size_px: float = Field(gt=0)
    font_weight: int = Field(default=400, ge=100, le=900)
    italic: bool = False
    fill_color: ColorValue = Field(default_factory=lambda: ColorValue(r=0.0, g=0.0, b=0.0, a=1.0))
    stroke: StrokeStyle | None = None
    shadow: ShadowStyle | None = None
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    letter_spacing_px: float = 0.0
    line_height_ratio: float = Field(default=1.2, gt=0.0)
    align_horizontal: Literal["left", "center", "right"] = "left"
    align_vertical: Literal["top", "middle", "bottom"] = "top"
    wrap: bool = True
    overflow_policy: Literal["warn", "ellipsis"] = "warn"


class TextEntity(EntityMeta):
    type: Literal["text"] = "text"
    text_kind: Literal["subtitle", "title", "label", "dialogue"]
    content: str = Field(max_length=100_000)
    geometry: GeometrySize
    box_mode: Literal["fixed", "auto"] = "fixed"
    transform: Transform2D = Field(default_factory=Transform2D)
    layer: LayerState = Field(default_factory=LayerState)
    style: TextStyle
