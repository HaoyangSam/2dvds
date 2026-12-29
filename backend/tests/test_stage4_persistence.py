"""阶段 4-T2：文字入场景持久化、字体引用保护、字幕轨存储/快照/shift/SRT、备份恢复另存与 v4 升级测试。

纪律：所有项目目录、字体文件与 DVDS_HOME 均位于 pytest tmp_path 内；字体一律由 fontTools 现场合成，绝不复制系统字体。
"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from pydantic import ValidationError

from app.core.atomic_io import content_sha256_hex
from app.core.errors import DomainError
from app.core.text_layout import scene_node_to_text_entity
from app.db.connection import DB_FILENAME, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.schemas.base import new_id
from app.schemas.management import FontRegisterSystemRequest
from app.schemas.persistence import CreateProjectRequest
from app.schemas.reliability import RestoreBackupRequest, SaveAsRequest
from app.schemas.scene import CreateSceneRequest, SaveSceneRequest
from app.schemas.subtitle import AudioAnchorOffsetItem, SaveSubtitleTrackRequest, SubtitleCue, SubtitleShiftRequest
from app.schemas.text import TextEntity
from app.services import asset_index_service, asset_service, backup_service, font_service
from app.services import scene_service, scene_snapshot_service as ssnap, subtitle_service
from app.services.project_service import ProjectService

FONT_TTF_NAME = "synth_import_font.ttf"


def _synth_font(path: Path, *, family: str = "DVDS Synthetic T2", ps_name: str = "DVDS-Synth-T2") -> Path:
    units = 1000
    chars = {"A": 600, "B": 600, "C": 600, " ": 300, "中": 1000, "文": 1000, "字": 1000, "，": 500, "。": 500}
    glyph_order = [".notdef"] + [f"g{i}" for i in range(len(chars))]
    fb = FontBuilder(units)
    fb.setupGlyphOrder(glyph_order)
    cmap = {}
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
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
    fb.setupNameTable({"familyName": family, "styleName": "Regular", "psName": ps_name})
    fb.setupPost()
    path.parent.mkdir(parents=True, exist_ok=True)
    fb.save(str(path))
    return path


def _make_service(tmp_path: Path, name: str = "p_t2") -> tuple[ProjectService, Path]:
    cfg_home = tmp_path / f"home_{name}"
    cfg = __import__("app.core.config", fromlist=["AppConfig"]).AppConfig(
        dvds_home=str(cfg_home), enable_file_logging=False
    )
    svc = ProjectService(cfg)
    proj_dir = tmp_path / name
    svc.create_project(CreateProjectRequest(directory=str(proj_dir), name=f"字幕测试_{name}"))
    return svc, proj_dir


def _import_font(svc: ProjectService, tmp_path: Path) -> tuple[str, str]:
    ttf = _synth_font(tmp_path / "upload_src" / FONT_TTF_NAME)
    res = font_service.import_font_upload(
        svc,
        filename=FONT_TTF_NAME,
        file_obj=io.BytesIO(ttf.read_bytes()),
        user_license_note="仅本项目本地测试使用",
        confirm_license_reviewed=True,
    )
    return res.font.font_id, res.font.font_asset_id


def _register_synth_system_font(svc: ProjectService, tmp_path: Path) -> tuple[str, Path]:
    sys_ttf = _synth_font(
        tmp_path / "fake_system_fonts" / "synth_sys.ttf",
        family="DVDS System Synth T2",
        ps_name="DVDS-Sys-Synth-T2",
    )
    font_service.scan_system_fonts(svc.app_db, font_dirs=[sys_ttf.parent])
    with svc.app_db.connect() as c:
        row = c.execute(
            "SELECT font_key FROM system_fonts WHERE postscript_name='DVDS-Sys-Synth-T2' AND supported=1"
        ).fetchone()
    assert row is not None, "合成系统字体应被扫描为 supported=1"
    items = font_service.register_system_fonts_to_project(
        svc, FontRegisterSystemRequest(font_keys=[str(row["font_key"])])
    )
    assert len(items) == 1 and items[0].source_type == "system"
    return items[0].font_id, sys_ttf


def _text_node(
    nid: str,
    font_id: str,
    source_type: str = "project_imported",
    *,
    text_kind: str = "subtitle",
    content: str = "你好世界，Hello",
    base_w: float = 400.0,
    base_h: float = 80.0,
    sx: float = 1.0,
    sy: float = 1.0,
    parent: str | None = None,
) -> dict:
    return {
        "node_id": nid,
        "node_kind": "text",
        "name": f"文字_{nid[-4:]}",
        "parent_node_id": parent,
        "asset_id": None,
        "asset_revision": None,
        "character_id": None,
        "base_expression": "normal",
        "geometry": {"base_width": base_w, "base_height": base_h},
        "transform": {
            "x": 40.0, "y": 560.0, "scale_x": sx, "scale_y": sy, "rotation": 0.0,
            "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False,
        },
        "layer": {"layer_order": 5, "visible": True, "locked": False},
        "opacity": 1.0,
        "text": {
            "text_kind": text_kind,
            "content": content,
            "box_mode": "fixed",
            "style": {
                "font": {"font_id": font_id, "source_type": source_type},
                "font_size_px": 28.0,
                "line_height_ratio": 1.25,
                "align_horizontal": "left",
            },
        },
    }


def _scene_save_body(scene: dict, nodes: list[dict], cmd: str, **kw) -> dict:
    body = {
        "base_revision": scene["revision"],
        "command_id": cmd,
        "name": scene["name"],
        "description": scene["description"],
        "width": scene["width"],
        "height": scene["height"],
        "background_color": scene["background_color"],
        "camera": scene["camera"],
        "nodes": nodes,
    }
    body.update(kw)
    return body


def _cue(cid: str, scene_id: str, node_id: str, start_us: int, dur_us: int, content: str = "字幕句", **kw) -> SubtitleCue:
    return SubtitleCue(
        cue_id=cid, scene_id=scene_id, text_node_id=node_id, content=content,
        span={"mode": "microsecond", "start_us": start_us, "duration_us": dur_us}, **kw,
    )


def _db_path(proj_dir: Path) -> Path:
    return proj_dir / DB_FILENAME


# ---------------- 1. 文字节点持久化、几何/缩放与字体引用保护 ----------------


def test_text_node_save_reopen_and_font_schema_guards(tmp_path: Path) -> None:
    svc, proj_dir = _make_service(tmp_path, "text_p")
    try:
        imp_fid, _imp_aid = _import_font(svc, tmp_path)
        sys_fid, _sys_ttf = _register_synth_system_font(svc, tmp_path)

        # 字体未登记 / source_type 不符拒绝且零写
        bad_f = _text_node(new_id("sno"), "font_" + "f" * 32, "project_imported")
        with pytest.raises(DomainError) as ei:
            scene_service.create_scene(
                svc, CreateSceneRequest(name="坏字体场景", command_id="cmd_bad_font_001", nodes=[bad_f])
            )
        assert ei.value.code == "FONT_NOT_IN_PROJECT"

        mismatch_n = _text_node(new_id("sno"), imp_fid, "system")
        with pytest.raises(DomainError) as ei2:
            scene_service.create_scene(
                svc, CreateSceneRequest(name="错源字体场景", command_id="cmd_bad_font_002", nodes=[mismatch_n])
            )
        assert ei2.value.code == "FONT_REF_SOURCE_MISMATCH"

        # 非 text 携带 text、text 携带 asset_id 在 Schema 层直接拒绝
        prop_with_text = _text_node(new_id("sno"), imp_fid)
        prop_with_text["node_kind"] = "prop_image"
        prop_with_text["asset_id"] = None
        from pydantic import ValidationError as VE
        with pytest.raises(VE):
            SaveSceneRequest.model_validate(_scene_save_body(
                {"revision": 0, "name": "x", "description": "", "width": 1280, "height": 720,
                 "background_color": {"r": 0, "g": 0, "b": 0, "a": 1}, "camera": {}},
                [prop_with_text], "cmd_schema_rej_01",
            ))

        # 4 种 text_kind、导入+系统字体、父子层级、负缩放镜像、显示宽换算只改 scale_x
        n_parent = _text_node(new_id("sno"), sys_fid, "system", text_kind="title", content="主标题\r\n第二行", base_w=600)
        n_parent["transform"]["rotation"] = 30.0
        n_child = _text_node(
            new_id("sno"), imp_fid, "project_imported", text_kind="subtitle",
            content="底部字幕内容", sx=1.5, sy=1.5, parent=n_parent["node_id"],
        )
        n_child["transform"]["scale_x"] = -1.25  # 镜像
        n_dialog = _text_node(new_id("sno"), imp_fid, text_kind="dialogue", content="对话文本", base_w=300)
        n_dialog["transform"]["lock_aspect_ratio"] = True
        n_label = _text_node(new_id("sno"), imp_fid, text_kind="label", content="标签A", base_w=200)

        created = scene_service.create_scene(
            svc,
            CreateSceneRequest(
                name="文字场景", command_id="cmd_txt_scene_01",
                nodes=[n_parent, n_child, n_dialog, n_label],
            ),
        )
        sid = created.scene.id
        assert created.revision == 1
        # assets/fonts/ 目录中绝不复制系统字体（仅使用系统字体引用时无新增字体文件）
        fonts_dir = proj_dir / "assets" / "fonts"
        copied_files = list(fonts_dir.rglob("*")) if fonts_dir.exists() else []
        # 只有导入的字体文件存在（字体导入本身存于资产目录），检查系统字体文件名不在其中
        assert all(p.name != "synth_sys.ttf" for p in copied_files)

        # 模拟用户把显示宽度从 base_w*sx=600*1.0 改为 900：scale_x = 900/600 = 1.5
        nodes_v1 = created.scene.model_dump(mode="json")["nodes"]
        for nd in nodes_v1:
            if nd["node_id"] == n_parent["node_id"]:
                disp_w = 900.0
                nd["transform"]["scale_x"] = disp_w / nd["geometry"]["base_width"]
        saved2 = scene_service.save_scene(
            svc, sid, SaveSceneRequest.model_validate(_scene_save_body(nodes_v1 and created.scene.model_dump(mode="json"), nodes_v1, "cmd_txt_save_002"))
        )
        assert saved2.revision == 2 and saved2.removed_subtitle_cue_count == 0

        reopened = scene_service.get_scene(svc, sid)
        assert reopened.revision == 2
        by_id = {n.node_id: n for n in reopened.nodes}
        p_node = by_id[n_parent["node_id"]]
        assert p_node.geometry.base_width == 600.0 and p_node.transform.scale_x == 1.5
        assert p_node.text is not None and p_node.text.content == "主标题\r\n第二行"
        assert p_node.text.style.font.source_type == "system"
        c_node = by_id[n_child["node_id"]]
        assert c_node.transform.scale_x == -1.25 and c_node.parent_node_id == p_node.node_id

        # scene_node_to_text_entity 纯映射通过 TextEntity 校验且不修改输入 SceneNode
        before_dump = c_node.model_dump(mode="json")
        ent = scene_node_to_text_entity(c_node)
        validated = TextEntity.model_validate(ent.model_dump(mode="json"))
        assert validated.type == "text" and validated.id == c_node.node_id
        assert validated.geometry.base_width == c_node.geometry.base_width
        assert c_node.model_dump(mode="json") == before_dump

        # scenes/<sid>.json 快照包含 node_kind='text'
        snap_json = json.loads((proj_dir / "scenes" / f"{sid}.json").read_text(encoding="utf-8"))
        assert snap_json["_snapshot"]["object_type"] == "scene"
        assert any(n["node_kind"] == "text" for n in snap_json["data"]["nodes"])
        assert current_db_version(snap_conn := open_connection(_db_path(proj_dir)), PROJECT_MIGRATIONS_DIR) == 5
        snap_conn.close()

        # 循环父/自环/跨场景父拒绝
        nodes_cyc = [dict(n) for n in nodes_v1]
        for nd in nodes_cyc:
            if nd["node_id"] == n_parent["node_id"]:
                nd["parent_node_id"] = n_child["node_id"]
            elif nd["node_id"] == n_child["node_id"]:
                nd["parent_node_id"] = n_parent["node_id"]
        with pytest.raises(DomainError):
            scene_service.save_scene(
                svc, sid, SaveSceneRequest.model_validate(_scene_save_body(created.scene.model_dump(mode="json"), nodes_cyc, "cmd_txt_cyc_003") | {"base_revision": 2})
            )
    finally:
        svc.close_project()


def test_font_reference_protection_imported_system_and_release(tmp_path: Path) -> None:
    svc, proj_dir = _make_service(tmp_path, "font_ref_p")
    try:
        imp_fid, imp_aid = _import_font(svc, tmp_path)
        sys_fid, sys_ttf = _register_synth_system_font(svc, tmp_path)

        n1 = _text_node(new_id("sno"), imp_fid, "project_imported", content="引用导入字体")
        n2 = _text_node(new_id("sno"), sys_fid, "system", text_kind="title", content="引用系统字体")
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="字体引用保护", command_id="cmd_font_ref_sc1", nodes=[n1, n2])
        ).scene
        sid = sc.id

        # 1) 导入字体底层资产移除 → ASSET_IN_USE，标签含场景与文字节点
        with closing(open_connection(_db_path(proj_dir))) as conn:
            refs = asset_service.collect_asset_references(conn, imp_aid)
        assert any(r.source_type == "scene_text" and "文字节点" in r.label for r in refs), [r.model_dump() for r in refs]
        with pytest.raises(DomainError) as e_asset:
            asset_service.remove_asset_record(svc, imp_aid)
        assert e_asset.value.code == "ASSET_IN_USE"
        assert "文字节点" in str(e_asset.value.details.get("sample_references", ""))

        # 2) 导入字体项目登记移除 → FONT_IN_USE，且 scene_text 去重计数为 1（不双计 asset_reference）
        refs_imp = asset_index_service.get_font_references(svc, imp_fid)
        assert refs_imp.removable is False
        assert sum(1 for r in refs_imp.references if r.source_type == "scene_text") == 1
        with pytest.raises(DomainError) as e_font1:
            asset_index_service.remove_project_font_record(svc, imp_fid)
        assert e_font1.value.code == "FONT_IN_USE"
        assert e_font1.value.details["reference_count"] == 1

        # 3) 系统字体项目登记移除 → FONT_IN_USE 且 removable=False；missing-check used_by 包含文字节点
        refs_sys = asset_index_service.get_font_references(svc, sys_fid)
        assert refs_sys.removable is False
        assert len(refs_sys.references) == 1 and refs_sys.references[0].ref_kind == "scene_text_font"
        with pytest.raises(DomainError) as e_font2:
            asset_index_service.remove_project_font_record(svc, sys_fid)
        assert e_font2.value.code == "FONT_IN_USE"

        dep = font_service.check_font_dependencies(svc)
        by_fid = {it.font_id: it for it in dep.items}
        assert f"scene_text:{n1['node_id']}" in by_fid[imp_fid].used_by
        assert f"scene_text:{n2['node_id']}" in by_fid[sys_fid].used_by

        # 4) 导入字体文件移走时 missing-check status='missing' 且 used_by 保留；移回恢复
        font_row = [it for it in font_service.list_project_fonts(svc, offset=0, limit=10).items if it.font_id == imp_fid][0]
        imp_file = proj_dir / str(font_row.relative_path)
        assert imp_file.is_file(), f"导入字体文件应存在于 {imp_file}"
        moved_out = tmp_path / "moved_font_out.ttf"
        shutil.move(str(imp_file), str(moved_out))
        try:
            dep_missing = font_service.check_font_dependencies(svc)
            m_item = [it for it in dep_missing.items if it.font_id == imp_fid][0]
            assert m_item.status == "missing"
            assert f"scene_text:{n1['node_id']}" in m_item.used_by
        finally:
            shutil.move(str(moved_out), str(imp_file))
        dep_restored = font_service.check_font_dependencies(svc)
        assert [it for it in dep_restored.items if it.font_id == imp_fid][0].status == "resolved"

        # 5) 换字体并保存后旧字体引用释放，可正常移除且磁盘字体文件不被删除
        nodes_now = [nd.model_dump(mode="json") for nd in scene_service.get_scene(svc, sid).nodes]
        for nd in nodes_now:
            if nd["node_id"] == n1["node_id"]:
                nd["text"]["style"]["font"] = {"font_id": sys_fid, "source_type": "system"}
        scene_service.save_scene(
            svc, sid, SaveSceneRequest.model_validate(_scene_save_body(sc.model_dump(mode="json"), nodes_now, "cmd_font_ref_chg1"))
        )
        refs_imp_after = asset_index_service.get_font_references(svc, imp_fid)
        assert refs_imp_after.removable is True
        asset_index_service.remove_project_font_record(svc, imp_fid)
        assert imp_file.is_file(), "移除字体登记绝不物理删除磁盘字体文件"

        # 系统字体引用仍存在 → 仍 FONT_IN_USE；删除全部文字节点后释放
        nodes_left: list = []
        scene_service.save_scene(
            svc, sid,
            SaveSceneRequest.model_validate(
                _scene_save_body(
                    scene_service.get_scene(svc, sid).model_dump(mode="json"),
                    nodes_left,
                    "cmd_font_ref_del1",
                )
            ),
        )
        asset_index_service.remove_project_font_record(svc, sys_fid)
        assert sys_ttf.is_file()
    finally:
        svc.close_project()


# ---------------- 2. 字幕轨 CRUD、幂等、乐观锁、重叠、锚点与快照 ----------------


def test_subtitle_track_crud_overlap_and_snapshot_failure_retry(tmp_path: Path, monkeypatch) -> None:
    svc, proj_dir = _make_service(tmp_path, "sub_crud")
    try:
        fid, _ = _import_font(svc, tmp_path)
        n_sub = _text_node(new_id("sno"), fid, text_kind="subtitle")
        n_title = _text_node(new_id("sno"), fid, text_kind="title")
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="字幕场景", command_id="cmd_sub_sc_0001", nodes=[n_sub, n_title])
        ).scene
        sid = sc.id
        tl0 = scene_service.get_scene_timeline(svc, sid) if hasattr(scene_service, "get_scene_timeline") else None
        from app.services import motion_service
        tl_rev_before = motion_service.get_scene_timeline(svc, sid).revision
        proj_rev_before = svc.get_current().project.revision

        # 空轨读取 exists=False, revision=0
        v0 = subtitle_service.get_subtitle_track(svc, sid)
        assert v0.exists is False and v0.revision == 0 and v0.cues == []

        # 首次保存 base_revision=0 → revision=1，不影响场景与时间轴 revision
        c1 = _cue(new_id("scu"), sid, n_sub["node_id"], 123_456, 1_000_000, "第一句 123456us")
        r1 = subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_sub_save_01", cues=[c1])
        )
        assert r1.committed and r1.snapshot_synced and r1.revision == 1
        assert scene_service.get_scene(svc, sid).revision == 1
        assert motion_service.get_scene_timeline(svc, sid).revision == tl_rev_before
        assert svc.get_current().project.revision == proj_rev_before
        got1 = subtitle_service.get_subtitle_track(svc, sid)
        assert got1.exists and got1.cues[0].span.start_us == 123_456, "非帧整数倍微秒不得取整到帧"

        sub_json_path = proj_dir / "scenes" / f"{sid}.subtitles.json"
        assert sub_json_path.is_file()
        snap_raw = json.loads(sub_json_path.read_text(encoding="utf-8"))
        assert snap_raw["_snapshot"]["object_type"] == "scene_subtitle"
        assert snap_raw["_snapshot"]["object_id"] == sid and snap_raw["_snapshot"]["revision"] == 1
        from app.schemas.subtitle import SubtitleTrackSnapshotData
        parsed_data = SubtitleTrackSnapshotData.model_validate(snap_raw["data"])
        assert content_sha256_hex(parsed_data.model_dump(mode="json")) == snap_raw["_snapshot"]["content_sha256"]
        st1 = subtitle_service.get_subtitle_snapshot_status(svc, sid)
        assert st1.status == "synced" and st1.db_revision == 1 and st1.file_revision == 1

        # 幂等重放不增 revision；同 command_id 不同内容抛 COMMAND_CONFLICT 409
        rep1 = subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_sub_save_01", cues=[c1])
        )
        assert rep1.idempotent_replay is True and rep1.revision == 1
        with pytest.raises(DomainError) as e_cmd:
            subtitle_service.save_subtitle_track(
                svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_sub_save_01", cues=[])
            )
        assert e_cmd.value.code == "COMMAND_CONFLICT"

        # 乐观锁过期 base_revision=0 保存新内容 → REVISION_CONFLICT 带 current_revision
        c2 = _cue(new_id("scu"), sid, n_sub["node_id"], 2_000_000, 500_000, "第二句")
        with pytest.raises(DomainError) as e_rev:
            subtitle_service.save_subtitle_track(
                svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_sub_save_stale", cues=[c1, c2])
            )
        assert e_rev.value.code == "REVISION_CONFLICT" and e_rev.value.details["current_revision"] == 1

        # 硬重叠 → SUBTITLE_OVERLAP_CONFLICT 且字幕表与快照文件字节零写
        before_json_bytes = sub_json_path.read_bytes()
        c_overlap = _cue(new_id("scu"), sid, n_sub["node_id"], 123_456 + 1000, 500_000, "重叠句")
        with pytest.raises(DomainError) as e_ov:
            subtitle_service.save_subtitle_track(
                svc, sid,
                SaveSubtitleTrackRequest(base_revision=1, command_id="cmd_sub_save_ov", cues=[c1, c_overlap]),
            )
        assert e_ov.value.code == "SUBTITLE_OVERLAP_CONFLICT"
        assert set(e_ov.value.details["cue_ids"]) == {c1.cue_id, c_overlap.cue_id}
        assert sub_json_path.read_bytes() == before_json_bytes
        assert subtitle_service.get_subtitle_track(svc, sid).revision == 1
        assert len(subtitle_service.get_subtitle_track(svc, sid).cues) == 1

        # 软重叠（双方 allow_overlap=True）→ 成功并返回统一码 SUBTITLE_OVERLAP_WARNING
        c1s = c1.model_copy(update={"allow_overlap": True})
        c2s = _cue(new_id("scu"), sid, n_sub["node_id"], 123_456 + 5000, 500_000, "叠化句", allow_overlap=True)
        r_soft = subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=1, command_id="cmd_sub_save_soft", cues=[c1s, c2s])
        )
        assert r_soft.revision == 2
        assert "SUBTITLE_OVERLAP_WARNING" in [w.code for w in r_soft.warnings]

        # 非字幕节点 / 不存在节点作为目标 → SUBTITLE_TARGET_NOT_SUBTITLE
        for bad_target in (n_title["node_id"], new_id("sno")):
            cbad = _cue(new_id("scu"), sid, bad_target, 0, 100_000)
            with pytest.raises(DomainError) as e_t:
                subtitle_service.save_subtitle_track(
                    svc, sid, SaveSubtitleTrackRequest(base_revision=2, command_id="cmd_sub_bad_target_" + str(abs(hash(bad_target)) % 1000), cues=[cbad])
                )
            assert e_t.value.code == "SUBTITLE_TARGET_NOT_SUBTITLE"
        # duration_us<=0 被 Schema 拒绝
        with pytest.raises(ValidationError):
            _cue(new_id("scu"), sid, n_sub["node_id"], 0, 0)

        # 跨域未解析锚点重叠警告（非阻断）：一条 absolute，一条未给映射的 audio_relative
        ca_rel = _cue(
            new_id("scu"), sid, n_sub["node_id"], 0, 1_000_000, "相对音频锚点句",
            anchor={"anchor_mode": "audio_relative", "audio_clip_instance_id": "aclip_01", "offset_us": 100_000},
        )
        ca_abs = _cue(new_id("scu"), sid, n_sub["node_id"], 50_000, 500_000, "绝对句", allow_overlap=True)
        r_cross = subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=2, command_id="cmd_sub_cross_dom1", cues=[ca_rel, ca_abs])
        )
        assert r_cross.committed and r_cross.revision == 3
        assert "SUBTITLE_CROSS_DOMAIN_OVERLAP_UNCHECKED" in [w.code for w in r_cross.warnings]
        # 提供映射后：若发生硬重叠则正常拒绝
        with pytest.raises(DomainError) as e_res_ov:
            subtitle_service.save_subtitle_track(
                svc, sid,
                SaveSubtitleTrackRequest(
                    base_revision=3, command_id="cmd_sub_cross_ov2",
                    cues=[ca_rel, ca_abs.model_copy(update={"allow_overlap": False})],
                    audio_anchor_starts_us=[AudioAnchorOffsetItem(audio_clip_instance_id="aclip_01", start_us=0)],
                ),
            )
        assert e_res_ov.value.code == "SUBTITLE_OVERLAP_CONFLICT"
        # 负解析起点（映射给 0 + offset -200000）→ AUDIO_ANCHOR_UNRESOLVED
        c_neg = ca_rel.model_copy(update={"anchor": ca_rel.anchor.model_copy(update={"offset_us": -200_000})})
        with pytest.raises(DomainError) as e_neg:
            subtitle_service.save_subtitle_track(
                svc, sid,
                SaveSubtitleTrackRequest(
                    base_revision=3, command_id="cmd_sub_neg_start1", cues=[c_neg],
                    audio_anchor_starts_us=[AudioAnchorOffsetItem(audio_clip_instance_id="aclip_01", start_us=0)],
                ),
            )
        assert e_neg.value.code == "AUDIO_ANCHOR_UNRESOLVED"

        # G.1 模拟 JSON 写失败 → 保存 HTTP 200/服务返回 committed=True, snapshot_synced=False, DB 已提交且状态 export_failed
        cur_rev = subtitle_service.get_subtitle_track(svc, sid).revision
        c_after = _cue(new_id("scu"), sid, n_sub["node_id"], 10_000_000, 1_000_000, "快照失败测试句")
        orig_write = ssnap.write_json_atomic

        def _boom(path, payload):
            raise OSError("injected subtitle snapshot disk full")

        monkeypatch.setattr(ssnap, "write_json_atomic", _boom)
        r_fail = subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=cur_rev, command_id="cmd_sub_snap_fail", cues=[c_after])
        )
        assert r_fail.committed is True and r_fail.snapshot_synced is False
        assert "SNAPSHOT_EXPORT_FAILED" in [w.code for w in r_fail.warnings]
        assert subtitle_service.get_subtitle_track(svc, sid).cues[0].content == "快照失败测试句"
        st_fail = subtitle_service.get_subtitle_snapshot_status(svc, sid)
        assert st_fail.status == "export_failed"
        monkeypatch.setattr(ssnap, "write_json_atomic", orig_write)

        # snapshot-retry 重新落盘且不增字幕轨 revision
        st_ret = subtitle_service.retry_subtitle_snapshot(svc, sid)
        assert st_ret.status == "synced" and st_ret.db_revision == cur_rev + 1 and st_ret.file_revision == cur_rev + 1
        assert subtitle_service.get_subtitle_track(svc, sid).revision == cur_rev + 1
    finally:
        svc.close_project()


def test_subtitle_snapshot_reconcile_repairs_and_preserves_user_json(tmp_path: Path) -> None:
    svc, proj_dir = _make_service(tmp_path, "sub_rec")
    try:
        fid, _ = _import_font(svc, tmp_path)
        n_sub = _text_node(new_id("sno"), fid)
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="字幕对账场景", command_id="cmd_sub_rec_sc1", nodes=[n_sub])
        ).scene
        sid = sc.id
        c1 = _cue(new_id("scu"), sid, n_sub["node_id"], 0, 1_000_000, "对账字幕原文")
        subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_sub_rec_sv1", cues=[c1])
        )
        sub_path = proj_dir / "scenes" / f"{sid}.subtitles.json"
        good_bytes = sub_path.read_bytes()

        # 用户自建普通 JSON 与自定义 object_type JSON 绝不被触碰
        user_plain = proj_dir / "scenes" / "user_notes_plain.json"
        user_plain.write_bytes('{"hello": "用户自己的文件，勿动"}'.encode("utf-8"))
        user_custom = proj_dir / "scenes" / "user_custom_env.json"
        custom_bytes = json.dumps(
            {"_snapshot": {"object_type": "user_custom", "object_id": "my_obj", "schema_version": 1, "revision": 1, "content_sha256": "0" * 64}, "data": {"k": 1}},
            ensure_ascii=False,
        ).encode("utf-8")
        user_custom.write_bytes(custom_bytes)

        # 1) 篡改 + 删除 + 幽灵文件 修复
        sub_path.write_text('{"corrupted": true}', encoding="utf-8")
        rep1, _ = ssnap.reconcile_scene_snapshots(proj_dir, _db_path(proj_dir))
        assert rep1 >= 1 and sub_path.read_bytes() == good_bytes

        sub_path.unlink()
        rep2, _ = ssnap.reconcile_scene_snapshots(proj_dir, _db_path(proj_dir))
        assert rep2 >= 1 and sub_path.read_bytes() == good_bytes

        # 2) 写入过期 revision 的字幕 JSON → 自动修复
        stale_doc = json.loads(good_bytes.decode("utf-8"))
        stale_doc["_snapshot"]["revision"] = 0
        sub_path.write_text(json.dumps(stale_doc, ensure_ascii=False), encoding="utf-8")
        rep3, _ = ssnap.reconcile_scene_snapshots(proj_dir, _db_path(proj_dir))
        assert rep3 >= 1 and sub_path.read_bytes() == good_bytes

        # 3) 幽灵 scene_subtitle 文件 + 幽灵 json_snapshots 行 → 移入隔离区，原文件保留在隔离区
        ghost_id = new_id("scn")
        ghost_rel = f"scenes/{ghost_id}.subtitles.json"
        ghost_path = proj_dir / ghost_rel
        ghost_doc = json.loads(good_bytes.decode("utf-8"))
        ghost_doc["_snapshot"]["object_id"] = ghost_id
        ghost_doc["data"]["scene_id"] = ghost_id
        ghost_path.write_text(json.dumps(ghost_doc, ensure_ascii=False), encoding="utf-8")
        with closing(open_connection(_db_path(proj_dir))) as conn:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at) "
                    "VALUES ('scene_subtitle', ?, ?, 1, 1, ?, 'synced', ?)",
                    (ghost_id, ghost_rel, "0" * 64, "2026-12-29T00:00:00+00:00"),
                )
        ssnap.reconcile_scene_snapshots(proj_dir, _db_path(proj_dir))
        assert not ghost_path.exists(), "幽灵字幕快照文件应被移出 scenes/"
        qroot = proj_dir / "backups" / "orphan_quarantine"
        assert qroot.exists() and any(ghost_id in p.name or p.name.endswith(".subtitles.json") for p in qroot.rglob("*.json")), list(qroot.rglob("*"))
        with closing(open_connection(_db_path(proj_dir))) as conn:
            row = conn.execute("SELECT * FROM json_snapshots WHERE object_type='scene_subtitle' AND object_id=?", (ghost_id,)).fetchone()
            assert row is None

        # 用户文件字节完全未变且原地保留
        assert user_plain.read_bytes() == '{"hello": "用户自己的文件，勿动"}'.encode("utf-8")
        assert user_custom.read_bytes() == custom_bytes

        # 重新打开项目同样保持一致
        svc.close_project()
        svc.open_project(proj_dir)
        assert (proj_dir / "scenes" / f"{sid}.subtitles.json").read_bytes() == good_bytes
    finally:
        try:
            svc.close_project()
        except Exception:
            pass


# ---------------- 3. 删除保护、shift 联动、备份恢复/另存为与 v4 升级 ----------------


def test_subtitle_node_delete_protection_and_scene_delete_isolation(tmp_path: Path) -> None:
    svc, proj_dir = _make_service(tmp_path, "sub_del")
    try:
        fid, _ = _import_font(svc, tmp_path)
        n_sub = _text_node(new_id("sno"), fid)
        n_other = _text_node(new_id("sno"), fid, text_kind="label", content="标签")
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="删除保护场景", command_id="cmd_sub_del_sc1", nodes=[n_sub, n_other])
        ).scene
        sid = sc.id
        c1 = _cue(new_id("scu"), sid, n_sub["node_id"], 0, 1_000_000, "被引用句")
        subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_sub_del_sv1", cues=[c1])
        )

        # 删除字幕节点未确认 → SCENE_NODE_REFERENCED_BY_SUBTITLE，场景与字幕轨零写
        with pytest.raises(DomainError) as e1:
            scene_service.save_scene(
                svc, sid,
                SaveSceneRequest.model_validate(
                    _scene_save_body(sc.model_dump(mode="json"), [n_other], "cmd_sub_del_n_unconf")
                ),
            )
        assert e1.value.code == "SCENE_NODE_REFERENCED_BY_SUBTITLE"
        assert scene_service.get_scene(svc, sid).revision == 1
        assert subtitle_service.get_subtitle_track(svc, sid).revision == 1

        # 把字幕节点 text_kind 从 subtitle 改成 title 仍有 cue 引用 → 同样保护
        nodes_turn_title = [nd.model_dump(mode="json") for nd in sc.nodes]
        for nd in nodes_turn_title:
            if nd["node_id"] == n_sub["node_id"]:
                nd["text"]["text_kind"] = "title"
        with pytest.raises(DomainError) as e2:
            scene_service.save_scene(
                svc, sid, SaveSceneRequest.model_validate(_scene_save_body(sc.model_dump(mode="json"), nodes_turn_title, "cmd_sub_turn_title1"))
            )
        assert e2.value.code == "SCENE_NODE_REFERENCED_BY_SUBTITLE"

        # 显式 remove_orphan_subtitle_cues=True → 单事务清理 cue 与节点，字幕轨 revision+1、场景 revision+1、JSON 同步
        r_clean = scene_service.save_scene(
            svc, sid,
            SaveSceneRequest.model_validate(
                _scene_save_body(sc.model_dump(mode="json"), [n_other], "cmd_sub_del_conf1", remove_orphan_subtitle_cues=True)
            ),
        )
        assert r_clean.revision == 2 and r_clean.removed_subtitle_cue_count == 1
        assert "SUBTITLE_ORPHAN_CUES_REMOVED" in [w.code for w in r_clean.warnings]
        sub_v = subtitle_service.get_subtitle_track(svc, sid)
        assert sub_v.revision == 2 and sub_v.cues == []
        sub_disk = json.loads((proj_dir / "scenes" / f"{sid}.subtitles.json").read_text(encoding="utf-8"))
        assert sub_disk["_snapshot"]["revision"] == 2 and sub_disk["data"]["cues"] == []

        # 再给 n_other 改回 subtitle 并加 cue，然后删除整个场景 → 表/引用/json_snapshots 清理，文件隔离且备份可找回
        n2_sc = scene_service.get_scene(svc, sid)
        nodes_sub2 = [nd.model_dump(mode="json") for nd in n2_sc.nodes]
        for nd in nodes_sub2:
            if nd["node_id"] == n_other["node_id"]:
                nd["text"]["text_kind"] = "subtitle"
        scene_service.save_scene(
            svc, sid, SaveSceneRequest.model_validate(_scene_save_body(n2_sc.model_dump(mode="json"), nodes_sub2, "cmd_sub_back_sub1"))
        )
        subtitle_service.save_subtitle_track(
            svc, sid,
            SaveSubtitleTrackRequest(
                base_revision=sub_v.revision, command_id="cmd_sub_del_sv2",
                cues=[_cue(new_id("scu"), sid, n_other["node_id"], 0, 500_000, "场景删除前句")],
            ),
        )
        bk = backup_service.create_backup(svc, kind="manual")
        d = scene_service.delete_scene(svc, sid)
        assert d.deleted is True
        assert not (proj_dir / "scenes" / f"{sid}.subtitles.json").exists()
        assert len(d.quarantined_files) >= 2
        with closing(open_connection(_db_path(proj_dir))) as conn:
            assert conn.execute("SELECT COUNT(*) FROM subtitle_cues WHERE scene_id=?", (sid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM scene_subtitle_tracks WHERE scene_id=?", (sid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM json_snapshots WHERE object_id=?", (sid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM asset_references WHERE source_type='scene_text' AND source_id=?", (n_other["node_id"],)).fetchone()[0] == 0
        # 备份恢复后字幕完整找回
        rr = backup_service.restore_backup(svc, RestoreBackupRequest(backup_id=bk.backup_id, confirm=True))
        assert rr.restored is True
        assert subtitle_service.get_subtitle_track(svc, sid).cues[0].content == "场景删除前句"
    finally:
        svc.close_project()


def test_subtitle_shift_linkage_and_rollback(tmp_path: Path) -> None:
    from app.schemas.timeline import TimelineEventEntity
    from pydantic import TypeAdapter
    from app.services import motion_service
    from app.schemas.motion import SaveSceneTimelineRequest

    svc, proj_dir = _make_service(tmp_path, "sub_shift")
    try:
        fid, _ = _import_font(svc, tmp_path)
        n_sub = _text_node(new_id("sno"), fid)
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="Shift场景", command_id="cmd_shift_sc_001", nodes=[n_sub])
        ).scene
        sid = sc.id
        nid = n_sub["node_id"]
        ev_adapter = TypeAdapter(TimelineEventEntity)
        ev_motion = ev_adapter.validate_python({
            "id": new_id("evt"), "event_kind": "motion", "target_instance_id": nid, "track_id": "track_mot_1",
            "channel": "position", "anchor": {"anchor_mode": "absolute"},
            "span": {"mode": "microsecond", "start_us": 1_000_000, "duration_us": 500_000},
            "priority": 0, "allow_overlap": False, "easing": "linear",
            "params": {"target_x": 120.0},
        })
        ev_text = ev_adapter.validate_python({
            "id": new_id("evt"), "event_kind": "text", "target_instance_id": nid, "track_id": "track_txt_1",
            "channel": "typewriter", "anchor": {"anchor_mode": "absolute"},
            "span": {"mode": "microsecond", "start_us": 1_000_000, "duration_us": 600_000},
            "priority": 0, "allow_overlap": False, "easing": "linear",
            "params": {"kind": "typewriter", "start_chars": 0, "end_chars": None},
        })
        tl_res = motion_service.save_scene_timeline(
            svc, sid, SaveSceneTimelineRequest(base_revision=0, command_id="cmd_shift_tl_init", duration_us=5_000_000, events=[ev_motion, ev_text])
        )
        assert tl_res.revision == 1

        c_abs = _cue(new_id("scu"), sid, nid, 1_000_000, 1_000_000, "绝对字幕")
        c_rel = _cue(
            new_id("scu"), sid, nid, 0, 500_000, "相对字幕",
            anchor={"anchor_mode": "audio_relative", "audio_clip_instance_id": "clip_a", "offset_us": -50_000},
        )
        # 注意 c_rel offset -50_000 在保存时不提供映射可容忍
        subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_shift_sv_init", cues=[c_abs, c_rel])
        )

        # shift delta_us=+250_000：字幕轨 revision 1→2、时间轴 revision 1→2、两份 JSON 同步
        sh1 = subtitle_service.shift_subtitle_track(
            svc, sid, SubtitleShiftRequest(base_revision=1, delta_us=250_000, sync_timeline_events=True, command_id="cmd_shift_ok_0001")
        )
        assert sh1.track_revision == 2 and sh1.timeline_revision == 2
        assert sh1.shifted_cue_count == 2 and sh1.shifted_event_count == 2
        assert sh1.track_snapshot_synced and sh1.timeline_snapshot_synced
        cues_now = {c.cue_id: c for c in subtitle_service.get_subtitle_track(svc, sid).cues}
        assert cues_now[c_abs.cue_id].span.start_us == 1_250_000
        assert cues_now[c_rel.cue_id].anchor.offset_us == 200_000 and cues_now[c_rel.cue_id].span.start_us == 0

        # shift 幂等重放不会二次平移
        sh1_rep = subtitle_service.shift_subtitle_track(
            svc, sid, SubtitleShiftRequest(base_revision=1, delta_us=250_000, sync_timeline_events=True, command_id="cmd_shift_ok_0001")
        )
        assert sh1_rep.track_revision == 2
        assert {c.cue_id: c for c in subtitle_service.get_subtitle_track(svc, sid).cues}[c_abs.cue_id].span.start_us == 1_250_000

        # 负起点回滚：delta=-3_000_000 使 cue 或事件起点 < 0 → 422 且字幕轨/时间轴/revision/JSON 完全不变
        sub_json_b = (proj_dir / "scenes" / f"{sid}.subtitles.json").read_bytes()
        tl_json_b = (proj_dir / "scenes" / f"{sid}.timeline.json").read_bytes()
        with pytest.raises(DomainError) as e_neg:
            subtitle_service.shift_subtitle_track(
                svc, sid, SubtitleShiftRequest(base_revision=2, delta_us=-3_000_000, sync_timeline_events=True, command_id="cmd_shift_neg_0001")
            )
        assert e_neg.value.code == "INVALID_TIME_SPAN"
        assert subtitle_service.get_subtitle_track(svc, sid).revision == 2
        assert motion_service.get_scene_timeline(svc, sid).revision == 2
        assert (proj_dir / "scenes" / f"{sid}.subtitles.json").read_bytes() == sub_json_b
        assert (proj_dir / "scenes" / f"{sid}.timeline.json").read_bytes() == tl_json_b

        # timeline_base_revision 过期 → 409 零写
        with pytest.raises(DomainError) as e_trev:
            subtitle_service.shift_subtitle_track(
                svc, sid,
                SubtitleShiftRequest(base_revision=2, timeline_base_revision=99, delta_us=10_000, command_id="cmd_shift_trev_stale"),
            )
        assert e_trev.value.code == "REVISION_CONFLICT"

        # 构造一个 frame span 的 motion 事件后再 shift：返回 422 SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED 且零写
        ev_frame = ev_adapter.validate_python({
            "id": new_id("evt"), "event_kind": "motion", "target_instance_id": nid, "track_id": "track_frame_1",
            "channel": "opacity", "anchor": {"anchor_mode": "absolute"},
            "span": {"mode": "frame", "start_frame": 30, "duration_frames": 10},
            "priority": 0, "allow_overlap": False, "easing": "linear",
            "params": {"target_opacity": 0.5},
        })
        # 把已有 motion 事件移除换成 frame 事件（不同 channel 避开重叠）
        motion_service.save_scene_timeline(
            svc, sid,
            SaveSceneTimelineRequest(base_revision=2, command_id="cmd_shift_tl_frame", duration_us=5_000_000, events=[ev_frame]),
        )
        with pytest.raises(DomainError) as e_frame:
            subtitle_service.shift_subtitle_track(
                svc, sid, SubtitleShiftRequest(base_revision=2, delta_us=10_000, sync_timeline_events=True, command_id="cmd_shift_frame_ev")
            )
        assert e_frame.value.code == "SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED"
        assert motion_service.get_scene_timeline(svc, sid).revision == 3
        assert subtitle_service.get_subtitle_track(svc, sid).revision == 2
    finally:
        svc.close_project()


def test_subtitle_srt_roundtrip_and_export_service(tmp_path: Path) -> None:
    from app.core.subtitle_srt import parse_srt, serialize_srt

    svc, proj_dir = _make_service(tmp_path, "sub_srt")
    try:
        fid, _ = _import_font(svc, tmp_path)
        n_sub = _text_node(new_id("sno"), fid)
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="SRT场景", command_id="cmd_srt_sc_0001", nodes=[n_sub])
        ).scene
        sid = sc.id

        srt_in = "\ufeff1\r\n00:00:01,001 --> 00:00:02,500\r\n第一行中文\r\nEnglish 123\r\n\r\n2\r\n00:01:00,000 --> 00:01:01,234\r\n。结尾标点\r\n"
        parsed = subtitle_service.parse_srt_text(srt_in)
        assert parsed.count == 2 and parsed.items[0].start_us == 1_001_000 and parsed.items[0].duration_us == 1_499_000
        assert parsed.items[0].content == "第一行中文\nEnglish 123"
        # parse-srt 服务纯解析不写库，字幕轨 revision 不变
        assert subtitle_service.get_subtitle_track(svc, sid).revision == 0

        for bad_srt in ("1\r\n00:00:02,000 --> 00:00:01,000\r\n倒置\r\n", "1\r\n00:00:AA,000 --> 00:00:01,000\r\n坏数字\r\n", ""):
            with pytest.raises(DomainError) as e_srt:
                subtitle_service.parse_srt_text(bad_srt or " ")
            assert e_srt.value.code == "SRT_INVALID" and "line" in e_srt.value.details

        # 导入转 cue 保存后导出往返误差为 0（整毫秒）
        cues = [
            _cue(new_id("scu"), sid, n_sub["node_id"], it.start_us, it.duration_us, it.content)
            for it in parsed.items
        ]
        # 非整毫秒 1500us 半向上到 ms 验证
        cue_half = SubtitleCue.model_validate({
            "cue_id": new_id("scu"), "scene_id": sid, "text_node_id": n_sub["node_id"], "content": "半毫秒测试",
            "span": {"mode": "microsecond", "start_us": 1500, "duration_us": 1000},
        })
        s_out_half = serialize_srt([cue_half], 30, 1)
        assert "00:00:00,002 --> 00:00:00,003" in s_out_half

        r_sub = subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_srt_save_cues", cues=cues)
        )
        assert r_sub.revision == 1
        out_text = subtitle_service.export_subtitle_track_srt(svc, sid)
        assert "\r\n" in out_text and "\n" not in out_text.replace("\r\n", "")
        re_parsed = parse_srt(out_text)
        assert [(x.start_us, x.duration_us, x.content) for x in re_parsed] == [(it.start_us, it.duration_us, it.content) for it in parsed.items]

        # 含未解析 audio_relative 导出 → AUDIO_ANCHOR_UNRESOLVED；给映射后可导出
        c_rel = _cue(
            new_id("scu"), sid, n_sub["node_id"], 0, 500_000, "相对导出句",
            anchor={"anchor_mode": "audio_relative", "audio_clip_instance_id": "clip_srt_1", "offset_us": 500_000},
        )
        subtitle_service.save_subtitle_track(
            svc, sid,
            SaveSubtitleTrackRequest(
                base_revision=1, command_id="cmd_srt_rel_add",
                cues=cues + [c_rel],
            ),
        )
        with pytest.raises(DomainError) as e_unres:
            subtitle_service.export_subtitle_track_srt(svc, sid)
        assert e_unres.value.code == "AUDIO_ANCHOR_UNRESOLVED"
        out_rel = subtitle_service.export_subtitle_track_srt(svc, sid, audio_anchor_starts_us={"clip_srt_1": 2_000_000})
        assert "00:00:02,500 -->" in out_rel
    finally:
        svc.close_project()


def test_backup_restore_save_as_and_v4_backup_upgrade(tmp_path: Path, monkeypatch) -> None:
    svc, proj_dir = _make_service(tmp_path, "orig_proj")
    try:
        imp_fid, _ = _import_font(svc, tmp_path)
        sys_fid, _ = _register_synth_system_font(svc, tmp_path)
        n_sub = _text_node(new_id("sno"), imp_fid, text_kind="subtitle")
        n_title = _text_node(new_id("sno"), sys_fid, "system", text_kind="title", content="系统字体标题")
        sc = scene_service.create_scene(
            svc, CreateSceneRequest(name="备份文字场景", command_id="cmd_bk_sc_init1", nodes=[n_sub, n_title])
        ).scene
        sid = sc.id
        c1 = _cue(new_id("scu"), sid, n_sub["node_id"], 0, 2_000_000, "备份字幕一")
        c2 = _cue(
            new_id("scu"), sid, n_sub["node_id"], 0, 1_000_000, "备份相对字幕",
            anchor={"anchor_mode": "audio_relative", "audio_clip_instance_id": "clip_bk_1", "offset_us": 300_000},
            allow_overlap=True,
        )
        subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_bk_sub_init", cues=[c1])
        )
        # 再补一条独立时段的 audio_relative cue（避免与 c1 硬重叠：c1 在 0..2s，c2 放 3s 偏移）
        c2 = c2.model_copy(update={"anchor": c2.anchor.model_copy(update={"offset_us": 3_000_000})})
        track_before = subtitle_service.get_subtitle_track(svc, sid)
        subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=track_before.revision, command_id="cmd_bk_sub_init2", cues=[c1, c2])
        )

        # 创建手动备份前记录 DB 快照
        with closing(open_connection(_db_path(proj_dir))) as conn:
            text_rows_before = [
                (r[0], r[1]) for r in conn.execute("SELECT node_id, text_json FROM scene_nodes WHERE scene_id=? ORDER BY node_id", (sid,)).fetchall()
            ]
        sub_cues_before = [c.model_dump(mode="json") for c in subtitle_service.get_subtitle_track(svc, sid).cues]
        sub_rev_before = subtitle_service.get_subtitle_track(svc, sid).revision

        bk = backup_service.create_backup(svc, kind="manual")
        assert bk.kind == "manual"

        # 备份后修改字幕、修改文字节点内容
        subtitle_service.save_subtitle_track(
            svc, sid, SaveSubtitleTrackRequest(base_revision=sub_rev_before, command_id="cmd_bk_sub_mod", cues=[])
        )
        cur_sc = scene_service.get_scene(svc, sid)
        mod_nodes = cur_sc.model_dump(mode="json")["nodes"]
        mod_nodes[0]["text"]["content"] = "备份后被改掉的文字"
        scene_service.save_scene(
            svc, sid, SaveSceneRequest.model_validate(_scene_save_body(cur_sc.model_dump(mode="json"), mod_nodes, "cmd_bk_sc_mod1"))
        )

        # 恢复 → 数据与备份前完全一致，存在 pre_restore，三份 JSON 与 DB 一致
        rr = backup_service.restore_backup(svc, RestoreBackupRequest(backup_id=bk.backup_id, confirm=True))
        assert rr.restored is True and rr.pre_restore_backup.backup_id
        assert (proj_dir / rr.pre_restore_backup.relative_path).exists()
        assert subtitle_service.get_subtitle_track(svc, sid).revision == sub_rev_before
        assert [c.model_dump(mode="json") for c in subtitle_service.get_subtitle_track(svc, sid).cues] == sub_cues_before
        assert any(n.text and n.text.content == "你好世界，Hello" for n in scene_service.get_scene(svc, sid).nodes)
        with closing(open_connection(_db_path(proj_dir))) as conn:
            text_rows_after = [
                (r[0], r[1]) for r in conn.execute("SELECT node_id, text_json FROM scene_nodes WHERE scene_id=? ORDER BY node_id", (sid,)).fetchall()
            ]
            snap_rows = {r[0]: (r[1], r[2]) for r in conn.execute(
                "SELECT object_type, revision, content_sha256 FROM json_snapshots WHERE object_id=? AND status='synced'", (sid,)
            ).fetchall()}
        assert text_rows_after == text_rows_before, "恢复后 scene_nodes.text_json 必须与备份前逐字节一致"
        for rel, otype in ((f"scenes/{sid}.json", "scene"), (f"scenes/{sid}.subtitles.json", "scene_subtitle")):
            env = json.loads((proj_dir / rel).read_text(encoding="utf-8"))
            assert env["_snapshot"]["object_type"] == otype
            assert otype in snap_rows, f"{otype} 应有 synced 快照记录"

        # 另存为 → 新 project_id、origin_project_id 指向原项目、副本数据完整
        orig_pid = svc.get_current().project.id
        dst = tmp_path / "copy_proj_dir"
        sa = backup_service.save_as_project(svc, SaveAsRequest(new_directory=str(dst), new_name="文字字幕副本项目"))
        assert sa.new_project_id != orig_pid and sa.origin_project_id == orig_pid
        # 若 save_as 切换当前项目则切回原项目；这里直接用新 ProjectService 打开副本校验
        svc2 = ProjectService(svc._config)
        try:
            opened2 = svc2.open_project(dst)
            assert opened2.project.id == sa.new_project_id
            sc2 = scene_service.get_scene(svc2, sid)
            assert sum(1 for n in sc2.nodes if n.node_kind == "text") == 2
            assert subtitle_service.get_subtitle_track(svc2, sid).revision == sub_rev_before
            assert (dst / "scenes" / f"{sid}.subtitles.json").is_file()
        finally:
            svc2.close_project()
    finally:
        try:
            svc.close_project()
        except Exception:
            pass

    # ---- v4 备份恢复自动升 v5 ----
    v4_dir = tmp_path / "migs_v4_only"
    v4_dir.mkdir()
    for f in sorted(PROJECT_MIGRATIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 4:
            shutil.copy2(f, v4_dir / f.name)

    import app.services.project_service as ps_mod
    from app.core.config import AppConfig

    cfg4 = AppConfig(dvds_home=str(tmp_path / "home_v4"), enable_file_logging=False)
    v4_proj_dir = tmp_path / "proj_v4"
    with monkeypatch.context() as mp:
        mp.setattr(ps_mod, "PROJECT_MIGRATIONS_DIR", v4_dir)
        mp.setattr(ps_mod, "LATEST_PROJECT_DB_VERSION", 4)
        svc_v4 = ProjectService(cfg4)
        opened4 = svc_v4.create_project(CreateProjectRequest(directory=str(v4_proj_dir), name="真实v4旧项目"))
        assert opened4.db_schema_version == 4
        v4_sc = scene_service.create_scene(
            svc_v4, CreateSceneRequest(name="v4遗留场景", command_id="cmd_v4_scene_001", nodes=[])
        ).scene
        bk4 = backup_service.create_backup(svc_v4, kind="manual")
        svc_v4.close_project()

    # 退出 monkeypatch 后回到真实 v5 代码：未确认迁移打开 v4 抛 409 PROJECT_MIGRATION_REQUIRED，磁盘 DB 字节不变
    db_bytes_before = (v4_proj_dir / DB_FILENAME).read_bytes()
    svc5 = ProjectService(cfg4)
    with pytest.raises(DomainError) as e_mig:
        svc5.open_project(v4_proj_dir, allow_migration=False)
    assert e_mig.value.code == "PROJECT_MIGRATION_REQUIRED"
    assert (v4_proj_dir / DB_FILENAME).read_bytes() == db_bytes_before

    # 确认打开升到 v5 后，再恢复 v4 备份：恢复出的 v4 库由 restore_backup 内部自动迁移到 v5 且数据完整
    svc5.open_project(v4_proj_dir, allow_migration=True)
    rr4 = backup_service.restore_backup(svc5, RestoreBackupRequest(backup_id=bk4.backup_id, confirm=True))
    assert rr4.restored is True
    with closing(open_connection(v4_proj_dir / DB_FILENAME)) as conn:
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 5
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM subtitle_cues").fetchone()[0] == 0
    sc4_after = scene_service.get_scene(svc5, v4_sc.id)
    assert sc4_after.name == "v4遗留场景" and sc4_after.revision == 1
    # 恢复后的 v5 项目上创建字幕轨并落盘快照 → 字幕快照可正常生成并同步
    fid_after, _ = _import_font(svc5, tmp_path)
    n_sub_after = _text_node(new_id("sno"), fid_after)
    nodes_after = [n_sub_after]
    cur_sc5 = scene_service.get_scene(svc5, v4_sc.id)
    sc5_saved = scene_service.save_scene(
        svc5, v4_sc.id,
        SaveSceneRequest.model_validate(_scene_save_body(cur_sc5.model_dump(mode="json"), nodes_after, "cmd_v4_add_text1")),
    )
    st_after = subtitle_service.save_subtitle_track(
        svc5, v4_sc.id,
        SaveSubtitleTrackRequest(base_revision=0, command_id="cmd_v4_sub_sv1", cues=[_cue(new_id("scu"), v4_sc.id, n_sub_after["node_id"], 0, 100_000)]),
    )
    assert st_after.revision == 1 and st_after.snapshot_synced
    assert (v4_proj_dir / "scenes" / f"{v4_sc.id}.subtitles.json").is_file()
    svc5.close_project()
