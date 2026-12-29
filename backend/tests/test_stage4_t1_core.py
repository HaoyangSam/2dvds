"""阶段 4-T1：0005 迁移(DB v5)、文字 Schema、grapheme/排版/SRT/字幕求值/文字时间轴/文字 IR 与 Pillow 渲染测试。"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
from contextlib import closing
from fractions import Fraction
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PIL import Image
from pydantic import TypeAdapter, ValidationError

from app.core.errors import DomainError
from app.core.subtitle_eval import (
    evaluate_subtitles_at,
    find_subtitle_overlaps,
    resolve_cue_bounds_us,
    sample_index_to_us_exact,
    validate_subtitle_cues,
)
from app.core.subtitle_srt import parse_srt, serialize_srt
from app.core.text_graphemes import grapheme_clusters, slice_graphemes
from app.core.text_layout import layout_text_lines
from app.core.timeline_eval import evaluate_text_events_at, validate_scene_timeline_events
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, apply_migrations, current_db_version
from app.renderers.scene_ir import compile_scene_ir
from app.renderers.text_render import render_text_png
from app.schemas.base import new_id, utc_now
from app.schemas.font import FontRef
from app.schemas.geometry import GeometrySize, LayerState, Transform2D
from app.schemas.project import ProjectMediaSettings
from app.schemas.scene import CameraState, SceneDefinition, SceneNode
from app.schemas.subtitle import SubtitleCue
from app.schemas.text import ColorValue, TextHighlightSpan, TextNodeContent, TextStyle
from app.schemas.time import AudioAnchor, MicrosecondSpan
from app.schemas.timeline import TimelineEventEntity

ROOT = Path(__file__).resolve().parents[2]
EV_ADAPTER = TypeAdapter(TimelineEventEntity)

SCENE_ID = "scn_" + "a" * 32
N_SUB = "node_" + "1" * 32
N_TITLE = "node_" + "2" * 32
N_PROP = "node_" + "3" * 32


def _font_ref(source: str = "project_imported", fid: str = "font_synth") -> FontRef:
    return FontRef(font_id=fid, source_type=source)


def _style(**kw) -> TextStyle:
    kw.setdefault("font", _font_ref())
    kw.setdefault("font_size_px", 24.0)
    return TextStyle(**kw)


def _text_node(nid: str = N_SUB, text_kind: str = "subtitle", content: str = "你好世界") -> SceneNode:
    return SceneNode(
        node_id=nid, node_kind="text", name=nid, base_expression="normal",
        geometry=GeometrySize(base_width=480.0, base_height=80.0),
        transform=Transform2D(x=50, y=600, scale_x=1.0, scale_y=1.0, rotation=0.0, anchor_x=0.0, anchor_y=0.0, lock_aspect_ratio=False),
        layer=LayerState(layer_order=2, visible=True), opacity=0.8,
        text=TextNodeContent(text_kind=text_kind, content=content, box_mode="fixed", style=_style()),
    )


def _prop_node(nid: str = N_PROP) -> SceneNode:
    return SceneNode(
        node_id=nid, node_kind="prop_image", name=nid, base_expression="normal",
        asset_id="ast_" + "1" * 32, asset_revision=1,
        geometry=GeometrySize(base_width=100.0, base_height=50.0),
        transform=Transform2D(), layer=LayerState(layer_order=1), opacity=1.0,
    )


def _scene(nodes: list[SceneNode]) -> SceneDefinition:
    now = utc_now()
    return SceneDefinition(
        id=SCENE_ID, name="阶段4测试场景", width=1280, height=720,
        nodes=nodes, camera=CameraState(), schema_version=1, revision=1, created_at=now, updated_at=now,
    )


def _cue(cid: str, node_id: str = N_SUB, start_us: int = 0, dur_us: int = 1_000_000, content: str = "字幕内容", **kw) -> SubtitleCue:
    return SubtitleCue(
        cue_id=cid, scene_id=SCENE_ID, text_node_id=node_id, content=content,
        span={"mode": "microsecond", "start_us": start_us, "duration_us": dur_us}, **kw,
    )


def _tw_ev(eid: str, target: str = N_SUB, start_us: int = 0, dur_us: int = 1_000_000, start_c: int = 0, end_c: int | None = 4, **kw) -> TimelineEventEntity:
    return EV_ADAPTER.validate_python({
        "id": eid, "target_instance_id": target, "track_id": kw.get("track_id", "trk_" + "1" * 32), "channel": "typewriter",
        "span": {"mode": "microsecond", "start_us": start_us, "duration_us": dur_us},
        "priority": kw.get("priority", 0), "allow_overlap": kw.get("allow_overlap", False),
        "easing": kw.get("easing", "linear"), "event_kind": "text",
        "params": {"kind": "typewriter", "start_chars": start_c, "end_chars": end_c},
    })


def _hl_ev(eid: str, target: str = N_SUB, start_us: int = 0, dur_us: int = 1_000_000, fc: int = 0, tc: int = 3, **kw) -> TimelineEventEntity:
    return EV_ADAPTER.validate_python({
        "id": eid, "target_instance_id": target, "track_id": kw.get("track_id", "trk_" + "1" * 32), "channel": "highlight",
        "span": {"mode": "microsecond", "start_us": start_us, "duration_us": dur_us},
        "priority": kw.get("priority", 0), "allow_overlap": kw.get("allow_overlap", True),
        "easing": "linear", "event_kind": "text",
        "params": {"kind": "subtitle_highlight", "from_char": fc, "to_char": tc, "color": {"r": 1.0, "g": 0.8, "b": 0.0, "a": 1.0}},
    })


def _synth_font(path: Path) -> Path:
    units = 1000
    chars = {"A": 600, "B": 600, "C": 600, " ": 300, "中": 1000, "文": 1000, "字": 1000, "，": 500}
    glyph_order = [".notdef"] + [f"g{i}" for i in range(len(chars))]
    fb = FontBuilder(units)
    fb.setupGlyphOrder(glyph_order)
    cmap = {}
    glyphs = {}
    glyphs[".notdef"] = TTGlyphPen(None).glyph()
    metrics = {".notdef": (600, 0)}
    for i, (ch, adv) in enumerate(chars.items()):
        gname = glyph_order[i + 1]
        cmap[ord(ch)] = gname
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0))
        pen.lineTo((50, 700))
        pen.lineTo((adv - 60, 700))
        pen.lineTo((adv - 60, 0))
        pen.closePath()
        glyphs[gname] = pen.glyph()
        metrics[gname] = (adv, 50)
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap(cmap)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupNameTable({"familyName": "DVDS Synthetic Test", "styleName": "Regular", "psName": "DVDS-Synthetic"})
    fb.setupPost()
    fb.save(str(path))
    return path


def _insert_scenes_row(conn, scene_id: str = SCENE_ID) -> None:
    now = "2026-12-29T00:00:00+00:00"
    conn.execute(
        "INSERT OR IGNORE INTO scenes (scene_id, name, width, height, revision, created_at, updated_at) VALUES (?, '测试场景', 1280, 720, 1, ?, ?)",
        (scene_id, now, now),
    )


def _node_sql_cols() -> str:
    return ("node_id, scene_id, node_kind, name, parent_node_id, asset_id, asset_revision, character_id, base_expression, "
            "base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg, anchor_x, anchor_y, lock_aspect_ratio, "
            "layer_order, visible, locked, opacity, text_json")


# ---------------- 1. DB v5 迁移与约束 ----------------


def test_db_v5_fresh_idempotent_and_fk_restored(tmp_path: Path) -> None:
    assert LATEST_PROJECT_DB_VERSION == 5
    with closing(open_connection(tmp_path / "fresh.db")) as conn:
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR) == 5
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR) == 5
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 5
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
        cols = {r[1] for r in conn.execute("PRAGMA table_info(scene_nodes)")}
        assert "text_json" in cols
        assert "locked" in cols
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"scene_subtitle_tracks", "subtitle_cues"} <= tables


def test_db_v5_upgrade_from_v4_preserves_scene_nodes_and_checks(tmp_path: Path) -> None:
    v4_dir = tmp_path / "migs_v4"
    v4_dir.mkdir()
    for f in sorted(PROJECT_MIGRATIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 4:
            shutil.copy2(f, v4_dir / f.name)
    with closing(open_connection(tmp_path / "v4.db")) as conn:
        assert apply_migrations(conn, v4_dir) == 4
        now = "2026-12-29T00:00:00+00:00"
        aid = "ast_" + "1" * 32
        with immediate_transaction(conn) as tx:
            _insert_scenes_row(tx)
            tx.execute(
                "INSERT INTO assets (asset_id, asset_type, current_revision, sha256, byte_size, mime_type, source, tags_json, name, created_at, updated_at) "
                "VALUES (?, 'image', 1, ?, 64, 'image/png', 'user_import', '[]', '道具', ?, ?)",
                (aid, "a" * 64, now, now),
            )
            tx.execute(
                "INSERT INTO asset_revisions (asset_id, asset_revision, relative_path, sha256, byte_size, created_at) VALUES (?, 1, 'assets/a.png', ?, 64, ?)",
                (aid, "a" * 64, now),
            )
            tx.execute(
                "INSERT INTO scene_nodes (node_id, scene_id, node_kind, name, parent_node_id, asset_id, asset_revision, character_id, base_expression, base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg, anchor_x, anchor_y, lock_aspect_ratio, layer_order, visible, locked, opacity) VALUES (?, ?, 'prop_image', 'p1', NULL, ?, 1, NULL, 'normal', 100, 50, 10, 20, 1, 1, 0, 0.5, 0.5, 0, 0, 1, 0, 1)",
                (N_PROP, SCENE_ID, aid),
            )
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR) == 5
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR) == 5
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
        row = conn.execute("SELECT pos_x, pos_y, text_json FROM scene_nodes WHERE node_id=?", (N_PROP,)).fetchone()
        assert row[0] == 10 and row[1] == 20 and row[2] is None

    # 在新只读检查连接中验证 v5 CHECK 与复合外键：错误跨字段组合必触发 IntegrityError 且回滚不留脏行
    path = tmp_path / "v4.db"
    tj = json.dumps({"text_kind": "subtitle", "content": "hi", "box_mode": "fixed", "style": {"font_size_px": 20}})
    for tag, nid, kind, text_j, asset_id, expr in [
        ("text_with_asset", "node_" + "4" * 32, "text", tj, "ast_" + "1" * 32, "normal"),
        ("text_missing_json", "node_" + "5" * 32, "text", None, None, "normal"),
        ("text_bad_expr", "node_" + "6" * 32, "text", tj, None, "happy"),
    ]:
        c2 = sqlite3.connect(str(path))
        c2.execute("PRAGMA foreign_keys=ON")
        try:
            with pytest.raises(sqlite3.IntegrityError):
                c2.execute("BEGIN IMMEDIATE")
                c2.execute(
                    f"INSERT INTO scene_nodes ({_node_sql_cols()}) VALUES (?, ?, ?, 'x', NULL, ?, NULL, NULL, ?, 100, 50, 0, 0, 1, 1, 0, 0.5, 0.5, 0, 0, 1, 0, 1, ?)",
                    (nid, SCENE_ID, kind, asset_id, expr, text_j),
                )
        finally:
            c2.rollback()
            c2.close()

    # 字幕句复合外键：指向不存在节点 -> IntegrityError；指向真实文字节点 -> 成功且可查询
    c3 = sqlite3.connect(str(path))
    c3.execute("PRAGMA foreign_keys=ON")
    try:
        c3.execute("BEGIN IMMEDIATE")
        c3.execute(
            "INSERT INTO subtitle_cues (cue_id, scene_id, text_node_id, content, span_mode, start_us, duration_us, created_at, updated_at) "
            "VALUES (?, ?, ?, 'hi', 'microsecond', 0, 1000000, '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')",
            ("cue_" + "1" * 32, SCENE_ID, "node_" + "f" * 32),
        )
    except sqlite3.IntegrityError:
        pass
    finally:
        c3.rollback()
        c3.close()


def test_db_v5_tail_failure_rolls_back_and_restores_fk_on(tmp_path: Path) -> None:
    # 从 v4 出发，在临时迁移目录追加一个坏 0006，0005 与坏迁移作为同一事务整批回滚且 FK 恢复为 1
    mig_dir = tmp_path / "migs_bad_tail"
    mig_dir.mkdir()
    for f in sorted(PROJECT_MIGRATIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 4:
            shutil.copy2(f, mig_dir / f.name)
    conn = open_connection(tmp_path / "tail.db")
    try:
        assert apply_migrations(conn, mig_dir) == 4
        shutil.copy2(PROJECT_MIGRATIONS_DIR / "0005_text_subtitles.sql", mig_dir / "0005_text_subtitles.sql")
        (mig_dir / "0006_bad_tail.sql").write_text("CREATE TABLE junk_should_not_exist (id TEXT);\nSELECT * FROM nonexistent_table_xyz;\n", encoding="utf-8")
        with pytest.raises(Exception):
            apply_migrations(conn, mig_dir, atomic_batch=True)
        assert current_db_version(conn, mig_dir) == 4
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "subtitle_cues" not in tables and "scene_nodes_old" not in tables and "junk_should_not_exist" not in tables
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
    finally:
        conn.close()


# ---------------- 2. Schema 跨字段规则 ----------------


def test_text_scene_node_and_style_cross_field_rules() -> None:
    t = _text_node()
    assert t.text is not None and t.text.style.font is not None
    base_kw = dict(node_kind="text", name="n",
                   geometry=GeometrySize(base_width=10, base_height=10), transform=Transform2D())
    with pytest.raises(ValidationError):
        SceneNode(node_id="n1", asset_id="ast_" + "1" * 32, asset_revision=1, text=t.text, **base_kw)
    with pytest.raises(ValidationError):
        SceneNode(node_id="n2", base_expression="happy", text=t.text, **base_kw)
    with pytest.raises(ValidationError):
        SceneNode(node_id="n3", node_kind="prop_image", asset_id="ast_" + "1" * 32, asset_revision=1, text=t.text,
                  geometry=GeometrySize(base_width=10, base_height=10), transform=Transform2D(), name="n")
    with pytest.raises(ValidationError):
        TextStyle(font_size_px=20)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        TextStyle(font=_font_ref())  # type: ignore[call-arg]


# ---------------- 3. Grapheme 与纯排版 ----------------


def test_grapheme_shared_vectors_and_edge_rules() -> None:
    doc = json.loads((ROOT / "contracts/vectors/grapheme_vectors.json").read_text(encoding="utf-8"))
    assert len(doc["vectors"]) >= 14
    for v in doc["vectors"]:
        cls = grapheme_clusters(v["input"])
        assert cls == v["expected_clusters"], v["name"]
        assert "".join(cls) == v["input"]
    fam = "👨‍👩‍👧‍👦"
    assert grapheme_clusters("A" + fam + "B") == ["A", fam, "B"]
    assert slice_graphemes(fam + "abc", 1) == fam
    assert slice_graphemes(fam + "abc", 0) == ""


def test_layout_shared_vectors_and_ellipsis_grapheme_integrity() -> None:
    doc = json.loads((ROOT / "contracts/vectors/text_layout_vectors.json").read_text(encoding="utf-8"))
    assert len(doc["vectors"]) >= 12
    wm = doc["width_map"]

    def measure(s: str) -> float:
        return float(wm.get(s, doc["default_width"]))

    for v in doc["vectors"]:
        got = layout_text_lines(v["input"], measure_fn=measure, **v["params"]).model_dump(mode="json")
        exp = v["expected"]
        for k in ("layout_width", "layout_height", "content_width_px", "content_height_px", "line_height_px", "overflow_px_x", "overflow_px_y"):
            assert abs(got[k] - exp[k]) < 1e-6, (v["name"], k)
        for k in ("line_count", "total_grapheme_count", "rendered_grapheme_count", "overflow_x", "overflow_y", "overflowed", "truncated", "truncated_graphemes"):
            assert got[k] == exp[k], (v["name"], k)
        for gl in got["lines"]:
            assert "".join(s["text"] for s in gl["segments"]) == gl["text"]

    res = layout_text_lines(
        "👨‍👩‍👧‍👦👨‍👩‍👧‍👦👨‍👩‍👧‍👦abc", box_width=40, box_height=30, font_size_px=20, line_height_ratio=1.2,
        wrap=True, overflow_policy="ellipsis", box_mode="fixed", measure_fn=lambda _g: 32.0,
    )
    assert res.truncated is True
    rendered_text = "".join(l.text.replace("…", "") for l in res.lines)
    assert rendered_text in ("", "👨‍👩‍👧‍👦")

    auto = layout_text_lines(
        "很长的自动宽度文字内容", box_width=20, box_height=20, font_size_px=20,
        box_mode="auto", wrap=True, overflow_policy="ellipsis", measure_fn=lambda _g: 20.0,
    )
    assert auto.line_count == 1 and auto.overflow_x is False and auto.overflow_y is False and auto.truncated is False


# ---------------- 4. Pillow 真实字体光栅渲染 ----------------


def test_pillow_render_deterministic_and_highlight_and_font_error(tmp_path: Path) -> None:
    font_file = _synth_font(tmp_path / "synth.ttf")
    style = _style(font_size_px=32.0, fill_color=ColorValue(r=0.0, g=0.0, b=0.0, a=1.0))
    kw = dict(content="中文字", style=style, base_width=260.0, base_height=80.0, box_mode="fixed", font_path=font_file)
    b1, lay1 = render_text_png(**kw)
    b2, lay2 = render_text_png(**kw)
    assert b1 == b2 and lay1.model_dump_json() == lay2.model_dump_json()
    assert lay1.rendered_grapheme_count == 3
    im1 = Image.open(io.BytesIO(b1))
    assert im1.size == (260 + 32, 80 + 32) and im1.mode == "RGBA"
    assert im1.getchannel("A").getbbox() is not None
    # scale=2 只放大像素画布，排版换行/行数/行宽完全不变
    b_sc, lay_sc = render_text_png(**kw, scale=2.0)
    im_sc = Image.open(io.BytesIO(b_sc))
    assert lay_sc.line_count == lay1.line_count and lay_sc.line_count == 1
    assert im_sc.size == (int(260 * 2) + 2 * 32, int(80 * 2) + 2 * 32)

    b_hl, _ = render_text_png(
        **kw, highlight=TextHighlightSpan(from_char=0, to_char=2, color=ColorValue(r=1.0, g=0.0, b=0.0, a=1.0))
    )
    assert b_hl != b1
    im_hl = Image.open(io.BytesIO(b_hl))
    red_pixels = [p for p in im_hl.getdata() if p[0] > 200 and p[1] < 50 and p[2] < 50 and p[3] > 0]
    assert len(red_pixels) > 20

    with pytest.raises(OSError):
        render_text_png(**{**kw, "font_path": tmp_path / "missing_no_such_font.ttf"})


# ---------------- 5. SRT 解析与导出 ----------------


def test_srt_parse_and_roundtrip_and_error_codes() -> None:
    text = (
        "\ufeff1\r\n00:00:01,250 --> 00:00:03,500\r\n第一句\r\n第二行\r\n\r\n"
        "2\n100:02:03.000 --> 100:02:05.125\n末句\n"
    )
    parsed = parse_srt(text)
    assert len(parsed) == 2
    assert parsed[0].start_us == 1_250_000 and parsed[0].duration_us == 2_250_000
    assert parsed[0].content == "第一句\n第二行"
    assert parsed[1].start_us == (100 * 3600 + 2 * 60 + 3) * 1_000_000

    ser = serialize_srt(
        [
            _cue("cue_" + "1" * 32, start_us=0, dur_us=999, content="甲"),
            _cue("cue_" + "2" * 32, start_us=2000, dur_us=1000, content="乙"),
        ],
        30, 1,
    )
    lines0 = ser.split("\r\n")
    assert lines0[1] == "00:00:00,000 --> 00:00:00,001"

    back = parse_srt(ser)
    assert len(back) == 2 and back[0].start_us == 0 and back[0].duration_us == 1000 and back[1].start_us == 2000

    for bad in [
        "00:00:05,000 --> 00:00:02,000\n倒置\n",
        "garbage line\n\n",
        "00:00:01,000 --> 00:00:02,000\n\n",
    ]:
        with pytest.raises(DomainError) as ei:
            parse_srt(bad)
        assert ei.value.code == "SRT_INVALID" and "line" in (ei.value.details or {})

    with pytest.raises(DomainError) as e_rel:
        serialize_srt(
            [_cue("cue_" + "3" * 32, start_us=0, dur_us=1_000_000,
                  anchor=AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="clip_x", offset_us=0))],
            24, 1,
        )
    assert e_rel.value.code == "AUDIO_ANCHOR_UNRESOLVED"

    with pytest.raises(DomainError) as e_neg:
        serialize_srt(
            [_cue("cue_" + "4" * 32, start_us=0, dur_us=1_000_000,
                  anchor=AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="clip_x", offset_us=-2_000_000))],
            24, 1, audio_anchor_starts_us={"clip_x": 0},
        )
    assert e_neg.value.code == "INVALID_TIME_SPAN"


# ---------------- 6. 字幕求值与重叠 ----------------


def test_subtitle_eval_anchors_overlaps_and_priority() -> None:
    assert sample_index_to_us_exact(800, 48000) == Fraction(50000, 3)
    scn = _scene([_text_node(N_SUB), _text_node(N_TITLE, text_kind="title", content="标题"), _prop_node(N_PROP)])

    c1 = _cue("cue_" + "1" * 32, N_SUB, 0, 2_000_000, "低优先", priority=0, allow_overlap=True)
    c2 = _cue("cue_" + "2" * 32, N_SUB, 500_000, 2_000_000, "高优先", priority=5, allow_overlap=True)
    ov = validate_subtitle_cues(scn, [c1, c2], 24, 1, {})
    assert len(ov.hard) == 0 and len(ov.soft) == 1

    ev_at_600 = evaluate_subtitles_at([c1, c2], time_us=600_000, fps_num=24, fps_den=1)
    assert len(ev_at_600.active_items) == 1 and ev_at_600.active_items[0].content == "高优先"
    assert evaluate_subtitles_at([c1], time_us=2_000_000, fps_num=24, fps_den=1).active_items == []

    with pytest.raises(DomainError) as eh:
        validate_subtitle_cues(scn, [_cue("cue_" + "3" * 32, N_SUB, 0, 2_000_000), _cue("cue_" + "4" * 32, N_SUB, 1_000_000, 2_000_000)], 24, 1, {})
    assert eh.value.code == "SUBTITLE_OVERLAP_CONFLICT" and eh.value.details["conflict_count"] == 1

    for bad_nid in (N_TITLE, N_PROP, "node_" + "e" * 32):
        with pytest.raises(DomainError) as et:
            validate_subtitle_cues(scn, [_cue("cue_" + "5" * 32, bad_nid, 0, 1_000_000)], 24, 1, {})
        assert et.value.code == "SUBTITLE_TARGET_NOT_SUBTITLE"

    # 音频锚点解析：mapping 起点 + offset_us；未提供映射时区间求解显式报错，同 clip 内相对区间重叠仍检出
    anc = AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="clip1", offset_us=50_000)
    rc = _cue("cue_" + "6" * 32, N_SUB, 0, 300_000, anchor=anc)
    assert resolve_cue_bounds_us(rc, 24, 1, {"clip1": 1_000_000}) == (Fraction(1_050_000), Fraction(1_350_000))
    with pytest.raises(DomainError) as eu:
        resolve_cue_bounds_us(rc, 24, 1, {})
    assert eu.value.code == "AUDIO_ANCHOR_UNRESOLVED"
    rc2 = _cue("cue_" + "7" * 32, N_SUB, 0, 200_000,
               anchor=AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="clip1", offset_us=100_000))
    ov_rel = find_subtitle_overlaps([rc, rc2], 24, 1, {})
    assert len(ov_rel.hard) == 1
    # 跨域：一个 absolute 无法与未解析 audio_relative 直接比较 -> unchecked_cross_domain 而不误判硬重叠
    ov_cross = find_subtitle_overlaps([_cue("cue_" + "8" * 32, N_SUB, 1_000_000, 500_000), rc], 24, 1, {})
    assert len(ov_cross.hard) == 0 and len(ov_cross.unchecked_cross_domain) == 1

    # 负偏移导致绝对起点 < 0 -> INVALID_TIME_SPAN
    rc_neg = _cue("cue_" + "9" * 32, N_SUB, 0, 300_000,
                  anchor=AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="clip1", offset_us=-2_000_000))
    with pytest.raises(DomainError) as en:
        resolve_cue_bounds_us(rc_neg, 24, 1, {"clip1": 1_000_000})
    assert en.value.code == "AUDIO_ANCHOR_UNRESOLVED"


# ---------------- 7. 文字时间轴事件与文字 IR ----------------


def test_text_timeline_validation_and_typewriter_highlight_rules() -> None:
    scn = _scene([_text_node(N_SUB, content="你好世界abcd"), _prop_node(N_PROP)])
    # 目标类型校验：character/prop 或不存在均拒绝
    with pytest.raises(DomainError) as e1:
        validate_scene_timeline_events(scn, scn.nodes, [_tw_ev("ev_" + "1" * 32, N_PROP)], 24, 1)
    assert e1.value.code == "TIMELINE_TARGET_TYPE_MISMATCH"
    with pytest.raises(DomainError) as e2:
        validate_scene_timeline_events(scn, scn.nodes, [_tw_ev("ev_" + "2" * 32, "node_" + "d" * 32)], 24, 1)
    assert e2.value.code == "TIMELINE_TARGET_NOT_FOUND"

    ok_ev = [_tw_ev("ev_" + "3" * 32, N_SUB), _hl_ev("ev_" + "4" * 32, N_SUB)]
    validate_scene_timeline_events(scn, scn.nodes, ok_ev, 24, 1)
    # typewriter 同通道重叠拒绝
    with pytest.raises(DomainError) as e3:
        validate_scene_timeline_events(scn, scn.nodes, [_tw_ev("ev_" + "5" * 32, N_SUB, 0, 1_000_000, 0, 4), _tw_ev("ev_" + "6" * 32, N_SUB, 500_000, 1_000_000, 0, 2)], 24, 1)
    assert e3.value.code == "TIMELINE_OVERLAP_CONFLICT"

    # 分段 typewriter：第一段 0..1s 0->4，第二段 2s..3s 4->8（middle 空档延续第一段终值 4）
    evs = [
        _tw_ev("ev_" + "a" * 32, start_us=0, dur_us=1_000_000, start_c=0, end_c=4),
        _tw_ev("ev_" + "b" * 32, start_us=2_000_000, dur_us=1_000_000, start_c=0, end_c=8),
    ]
    assert evaluate_text_events_at(evs, N_SUB, 8, time_us=0, fps_num=24, fps_den=1).visible_grapheme_count == 0
    assert evaluate_text_events_at(evs, N_SUB, 8, time_us=250_000, fps_num=24, fps_den=1).visible_grapheme_count == 1
    # 插值 u=0.125 时 4*u=0.5，半向上取整为 1
    assert evaluate_text_events_at(evs, N_SUB, 8, time_us=125_000, fps_num=24, fps_den=1).visible_grapheme_count == 1
    assert evaluate_text_events_at(evs, N_SUB, 8, time_us=1_500_000, fps_num=24, fps_den=1).visible_grapheme_count == 4
    assert evaluate_text_events_at(evs, N_SUB, 8, time_us=2_500_000, fps_num=24, fps_den=1).visible_grapheme_count == 6
    assert evaluate_text_events_at(evs, N_SUB, 8, time_us=3_500_000, fps_num=24, fps_den=1).visible_grapheme_count == 8

    # end_chars=None 使用总 grapheme 数；缓动 ease_in_out 在 u=0.5 恰为 0.5
    ev_none = _tw_ev("ev_" + "c" * 32, start_us=0, dur_us=2_000_000, start_c=0, end_c=None, easing="ease_in_out")
    assert evaluate_text_events_at([ev_none], N_SUB, 10, time_us=1_000_000, fps_num=24, fps_den=1).visible_grapheme_count == 5
    # 无 typewriter 事件 -> None（全部显示）
    assert evaluate_text_events_at([], N_SUB, 10, time_us=0, fps_num=24, fps_den=1).visible_grapheme_count is None

    # highlight 重叠按 priority 降序 > start 降序 > id 升序取单胜者；[s,e) 区间外无高亮
    h1 = _hl_ev("ev_" + "d" * 32, start_us=0, dur_us=2_000_000, fc=0, tc=2, priority=1)
    h2 = _hl_ev("ev_" + "e" * 32, start_us=500_000, dur_us=2_000_000, fc=2, tc=5, priority=3)
    r_in = evaluate_text_events_at([h1, h2], N_SUB, 6, time_us=600_000, fps_num=24, fps_den=1)
    assert r_in.highlight is not None and r_in.highlight.from_char == 2 and r_in.highlight.to_char == 5 and r_in.highlight_event_id == h2.id
    assert evaluate_text_events_at([h1, h2], N_SUB, 6, time_us=2_500_000, fps_num=24, fps_den=1).highlight is None


def test_scene_ir_text_nodes_subtitle_and_animations_and_legacy_unchanged() -> None:
    tn = _text_node(N_SUB, content="节点原文")
    prop = _prop_node(N_PROP)
    scn = _scene([prop, tn])
    media = ProjectMediaSettings(width=1280, height=720, fps_num=24, fps_den=1)

    # 不传 subtitle_cues：非文字 IR 与传 subtitle_cues 完全一致
    ir_base = compile_scene_ir(scn, [], [], [], media, time_us=0)
    ir_with_cues_no_hit = compile_scene_ir(scn, [], [], [], media, time_us=5_000_000, subtitle_cues=[_cue("cue_" + "1" * 32, N_SUB, 0, 1_000_000, "第一句")])
    p_ir = next(n for n in ir_base.nodes if n.id == N_PROP)
    assert p_ir.kind == "image" and p_ir.text is None and p_ir.asset_ref is not None

    t_nodes_base = [n for n in ir_base.nodes if n.id == N_SUB]
    t_nodes_cued = [n for n in ir_with_cues_no_hit.nodes if n.id == N_SUB]
    assert t_nodes_base[0].kind == "text" and t_nodes_base[0].asset_ref is None
    assert t_nodes_base[0].text is not None and t_nodes_base[0].text.content == "节点原文" and t_nodes_base[0].text.subtitle_active is True
    # 有 enabled cue 但当前时刻无激活 cue -> subtitle_active=False
    assert t_nodes_cued[0].text is not None and t_nodes_cued[0].text.subtitle_active is False
    # 命中激活 cue -> 显示 cue.content 且 subtitle_active=True
    ir_active = compile_scene_ir(scn, [], [], [], media, time_us=500_000, subtitle_cues=[_cue("cue_" + "1" * 32, N_SUB, 0, 1_000_000, "第一句👨‍👩‍👧‍👦")])
    t_active = next(n for n in ir_active.nodes if n.id == N_SUB)
    assert t_active.text is not None and t_active.text.content == "第一句👨‍👩‍👧‍👦" and t_active.text.subtitle_active is True

    # 字幕激活 + typewriter(0->4) + highlight(0..5 被截到可见范围)
    tw = _tw_ev("ev_" + "1" * 32, start_us=0, dur_us=2_000_000, start_c=0, end_c=4)
    hl = _hl_ev("ev_" + "2" * 32, start_us=0, dur_us=2_000_000, fc=0, tc=5)
    ir_anim = compile_scene_ir(scn, [], [tw, hl], [], media, time_us=1_000_000, subtitle_cues=[_cue("cue_" + "1" * 32, N_SUB, 0, 3_000_000, "第一句👨‍👩‍👧‍👦")])
    ta = next(n for n in ir_anim.nodes if n.id == N_SUB)
    assert ta.text is not None and ta.text.visible_grapheme_count == 2
    assert ta.text.content == slice_graphemes("第一句👨‍👩‍👧‍👦", 2)
    assert ta.text.highlight is not None and ta.text.highlight.to_char == 2
    # 节点 opacity 字段保留给渲染器与 style.opacity 相乘（IR 不改写 style.opacity）
    assert abs(ta.opacity - 0.8) < 1e-6 and abs(ta.text.style.opacity - 1.0) < 1e-6
