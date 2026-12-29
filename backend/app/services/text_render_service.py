"""阶段 4 Text Renderer 服务：真实字体解析、批量排版测量、Pillow 样张光栅渲染与导出前预检。

安全与诚实性纪律：
- 绝不静默替换字体：字体未登记/文件缺失/系统字体不可用一律返回 missing（PNG 接口抛 409 TEXT_FONT_MISSING）；
- 跨项目字体隔离：`font_id` 只在当前打开项目的 `project_fonts` 中查找，找不到即 missing，绝不查询其他项目；
- 不缓存跨请求存活的 FreeType 字体句柄（避免 Windows 文件句柄锁定阻止用户移动/备份字体文件）；
  跨请求只缓存纯数据（SHA-256、TTFont cmap/元数据集合、字符宽度浮点数，key 绑定文件 SHA/大小/mtime），
  FreeType `ImageFont` 仅在单次 batch 请求内部按字体与字号共享并在请求结束时释放；
- 系统字体只引用本机文件路径做测量/样张光栅化，不复制进项目目录，也不经接口分发系统字体文件。
"""
from __future__ import annotations

import math
import sqlite3
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from fontTools.ttLib import TTFont

from app.services.font_metadata import stream_sha256
from app.core.errors import DomainError
from app.core.subtitle_eval import resolve_cue_bounds_us
from app.core.text_layout import layout_text_lines
from app.db.connection import open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.renderers.text_render import load_pillow_font, render_text_png
from app.schemas.api import ApiWarning
from app.schemas.text import (
    TextEntity,
    TextFaceInfo,
    TextLayoutBatchRequest,
    TextNodeLayoutBatchResponse,
    TextNodeLayoutItem,
    TextRenderPreviewRequest,
    TextStyle,
    UnsupportedCharItem,
)
from app.schemas.text_api import (
    TextPreflightFontIssue,
    TextPreflightReport,
    TextPreflightTextIssue,
    TextPreflightRequest,
)
from app.services import scene_snapshot_service as ssnap
from app.services.font_service import _find_system_font_row
from app.services.project_service import ProjectService
from app.core.paths import resolve_within_root

_CACHE_MAX_FONT_META = 32
_CACHE_MAX_SHA = 64
_CACHE_MAX_MEASURE = 131072

# cmap / 元数据纯数据缓存：key=(path_str, size_bytes, mtime_ns, face_index) -> _FontMetaData
_FONT_META_CACHE: OrderedDict[tuple, "_FontMetaData"] = OrderedDict()
# SHA-256 缓存：key=(path_str, size_bytes, mtime_ns) -> sha256_hex
_SHA_CACHE: OrderedDict[tuple, str] = OrderedDict()
# 测量宽度缓存：key=(path_str, sha, face_index, size_px, tuple(variation_axes), grapheme) -> float
_MEASURE_CACHE: OrderedDict[tuple, float] = OrderedDict()


@dataclass
class _FontMetaData:
    cmap_codepoints: set[int]
    family_name: str
    subfamily_name: str
    postscript_name: str
    fvar_tags: tuple[str, ...] = ()
    fvar_defaults: tuple[float, ...] = ()


@dataclass
class ResolvedFont:
    status: str  # resolved | missing | version_mismatch
    font_path: Path | None = None
    face_index: int = 0
    family_name: str = ""
    subfamily_name: str = ""
    postscript_name: str = ""
    registered_weight: int = 400
    is_variable: bool = False
    wght_min: float | None = None
    wght_max: float | None = None
    fvar_tags: tuple[str, ...] = ()
    fvar_defaults: tuple[float, ...] = ()
    message: str = ""
    warnings: list[ApiWarning] = field(default_factory=list)


def _file_stat_key(p: Path) -> tuple[str, int, int] | None:
    try:
        st = p.stat()
        return (str(p), st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _cached_sha256(p: Path) -> str | None:
    k = _file_stat_key(p)
    if k is None:
        return None
    val = _SHA_CACHE.get(k)
    if val is not None:
        _SHA_CACHE.move_to_end(k)
        return val
    sha = stream_sha256(p)
    _SHA_CACHE[k] = sha
    _SHA_CACHE.move_to_end(k)
    while len(_SHA_CACHE) > _CACHE_MAX_SHA:
        _SHA_CACHE.popitem(last=False)
    return sha


def _name_str(font: TTFont, name_id: int) -> str:
    try:
        rec = font["name"].getDebugName(name_id)
        return str(rec or "")
    except Exception:
        return ""


def _load_font_meta(path: Path, face_index: int) -> _FontMetaData:
    key = _file_stat_key(path)
    ck = (str(path), key[1], key[2], face_index) if key else (str(path), 0, 0, face_index)
    cached = _FONT_META_CACHE.get(ck)
    if cached is not None:
        _FONT_META_CACHE.move_to_end(ck)
        return cached
    tt = TTFont(str(path), fontNumber=int(face_index), lazy=False)
    try:
        cmap = tt.getBestCmap() or {}
        codepoints = set(int(cp) for cp in cmap.keys())
        fam = _name_str(tt, 1)
        sub = _name_str(tt, 2)
        ps = _name_str(tt, 6)
        tags: list[str] = []
        defaults: list[float] = []
        if "fvar" in tt:
            for ax in tt["fvar"].axes:
                tags.append(str(ax.axisTag))
                defaults.append(float(ax.defaultValue))
    finally:
        tt.close()  # 立即释放文件句柄，绝不跨请求占用磁盘字体文件
    meta = _FontMetaData(codepoints, fam, sub, ps, tuple(tags), tuple(defaults))
    _FONT_META_CACHE[ck] = meta
    _FONT_META_CACHE.move_to_end(ck)
    while len(_FONT_META_CACHE) > _CACHE_MAX_FONT_META:
        _FONT_META_CACHE.popitem(last=False)
    return meta


def clear_text_render_caches() -> None:
    _FONT_META_CACHE.clear()
    _SHA_CACHE.clear()
    _MEASURE_CACHE.clear()


def get_text_render_cache_stats() -> dict[str, int]:
    return {
        "font_meta_entries": len(_FONT_META_CACHE),
        "sha_entries": len(_SHA_CACHE),
        "measure_entries": len(_MEASURE_CACHE),
    }


def _variation_axes_for_weight(meta: _FontMetaData, font_weight: int) -> list[int] | None:
    if "wght" not in meta.fvar_tags or not meta.fvar_defaults:
        return None
    # 字重轴取 style.font_weight 并由 Pillow 侧/轴范围夹取（此处按整数四舍五入），其余轴用 fvar 默认值
    w = int(max(1, min(1000, int(font_weight))))
    return [w if tag == "wght" else int(round(d)) for tag, d in zip(meta.fvar_tags, meta.fvar_defaults)]


def _resolve_font(
    conn: sqlite3.Connection,
    root: Path,
    project_service: ProjectService,
    font_id: str,
    source_type: str,
    font_weight: int,
) -> ResolvedFont:
    row = conn.execute("SELECT * FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
    if row is None:
        return ResolvedFont(
            status="missing",
            message=f"字体 {font_id} 未在当前项目字体库中登记，禁止跨项目借用或静默替换字体",
        )
    if str(row["source_type"]) != source_type:
        return ResolvedFont(
            status="missing",
            family_name=str(row["family_name"]),
            message=f"字体 {font_id} 在项目库中的 source_type={row['source_type']} 与文字声明 {source_type} 不一致，拒绝静默替换",
        )

    source_kind = str(row["source_type"])
    face_index = int(row["face_index"] or 0)
    reg_weight = int(row["weight"] or 400)
    is_var = bool(row["is_variable"])
    w_min = float(row["wght_min"]) if row["wght_min"] is not None else None
    w_max = float(row["wght_max"]) if row["wght_max"] is not None else None
    expected_sha = row["expected_sha256"] or None

    fpath: Path | None = None
    status = "resolved"
    message = ""
    warnings: list[ApiWarning] = []

    if source_kind == "project_imported":
        font_asset_id = row["font_asset_id"]
        if not font_asset_id:
            return ResolvedFont(status="missing", family_name=str(row["family_name"]), message="导入字体缺少资产绑定记录")
        from app.repositories import asset_repo

        ver = asset_repo.get_asset_version(conn, str(font_asset_id))
        if ver is None:
            return ResolvedFont(status="missing", family_name=str(row["family_name"]), message="导入字体的资产版本记录缺失")
        try:
            fpath = resolve_within_root(root, str(ver["relative_path"]))
        except DomainError as exc:
            return ResolvedFont(status="missing", family_name=str(row["family_name"]), message=f"导入字体相对路径不安全：{exc.message}")
        if not fpath.is_file():
            return ResolvedFont(
                status="missing", family_name=str(row["family_name"]),
                message=f"导入字体文件 {ver['relative_path']} 在项目中缺失（可能已被移动或删除），未做任何替代",
            )
    else:
        with project_service.app_db.connect() as aconn:
            skey = row["system_font_key"] if "system_font_key" in row.keys() else None
            sr = (
                aconn.execute("SELECT * FROM system_fonts WHERE supported=1 AND font_key=?", (skey,)).fetchone()
                if skey else None
            )
            if sr is None:
                sr = _find_system_font_row(aconn, row)
            if sr is None:
                return ResolvedFont(
                    status="missing", family_name=str(row["family_name"]),
                    message=f"当前电脑系统字体缓存中未找到系统字体「{row['family_name']}」，未做任何静默替换",
                )
            sr_dict = dict(sr)
            fpath = Path(str(sr_dict.get("font_file_path") or ""))
            face_index = int(sr_dict.get("face_index") if sr_dict.get("face_index") is not None else face_index)
            if not fpath.is_file():
                return ResolvedFont(
                    status="missing", family_name=str(row["family_name"]),
                    message=f"系统字体文件 {fpath.name} 在本机磁盘不可用，未做任何静默替换",
                )

    sha = _cached_sha256(fpath)
    if sha is not None and expected_sha and sha != expected_sha:
        status = "version_mismatch"
        message = f"字体「{row['family_name']}」当前文件哈希与登记期望哈希不一致（跨机版本差异或文件被改动），排版仍按真实当前文件计算"
        warnings.append(
            ApiWarning(
                code="FONT_VERSION_MISMATCH",
                message=message,
                suggestion="请检查字体样张效果确认排版可接受，或重新导入目标版本字体",
            )
        )

    try:
        meta = _load_font_meta(fpath, face_index)
    except Exception as exc:
        return ResolvedFont(
            status="missing", family_name=str(row["family_name"]), face_index=face_index,
            message=f"字体文件无法被 fontTools 读取（已损坏或格式不受支持）：{type(exc).__name__}: {exc}",
        )

    if not is_var and int(font_weight) != reg_weight:
        warnings.append(
            ApiWarning(
                code="FONT_FACE_STYLE_DIFFERS",
                message=(
                    f"请求的 font_weight={font_weight} 与绑定静态字面字重 {reg_weight} 不同："
                    f"后端排版与样张按真实字面（weight={reg_weight}）渲染，不会伪造合成粗体"
                ),
                suggestion="如需精确字重请在字体面板登记对应字重的字面或选用可变字体",
            )
        )

    family = meta.family_name or str(row["family_name"])
    return ResolvedFont(
        status=status,
        font_path=fpath,
        face_index=face_index,
        family_name=family,
        subfamily_name=meta.subfamily_name or str(row["subfamily_name"]),
        postscript_name=meta.postscript_name or str(row["postscript_name"] or ""),
        registered_weight=reg_weight,
        is_variable=is_var,
        wght_min=w_min,
        wght_max=w_max,
        fvar_tags=meta.fvar_tags,
        fvar_defaults=meta.fvar_defaults,
        message=message,
        warnings=warnings,
    )


def _variation_axes_for(rf: ResolvedFont, font_weight: int) -> list[int] | None:
    if not rf.fvar_tags or "wght" not in rf.fvar_tags:
        return None
    w = font_weight
    if rf.wght_min is not None:
        w = max(w, rf.wght_min)
    if rf.wght_max is not None:
        w = min(w, rf.wght_max)
    w_int = int(round(w))
    return [w_int if tag == "wght" else int(round(d)) for tag, d in zip(rf.fvar_tags, rf.fvar_defaults)]


def detect_unsupported_characters(content: str, cmap: set[int], max_items: int = 100) -> list[UnsupportedCharItem]:
    """列出 cmap 缺失的独立码点；换行、ZWJ、变体选择符、组合附加符号与 Emoji 肤色修饰符不误报。"""
    seen: set[int] = set()
    out: list[UnsupportedCharItem] = []
    for ch in content:
        cp = ord(ch)
        if cp in seen:
            continue
        if ch in ("\n", "\r", "\u200d", "\ufe0e", "\ufe0f"):
            continue
        if 0xE0100 <= cp <= 0xE01EF or 0x1F3FB <= cp <= 0x1F3FF:
            continue
        cat = unicodedata.category(ch)
        if cat in ("Mn", "Me"):  # 组合标记（如 U+0301）通常由基础字形组合或零宽处理，避免对 grapheme 误报
            continue
        if cp not in cmap:
            seen.add(cp)
            out.append(UnsupportedCharItem(character=ch, codepoint=cp, codepoint_hex=f"U+{cp:04X}"))
            if len(out) >= max_items:
                break
    return out


def detect_unsupported_features(content: str) -> list[str]:
    """复杂连写塑形脚本检测：阿拉伯连写与印度系叠合字符不做虚标支持，明确列出特性标签。"""
    has_arabic = False
    has_indic = False
    for ch in content:
        cp = ord(ch)
        if (0x0600 <= cp <= 0x06FF) or (0x0750 <= cp <= 0x077F) or (0x08A0 <= cp <= 0x08FF) or (0xFB50 <= cp <= 0xFDFF) or (0xFE70 <= cp <= 0xFEFF):
            has_arabic = True
        elif 0x0900 <= cp <= 0x0DFF:
            has_indic = True
    feats: list[str] = []
    if has_arabic:
        feats.append("arabic_cursive_shaping")
    if has_indic:
        feats.append("indic_conjunct_shaping")
    return feats


def _make_measure_fn(
    font_obj,
    measure_key_prefix: tuple,
) -> Callable[[str], float]:
    cache: dict[str, float] = {}

    def measure(s: str) -> float:
        v = cache.get(s)
        if v is not None:
            return v
        global_key = (*measure_key_prefix, s)
        gv = _MEASURE_CACHE.get(global_key)
        if gv is not None:
            _MEASURE_CACHE.move_to_end(global_key)
            cache[s] = gv
            return gv
        val = float(font_obj.getlength(s))
        cache[s] = val
        _MEASURE_CACHE[global_key] = val
        _MEASURE_CACHE.move_to_end(global_key)
        while len(_MEASURE_CACHE) > _CACHE_MAX_MEASURE:
            _MEASURE_CACHE.popitem(last=False)
        return val

    return measure


def _compute_layout_with_font(
    font_obj,
    *,
    content: str,
    style: TextStyle,
    box_width: float,
    box_height: float,
    box_mode: str,
    measure_key_prefix: tuple,
):
    mfn = _make_measure_fn(font_obj, measure_key_prefix)
    return layout_text_lines(
        content,
        box_width=float(box_width),
        box_height=float(box_height),
        font_size_px=float(style.font_size_px),
        line_height_ratio=style.line_height_ratio,
        letter_spacing_px=style.letter_spacing_px,
        align_horizontal=style.align_horizontal,
        align_vertical=style.align_vertical,
        wrap=style.wrap,
        overflow_policy=style.overflow_policy,
        box_mode=box_mode,  # type: ignore[arg-type]
        measure_fn=mfn,
    )


def layout_batch(service: ProjectService, req: TextLayoutBatchRequest) -> TextNodeLayoutBatchResponse:
    t0 = time.perf_counter()
    root, db_path = service.require_open_paths()
    # 单次 batch 内部共享 FreeType 字体对象（按 路径+字号+face+variation 分组），请求结束统一释放，不跨请求持有文件句柄
    live_fonts: dict[tuple, object] = {}
    out_items: list[TextNodeLayoutItem] = []
    try:
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            resolved_by_font: dict[tuple[str, str, int], ResolvedFont] = {}
            for ent in req.items:
                fid = ent.style.font.font_id
                stype = ent.style.font.source_type
                fweight = int(ent.style.font_weight)
                rkey = (fid, stype, fweight)
                rf = resolved_by_font.get(rkey)
                if rf is None:
                    rf = _resolve_font(conn, root, service, fid, stype, fweight)
                    resolved_by_font[rkey] = rf

                if rf.status == "missing" or rf.font_path is None:
                    out_items.append(
                        TextNodeLayoutItem(
                            id=ent.id, ok=False, font_status="missing", layout=None,
                            warnings=list(rf.warnings), error_code="TEXT_FONT_MISSING", message=rf.message,
                        )
                    )
                    continue

                vaxes = _variation_axes_for(rf, fweight)
                fkey = (str(rf.font_path), rf.face_index, float(ent.style.font_size_px), tuple(vaxes or ()))
                try:
                    font_obj = live_fonts.get(fkey)
                    if font_obj is None:
                        font_obj = load_pillow_font(
                            rf.font_path,
                            font_size_px=float(ent.style.font_size_px),
                            face_index=rf.face_index,
                            variation_axes=vaxes,
                        )
                        live_fonts[fkey] = font_obj
                    meta = _load_font_meta(rf.font_path, rf.face_index)
                    layout = _compute_layout_with_font(
                        font_obj,
                        content=ent.content,
                        style=ent.style,
                        box_width=ent.geometry.base_width,
                        box_height=ent.geometry.base_height,
                        box_mode=ent.box_mode,
                        measure_key_prefix=(str(rf.font_path), rf.face_index, float(ent.style.font_size_px), tuple(vaxes or ())),
                    )
                    unsup = detect_unsupported_characters(ent.content, meta.cmap_codepoints)
                    feats = detect_unsupported_features(ent.content)
                except Exception as exc:
                    out_items.append(
                        TextNodeLayoutItem(
                            id=ent.id, ok=False, font_status="missing", layout=None,
                            warnings=list(rf.warnings), error_code="TEXT_FONT_MISSING",
                            message=f"字体文件光栅加载失败：{type(exc).__name__}: {exc}",
                        )
                    )
                    continue

                out_items.append(
                    TextNodeLayoutItem(
                        id=ent.id, ok=True, font_status=rf.status,  # type: ignore[arg-type]
                        font_face_info=TextFaceInfo(
                            family_name=rf.family_name,
                            subfamily_name=rf.subfamily_name,
                            postscript_name=rf.postscript_name,
                            face_index=rf.face_index,
                            registered_weight=rf.registered_weight,
                            requested_weight=fweight,
                        ),
                        layout=layout,
                        unsupported_characters=unsup,
                        unsupported_features=feats,
                        warnings=list(rf.warnings),
                        error_code=None,
                        message=rf.message or f"字体匹配：{rf.family_name}（face_index={rf.face_index}）",
                    )
                )
    finally:
        # 显式清空本批 FreeType 引用（CPython 引用计数归零即关闭底层 FreeType 文件流）
        live_fonts.clear()

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 4)
    return TextNodeLayoutBatchResponse(items=out_items, elapsed_ms=max(0.0, elapsed_ms))


def render_preview_png(service: ProjectService, req: TextRenderPreviewRequest) -> tuple[bytes, str, int]:
    root, db_path = service.require_open_paths()
    ent = req.entity
    with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
        rf = _resolve_font(conn, root, service, ent.style.font.font_id, ent.style.font.source_type, ent.style.font_weight)
    if rf.status == "missing" or rf.font_path is None:
        raise DomainError(
            "TEXT_FONT_MISSING",
            f"无法生成文字样张：{rf.message}。软件禁止用默认字体静默替代缺失字体出图",
            category="conflict",
            source="text_render_service",
            details={"font_id": ent.style.font.font_id, "text_entity_id": ent.id},
        )
    vaxes = _variation_axes_for(rf, ent.style.font_weight)
    try:
        png, layout = render_text_png(
            content=ent.content,
            style=ent.style,
            base_width=ent.geometry.base_width,
            base_height=ent.geometry.base_height,
            box_mode=ent.box_mode,
            font_path=rf.font_path,
            face_index=rf.face_index,
            variation_axes=vaxes,
            scale=float(req.scale),
        )
    except OSError as exc:
        raise DomainError(
            "TEXT_FONT_MISSING",
            f"字体文件无法用于 FreeType 光栅化：{exc}",
            category="conflict",
            source="text_render_service",
            details={"font_id": ent.style.font.font_id},
        ) from exc
    return png, rf.status, int(layout.line_count)


def run_text_preflight(service: ProjectService, scene_id: str, req: TextPreflightRequest) -> TextPreflightReport:
    root, db_path = service.require_open_paths()
    warnings: list[ApiWarning] = []

    with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
        if req.scene is not None:
            if req.scene.id != scene_id:
                raise DomainError(
                    "SCENE_ID_MISMATCH",
                    f"预检草稿场景 id={req.scene.id} 与路径 scene_id={scene_id} 不一致",
                    source="text_render_service",
                )
            scene = req.scene
        else:
            from app.services.scene_service import _get_defn_or_404
            scene = _get_defn_or_404(conn, scene_id)

        # 字幕 cues：优先草稿，其次已保存字幕表（若未提供草稿）
        if req.subtitle_cues is not None:
            cues = list(req.subtitle_cues)
        elif current_db_version(conn, PROJECT_MIGRATIONS_DIR) >= 5:
            cues = ssnap.read_subtitle_cues_conn(conn, scene_id)
        else:
            cues = []

        text_nodes = [n for n in scene.nodes if n.node_kind == "text" and n.text is not None]
        node_by_id = {n.node_id: n for n in text_nodes}
        anchor_map = {**ssnap.read_audio_anchor_map_conn(conn, scene_id), **{it.audio_clip_instance_id: int(it.start_us) for it in req.audio_anchor_starts_us}}

        missing_fonts_map: dict[str, TextPreflightFontIssue] = {}
        mismatch_fonts_map: dict[str, TextPreflightFontIssue] = {}

        def _record_font_issue(kind: str, source_type: str, rf: ResolvedFont, font_id: str, node_id: str | None, cue_id: str | None) -> None:
            target_map = missing_fonts_map if kind == "missing" else mismatch_fonts_map
            item = target_map.get(font_id)
            if item is None:
                item = TextPreflightFontIssue(
                    font_id=font_id,
                    family_name=rf.family_name,
                    source_type=source_type,
                    text_node_ids=[],
                    cue_ids=[],
                    message=rf.message,
                )
                target_map[font_id] = item
            if node_id and node_id not in item.text_node_ids:
                item.text_node_ids.append(node_id)
            if cue_id and cue_id not in item.cue_ids:
                item.cue_ids.append(cue_id)

        font_ref_source: dict[str, str] = {}
        layout_cache: dict[str, tuple] = {}  # node_id -> (rf, layout, unsup, feats)
        live_fonts: dict[tuple, object] = {}

        def _layout_for(content: str, n, rf: ResolvedFont, style: TextStyle, bw: float, bh: float, bmode: str):
            fweight = int(style.font_weight)
            vaxes = _variation_axes_for(rf, fweight)
            fkey = (str(rf.font_path), rf.face_index, float(style.font_size_px), tuple(vaxes or ()))
            font_obj = live_fonts.get(fkey)
            if font_obj is None:
                font_obj = load_pillow_font(
                    rf.font_path, font_size_px=float(style.font_size_px), face_index=rf.face_index, variation_axes=vaxes
                )
                live_fonts[fkey] = font_obj
            meta = _load_font_meta(rf.font_path, rf.face_index)
            lay = _compute_layout_with_font(
                font_obj, content=content, style=style, box_width=bw, box_height=bh, box_mode=bmode,
                measure_key_prefix=(str(rf.font_path), rf.face_index, float(style.font_size_px), tuple(vaxes or ())),
            )
            return lay, detect_unsupported_characters(content, meta.cmap_codepoints), detect_unsupported_features(content)

        overflow_items: list[TextPreflightTextIssue] = []
        ellipsis_items: list[TextPreflightTextIssue] = []
        unsup_char_items: list[TextPreflightTextIssue] = []
        unsup_feat_items: list[TextPreflightTextIssue] = []

        def _collect_layout_issues(target_kind: str, n, cue_id: str | None, lay, unsup, feats) -> None:
            style = n.text.style
            common = {
                "target_kind": target_kind,
                "text_node_id": n.node_id,
                "cue_id": cue_id,
                "font_id": style.font.font_id,
            }
            # 仅 warn 策略的自然溢出计入阻断 overflow_items；ellipsis 截断单列非阻断列表
            if lay.overflowed and style.overflow_policy == "warn" and n.text.box_mode == "fixed":
                overflow_items.append(
                    TextPreflightTextIssue(
                        **common,
                        overflow_px_x=float(lay.overflow_px_x),
                        overflow_px_y=float(lay.overflow_px_y),
                        truncated_graphemes=0,
                        message=f"文本在 warn 策略下超出文本框（水平 {lay.overflow_px_x:.2f}px，垂直 {lay.overflow_px_y:.2f}px）",
                    )
                )
            if lay.truncated:
                ellipsis_items.append(
                    TextPreflightTextIssue(
                        **common,
                        overflow_px_x=float(lay.overflow_px_x),
                        overflow_px_y=float(lay.overflow_px_y),
                        truncated_graphemes=int(lay.truncated_graphemes),
                        message=f"ellipsis 策略省略截断 {lay.truncated_graphemes} 个 grapheme（非阻断）",
                    )
                )
            if unsup:
                unsup_char_items.append(
                    TextPreflightTextIssue(
                        **common,
                        characters=[u.character for u in unsup],
                        codepoints=[u.codepoint_hex for u in unsup],
                        message=f"字体 cmap 缺少 {len(unsup)} 个字符（已列入不支持字符，绝不静默替换）",
                    )
                )
            if feats:
                unsup_feat_items.append(
                    TextPreflightTextIssue(
                        **common,
                        features=list(feats),
                        message=f"包含当前排版引擎不支持复杂连写塑形的脚本特性：{', '.join(feats)}",
                    )
                )

        try:
            # 1. 文字节点完整终态文本检查（不受 typewriter 当前可见字数影响）
            node_rf: dict[str, ResolvedFont] = {}
            for n in text_nodes:
                style = n.text.style
                font_ref_source[style.font.font_id] = style.font.source_type
                rf = _resolve_font(conn, root, service, style.font.font_id, style.font.source_type, style.font_weight)
                node_rf[n.node_id] = rf
                for w in rf.warnings:
                    if w not in warnings:
                        warnings.append(w)
                if rf.status == "missing":
                    _record_font_issue("missing", style.font.source_type, rf, style.font.font_id, n.node_id, None)
                    continue
                if rf.status == "version_mismatch":
                    _record_font_issue("mismatch", style.font.source_type, rf, style.font.font_id, n.node_id, None)
                lay, unsup, feats = _layout_for(n.text.content, n, rf, style, n.geometry.base_width, n.geometry.base_height, n.text.box_mode)
                layout_cache[n.node_id] = (lay, unsup, feats)
                _collect_layout_issues("text_node", n, None, lay, unsup, feats)

            # 2. 字幕句检查（目标文字节点的样式与文本框、cue 自身文本；同时检查音频锚点可解析性）
            checked_cues = 0
            unresolved_anchor: list[str] = []
            fps_num, fps_den = int(service.get_current().project.settings.fps_num), int(service.get_current().project.settings.fps_den)
            for c in cues:
                checked_cues += 1
                n = node_by_id.get(c.text_node_id)
                if c.enabled and c.anchor.anchor_mode == "audio_relative":
                    try:
                        resolve_cue_bounds_us(c, fps_num, fps_den, anchor_map)
                    except DomainError as exc:
                        if exc.code in ("AUDIO_ANCHOR_UNRESOLVED", "INVALID_TIME_SPAN"):
                            if c.cue_id not in unresolved_anchor:
                                unresolved_anchor.append(c.cue_id)
                        else:
                            raise
                if not c.enabled or n is None:
                    continue
                rf = node_rf.get(n.node_id)
                if rf is None:
                    continue
                style = n.text.style
                if rf.status == "missing":
                    _record_font_issue("missing", style.font.source_type, rf, style.font.font_id, None, c.cue_id)
                    continue
                if rf.status == "version_mismatch":
                    _record_font_issue("mismatch", style.font.source_type, rf, style.font.font_id, None, c.cue_id)
                lay, unsup, feats = _layout_for(c.content, n, rf, style, n.geometry.base_width, n.geometry.base_height, n.text.box_mode)
                _collect_layout_issues("subtitle_cue", n, c.cue_id, lay, unsup, feats)
        finally:
            live_fonts.clear()

        missing_fonts = sorted(missing_fonts_map.values(), key=lambda x: x.font_id)
        version_mismatch_fonts = sorted(mismatch_fonts_map.values(), key=lambda x: x.font_id)
        unresolved_anchor.sort()

        ready = not (
            missing_fonts
            or overflow_items
            or unsup_char_items
            or unsup_feat_items
            or unresolved_anchor
        )
        return TextPreflightReport(
            ready=ready,
            scene_id=scene.id,
            checked_text_node_count=len(text_nodes),
            checked_subtitle_cue_count=checked_cues,
            missing_fonts=missing_fonts,
            version_mismatch_fonts=version_mismatch_fonts,
            overflow_items=overflow_items,
            ellipsis_truncated_items=ellipsis_items,
            unsupported_char_items=unsup_char_items,
            unsupported_feature_items=unsup_feat_items,
            unresolved_audio_anchor_cues=unresolved_anchor,
            warnings=warnings,
        )
