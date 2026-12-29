"""文字对象、文字样式与排版结果 Schema（强类型、可导出 JSON Schema）。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .api import ApiWarning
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


class TextNodeContent(BaseSchema):
    """挂载在 SceneNode.node_kind='text' 上的文字内容定义；节点几何/变换/层级由 SceneNode 统一管理。"""

    text_kind: Literal["subtitle", "title", "label", "dialogue"]
    content: str = Field(max_length=100_000)
    box_mode: Literal["fixed", "auto"] = "fixed"
    style: TextStyle


class TextHighlightSpan(BaseSchema):
    from_char: int = Field(ge=0)
    to_char: int = Field(gt=0)
    color: ColorValue

    @model_validator(mode="after")
    def check_non_empty(self) -> TextHighlightSpan:
        if self.to_char <= self.from_char:
            raise ValueError("TextHighlightSpan 要求 to_char > from_char")
        return self


class UnsupportedCharItem(BaseSchema):
    character: str
    codepoint: int = Field(ge=0)
    codepoint_hex: str = Field(pattern=r"^U\+[0-9A-F]{4,6}$")


class TextLayoutSegment(BaseSchema):
    text: str
    x_offset: float
    width_px: float = Field(ge=0.0)
    source_start_char: int = Field(ge=0)
    source_end_char: int = Field(ge=0)
    is_ellipsis: bool = False


class TextLayoutLine(BaseSchema):
    line_index: int = Field(ge=0)
    text: str
    source_start_char: int = Field(ge=0)
    source_end_char: int = Field(ge=0)
    x_offset: float
    y_offset: float
    width_px: float = Field(ge=0.0)
    is_truncated: bool = False
    segments: list[TextLayoutSegment] = Field(default_factory=list)


class TextLayoutResult(BaseSchema):
    layout_width: float = Field(ge=0.0)
    layout_height: float = Field(ge=0.0)
    content_width_px: float = Field(ge=0.0)
    content_height_px: float = Field(ge=0.0)
    line_height_px: float = Field(gt=0.0)
    line_count: int = Field(ge=0)
    total_grapheme_count: int = Field(ge=0)
    rendered_grapheme_count: int = Field(ge=0)
    overflow_x: bool
    overflow_y: bool
    overflowed: bool
    overflow_px_x: float = Field(ge=0.0)
    overflow_px_y: float = Field(ge=0.0)
    truncated: bool
    truncated_graphemes: int = Field(ge=0)
    lines: list[TextLayoutLine] = Field(default_factory=list)


class TextLayoutBatchRequest(BaseSchema):
    items: list[TextEntity] = Field(default_factory=list, max_length=1000)


class TextFaceInfo(BaseSchema):
    """实际加载的字体字面元信息（用于核对 weight 差异、face_index 与版本差异时的真实字体身份）。"""

    family_name: str = ""
    subfamily_name: str = ""
    postscript_name: str = ""
    face_index: int = Field(default=0, ge=0)
    registered_weight: int = Field(default=400)
    requested_weight: int = Field(default=400)


class TextNodeLayoutItem(BaseSchema):
    id: str = Field(min_length=1)
    ok: bool
    font_status: Literal["resolved", "missing", "version_mismatch"]
    font_face_info: TextFaceInfo | None = None
    layout: TextLayoutResult | None = None
    unsupported_characters: list[UnsupportedCharItem] = Field(default_factory=list)
    unsupported_features: list[str] = Field(default_factory=list)
    warnings: list[ApiWarning] = Field(default_factory=list)
    error_code: str | None = None
    message: str = ""


class TextNodeLayoutBatchResponse(BaseSchema):
    items: list[TextNodeLayoutItem] = Field(default_factory=list)
    elapsed_ms: float = Field(ge=0.0)


class TextRenderPreviewRequest(BaseSchema):
    entity: TextEntity
    scale: float = Field(default=1.0, ge=0.25, le=4.0)
