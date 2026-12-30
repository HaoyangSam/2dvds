"""Pillow FreeType 真实字体光栅渲染纯函数：按排版结果合成 RGBA PNG 字节（不改原文字内容）。"""
from __future__ import annotations

import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.core.text_graphemes import grapheme_clusters
from app.core.text_layout import layout_text_lines
from app.schemas.text import ColorValue, TextHighlightSpan, TextLayoutResult, TextStyle


def _rgba(c: ColorValue, opacity_mul: float = 1.0) -> tuple[int, int, int, int]:
    a = max(0.0, min(1.0, float(c.a) * float(opacity_mul)))
    return (
        int(round(max(0.0, min(1.0, c.r)) * 255.0)),
        int(round(max(0.0, min(1.0, c.g)) * 255.0)),
        int(round(max(0.0, min(1.0, c.b)) * 255.0)),
        int(round(a * 255.0)),
    )


def load_pillow_font(
    font_path: str | Path,
    *,
    font_size_px: float,
    face_index: int = 0,
    variation_axes: list[int] | None = None,
):
    """加载真实字体文件（支持 .ttc face_index 与小数字号）；可选设置可变字体轴值。"""
    font = ImageFont.truetype(str(font_path), size=float(font_size_px), index=int(face_index))
    if variation_axes:
        try:
            font.set_variation_by_axes([int(v) for v in variation_axes])
        except (OSError, ValueError) as exc:
            raise ValueError(f"可变字体轴设置失败：{exc}") from exc
    return font


def text_canvas_origin_offset(style: TextStyle, scale: float = 1.0) -> int:
    """文字光栅画布内排版原点（文本框左上角）的像素边距。

    与 render_text_png 内部 margin 公式严格一致，供整片帧合成器将 PNG 画布原点对齐到节点局部坐标 (0,0)。
    """
    sc = float(scale)
    stroke_px = float(style.stroke.width_px) * sc if style.stroke else 0.0
    blur_px = float(style.shadow.blur_px) * sc if style.shadow else 0.0
    sh_dx = float(style.shadow.offset_x_px) * sc if style.shadow else 0.0
    sh_dy = float(style.shadow.offset_y_px) * sc if style.shadow else 0.0
    return int(math.ceil(stroke_px + blur_px * 2.0 + abs(sh_dx) + abs(sh_dy) + 16.0 * sc))


def render_text_png(
    *,
    content: str,
    style: TextStyle,
    base_width: float,
    base_height: float,
    box_mode: str,
    font_path: str | Path,
    face_index: int = 0,
    variation_axes: list[int] | None = None,
    highlight: TextHighlightSpan | None = None,
    scale: float = 1.0,
) -> tuple[bytes, TextLayoutResult]:
    """用 Pillow FreeType 把真实字体渲染为 PNG bytes 与对应 TextLayoutResult。

    合成顺序：阴影高斯模糊层 → 描边+填充正文 → 高亮填充叠色（仅覆盖高亮 grapheme 区间）。
    同一环境、相同参数输出 PNG 字节完全一致；不修改输入对象。
    """
    sc = float(scale)
    eff_size = float(style.font_size_px) * sc
    # 排版始终用基础字号与基础框宽计算（scale 只改变光栅化分辨率，绝不改变换行/省略结果）
    font_base = load_pillow_font(font_path, font_size_px=float(style.font_size_px), face_index=face_index, variation_axes=variation_axes)
    font = load_pillow_font(font_path, font_size_px=eff_size, face_index=face_index, variation_axes=variation_axes)
    width_cache: dict[str, float] = {}

    def measure_fn(s: str) -> float:
        val = width_cache.get(s)
        if val is None:
            val = float(font_base.getlength(s))
            width_cache[s] = val
        return val

    layout = layout_text_lines(
        content,
        box_width=base_width,
        box_height=base_height,
        font_size_px=float(style.font_size_px),
        line_height_ratio=style.line_height_ratio,
        letter_spacing_px=style.letter_spacing_px,
        align_horizontal=style.align_horizontal,
        align_vertical=style.align_vertical,
        wrap=style.wrap,
        overflow_policy=style.overflow_policy,
        box_mode=box_mode,  # type: ignore[arg-type]
        measure_fn=measure_fn,
    )

    stroke_px = float(style.stroke.width_px) * sc if style.stroke else 0.0
    stroke_int = max(0, int(round(stroke_px)))
    blur_px = float(style.shadow.blur_px) * sc if style.shadow else 0.0
    sh_dx = float(style.shadow.offset_x_px) * sc if style.shadow else 0.0
    sh_dy = float(style.shadow.offset_y_px) * sc if style.shadow else 0.0
    margin = text_canvas_origin_offset(style, sc)

    # 合成斜体（合成字体或缺少斜体字面时按 style.italic 施加确定性右倾斜切，不改变排版坐标与输入对象）
    italic_shear = 0.26 if bool(style.italic) else 0.0
    height_px = max(1, int(math.ceil(layout.layout_height * sc)) + 2 * margin)
    shear_extra_w = int(math.ceil(abs(italic_shear) * height_px)) + 2 if italic_shear else 0
    width_px = max(1, int(math.ceil(layout.layout_width * sc)) + 2 * margin) + shear_extra_w
    canvas = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))

    stroke_rgba = _rgba(style.stroke.color, style.opacity) if style.stroke else (0, 0, 0, 0)

    # 1) 阴影层（按整段文字绘制到独立图层后高斯模糊再合成）
    if style.shadow is not None and style.shadow.color.a > 0:
        shadow_layer = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow_layer)
        sh_fill = _rgba(style.shadow.color, style.opacity)
        for line in layout.lines:
            for seg in line.segments:
                if not seg.text:
                    continue
                sdraw.text(
                    (margin + seg.x_offset * sc + sh_dx, margin + line.y_offset * sc + sh_dy),
                    seg.text,
                    font=font,
                    fill=sh_fill,
                    anchor="la",
                    stroke_width=stroke_int,
                    stroke_fill=sh_fill,
                )
        if blur_px > 0:
            shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=blur_px))
        canvas = Image.alpha_composite(canvas, shadow_layer)

    # 2) 正文（描边 + 填充）
    draw = ImageDraw.Draw(canvas)
    fill_rgba = _rgba(style.fill_color, style.opacity)
    for line in layout.lines:
        for seg in line.segments:
            if not seg.text:
                continue
            draw.text(
                (margin + seg.x_offset * sc, margin + line.y_offset * sc),
                seg.text,
                font=font,
                fill=fill_rgba,
                anchor="la",
                stroke_width=stroke_int,
                stroke_fill=stroke_rgba if style.stroke else fill_rgba,
            )

    # 3) 高亮叠色（按 segment 源 grapheme 区间交集精确偏移）
    if highlight is not None and highlight.to_char > highlight.from_char:
        hl_rgba = _rgba(highlight.color, style.opacity)
        for line in layout.lines:
            for seg in line.segments:
                if seg.is_ellipsis or not seg.text or seg.source_end_char <= seg.source_start_char:
                    continue
                a = max(seg.source_start_char, highlight.from_char)
                b = min(seg.source_end_char, highlight.to_char)
                if a >= b:
                    continue
                seg_g = grapheme_clusters(seg.text)
                seg_len = seg.source_end_char - seg.source_start_char
                if len(seg_g) != seg_len:
                    continue
                rel_a = a - seg.source_start_char
                rel_b = b - seg.source_start_char
                sub_text = "".join(seg_g[rel_a:rel_b])
                pre_w = 0.0
                for idx_g in range(rel_a):
                    pre_w += measure_fn(seg_g[idx_g])
                x_sub = seg.x_offset + pre_w + (style.letter_spacing_px * rel_a if rel_a > 0 else 0.0)
                draw.text(
                    (margin + x_sub * sc, margin + line.y_offset * sc),
                    sub_text,
                    font=font,
                    fill=hl_rgba,
                    anchor="la",
                    stroke_width=0,
                )

    if italic_shear:
        # 输出坐标 (x_out, y_out) 反查输入：x_in = x_out + k*(y_out - height_px)，使顶部向右倾斜且底部不偏移
        canvas = canvas.transform(
            (width_px, height_px),
            Image.Transform.AFFINE,
            (1.0, italic_shear, -italic_shear * height_px, 0.0, 1.0, 0.0),
            resample=Image.Resampling.BICUBIC,
        )

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", compress_level=6)
    return buf.getvalue(), layout


__all__ = ["load_pillow_font", "render_text_png", "text_canvas_origin_offset"]
