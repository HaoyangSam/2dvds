"""阶段 7 整片帧光栅合成纯渲染器（0 依赖数据库）。

输入 RenderSceneSnapshot（已含相机矩阵、时间轴求值与字幕激活结果）与外部注入的图片/字体解析器，
在 Pillow RGBA 画布上按扁平绘制顺序合成：
- 纯色背景 + 背景图 / 道具图 / 角色部件：按 world_matrix 做逆向仿射映射（Konva 锚点语义一致）；
- 文字与字幕：仅对 node.visible 且 node.text.subtitle_active 的 text 节点调用真实 FreeType 光栅器一次；
  字幕管理节点在非激活帧 subtitle_active=False 自然跳过，非字幕管理文字恒为 True，绝不重复叠加字幕层。
"""
from __future__ import annotations

import io
import json
import math
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from PIL import Image

from app.core.errors import DomainError
from app.renderers.ir import RenderNode, RenderSceneSnapshot
from app.renderers.text_render import render_text_png, text_canvas_origin_offset
from app.schemas.geometry import Affine2D
from app.schemas.text import TextStyle


class FontResolveLike(Protocol):
    status: str
    font_path: Path | None
    face_index: int
    fvar_tags: tuple[str, ...]
    fvar_defaults: tuple[float, ...]
    wght_min: float | None
    wght_max: float | None
    message: str


def affine_to_pil_inverse(
    m: Affine2D,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> tuple[float, float, float, float, float, float]:
    """计算 PIL Image.transform(AFFINE) 的逆向系数 (a,b,c,d,e,f)。

    正向映射定义：源图像素 (u, v) 先平移 (offset_x, offset_y) 到节点局部坐标 (u+offset_x, v+offset_y)，
    再经 world_matrix 变换到输出画布坐标 (x, y)：
        x = m.a*(u+ox) + m.c*(v+oy) + m.e
        y = m.b*(u+ox) + m.d*(v+oy) + m.f
    PIL 需要逆向公式 u = a*x + b*y + c, v = d*x + e*y + f。
    """
    det = float(m.a) * float(m.d) - float(m.b) * float(m.c)
    if abs(det) < 1e-12:
        raise ValueError("world_matrix 行列式接近 0（缩放为 0），无法计算逆向仿射矩阵")
    ia = float(m.d) / det
    ib = -float(m.c) / det
    id_ = -float(m.b) / det
    ie = float(m.a) / det
    ae = float(m.a) * offset_x + float(m.c) * offset_y + float(m.e)
    af = float(m.b) * offset_x + float(m.d) * offset_y + float(m.f)
    ic = -(ia * ae + ib * af)
    if_ = -(id_ * ae + ie * af)
    return (ia, ib, ic, id_, ie, if_)


def _variation_axes(rf: Any, font_weight: int) -> list[int] | None:
    tags = tuple(getattr(rf, "fvar_tags", ()) or ())
    if not tags or "wght" not in tags:
        return None
    w = float(font_weight)
    wmin = getattr(rf, "wght_min", None)
    wmax = getattr(rf, "wght_max", None)
    if wmin is not None:
        w = max(w, float(wmin))
    if wmax is not None:
        w = min(w, float(wmax))
    wi = int(round(w))
    defaults = tuple(getattr(rf, "fvar_defaults", ()) or ())
    return [wi if t == "wght" else int(round(d)) for t, d in zip(tags, defaults)]


def _apply_opacity(img: Image.Image, opacity: float) -> Image.Image:
    op = max(0.0, min(1.0, float(opacity)))
    if op >= 0.999:
        return img
    if op <= 0.0:
        return Image.new("RGBA", img.size, (0, 0, 0, 0))
    out = img.copy()
    lut = [int(round(i * op)) for i in range(256)]
    out.putalpha(out.getchannel("A").point(lut))
    return out


class FrameRasterizer:
    """带跨帧缓存的帧光栅器：缓存源图与静态文字 PNG，避免逐帧重复解码/FreeType 排版。

    - base_sizes_by_node_id：RenderNode.id → (base_width, base_height)（含角色部件 `node_id:comp_id`）；
    - subtitle_managed_node_ids：本场景受字幕表管理的文字节点 ID 集合（用于 burn_subtitles=False 过滤）；
    - burn_subtitles：False 时跳过受字幕表管理的文字节点（非字幕普通文字仍正常绘制）。
    """

    def __init__(
        self,
        *,
        base_sizes_by_node_id: Mapping[str, tuple[float, float]],
        image_path_loader: Callable[[str, int], Path],
        font_resolver: Callable[[Any, int], Any],
        subtitle_managed_node_ids: set[str] | None = None,
        burn_subtitles: bool = True,
        max_image_cache_items: int = 32,
        max_image_cache_bytes: int = 256 * 1024 * 1024,
        max_text_cache_items: int = 128,
        max_text_cache_bytes: int = 128 * 1024 * 1024,
    ) -> None:
        self.base_sizes = base_sizes_by_node_id
        self.image_path_loader = image_path_loader
        self.font_resolver = font_resolver
        self.subtitle_managed_node_ids = subtitle_managed_node_ids or set()
        self.burn_subtitles = burn_subtitles
        self.max_image_cache_items = max(1, min(32, int(max_image_cache_items)))
        self.max_image_cache_bytes = max(1024 * 1024, min(256 * 1024 * 1024, int(max_image_cache_bytes)))
        self.max_text_cache_items = max(1, min(128, int(max_text_cache_items)))
        self.max_text_cache_bytes = max(1024 * 1024, min(128 * 1024 * 1024, int(max_text_cache_bytes)))
        self._image_cache: OrderedDict[tuple[str, int], Image.Image] = OrderedDict()
        self._text_cache: OrderedDict[str, Image.Image] = OrderedDict()
        self._text_offsets: dict[str, tuple[int, int]] = {}
        self._image_cache_bytes = 0
        self._text_cache_bytes = 0

    @staticmethod
    def _img_nbytes(im: Image.Image) -> int:
        return int(im.width) * int(im.height) * 4

    def clear_caches(self) -> None:
        for im in self._image_cache.values():
            im.close()
        for im in self._text_cache.values():
            im.close()
        self._image_cache.clear()
        self._text_cache.clear()
        self._text_offsets.clear()
        self._image_cache_bytes = 0
        self._text_cache_bytes = 0

    def stats(self) -> dict[str, int]:
        return {
            "image_items": len(self._image_cache),
            "image_bytes": sum(self._img_nbytes(im) for im in self._image_cache.values()),
            "max_image_items": self.max_image_cache_items,
            "max_image_bytes": self.max_image_cache_bytes,
            "text_items": len(self._text_cache),
            "text_bytes": sum(self._img_nbytes(im) for im in self._text_cache.values()),
            "max_text_items": self.max_text_cache_items,
            "max_text_bytes": self.max_text_cache_bytes,
        }

    def _load_source_image(self, asset_id: str, asset_revision: int) -> Image.Image:
        key = (asset_id, int(asset_revision))
        im = self._image_cache.get(key)
        if im is not None:
            self._image_cache.move_to_end(key)
            return im
        p = self.image_path_loader(asset_id, int(asset_revision))
        try:
            opened = Image.open(p)
            im = opened.convert("RGBA")
            opened.close()
        except Exception as exc:
            raise DomainError(
                "EXPORT_IMAGE_DECODE_FAILED",
                f"图片素材无法解码：{asset_id} v{asset_revision}（{p}）：{exc}",
                source="frame_renderer",
            ) from exc
        nbytes = self._img_nbytes(im)
        if nbytes > self.max_image_cache_bytes:
            # 单图超过缓存字节预算时不入库，返回临时图（调用方 transform 后由 GC/显式释放处理）
            return im
        self._image_cache[key] = im
        self._image_cache.move_to_end(key)
        while len(self._image_cache) > self.max_image_cache_items or sum(self._img_nbytes(v) for v in self._image_cache.values()) > self.max_image_cache_bytes:
            self._image_cache.popitem(last=False)[1].close()
        return im

    def _render_image_node(self, node: RenderNode) -> tuple[Image.Image, tuple[float, float, float, float, float, float], tuple[float, float, float, float]] | None:
        ref = node.asset_ref
        if ref is None or not ref.asset_id or ref.asset_revision is None:
            return None
        src = self._load_source_image(ref.asset_id, ref.asset_revision)
        bw, bh = self.base_sizes.get(node.id, (float(src.width), float(src.height)))
        target_w = max(1, int(round(bw)))
        target_h = max(1, int(round(bh)))
        layer_img = src if src.size == (target_w, target_h) else src.resize((target_w, target_h), Image.Resampling.LANCZOS)
        # 源局部矩形 4 角经正向 world_matrix 的屏幕包围盒
        m = node.world_matrix
        corners = [(m.a * u + m.c * v + m.e, m.b * u + m.d * v + m.f) for u, v in ((0.0, 0.0), (float(layer_img.width), 0.0), (0.0, float(layer_img.height)), (float(layer_img.width), float(layer_img.height)))]
        bbox = (min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners), max(c[1] for c in corners))
        return _apply_opacity(layer_img, node.opacity), affine_to_pil_inverse(m, 0.0, 0.0), bbox

    def _render_text_node(self, node: RenderNode) -> tuple[Image.Image, tuple[float, float, float, float, float, float], tuple[float, float, float, float]] | None:
        payload = node.text
        if payload is None or not payload.content or not payload.subtitle_active:
            return None
        if not self.burn_subtitles and node.id in self.subtitle_managed_node_ids:
            return None
        st: TextStyle = payload.style
        rf = self.font_resolver(st.font, int(st.font_weight))
        if getattr(rf, "status", "") != "resolved" or getattr(rf, "font_path", None) is None:
            raise DomainError(
                "EXPORT_FONT_MISSING",
                f"文字节点 {node.id} 字体不可用（{getattr(rf, 'status', '?')}）：{getattr(rf, 'message', '')}，禁止静默替换字体",
                source="frame_renderer",
            )
        vaxes = _variation_axes(rf, int(st.font_weight))
        bw, bh = payload.geometry.base_width, payload.geometry.base_height
        hl_key = payload.highlight.model_dump_json() if payload.highlight is not None else ""
        cache_key = json.dumps(
            [
                payload.content,
                st.model_dump(mode="json"),
                round(float(bw), 4),
                round(float(bh), 4),
                payload.box_mode or "fixed",
                str(rf.font_path),
                int(getattr(rf, "face_index", 0) or 0),
                vaxes,
                hl_key,
            ],
            ensure_ascii=False,
            sort_keys=True,
        )
        img = self._text_cache.get(cache_key)
        if img is not None:
            self._text_cache.move_to_end(cache_key)
            crop_x, crop_y = self._text_offsets.get(cache_key, (0, 0))
        else:
            try:
                png_bytes, _ = render_text_png(
                    content=payload.content,
                    style=st,
                    base_width=float(bw),
                    base_height=float(bh),
                    box_mode=payload.box_mode or "fixed",
                    font_path=rf.font_path,  # type: ignore[arg-type]
                    face_index=int(getattr(rf, "face_index", 0) or 0),
                    variation_axes=vaxes,
                    highlight=payload.highlight,
                    scale=1.0,
                )
            except OSError as exc:
                raise DomainError(
                    "EXPORT_FONT_MISSING",
                    f"字体文件 FreeType 光栅化失败（{rf.font_path}）：{exc}",
                    source="frame_renderer",
                ) from exc
            with Image.open(io.BytesIO(png_bytes)) as tmp:
                rendered_full = tmp.convert("RGBA")
            # 预裁全透明边缘以缩小后续仿射重采样的目标包围盒（像素等价：通过偏移修正仿射常数项）
            crop_box = rendered_full.getbbox()
            if crop_box is None:
                rendered_full.close()
                return None
            if crop_box != (0, 0, rendered_full.width, rendered_full.height):
                rendered = rendered_full.crop(crop_box)
                rendered_full.close()
                ox_px, oy_px = int(crop_box[0]), int(crop_box[1])
            else:
                rendered = rendered_full
                ox_px, oy_px = 0, 0
            crop_x, crop_y = ox_px, oy_px
            if self._img_nbytes(rendered) <= self.max_text_cache_bytes:
                self._text_cache[cache_key] = rendered
                self._text_offsets[cache_key] = (crop_x, crop_y)
                while (
                    len(self._text_cache) > self.max_text_cache_items
                    or sum(self._img_nbytes(v) for v in self._text_cache.values()) > self.max_text_cache_bytes
                ):
                    old_key, old_im = self._text_cache.popitem(last=False)
                    self._text_offsets.pop(old_key, None)
                    old_im.close()
            img = rendered
        margin = text_canvas_origin_offset(st, 1.0)
        m = node.world_matrix
        ox_l, oy_l = float(crop_x) - float(margin), float(crop_y) - float(margin)
        tw, th = float(img.width), float(img.height)
        # 裁剪后文字图 4 角对应节点局部点 (u+crop_x-margin, v+crop_y-margin) 的屏幕包围盒
        corners = [(m.a * (u + ox_l) + m.c * (v + oy_l) + m.e, m.b * (u + ox_l) + m.d * (v + oy_l) + m.f) for u, v in ((0.0, 0.0), (tw, 0.0), (0.0, th), (tw, th))]
        bbox = (min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners), max(c[1] for c in corners))
        return _apply_opacity(img, node.opacity), affine_to_pil_inverse(m, ox_l, oy_l), bbox

    def render_snapshot(self, snapshot: RenderSceneSnapshot, *, black_mix: float = 0.0) -> Image.Image:
        """合成单帧 RGBA 图像；black_mix ∈ [0,1] 表示向纯黑混合比例（用于镜头黑场淡入淡出，1 为纯黑）。"""
        w, h = int(snapshot.media.width), int(snapshot.media.height)
        bg = (28, 33, 44, 255)
        for n in snapshot.nodes:
            if n.kind == "background" and n.asset_ref is None and n.color is not None:
                bg = (
                    int(round(max(0.0, min(1.0, n.color.r)) * 255)),
                    int(round(max(0.0, min(1.0, n.color.g)) * 255)),
                    int(round(max(0.0, min(1.0, n.color.b)) * 255)),
                    int(round(max(0.0, min(1.0, n.color.a)) * 255)),
                )
                break
        canvas = Image.new("RGBA", (w, h), bg)
        for node in snapshot.nodes:
            if not node.visible or node.opacity <= 0.0:
                continue
            prepared = None
            if node.kind == "text":
                prepared = self._render_text_node(node)
            elif node.asset_ref is not None and node.kind in ("background", "image", "character_part"):
                prepared = self._render_image_node(node)
            if prepared is None:
                continue
            layer_img, coeffs, bbox = prepared
            # 纯整数平移（无旋转/缩放且平移为整数像素）与 BICUBIC 采样结果逐位一致，直接合成免重采样
            if (
                abs(coeffs[0] - 1.0) < 1e-9
                and abs(coeffs[1]) < 1e-9
                and abs(coeffs[3]) < 1e-9
                and abs(coeffs[4] - 1.0) < 1e-9
                and abs(coeffs[2] - round(coeffs[2])) < 1e-6
                and abs(coeffs[5] - round(coeffs[5])) < 1e-6
            ):
                dx = int(round(-coeffs[2]))
                dy = int(round(-coeffs[5]))
                if dx < w and dy < h and dx + layer_img.width > 0 and dy + layer_img.height > 0:
                    canvas.alpha_composite(layer_img, dest=(dx, dy))
                continue
            min_x, min_y, max_x, max_y = bbox
            # 裁剪到屏幕包围盒（外扩 1px 余量），仅对目标包围盒做逆向仿射变换，避免全画布 transform 放大计算量
            x0 = max(0, int(math.floor(min_x)) - 1)
            y0 = max(0, int(math.floor(min_y)) - 1)
            x1 = min(w, int(math.ceil(max_x)) + 1)
            y1 = min(h, int(math.ceil(max_y)) + 1)
            if x1 <= x0 or y1 <= y0:
                continue
            sub_coeffs = (
                coeffs[0],
                coeffs[1],
                coeffs[2] + coeffs[0] * x0 + coeffs[1] * y0,
                coeffs[3],
                coeffs[4],
                coeffs[5] + coeffs[3] * x0 + coeffs[4] * y0,
            )
            warped = layer_img.transform(
                (x1 - x0, y1 - y0),
                Image.Transform.AFFINE,
                sub_coeffs,
                resample=Image.Resampling.BICUBIC,
            )
            try:
                canvas.alpha_composite(warped, dest=(x0, y0))
            finally:
                warped.close()
        bm = max(0.0, min(1.0, float(black_mix)))
        if bm > 0.0:
            black = Image.new("RGBA", (w, h), (0, 0, 0, 255))
            blended = Image.blend(black, canvas, 1.0 - bm)
            black.close()
            canvas.close()
            return blended
        return canvas

    def render_rgba_bytes(
        self,
        snapshot: RenderSceneSnapshot,
        *,
        out_width: int | None = None,
        out_height: int | None = None,
        black_mix: float = 0.0,
    ) -> bytes:
        img = self.render_snapshot(snapshot, black_mix=black_mix)
        try:
            if out_width is not None and out_height is not None and (img.width != int(out_width) or img.height != int(out_height)):
                resized = img.resize((int(out_width), int(out_height)), Image.Resampling.LANCZOS)
                img.close()
                img = resized
            return img.tobytes()
        finally:
            img.close()


__all__ = ["FrameRasterizer", "affine_to_pil_inverse"]
