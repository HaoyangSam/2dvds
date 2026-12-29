"""阶段 4-T3：文字批量排版、真实 FreeType PNG 样张、字体状态/缺失替换防线、预检与字幕 HTTP API 测试。

纪律：全部项目目录、DVDS_HOME 与字体文件位于 pytest tmp_path；字体一律用 fontTools 现场合成，绝不复制系统字体进项目。
"""
from __future__ import annotations

import hashlib
import io
import shutil
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fontTools import varLib
from fontTools.designspaceLib import AxisDescriptor, DesignSpaceDocument, SourceDescriptor
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from PIL import Image, ImageChops

from app.core.subtitle_srt import serialize_srt
from app.db.connection import DB_FILENAME, open_connection
from app.schemas.base import new_id
from app.schemas.scene import SceneDefinition
from app.schemas.text import ColorValue, ShadowStyle, StrokeStyle, TextEntity, TextStyle
from app.schemas.time import AudioAnchor
from app.schemas.font import FontRef
from app.schemas.geometry import GeometrySize, LayerState, Transform2D
from app.schemas.scene import SceneNode
from app.schemas.text import TextNodeContent
from app.main import create_app
from app.core.config import AppConfig
from app.services import font_service


def _cmd() -> str:
    return "cmd_" + uuid.uuid4().hex


def _cid() -> str:
    return new_id("scu")


# ---------- 合成字体工厂 ----------

def _make_glyphs(chars: dict[str, int], rect_extra: int = 0) -> tuple[list[str], dict, dict, dict]:
    glyph_order = [".notdef"] + [f"g{i}" for i in range(len(chars))]
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    metrics = {".notdef": (600, 0)}
    cmap = {}
    for i, (ch, adv) in enumerate(chars.items()):
        gname = glyph_order[i + 1]
        cmap[ord(ch)] = gname
        pen = TTGlyphPen(None)
        # 简洁封闭矩形，保证非透明像素面积足够大
        x1 = min(adv - 40, 220 + rect_extra)
        x0 = 40
        pen.moveTo((x0, 0))
        pen.lineTo((x0, 700))
        pen.lineTo((x1, 700))
        pen.lineTo((x1, 0))
        pen.closePath()
        glyphs[gname] = pen.glyph()
        metrics[gname] = (adv, 0)
    return glyph_order, glyphs, metrics, cmap


BASE_CHARS = {
    "A": 620, "B": 620, "C": 620, "D": 620, "E": 620, "F": 620, "G": 620, "H": 620,
    "I": 620, "J": 620, "K": 620, "L": 620, "M": 620, "N": 620, "O": 620, "P": 620,
    "Q": 620, "R": 620, "S": 620, "T": 620, "U": 620, "V": 620, "W": 620, "X": 620,
    "Y": 620, "Z": 620, "0": 560, "1": 560, "2": 560, "3": 560, "4": 560, "5": 560,
    "6": 560, "7": 560, "8": 560, "9": 560, " ": 300, "!": 300, "?": 300, ".": 300, ",": 300,
    "你": 1000, "好": 1000, "世": 1000, "界": 1000, "中": 1000, "文": 1000, "字": 1000,
    "测": 1000, "试": 1000, "标": 1000, "题": 1000, "字": 1000, "幕": 1000, "，": 500, "。": 500, "！": 500,
}
# 刻意不放入 '龘'（U+9F98）与阿拉伯文用于不支持字符/复杂塑形测试
for _ch in "abcdefghijklmnopqrstuvwxyz":
    BASE_CHARS.setdefault(_ch, 560)
for _ch in Path(__file__).read_text(encoding="utf-8"):
    if 0x4E00 <= ord(_ch) <= 0x9FFF and _ch != "龘":
        BASE_CHARS.setdefault(_ch, 1000)



def _synth_ttf(path: Path, *, family: str = "DVDS API Font", ps_name: str = "DVDS-API-Regular", stem: int = 180, rect_extra: int = 0) -> Path:
    units = 1000
    go, glyphs, metrics, cmap = _make_glyphs(BASE_CHARS, rect_extra=rect_extra)
    fb = FontBuilder(units)
    fb.setupGlyphOrder(go)
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap(cmap)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular", "psName": ps_name})
    fb.setupPost()
    path.parent.mkdir(parents=True, exist_ok=True)
    fb.save(str(path))
    return path


def _synth_woff2(ttf_path: Path, out_path: Path) -> Path:
    tt = TTFont(str(ttf_path))
    tt.flavor = "woff2"
    tt.save(str(out_path))
    tt.close()
    assert out_path.read_bytes()[:4] == b"wOF2"
    return out_path


def _synth_variable_ttf(work: Path, out_path: Path) -> Path:
    # 3 个字重母版（横杠厚度随字重变化）经 fontTools varLib 生成真实 gvar 可变字体
    masters: list[Path] = []
    weights = [100, 400, 900]
    for idx, w in enumerate(weights):
        p = work / f"master_{w}.ttf"
        _synth_ttf(p, family="DVDS Var Font", ps_name=f"DVDSVar-{w}", rect_extra=(w - 400) // 2)
        masters.append(p)
    doc = DesignSpaceDocument()
    ax = AxisDescriptor()
    ax.tag, ax.name, ax.minimum, ax.default, ax.maximum = "wght", "Weight", 100.0, 400.0, 900.0
    doc.addAxis(ax)
    for w, p in zip(weights, masters):
        sd = SourceDescriptor()
        sd.path = str(p)
        sd.name = f"Master{w}"
        sd.familyName = "DVDS Var Font"
        sd.styleName = f"W{w}"
        sd.location = {"Weight": float(w)}
        doc.addSource(sd)
    vf, _, _ = varLib.build(doc)
    vf.save(str(out_path))
    return out_path


def _synth_ttc(work: Path, out_path: Path) -> Path:
    p0 = _synth_ttf(work / "src_ttf" / "t0.ttf", family="TTCFaceZero", ps_name="TTCFaceZero-Regular")
    p1 = _synth_ttf(work / "src_ttf" / "t1.ttf", family="TTCFaceOne", ps_name="TTCFaceOne-Bold")
    ttc = TTCollection()
    ttc.fonts = [TTFont(str(p0)), TTFont(str(p1))]
    ttc.save(str(out_path))
    ttc.close()
    return out_path


# ---------- 请求构造辅助 ----------

def _entity(
    fid: str, content: str = "你好世界 ABC", *,
    eid: str | None = None, source_type: str = "project_imported", font_size: float = 32.0,
    bw: float = 600.0, bh: float = 120.0, wrap: bool = True, overflow_policy: str = "warn",
    box_mode: str = "fixed", font_weight: int = 400, align: str = "left", stroke: bool = False, shadow: bool = False,
    fill: ColorValue | None = None,
) -> TextEntity:
    return TextEntity(
        id=eid or ("txt_" + uuid.uuid4().hex),
        name=eid or "文字实体",
        schema_version=1,
        revision=1,
        created_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        updated_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        content=content,
        text_kind="title",
        box_mode=box_mode,
        geometry=GeometrySize(base_width=bw, base_height=bh),
        transform=Transform2D(),
        layer=LayerState(),
        style=TextStyle(
            font=FontRef(font_id=fid, source_type=source_type),
            font_size_px=font_size,
            font_weight=font_weight,
            fill_color=fill or ColorValue(r=1.0, g=1.0, b=1.0, a=1.0),
            letter_spacing_px=2.0,
            line_height_ratio=1.25,
            align_horizontal=align,  # type: ignore[arg-type]
            wrap=wrap,
            overflow_policy=overflow_policy,  # type: ignore[arg-type]
            stroke=StrokeStyle(color=ColorValue(r=0.0, g=0.0, b=0.0, a=1.0), width_px=6.0) if stroke else None,
            shadow=ShadowStyle(color=ColorValue(r=0.1, g=0.2, b=0.8, a=0.8), offset_x_px=8.0, offset_y_px=8.0, blur_px=6.0) if shadow else None,
        ),
    )


def _text_node(nid: str, fid: str, content: str, *, bw=600.0, bh=120.0, policy="warn", wrap=True, font_source="project_imported", name="文字节点") -> SceneNode:
    ent = _entity(fid, content, eid=nid, bw=bw, bh=bh, overflow_policy=policy, wrap=wrap, source_type=font_source)
    return SceneNode(
        node_id=nid, node_kind="text", name=name, base_expression="normal",
        geometry=ent.geometry, transform=ent.transform, layer=ent.layer, opacity=1.0,
        text=TextNodeContent(text_kind="subtitle", content=content, box_mode="fixed", style=ent.style),
    )


def _cue(scene_id: str, node_id: str, content: str, start_us: int, dur_us: int, *, cid: str | None = None, anchor_mode: str = "absolute", clip_id: str | None = None, offset_us: int = 0, allow_overlap: bool = False, enabled: bool = True) -> dict:
    return {
        "cue_id": cid or _cid(), "scene_id": scene_id, "text_node_id": node_id, "content": content,
        "span": {"mode": "microsecond", "start_us": start_us, "duration_us": dur_us},
        "anchor": {"anchor_mode": anchor_mode, "audio_clip_instance_id": clip_id, "offset_us": offset_us},
        "priority": 0, "allow_overlap": allow_overlap, "enabled": enabled, "note": "",
    }


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig(dvds_home=str(tmp_path / "isolated_dvds_home"), enable_file_logging=False)
    app = create_app(config=cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj_a"), "name": "项目A"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        yield client, app, pid, tmp_path


def _import_ttf_http(client: TestClient, pid: str, ttf_path: Path, filename: str = "synth_api.ttf") -> dict:
    r = client.post(
        f"/api/v1/projects/{pid}/fonts/import",
        files={"file": (filename, ttf_path.read_bytes(), "font/ttf")},
        data={"user_license_note": "合成测试字体，仅测试用途", "confirm_license_reviewed": "true"},
    )
    assert r.status_code == 200, r.text
    return r.json()["font"]


def _create_scene_with_node(client: TestClient, pid: str, node: SceneNode, name: str = "文字场景") -> dict:
    r = client.post(
        f"/api/v1/projects/{pid}/scenes",
        json={"name": name, "nodes": [node.model_dump(mode="json")], "command_id": _cmd()},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _save_scene_nodes(client: TestClient, pid: str, scene_id: str, base_rev: int, nodes: list[SceneNode]) -> dict:
    cur = client.get(f"/api/v1/projects/{pid}/scenes/{scene_id}").json()
    payload = {k: cur[k] for k in ("name", "description", "width", "height", "background_color", "camera") if k in cur and cur[k] is not None}
    payload.update({"base_revision": base_rev, "command_id": _cmd(), "nodes": [n.model_dump(mode="json") for n in nodes]})
    r = client.post(
        f"/api/v1/projects/{pid}/scenes/{scene_id}/save",
        json=payload,
    )
    assert r.status_code == 200, r.text
    return r.json()


# ==========================================================================
# C. 文字批量排版
# ==========================================================================

def test_c_batch_layout_mixed_cjk_latin_alignment_and_unsupported_chars(env):
    client, _app, pid, tmp_path = env
    font = _import_ttf_http(client, pid, _synth_ttf(tmp_path / "src1.ttf"))
    fid = font["font_id"]

    ents = [
        _entity(fid, "单行文字", align="left"),
        _entity(fid, "中英混排 Mixed 123 测试", font_size=28.5, align="center"),
        _entity(fid, "第一行文字\n第二行内容\n第三行", bw=400, align="right"),
        _entity(fid, "缺字符龘字\n\u200d\ufe0f换行测试"),
    ]
    r = client.post(f"/api/v1/projects/{pid}/text-layout/batch", json={"items": [e.model_dump(mode="json") for e in ents]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["elapsed_ms"] >= 0
    items = data["items"]
    assert len(items) == 4
    assert [it["id"] for it in items] == [e.id for e in ents]
    for it in items[:3]:
        assert it["ok"] is True and it["font_status"] == "resolved" and it["layout"] is not None
        assert it["layout"]["layout_width"] > 0 and it["layout"]["layout_height"] > 0
        assert it["font_face_info"]["registered_weight"] == 400
        assert "你" in font["family_name"] or font["family_name"]
    assert items[2]["layout"]["line_count"] == 3
    # 缺字 '龘' 精确报告码位；换行、ZWJ、VS16 不误报
    uc = items[3]["unsupported_characters"]
    chars = [u["character"] for u in uc]
    codes = [u["codepoint_hex"] for u in uc]
    assert "龘" in chars and "U+9F98" in codes
    assert "\n" not in chars and "\u200d" not in chars and "\ufe0f" not in chars
    assert "U+000A" not in codes and "U+200D" not in codes and "U+FE0F" not in codes

    # 上限 1000：超过 1000 返回 422 校验错误
    too_many = [_entity(fid, "A") for _ in range(1001)]
    r_big = client.post(f"/api/v1/projects/{pid}/text-layout/batch", json={"items": [e.model_dump(mode="json") for e in too_many]})
    assert r_big.status_code == 422


def test_c_missing_font_no_silent_fallback_and_cross_project_blocked(env, tmp_path):
    client, _app, pid_a, tp = env
    fa = _import_ttf_http(client, pid_a, _synth_ttf(tp / "fa.ttf", family="FontA", ps_name="FontA-Reg"), "fa.ttf")
    # 把默认字体设为 fa（项目设置默认字体不得顶替缺字字体）
    cur = client.get("/api/v1/projects/current").json()
    r_def = client.put(f"/api/v1/projects/{pid_a}/fonts/default", json={"font_id": fa["font_id"], "base_revision": cur["project"]["revision"]})
    assert r_def.status_code == 200, r_def.text

    good = _entity(fa["font_id"], "正常字体渲染")
    bad_missing = _entity("font_" + "0" * 30 + "dead", "缺失字体不得替代")
    bad_mismatch_type = _entity(fa["font_id"], "来源类型不一致也拒绝替换", source_type="system")
    r = client.post(
        f"/api/v1/projects/{pid_a}/text-layout/batch",
        json={"items": [good.model_dump(mode="json"), bad_missing.model_dump(mode="json"), bad_mismatch_type.model_dump(mode="json")]},
    )
    assert r.status_code == 200, r.text
    i0, i1, i2 = r.json()["items"]
    assert i0["ok"] is True and i0["layout"] is not None
    for bad in (i1, i2):
        assert bad["ok"] is False and bad["font_status"] == "missing" and bad["layout"] is None
        assert bad["error_code"] == "TEXT_FONT_MISSING"

    # 跨项目字体隔离：B 项目导入字体后切回 A，A 中引用 B 的 font_id 视为 missing
    client.post("/api/v1/projects/close")
    r_b = client.post("/api/v1/projects", json={"directory": str(tp / "proj_b"), "name": "项目B"})
    assert r_b.status_code == 200, r_b.text
    pid_b = r_b.json()["project"]["id"]
    fb = _import_ttf_http(client, pid_b, _synth_ttf(tp / "fb.ttf", family="FontB", ps_name="FontB-Reg"), "fb.ttf")
    client.post("/api/v1/projects/close")
    r_open_a = client.post("/api/v1/projects/open", json={"directory": str(tp / "proj_a")})
    assert r_open_a.status_code == 200, r_open_a.text
    r_cross = client.post(
        f"/api/v1/projects/{pid_a}/text-layout/batch",
        json={"items": [_entity(fb["font_id"], "跨项目字体").model_dump(mode="json")]},
    )
    assert r_cross.status_code == 200
    assert r_cross.json()["items"][0]["font_status"] == "missing" and r_cross.json()["items"][0]["ok"] is False


def test_c_version_mismatch_weight_differs_and_file_moved_no_lock(env, tmp_path):
    client, app, pid, tp = env
    font = _import_ttf_http(client, pid, _synth_ttf(tp / "ver.ttf"), "ver.ttf")
    fid = font["font_id"]

    # 1) 篡改 expected_sha256 模拟跨机版本哈希不一致
    svc = app.state.project_service
    root, db_path = svc.require_open_paths()
    with open_connection(db_path) as conn:
        orig_sha = conn.execute("SELECT expected_sha256 FROM project_fonts WHERE font_id=?", (fid,)).fetchone()[0]
        conn.execute("UPDATE project_fonts SET expected_sha256=? WHERE font_id=?", ("0" * 64, fid))
        conn.commit()

    r = client.post(f"/api/v1/projects/{pid}/text-layout/batch", json={"items": [_entity(fid, "版本差异文字").model_dump(mode="json")]})
    it = r.json()["items"][0]
    assert it["font_status"] == "version_mismatch" and it["ok"] is True and it["layout"] is not None
    assert "FONT_VERSION_MISMATCH" in [w["code"] for w in it["warnings"]]

    # 恢复 expected_sha256
    with open_connection(db_path) as conn:
        conn.execute("UPDATE project_fonts SET expected_sha256=? WHERE font_id=?", (orig_sha, fid))
        conn.commit()

    # 2) 静态字面 weight 与请求 font_weight 不同 → 非阻断警告 + font_face_info 可核对
    r_w = client.post(
        f"/api/v1/projects/{pid}/text-layout/batch",
        json={"items": [_entity(fid, "字重差异测试", font_weight=700).model_dump(mode="json")]},
    )
    it_w = r_w.json()["items"][0]
    assert it_w["ok"] is True
    assert "FONT_FACE_STYLE_DIFFERS" in [w["code"] for w in it_w["warnings"]]
    assert it_w["font_face_info"]["registered_weight"] == 400 and it_w["font_face_info"]["requested_weight"] == 700

    # 3) 把导入字体文件移到项目外 → 证明服务不持有跨请求文件锁，且状态为 missing 不替代
    rel = font["relative_path"]
    f_on_disk = root / rel
    external = tp / "moved_outside_font.ttf"
    shutil.move(str(f_on_disk), str(external))  # 若被 FreeType 缓存锁住此处会 WinError 32 失败
    try:
        r_m = client.post(f"/api/v1/projects/{pid}/text-layout/batch", json={"items": [_entity(fid, "文件移走").model_dump(mode="json")]})
        im = r_m.json()["items"][0]
        assert im["font_status"] == "missing" and im["layout"] is None and im["ok"] is False
        # 样张接口必须 409 TEXT_FONT_MISSING
        rp = client.post(f"/api/v1/projects/{pid}/text-render/preview-png", json={"entity": _entity(fid, "文件移走").model_dump(mode="json")})
        assert rp.status_code == 409 and rp.json()["error"]["code"] == "TEXT_FONT_MISSING"
    finally:
        shutil.move(str(external), str(f_on_disk))
    r_back = client.post(f"/api/v1/projects/{pid}/text-layout/batch", json={"items": [_entity(fid, "文件放回恢复").model_dump(mode="json")]})
    assert r_back.json()["items"][0]["font_status"] == "resolved"


def test_c_font_formats_ttc_face_index_woff2_and_variable(env, tmp_path):
    client, app, pid, tp = env
    # 1) WOFF2 导入与排版/样张
    ttf = _synth_ttf(tp / "base_woff.ttf", family="WoffFont", ps_name="WoffFont-Regular")
    woff2_path = _synth_woff2(ttf, tp / "converted.woff2")
    r_w = client.post(
        f"/api/v1/projects/{pid}/fonts/import",
        files={"file": ("converted.woff2", woff2_path.read_bytes(), "font/woff2")},
        data={"user_license_note": "woff2 测试", "confirm_license_reviewed": "true"},
    )
    assert r_w.status_code == 200, r_w.text
    woff_fid = r_w.json()["font"]["font_id"]
    r_l = client.post(f"/api/v1/projects/{pid}/text-layout/batch", json={"items": [_entity(woff_fid, "WOFF2 测试文字").model_dump(mode="json")]})
    assert r_l.json()["items"][0]["ok"] is True and r_l.json()["items"][0]["font_status"] == "resolved"

    # 2) 可变字体（真实 gvar + fvar，font_weight 映射 wght 轴）
    var_path = _synth_variable_ttf(tp / "var_work", tp / "variable.ttf")
    r_v = client.post(
        f"/api/v1/projects/{pid}/fonts/import",
        files={"file": ("variable.ttf", var_path.read_bytes(), "font/ttf")},
        data={"user_license_note": "可变字体测试", "confirm_license_reviewed": "true"},
    )
    assert r_v.status_code == 200, r_v.text
    var_font = r_v.json()["font"]
    assert var_font["is_variable"] is True
    vfid = var_font["font_id"]
    r_vl = client.post(
        f"/api/v1/projects/{pid}/text-layout/batch",
        json={"items": [_entity(vfid, "可变字重轴测试", font_weight=100).model_dump(mode="json"), _entity(vfid, "可变字重轴测试", font_weight=850).model_dump(mode="json")]},
    )
    for it in r_vl.json()["items"]:
        assert it["ok"] is True and it["font_status"] == "resolved" and it["font_face_info"]["requested_weight"] in (100, 850)
    rp_v = client.post(f"/api/v1/projects/{pid}/text-render/preview-png", json={"entity": _entity(vfid, "可变字体样张", font_weight=800).model_dump(mode="json")})
    assert rp_v.status_code == 200 and rp_v.headers.get("x-font-status") == "resolved"

    # 3) TTC 集合通过自定义目录系统字体扫描注册非零 face_index
    ttc_path = _synth_ttc(tp / "ttc_fonts", tp / "ttc_fonts" / "synth_pair.ttc")
    svc = app.state.project_service
    font_service.scan_system_fonts(svc.app_db, font_dirs=[ttc_path.parent])
    from contextlib import closing
    with svc.app_db.connect() as aconn:
        rows = aconn.execute("SELECT font_key, postscript_name, face_index FROM system_fonts WHERE family_name IN ('TTCFaceZero','TTCFaceOne')").fetchall()
    assert len(rows) >= 2
    face1_keys = [r["font_key"] for r in rows if r["face_index"] == 1 and r["postscript_name"] == "TTCFaceOne-Bold"]
    assert face1_keys, f"expected face_index=1 entry in {[tuple(r) for r in rows]}"
    r_reg = client.post(f"/api/v1/projects/{pid}/fonts/register-system", json={"font_keys": face1_keys[:1]})
    assert r_reg.status_code == 200, r_reg.text
    sys_ttc_font = r_reg.json()[0]
    assert sys_ttc_font["source_type"] == "system" and sys_ttc_font["face_index"] == 1
    ttc_fid = sys_ttc_font["font_id"]
    r_t = client.post(
        f"/api/v1/projects/{pid}/text-layout/batch",
        json={"items": [_entity(ttc_fid, "TTC 非零字面测试", source_type="system").model_dump(mode="json")]},
    )
    it_t = r_t.json()["items"][0]
    assert it_t["ok"] is True and it_t["font_face_info"]["face_index"] == 1 and it_t["font_face_info"]["postscript_name"] == "TTCFaceOne-Bold"
    rp_t = client.post(f"/api/v1/projects/{pid}/text-render/preview-png", json={"entity": _entity(ttc_fid, "TTC 样张", source_type="system").model_dump(mode="json")})
    assert rp_t.status_code == 200 and Image.open(io.BytesIO(rp_t.content)).format == "PNG"
    # 系统字体文件仍不分发：既有 preview 接口对系统字体拒绝返回文件流
    rp_sys_file = client.get(f"/api/v1/projects/{pid}/fonts/{ttc_fid}/preview-file")
    assert rp_sys_file.status_code in (403, 404, 409)


# ==========================================================================
# D. PNG 真实样张光栅渲染
# ==========================================================================

def test_d_preview_png_deterministic_pixels_stroke_shadow_and_changes(env, tmp_path):
    client, _app, pid, tp = env
    font = _import_ttf_http(client, pid, _synth_ttf(tp / "png.ttf"))
    fid = font["font_id"]
    ent = _entity(fid, "你好样张", bw=360, bh=100, font_size=40.0, stroke=True, shadow=True)
    url = f"/api/v1/projects/{pid}/text-render/preview-png"

    r1 = client.post(url, json={"entity": ent.model_dump(mode="json"), "scale": 1.0})
    assert r1.status_code == 200 and r1.headers["content-type"].startswith("image/png")
    assert r1.headers["x-font-status"] == "resolved"
    assert int(r1.headers["x-text-layout-lines"]) >= 1
    assert r1.content[:8] == b"\x89PNG\r\n\x1a\n"

    im1 = Image.open(io.BytesIO(r1.content))
    assert im1.format == "PNG" and im1.mode == "RGBA"
    assert im1.size[0] > 0 and im1.size[1] > 0
    bbox = im1.getchannel("A").getbbox()
    assert bbox is not None and (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > 100  # 非透明像素充足
    # 描边+阴影外扩未被画布边缘裁切：非透明区域四周均留白边距
    assert bbox[0] >= 4 and bbox[1] >= 4 and bbox[2] <= im1.size[0] - 4 and bbox[3] <= im1.size[1] - 4, (bbox, im1.size)
    # 边距环带内确有像素（证明描边/阴影画进了外扩区域而非仅基础框内部）
    margin_ring = im1.crop((0, 0, bbox[0] + 1, im1.size[1]))
    assert margin_ring.getchannel("A").getextrema()[1] > 0

    # 两次请求字节完全一致（确定性光栅）
    r2 = client.post(url, json={"entity": ent.model_dump(mode="json"), "scale": 1.0})
    assert r1.content == r2.content

    # 改 fill_color 像素与哈希改变
    ent_color = _entity(fid, "你好样张", eid=ent.id, bw=360, bh=100, font_size=40.0, stroke=True, shadow=True, fill=ColorValue(r=1.0, g=0.0, b=0.0, a=1.0))
    r3 = client.post(url, json={"entity": ent_color.model_dump(mode="json"), "scale": 1.0})
    im3 = Image.open(io.BytesIO(r3.content))
    assert im3.size == im1.size and im3.tobytes() != im1.tobytes()
    assert ImageChops.difference(im1.convert("RGB"), im3.convert("RGB")).getbbox() is not None
    assert hashlib.sha256(r3.content).hexdigest() != hashlib.sha256(r1.content).hexdigest()

    # 改 content 后图像哈希改变
    ent_c2 = _entity(fid, "完全不同文字", eid=ent.id, bw=360, bh=100, font_size=40.0, stroke=True, shadow=True)
    r4 = client.post(url, json={"entity": ent_c2.model_dump(mode="json"), "scale": 1.0})
    assert hashlib.sha256(r4.content).hexdigest() != hashlib.sha256(r1.content).hexdigest()

    # scale=2.0 分辨率放大但排版行数不变
    r_sc = client.post(url, json={"entity": _entity(fid, "换行排版行数\n保持一致", eid=ent.id).model_dump(mode="json"), "scale": 1.0})
    r_sc2 = client.post(url, json={"entity": _entity(fid, "换行排版行数\n保持一致", eid=ent.id).model_dump(mode="json"), "scale": 2.0})
    im_a = Image.open(io.BytesIO(r_sc.content))
    im_b = Image.open(io.BytesIO(r_sc2.content))
    assert r_sc.headers["x-text-layout-lines"] == r_sc2.headers["x-text-layout-lines"]
    assert im_b.size[0] > im_a.size[0] and im_b.size[1] > im_a.size[1]


# ==========================================================================
# H. 导出前预检
# ==========================================================================

def test_h_preflight_all_branches_and_draft_readonly_and_typewriter_fulltext(env, tmp_path):
    client, app, pid, tp = env
    font = _import_ttf_http(client, pid, _synth_ttf(tp / "pf.ttf"))
    fid = font["font_id"]

    # 构造：正常节点 + 溢出 warn 节点 + ellipsis 截断节点 + 缺字节点 + 阿拉伯节点 + 音频锚点未解析 cue 的目标字幕节点
    n_ok = _text_node("node_" + "1" * 32, fid, "正常", bw=600, bh=120)
    n_ovf = _text_node("node_" + "2" * 32, fid, "这是一段非常非常非常非常非常非常长一定会溢出的小框文本", bw=120, bh=30, policy="warn")
    n_ell = _text_node("node_" + "3" * 32, fid, "这是一段非常非常非常非常非常非常长会被省略的文本", bw=120, bh=30, policy="ellipsis")
    n_uc = _text_node("node_" + "4" * 32, fid, "含缺字龘", bw=600, bh=120)
    n_ar = _text_node("node_" + "5" * 32, fid, "مرحبا بالعالم", bw=600, bh=120)
    n_sub = _text_node("node_" + "6" * 32, fid, "字幕节点", bw=600, bh=120)
    nodes = [n_ok, n_ovf, n_ell, n_uc, n_ar, n_sub]

    created = _create_scene_with_node(client, pid, n_ok, "预检测试场景")
    scene_id = created["scene"]["id"]
    saved = _save_scene_nodes(client, pid, scene_id, created["revision"], nodes)
    scene_rev_before = saved["revision"]

    # 保存一条 audio_relative 字幕 cue（未提供锚点映射）
    audio_cid = _cid()
    rs = client.put(
        f"/api/v1/projects/{pid}/scenes/{scene_id}/subtitles",
        json={"base_revision": 0, "command_id": _cmd(), "cues": [_cue(scene_id, n_sub.node_id, "音频相对字幕", 0, 2_000_000, cid=audio_cid, anchor_mode="audio_relative", clip_id="acli_voice1", offset_us=500_000)]},
    )
    assert rs.status_code == 200, rs.text
    sub_rev_before = rs.json()["revision"]

    # 全量保存态预检：多重阻断项并存，ready=False
    r = client.post(f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight", json={})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["ready"] is False
    assert rep["checked_text_node_count"] == 6
    assert rep["checked_subtitle_cue_count"] == 1
    assert any(i["text_node_id"] == n_ovf.node_id for i in rep["overflow_items"])
    assert any(i["text_node_id"] == n_ell.node_id for i in rep["ellipsis_truncated_items"])
    assert all(i["text_node_id"] != n_ell.node_id for i in rep["overflow_items"]), "ellipsis 截断不能混入 warn 溢出阻断列表"
    assert any("龘" in i["characters"] and "U+9F98" in i["codepoints"] for i in rep["unsupported_char_items"])
    assert any(i["features"] for i in rep["unsupported_feature_items"])
    assert audio_cid in rep["unresolved_audio_anchor_cues"]

    # 提供合法锚点映射后，unresolved_audio_anchor_cues 消失（其余阻断项仍在）
    r_map = client.post(
        f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight",
        json={"audio_anchor_starts_us": [{"audio_clip_instance_id": "acli_voice1", "start_us": 3_000_000}]},
    )
    assert audio_cid not in r_map.json()["unresolved_audio_anchor_cues"]

    # 只保留健康内容 + ellipsis + version_mismatch + typewriter 终态测试（验证非阻断项 ready=true）
    scene_g = client.get(f"/api/v1/projects/{pid}/scenes/{scene_id}").json()
    n_ovf_small = _text_node(n_ovf.node_id, fid, "短文本", bw=600, bh=120, policy="warn")
    # 让 typewriter 只显示前 2 字，但节点完整终态文本仍超长（H.2：预检不能只看前 2 字漏报溢出）
    n_ovf_tw = _text_node(n_ovf.node_id, fid, "完整终态文本长度足够长但当前打字机只显示前两字", bw=600, bh=120, policy="warn", wrap=False)
    n_ell_ok = _text_node(n_ell.node_id, fid, "ellipsis 省略内容在这里展示会被截断", bw=110, bh=30, policy="ellipsis")
    clean_nodes = [n_ell_ok, n_ovf_tw]
    sc_draft = SceneDefinition.model_validate(scene_g)
    sc_draft = sc_draft.model_copy(update={"nodes": clean_nodes})

    # 先测试纯 ellipsis 非阻断（无其他阻断项）
    sc_only_ell = sc_draft.model_copy(update={"nodes": [n_ell_ok]})
    r_ell = client.post(f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight", json={"scene": sc_only_ell.model_dump(mode="json"), "subtitle_cues": []})
    rep_ell = r_ell.json()
    assert rep_ell["ready"] is True and rep_ell["ellipsis_truncated_items"] and not rep_ell["overflow_items"], rep_ell

    # 再测试完整终态文本溢出（尽管时间轴有 typewriter 只显示前 2 字）：草稿预检阻断，且绝不写库/不改 revision
    r_full = client.post(f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight", json={"scene": sc_draft.model_dump(mode="json"), "subtitle_cues": []})
    rep_full = r_full.json()
    assert rep_full["ready"] is False and any(i["text_node_id"] == n_ovf_tw.node_id for i in rep_full["overflow_items"])
    # 若只看 typewriter 前 2 字，"完整终态..." 2 字宽 2*34=68px 不会超出 600px 宽，但预检正确报溢出，证明检查的是完整终态文本

    # 草稿里引用不存在的字体：missing_fonts 带 node_id，ready=False，且不写库不改场景 revision
    n_missing = _text_node("node_" + "9" * 32, "font_" + "f" * 32, "缺字体测试", bw=600, bh=120)
    n_missing = n_missing.model_copy(update={"text": n_missing.text.model_copy(update={"style": n_missing.text.style.model_copy(update={"font": FontRef(font_id="font_" + "f" * 32, source_type="project_imported")})})})
    sc_miss = SceneDefinition.model_validate(scene_g).model_copy(update={"nodes": [n_missing]})
    r_miss = client.post(f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight", json={"scene": sc_miss.model_dump(mode="json"), "subtitle_cues": []})
    rep_miss = r_miss.json()
    assert rep_miss["ready"] is False and len(rep_miss["missing_fonts"]) == 1
    mf = rep_miss["missing_fonts"][0]
    assert mf["font_id"] == "font_" + "f" * 32 and n_missing.node_id in mf["text_node_ids"] and mf["message"]

    # 仅 version_mismatch 非阻断 ready=True（用干净短文本草稿）
    with open_connection(app.state.project_service.require_open_paths()[1]) as conn:
        conn.execute("UPDATE project_fonts SET expected_sha256=? WHERE font_id=?", ("1" * 64, fid))
        conn.commit()
    try:
        sc_mm = SceneDefinition.model_validate(scene_g).model_copy(update={"nodes": [_text_node(n_ok.node_id, fid, "健康短文本", bw=600, bh=120)]})
        r_mm = client.post(f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight", json={"scene": sc_mm.model_dump(mode="json"), "subtitle_cues": []})
        rep_mm = r_mm.json()
        assert rep_mm["ready"] is True and len(rep_mm["version_mismatch_fonts"]) == 1 and rep_mm["version_mismatch_fonts"][0]["font_id"] == fid
    finally:
        with open_connection(app.state.project_service.require_open_paths()[1]) as conn:
            orig_sha = __import__("app.services.font_metadata", fromlist=["stream_sha256"]).stream_sha256(app.state.project_service.require_open_paths()[0] / font["relative_path"])
            conn.execute("UPDATE project_fonts SET expected_sha256=? WHERE font_id=?", (orig_sha, fid))
            conn.commit()

    # 证明预检草稿零写库：场景 revision 与字幕轨 revision 均未改变，且未保存草稿的 n_missing 不存在于库
    scene_after = client.get(f"/api/v1/projects/{pid}/scenes/{scene_id}").json()
    assert scene_after["revision"] == scene_rev_before
    assert all(n["node_id"] != n_missing.node_id for n in scene_after["nodes"])
    sub_after = client.get(f"/api/v1/projects/{pid}/scenes/{scene_id}/subtitles").json()
    assert sub_after["revision"] == sub_rev_before

    # 路径 scene_id 与草稿 scene.id 不一致 → 422 SCENE_ID_MISMATCH
    bad_sc = SceneDefinition.model_validate(scene_g).model_copy(update={"id": "scn_" + "f" * 32})
    r_bad = client.post(f"/api/v1/projects/{pid}/scenes/{scene_id}/text-preflight", json={"scene": bad_sc.model_dump(mode="json")})
    assert r_bad.status_code == 422 and r_bad.json()["error"]["code"] == "SCENE_ID_MISMATCH"


# ==========================================================================
# F. 字幕轨 HTTP、shift、SRT 与跨项目隔离
# ==========================================================================

def test_f_subtitle_http_lifecycle_overlap_snapshot_shift_and_srt(env, tmp_path):
    client, app, pid, tp = env
    font = _import_ttf_http(client, pid, _synth_ttf(tp / "sub.ttf"))
    fid = font["font_id"]
    n_sub = _text_node("node_" + "a" * 32, fid, "字幕一", bw=800, bh=120)
    scene_id = _create_scene_with_node(client, pid, n_sub, "字幕主场景")["scene"]["id"]
    s_url = f"/api/v1/projects/{pid}/scenes/{scene_id}/subtitles"

    # 空轨初读
    r0 = client.get(s_url)
    assert r0.status_code == 200 and r0.json()["exists"] is False and r0.json()["revision"] == 0

    # 保存 3 句 cue：c1 绝对 0-2s；c2 audio_relative 2-4s（offset=2s，clip=acli_v1）；c3 disabled 4-5s（导出 SRT 不应含）
    cid1, cid2, cid3 = _cid(), _cid(), _cid()
    cues = [
        _cue(scene_id, n_sub.node_id, "第一句字幕", 0, 2_000_000, cid=cid1),
        _cue(scene_id, n_sub.node_id, "第二句锚点字幕", 2_000_000, 2_000_000, cid=cid2, anchor_mode="audio_relative", clip_id="acli_v1", offset_us=2_000_000),
        _cue(scene_id, n_sub.node_id, "禁用字幕不应导出", 4_000_000, 1_000_000, cid=cid3, enabled=False),
    ]
    r1 = client.put(s_url, json={"base_revision": 0, "command_id": _cmd(), "cues": cues})
    assert r1.status_code == 200, r1.text
    assert r1.json()["revision"] == 1 and r1.json()["committed"] is True and r1.json()["snapshot_synced"] is True

    # 快照状态 synced 且 revision 三方一致
    st = client.get(s_url + "/snapshot-status")
    assert st.status_code == 200 and st.json()["status"] == "synced"
    assert st.json()["db_revision"] == st.json()["snapshot_revision"] == st.json()["file_revision"] == 1

    # 旧 base_revision 过期写 → 409 REVISION_CONFLICT 带 current_revision
    r_stale = client.put(s_url, json={"base_revision": 0, "command_id": _cmd(), "cues": cues})
    assert r_stale.status_code == 409 and r_stale.json()["error"]["code"] == "REVISION_CONFLICT"

    # 硬重叠 → 409 SUBTITLE_OVERLAP_CONFLICT，轨 revision 不变
    hard = [
        _cue(scene_id, n_sub.node_id, "重叠A", 100_000, 1_500_000, allow_overlap=False),
        _cue(scene_id, n_sub.node_id, "重叠B", 800_000, 1_500_000, allow_overlap=False),
    ]
    r_hard = client.put(s_url, json={"base_revision": 1, "command_id": _cmd(), "cues": hard})
    assert r_hard.status_code == 409 and r_hard.json()["error"]["code"] == "SUBTITLE_OVERLAP_CONFLICT"
    assert client.get(s_url).json()["revision"] == 1

    # 软重叠 allow_overlap=True → 200 且带 SUBTITLE_OVERLAP_WARNING 警告码（不升级为硬冲突）
    soft = [_cue(scene_id, n_sub.node_id, "软重叠1", 0, 1_000_000, allow_overlap=True), _cue(scene_id, n_sub.node_id, "软重叠2", 500_000, 1_000_000, allow_overlap=True)]
    r_soft = client.put(s_url, json={"base_revision": 1, "command_id": _cmd(), "cues": soft})
    assert r_soft.status_code == 200 and r_soft.json()["revision"] == 2
    assert "SUBTITLE_OVERLAP_WARNING" in [w["code"] for w in r_soft.json()["warnings"]]

    # 恢复非重叠 3 cue，再保存文字 motion 与 typewriter 时间轴事件（frame span 事件用于测回滚）
    r_restore = client.put(s_url, json={"base_revision": 2, "command_id": _cmd(), "cues": cues})
    assert r_restore.status_code == 200 and r_restore.json()["revision"] == 3
    ev_motion = {
        "id": new_id("evt"), "event_kind": "motion", "target_instance_id": n_sub.node_id, "track_id": "trk_" + "1" * 32,
        "channel": "position", "span": {"mode": "microsecond", "start_us": 1_000_000, "duration_us": 2_000_000},
        "anchor": {"anchor_mode": "absolute", "offset_us": 0}, "priority": 0, "allow_overlap": False, "easing": "linear",
        "params": {"kind": "transform", "target_x": 120.0},
    }
    ev_tw = {
        "id": new_id("evt"), "event_kind": "text", "target_instance_id": n_sub.node_id, "track_id": "trk_" + "2" * 32,
        "channel": "typewriter", "span": {"mode": "microsecond", "start_us": 2_000_000, "duration_us": 2_000_000},
        "anchor": {"anchor_mode": "absolute", "offset_us": 0}, "priority": 0, "allow_overlap": False, "easing": "linear",
        "params": {"kind": "typewriter", "start_chars": 0, "end_chars": 4},
    }
    tl_url = f"/api/v1/projects/{pid}/scenes/{scene_id}/timeline"
    r_tl = client.put(tl_url, json={"base_revision": 0, "command_id": _cmd(), "duration_us": 30_000_000, "events": [ev_motion, ev_tw]})
    assert r_tl.status_code == 200, r_tl.text
    tl_rev_before_shift = r_tl.json()["revision"]

    # shift 全部：字幕轨 revision 3→4；motion 事件位移 +1s，typewriter 位移 +1s（text 事件同步），audio_relative 改 offset_us 不改 span.start_us
    r_sh = client.post(
        s_url + "/shift",
        json={"base_revision": 3, "timeline_base_revision": tl_rev_before_shift, "delta_us": 1_000_000, "sync_timeline_events": True, "command_id": _cmd()},
    )
    assert r_sh.status_code == 200, r_sh.text
    shd = r_sh.json()
    assert shd["track_revision"] == 4 and shd["shifted_cue_count"] == 3 and shd["shifted_event_count"] == 2
    assert shd["track_snapshot_synced"] is True and shd["timeline_snapshot_synced"] is True

    sub_now = client.get(s_url).json()
    cues_now = {c["cue_id"]: c for c in sub_now["cues"]}
    assert cues_now[cid1]["span"]["start_us"] == 1_000_000  # absolute +1s
    assert cues_now[cid2]["span"]["start_us"] == 2_000_000  # audio_relative span.start_us 不动
    assert cues_now[cid2]["anchor"]["offset_us"] == 3_000_000  # 只改 offset_us（2s+1s）
    tl_now = client.get(tl_url).json()
    ev_spans = {e["id"]: e["span"] for e in tl_now["events"]}
    assert ev_spans[ev_motion["id"]]["start_us"] == 2_000_000 and ev_spans[ev_tw["id"]]["start_us"] == 3_000_000

    # 指定 text_node_id 的 shift 不影响其他字幕节点（新建第二个字幕节点并各存事件/字幕，验证隔离）
    n_sub2 = _text_node("node_" + "b" * 32, fid, "字幕二", bw=800, bh=120)
    cur_scene = client.get(f"/api/v1/projects/{pid}/scenes/{scene_id}").json()
    _save_scene_nodes(client, pid, scene_id, cur_scene["revision"], [SceneNode.model_validate(n) for n in cur_scene["nodes"]] + [n_sub2])
    cid_other = _cid()
    r_2nodes = client.put(s_url, json={"base_revision": 4, "command_id": _cmd(), "cues": [cues_now[cid1], {**_cue(scene_id, n_sub2.node_id, "其他节点字幕", 5_000_000, 1_000_000, cid=cid_other), "scene_id": scene_id}]})
    assert r_2nodes.status_code == 200, r_2nodes.text
    r_one_shift = client.post(s_url + "/shift", json={"base_revision": r_2nodes.json()["revision"], "text_node_id": n_sub2.node_id, "delta_us": 500_000, "sync_timeline_events": False, "command_id": _cmd()})
    assert r_one_shift.status_code == 200 and r_one_shift.json()["timeline_revision"] is None
    assert client.get(tl_url).json()["revision"] == tl_now["revision"]  # sync_timeline_events=False 时时间轴 revision 不变
    sub_after_one = {c["cue_id"]: c for c in client.get(s_url).json()["cues"]}
    assert sub_after_one[cid1]["span"]["start_us"] == 1_000_000  # 未平移
    assert sub_after_one[cid_other]["span"]["start_us"] == 5_500_000  # 平移了目标节点

    # shift 到负起点 → 422 INVALID_TIME_SPAN 且整事务回滚（revision 不变）
    rev_before_fail = client.get(s_url).json()["revision"]
    r_neg = client.post(s_url + "/shift", json={"base_revision": rev_before_fail, "text_node_id": n_sub.node_id, "delta_us": -999_000_000, "command_id": _cmd()})
    assert r_neg.status_code == 422 and r_neg.json()["error"]["code"] == "INVALID_TIME_SPAN"
    assert client.get(s_url).json()["revision"] == rev_before_fail

    # frame cue 平移明确拒绝（E.4：不偷偷按 fps 换算后丢失帧语义）
    r_fcue = client.put(s_url, json={"base_revision": rev_before_fail, "command_id": _cmd(), "cues": [{
        **_cue(scene_id, n_sub.node_id, "帧字幕", 0, 1_000_000),
        "span": {"mode": "frame", "start_frame": 10, "duration_frames": 30},
    }]})
    assert r_fcue.status_code == 200
    r_fshift = client.post(s_url + "/shift", json={"base_revision": r_fcue.json()["revision"], "delta_us": 1_000_000, "command_id": _cmd()})
    assert r_fshift.status_code == 422 and r_fshift.json()["error"]["code"] == "SUBTITLE_SHIFT_SPAN_MODE_UNSUPPORTED"

    # 恢复 microsecond 非重叠 cues 测试 SRT 导入/导出
    client.put(s_url, json={"base_revision": r_fcue.json()["revision"], "command_id": _cmd(), "cues": cues})
    sub_rev_before_srt = client.get(s_url).json()["revision"]
    srt_in = "1\n00:00:00,000 --> 00:00:02,500\n导入第一句\n\n2\n00:00:03,001 --> 00:00:05,000\n导入第二句\n"
    r_ps = client.post(s_url + "/parse-srt", json={"srt_text": srt_in})
    assert r_ps.status_code == 200, r_ps.text
    psd = r_ps.json()
    assert psd["count"] == 2 and psd["items"][0]["start_us"] == 0 and psd["items"][0]["duration_us"] == 2_500_000 and psd["items"][0]["content"] == "导入第一句"
    # parse-srt 只预览不写库
    assert client.get(s_url).json()["revision"] == sub_rev_before_srt

    # export-srt 只导 enabled cue、CRLF、锚点映射代入、与 serialize_srt 完全一致
    r_ex = client.post(s_url + "/export-srt", json={"audio_anchor_starts_us": [{"audio_clip_instance_id": "acli_v1", "start_us": 10_000_000}]})
    assert r_ex.status_code == 200 and "attachment" in r_ex.headers.get("content-disposition", "")
    txt = r_ex.content.decode("utf-8")
    assert "\r\n" in txt and "\n" not in txt.replace("\r\n", "")
    assert "第一句字幕" in txt and "第二句锚点字幕" in txt and "禁用字幕不应导出" not in txt
    from app.schemas.subtitle import SubtitleCue
    exp_cues = [SubtitleCue.model_validate(c) for c in client.get(s_url).json()["cues"] if c["enabled"]]
    cur_p = client.get("/api/v1/projects/current").json()["project"]["settings"]
    expected_srt = serialize_srt(exp_cues, int(cur_p["fps_num"]), int(cur_p["fps_den"]), {"acli_v1": 10_000_000})
    assert txt == expected_srt

    # snapshot-retry 接口可用
    r_rt = client.post(s_url + "/snapshot-retry")
    assert r_rt.status_code == 200 and r_rt.json()["db_revision"] == client.get(s_url).json()["revision"]


def test_i_cross_project_and_project_id_mismatch_guards(env, tmp_path):
    client, _app, pid_a, tp = env
    font = _import_ttf_http(client, pid_a, _synth_ttf(tp / "guard.ttf"))
    n = _text_node("node_" + "c" * 32, font["font_id"], "守卫测试")
    scene_id = _create_scene_with_node(client, pid_a, n, "A场景")["scene"]["id"]

    # 路径 project_id 不是当前打开项目 → 三个新路由 + 字幕路由全部 409 PROJECT_ID_MISMATCH
    for method, path, body in [
        ("post", f"/api/v1/projects/proj_wrong/text-layout/batch", {"items": []}),
        ("post", f"/api/v1/projects/proj_wrong/text-render/preview-png", {"entity": _entity(font["font_id"], "x").model_dump(mode="json")}),
        ("post", f"/api/v1/projects/proj_wrong/scenes/{scene_id}/text-preflight", {}),
        ("get", f"/api/v1/projects/proj_wrong/scenes/{scene_id}/subtitles", None),
        ("post", f"/api/v1/projects/proj_wrong/scenes/{scene_id}/subtitles/parse-srt", {"srt_text": "1\n00:00:00,000 --> 00:00:01,000\na\n"}),
    ]:
        resp = client.request(method, path, json=body) if body is not None else client.request(method, path)
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "PROJECT_ID_MISMATCH", (path, resp.status_code, resp.text)

    # 打开 B 项目后访问 A 的场景字幕 → 404（B 库内无此 scene_id），绝不跨项目读取
    client.post("/api/v1/projects/close")
    rb = client.post("/api/v1/projects", json={"directory": str(tp / "guard_proj_b"), "name": "守卫B"})
    assert rb.status_code == 200
    pid_b = rb.json()["project"]["id"]
    rb_sub = client.get(f"/api/v1/projects/{pid_b}/scenes/{scene_id}/subtitles")
    assert rb_sub.status_code == 404
    rb_pre = client.post(f"/api/v1/projects/{pid_b}/scenes/{scene_id}/text-preflight", json={})
    assert rb_pre.status_code == 404
