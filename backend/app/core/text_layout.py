"""纯排版决策内核：换行、auto/fixed 框尺寸、对齐、溢出与省略、片段坐标。

不访问数据库、不加载字体文件、不修改任何输入对象；宽度测量通过注入的 measure_fn 完成，
因此同一套规则可用真实 FreeType 测量（后端）或用确定性宽度表（共享向量与前端 TS）驱动。
"""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Literal

from app.core.text_graphemes import grapheme_clusters
from app.schemas.text import (
    TextLayoutLine,
    TextLayoutResult,
    TextLayoutSegment,
)

EPS = 1e-6


def _paragraph_slices(all_g: list[str]) -> list[tuple[list[str], int]]:
    """按 \\r\\n、\\r、\\n 分行；返回每段 grapheme 列表及该段首字符在整篇 grapheme 序列中的起始索引。"""
    # 用 grapheme 流扫描换行簇（\\r\\n 或 \\r 或 \\n），换行簇自身恰好是 1 个 grapheme
    paragraphs: list[tuple[list[str], int]] = []
    cur: list[str] = []
    seg_start = 0
    for idx, g in enumerate(all_g):
        if g in ("\n", "\r", "\r\n"):
            paragraphs.append((cur, seg_start))
            cur = []
            seg_start = idx + 1
        else:
            cur.append(g)
    paragraphs.append((cur, seg_start))
    return paragraphs


def layout_text_lines(
    content: str,
    *,
    box_width: float,
    box_height: float,
    font_size_px: float,
    line_height_ratio: float = 1.2,
    letter_spacing_px: float = 0.0,
    align_horizontal: Literal["left", "center", "right"] = "left",
    align_vertical: Literal["top", "middle", "bottom"] = "top",
    wrap: bool = True,
    overflow_policy: Literal["warn", "ellipsis"] = "warn",
    box_mode: Literal["fixed", "auto"] = "fixed",
    measure_fn: Callable[[str], float],
) -> TextLayoutResult:
    """对字符串执行纯排版计算。结果中 overflow_* 描述自然排版溢出（省略前），truncated 描述省略截断是否发生。"""
    if box_width <= 0 or box_height <= 0 or font_size_px <= 0 or line_height_ratio <= 0:
        raise ValueError("文本框宽高、字号与行距比必须为正值")

    line_height = float(font_size_px) * float(line_height_ratio)
    all_graphemes = grapheme_clusters(content)
    total_graphemes = len(all_graphemes)

    width_cache: dict[str, float] = {}

    def gw(g: str) -> float:
        val = width_cache.get(g)
        if val is None:
            val = float(measure_fn(g))
            width_cache[g] = val
        return val

    def line_width(cls: list[str]) -> float:
        if not cls:
            return 0.0
        return sum(gw(g) for g in cls) + float(letter_spacing_px) * max(0, len(cls) - 1)

    # 1. 生成自然换行（每行记录源 grapheme 区间 [src_start, src_end)）
    raw_lines: list[tuple[list[str], int, int]] = []
    for pg, p_start in _paragraph_slices(all_graphemes):
        if not pg:
            raw_lines.append(([], p_start, p_start))
            continue
        do_wrap = bool(wrap) and box_mode == "fixed"
        if not do_wrap:
            raw_lines.append((pg, p_start, p_start + len(pg)))
            continue
        i = 0
        plen = len(pg)
        while i < plen:
            j = i
            cur_w = 0.0
            while j < plen:
                w_g = gw(pg[j])
                next_w = w_g if j == i else cur_w + float(letter_spacing_px) + w_g
                if j > i and next_w > box_width + EPS:
                    break
                cur_w = next_w
                j += 1
            raw_lines.append((pg[i:j], p_start + i, p_start + j))
            i = j

    natural_content_w = max((line_width(cl) for cl, _s, _e in raw_lines), default=0.0)
    natural_content_h = float(len(raw_lines)) * line_height

    if box_mode == "fixed":
        box_w = float(box_width)
        box_h = float(box_height)
        raw_ox = natural_content_w - box_w
        raw_oy = natural_content_h - box_h
    else:
        box_w = max(natural_content_w, 1.0)
        box_h = max(natural_content_h, line_height)
        raw_ox = 0.0
        raw_oy = 0.0

    overflow_x = bool(raw_ox > EPS)
    overflow_y = bool(raw_oy > EPS)
    overflow_px_x = max(0.0, raw_ox) if overflow_x else 0.0
    overflow_px_y = max(0.0, raw_oy) if overflow_y else 0.0
    overflowed = overflow_x or overflow_y

    truncated = False
    final_lines_data: list[tuple[list[str], int, int, bool]] = []
    for cl, s0, e0 in raw_lines:
        final_lines_data.append((list(cl), s0, e0, False))

    if overflowed and overflow_policy == "ellipsis" and box_mode == "fixed":
        max_lines = max(1, int(math.floor((box_h + 1e-9) / line_height)))
        need_ellipsis = (len(raw_lines) > max_lines) or overflow_x
        if need_ellipsis:
            kept = final_lines_data[:max_lines]
            last_cl, last_s, last_e, _ = kept[-1]
            n_cl = len(last_cl)

            def w_with_ellipsis(k: int) -> float:
                return line_width(last_cl[:k] + ["…"])

            # 二分查找最长可放下前缀 + '…'（允许 k=0 保底 '…'）
            lo, hi = 0, n_cl
            best_k = -1
            while lo <= hi:
                mid = (lo + hi) // 2
                if w_with_ellipsis(mid) <= box_w + EPS:
                    best_k = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            k = best_k if best_k >= 0 else 0
            kept[-1] = (last_cl[:k], last_s, last_s + k, True)
            final_lines_data = kept
            truncated = True

    rendered_grapheme_count = sum((e0 - s0) for _cl, s0, e0, _t in final_lines_data)
    truncated_graphemes = max(0, total_graphemes - rendered_grapheme_count)

    # 垂直对齐：auto 模式 box_h == content_h，偏移自然为 0
    final_content_h = len(final_lines_data) * line_height
    if align_vertical == "top":
        y_start = 0.0
    elif align_vertical == "middle":
        y_start = (box_h - final_content_h) / 2.0
    else:
        y_start = box_h - final_content_h

    out_lines: list[TextLayoutLine] = []
    for idx, (cl, s0, e0, is_tr) in enumerate(final_lines_data):
        main_text = "".join(cl)
        w_line = line_width(cl)
        if align_horizontal == "left":
            x_off = 0.0
        elif align_horizontal == "center":
            x_off = (box_w - w_line) / 2.0
        else:
            x_off = box_w - w_line
        y_off = y_start + idx * line_height

        segments: list[TextLayoutSegment] = []
        if cl:
            segments.append(
                TextLayoutSegment(
                    text=main_text,
                    x_offset=x_off,
                    width_px=w_line,
                    source_start_char=s0,
                    source_end_char=e0,
                    is_ellipsis=False,
                )
            )
        line_text = main_text
        if is_tr:
            ellipsis_w = gw("…")
            ell_x = x_off + (w_line + float(letter_spacing_px) if cl else 0.0)
            segments.append(
                TextLayoutSegment(
                    text="…",
                    x_offset=ell_x,
                    width_px=ellipsis_w,
                    source_start_char=e0,
                    source_end_char=e0,
                    is_ellipsis=True,
                )
            )
            line_text = main_text + "…"
            w_line_full = line_width(cl + ["…"])
        else:
            w_line_full = w_line

        out_lines.append(
            TextLayoutLine(
                line_index=idx,
                text=line_text,
                source_start_char=s0,
                source_end_char=e0,
                x_offset=x_off,
                y_offset=y_off,
                width_px=w_line_full,
                is_truncated=is_tr,
                segments=segments,
            )
        )

    content_w_final = max((l.width_px for l in out_lines), default=0.0)
    return TextLayoutResult(
        layout_width=box_w,
        layout_height=box_h,
        content_width_px=content_w_final,
        content_height_px=final_content_h,
        line_height_px=line_height,
        line_count=len(out_lines),
        total_grapheme_count=total_graphemes,
        rendered_grapheme_count=rendered_grapheme_count,
        overflow_x=overflow_x,
        overflow_y=overflow_y,
        overflowed=overflowed,
        overflow_px_x=overflow_px_x,
        overflow_px_y=overflow_px_y,
        truncated=truncated,
        truncated_graphemes=truncated_graphemes,
        lines=out_lines,
    )


__all__ = ["layout_text_lines"]


def scene_node_to_text_entity(node: "SceneNode") -> "TextEntity":
    """把场景 text 节点转换为 TextEntity（不改输入对象，字段一一映射供 batch layout / PNG 样张使用）。"""
    from datetime import datetime, timezone

    from app.schemas.scene import SceneNode  # noqa: F401
    from app.schemas.text import TextEntity

    if node.node_kind != "text" or node.text is None:
        raise ValueError(f"节点 {node.node_id} 不是 text 节点或缺少 text 内容，不能转换为 TextEntity")
    now = datetime.now(timezone.utc)
    return TextEntity(
        id=node.node_id,
        name=node.name,
        schema_version=1,
        revision=1,
        created_at=now,
        updated_at=now,
        text_kind=node.text.text_kind,
        content=node.text.content,
        geometry=node.geometry.model_copy(deep=True),
        box_mode=node.text.box_mode,
        transform=node.transform.model_copy(deep=True),
        layer=node.layer.model_copy(deep=True),
        style=node.text.style.model_copy(deep=True),
    )
