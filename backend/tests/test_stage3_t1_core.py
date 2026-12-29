"""阶段 3-T1：0004 迁移、Schema 契约、时间轴求值与场景 IR 纯内核、动作模板纯函数测试。"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from app.core import transform as tf
from app.core.action_presets import (
    builtin_action_presets,
    instantiate_action_preset,
    preset_from_timeline_events,
    validate_action_preset_span_bounds,
)
from app.core.config import AppConfig
from app.core.errors import DomainError
from app.core.timeline_eval import (
    apply_expression_overrides,
    evaluate_timeline_at,
    soft_overlap_conflicts,
    validate_scene_timeline_events,
    validate_scene_tree,
)
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import (
    LATEST_PROJECT_DB_VERSION,
    PROJECT_MIGRATIONS_DIR,
    apply_migrations,
    current_db_version,
)
from app.main import create_app
from app.renderers.scene_ir import character_content_offset, compile_scene_ir
from app.schemas.asset import ResourceRef
from app.schemas.base import new_id, utc_now
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.geometry import GeometrySize, LayerState, Transform2D
from app.schemas.motion import (
    ActionPreset,
    ActionPresetCameraEvent,
    ExpressionMapPayload,
    ExpressionMapping,
    ExpressionPartOverride,
    SaveSceneTimelineRequest,
)
from app.schemas.project import ProjectMediaSettings
from app.schemas.scene import CameraState, SceneDefinition, SceneNode
from app.schemas.time import AudioAnchor, FrameSpan, MicrosecondSpan
from app.schemas.timeline import (
    CameraMotionParams,
    ExpressionEventParams,
    TimelineEventEntity,
    TransformMotionEvent,
    TransformMotionParams,
)
from app.services.project_service import ProjectService, _upsert_settings_row

ROOT = Path(__file__).resolve().parents[2]
EV_ADAPTER = TypeAdapter(TimelineEventEntity)


def _ev_us(eid: str, target: str, channel: str, start: int, dur: int, params: dict, kind: str = "motion", **kw):
    return EV_ADAPTER.validate_python({
        "id": eid, "target_instance_id": target, "track_id": kw.get("track_id", "track_1"), "channel": channel,
        "span": {"mode": "microsecond", "start_us": start, "duration_us": dur},
        "priority": kw.get("priority", 0), "allow_overlap": kw.get("allow_overlap", False), "easing": kw.get("easing", "linear"),
        "event_kind": kind, "params": params,
    })


def _node(nid: str, kind: str = "prop_image", x: float = 0.0, y: float = 0.0, sx: float = 1.0, sy: float = 1.0, rot: float = 0.0, lock: bool = False, parent: str | None = None, vis: bool = True, op: float = 1.0) -> SceneNode:
    kw = dict(
        node_id=nid, node_kind=kind, name=nid, parent_node_id=parent, base_expression="normal",
        geometry=GeometrySize(base_width=100.0, base_height=50.0),
        transform=Transform2D(x=x, y=y, scale_x=sx, scale_y=sy, rotation=rot, anchor_x=0.5, anchor_y=0.5, lock_aspect_ratio=lock),
        layer=LayerState(layer_order=0, visible=vis), opacity=op,
    )
    if kind == "character_instance":
        kw["character_id"] = "chr_" + "1" * 32
    else:
        kw["asset_id"] = "ast_" + "1" * 32
        kw["asset_revision"] = 1
    return SceneNode(**kw)


# ---------- B. 0004 迁移与升级安全 ----------


def _insert_asset_v1(tx, asset_id: str, rel_path: str, now_iso: str) -> None:
    tx.execute(
        "INSERT INTO assets (asset_id, asset_type, current_revision, sha256, byte_size, mime_type, source, tags_json, name, created_at, updated_at) "
        "VALUES (?, 'image', 1, ?, 64, 'image/png', 'user_import', '[]', '素材', ?, ?)",
        (asset_id, "a" * 64, now_iso, now_iso),
    )
    tx.execute(
        "INSERT INTO asset_revisions (asset_id, asset_revision, relative_path, sha256, byte_size, created_at) VALUES (?, 1, ?, ?, 64, ?)",
        (asset_id, rel_path, "a" * 64, now_iso),
    )


def _build_real_v3_project(tmp_path: Path, name: str = "legacy_v3") -> Path:
    proj = tmp_path / name
    proj.mkdir(parents=True)
    mig_dir = tmp_path / f"migs_v3_{name}"
    mig_dir.mkdir()
    for fname in ("0001_core.sql", "0002_assets_fonts.sql", "0003_characters.sql"):
        shutil.copy2(PROJECT_MIGRATIONS_DIR / fname, mig_dir / fname)
    now_iso = datetime.now(timezone.utc).isoformat()
    pid = new_id("proj")
    with closing(open_connection(proj / DB_FILENAME)) as conn:
        assert apply_migrations(conn, mig_dir) == 3
        with immediate_transaction(conn) as tx:
            tx.execute(
                "INSERT INTO project_meta (id, project_id, name, description, schema_version, revision, created_at, updated_at, last_opened_at, closed_cleanly) "
                "VALUES (1, ?, 'v3旧项目', '', 1, 5, ?, ?, ?, 1)",
                (pid, now_iso, now_iso, now_iso),
            )
            _upsert_settings_row(tx, ProjectMediaSettings(width=1280, height=720), None)
            aid_font = "ast_" + "f" * 32
            _insert_asset_v1(tx, aid_font, "assets/fonts/f.ttf", now_iso)
            tx.execute(
                "INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) VALUES ('project_font', 'pf_1', ?, 1, 'font_file', ?)",
                (aid_font, now_iso),
            )
    return proj


def test_b1_fresh_project_db_v4_tables_and_check_constraints(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home"), enable_file_logging=False)
    svc = ProjectService(cfg)
    proj = tmp_path / "p_v4"
    opened = svc.create_project(_create_req(proj, "场景测试项目"))
    assert opened.db_schema_version == 6 and opened.project.schema_version == 1
    assert LATEST_PROJECT_DB_VERSION == 6
    with closing(open_connection(proj / DB_FILENAME)) as conn:
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 6
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"scenes", "scene_nodes", "scene_timelines", "character_expression_maps", "action_presets"} <= tables
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # CHECK 验证：新类型合法、非法拒绝
        with immediate_transaction(conn) as tx:
            _insert_asset_v1(tx, "ast_" + "9" * 32, "assets/images/p.png", utc_now().isoformat())
        with immediate_transaction(conn) as tx:
            tx.execute("INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) VALUES ('scene_prop', 'sno_x', ?, 1, 'prop_image', ?)", ("ast_" + "9" * 32, utc_now().isoformat()))
        with pytest.raises(sqlite3.IntegrityError), immediate_transaction(conn) as tx:
            tx.execute("INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) VALUES ('scene_prop', 'sno_y', ?, 1, 'not_a_role', ?)", ("ast_" + "9" * 32, utc_now().isoformat()))
        with pytest.raises(sqlite3.IntegrityError), immediate_transaction(conn) as tx:
            tx.execute("INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) VALUES ('scene_bad_type', 'sno_z', ?, 1, 'prop_image', ?)", ("ast_" + "9" * 32, utc_now().isoformat()))
    svc.close_project()


def _create_req(directory: Path, name: str):
    from app.schemas.persistence import CreateProjectRequest

    return CreateProjectRequest(directory=str(directory), name=name)


def test_b2_b3_v3_upgrade_to_v4_preserves_asset_references_and_rejects_unconfirmed(tmp_path: Path) -> None:
    proj = _build_real_v3_project(tmp_path)
    cfg = AppConfig(dvds_home=str(tmp_path / "home_mig"), enable_file_logging=False)
    with TestClient(create_app(cfg)) as client:
        r0 = client.post("/api/v1/projects/open", json={"directory": str(proj), "confirm_migration": False})
        assert r0.status_code == 409 and r0.json()["error"]["code"] == "PROJECT_MIGRATION_REQUIRED"
        with closing(sqlite3.connect(str(proj / DB_FILENAME))) as raw:
            assert raw.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 3
        r1 = client.post("/api/v1/projects/open", json={"directory": str(proj), "confirm_migration": True})
        assert r1.status_code == 200, r1.text
        body = r1.json()
        assert body["db_schema_version"] == 6 and body["migrated_from_db_version"] == 3
        assert body["project"]["schema_version"] == 1 and body["project"]["revision"] == 5
        client.post("/api/v1/projects/close")

    with closing(open_connection(proj / DB_FILENAME)) as conn:
        refs = conn.execute("SELECT source_type, source_id, target_asset_id, target_asset_revision, ref_role FROM asset_references").fetchall()
        assert len(refs) == 1 and refs[0][0] == "project_font"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # 旧备份升级与 pre_migrate 检查
    backups = list((proj / "backups").glob("backup_pre_migrate_*.sqlite3"))
    assert len(backups) >= 1
    with closing(sqlite3.connect(str(backups[-1]))) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert bconn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 3


def _make_v3_db(path: Path) -> Path:
    mig_v3 = path.parent / (path.stem + "_migs_v3")
    mig_v3.mkdir(exist_ok=True)
    for fname in ("0001_core.sql", "0002_assets_fonts.sql", "0003_characters.sql"):
        shutil.copy2(PROJECT_MIGRATIONS_DIR / fname, mig_v3 / fname)
    with closing(open_connection(path)) as conn:
        assert apply_migrations(conn, mig_v3) == 3
        with immediate_transaction(conn) as tx:
            _insert_asset_v1(tx, "ast_" + "8" * 32, f"assets/images/{path.stem}.png", utc_now().isoformat())
            tx.execute("INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) VALUES ('character_component', 'cmp_1', ?, 1, 'component_image', ?)", ("ast_" + "8" * 32, utc_now().isoformat()))
    return path


def test_b4_0004_rebuild_failure_rolls_back_asset_references_and_tables(tmp_path: Path) -> None:
    bad_0004 = (PROJECT_MIGRATIONS_DIR / "0004_scenes_motion.sql").read_text(encoding="utf-8")
    bad_0004 += "\nINSERT INTO table_not_exist_stage3 VALUES (1);\n"

    for atomic in (False, True):
        db = _make_v3_db(tmp_path / f"fault_{atomic}.sqlite3")
        mdir = tmp_path / f"migs_bad4_{atomic}"
        mdir.mkdir()
        for fname in ("0001_core.sql", "0002_assets_fonts.sql", "0003_characters.sql"):
            shutil.copy2(PROJECT_MIGRATIONS_DIR / fname, mdir / fname)
        (mdir / "0004_scenes_motion.sql").write_text(bad_0004, encoding="utf-8")
        with closing(open_connection(db)) as conn:
            with pytest.raises(sqlite3.OperationalError):
                apply_migrations(conn, mdir, atomic_batch=atomic)
            assert current_db_version(conn, mdir) == 3
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            assert "scenes" not in tables and "scene_nodes" not in tables and "asset_references_v4" not in tables
            assert conn.execute("SELECT COUNT(*) FROM asset_references").fetchone()[0] == 1
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # 移除注入故障后正式 0004 可正常升级（不消耗 command 或残留脏行）
        with closing(open_connection(db)) as conn:
            assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR, atomic_batch=True) == 6


# ---------- C/F/G. Schema 强类型校验 ----------


def test_c_scene_node_and_dimension_schema_rules() -> None:
    with pytest.raises(ValidationError):
        SceneNode(node_id="sno_" + "1" * 32, node_kind="character_instance", name="x", geometry={"base_width": 10, "base_height": 10})
    with pytest.raises(ValidationError):
        SceneNode(node_id="sno_" + "1" * 32, node_kind="background_image", name="x", character_id="chr_" + "1" * 32, asset_id="ast_" + "1" * 32, asset_revision=1, geometry={"base_width": 10, "base_height": 10})
    with pytest.raises(ValidationError):
        SceneNode(node_id="sno_" + "1" * 32, node_kind="prop_image", name="x", asset_id="ast_" + "1" * 32, asset_revision=1, parent_node_id="sno_" + "1" * 32, geometry={"base_width": 10, "base_height": 10})
    now = utc_now()
    with pytest.raises(ValidationError):
        SceneDefinition(id=new_id("scn"), name="奇数宽", width=1281, height=720, created_at=now, updated_at=now)


def test_f_expression_override_and_payload_validators() -> None:
    cid = "cmp_" + "1" * 32
    aid = "ast_" + "1" * 32
    with pytest.raises(ValidationError):
        ExpressionPartOverride(component_id=cid, asset_id=aid)  # 不成对
    with pytest.raises(ValidationError):
        ExpressionPartOverride(component_id=cid)  # 空覆盖
    with pytest.raises(ValidationError):
        ExpressionPartOverride(component_id=cid, override_opacity=1.5)
    with pytest.raises(ValidationError):
        ExpressionMapping(expression="happy", overrides=[ExpressionPartOverride(component_id=cid, override_x=1), ExpressionPartOverride(component_id=cid, override_y=2)])
    with pytest.raises(ValidationError):
        ExpressionMapPayload(expressions=[ExpressionMapping(expression="sad"), ExpressionMapping(expression="sad")])
    with pytest.raises(ValidationError):
        ExpressionMapping.model_validate({"expression": "sadness", "overrides": []})


def test_g_timeline_schema_rejects_lipsync_audio_anchor_and_duplicate_ids() -> None:
    target = "sno_" + "1" * 32
    good = _ev_us("evt_" + "1" * 32, target, "position", 0, 1_000_000, {"kind": "transform", "target_x": 10, "target_opacity": 0.5})
    SaveSceneTimelineRequest(base_revision=0, command_id="cmd_stage3_1", duration_us=2_000_000, events=[good])
    lip = EV_ADAPTER.validate_python({
        "id": "evt_" + "2" * 32, "event_kind": "lip_sync", "target_instance_id": target, "track_id": "t", "channel": "lip_sync",
        "span": {"mode": "microsecond", "start_us": 0, "duration_us": 1000},
        "params": {"kind": "lip_sync", "viseme": "A"},
    })
    ok_lip = SaveSceneTimelineRequest(base_revision=0, command_id="cmd_stage3_2", duration_us=2_000_000, events=[lip])
    assert len(ok_lip.events) == 1 and ok_lip.events[0].event_kind == "lip_sync"
    bad_lip_ch = dict(lip.model_dump(mode="json"), channel="position")
    with pytest.raises(ValidationError):
        SaveSceneTimelineRequest(base_revision=0, command_id="cmd_stage3_2b", duration_us=2_000_000, events=[bad_lip_ch])
    rel = _ev_us("evt_" + "3" * 32, target, "position", 0, 1000, {"kind": "transform", "target_x": 1})
    rel.anchor = AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="acl_1")
    ok_rel = SaveSceneTimelineRequest(base_revision=0, command_id="cmd_stage3_3", duration_us=2000, events=[rel])
    assert ok_rel.events[0].anchor.anchor_mode == "audio_relative"
    rel_no_clip = _ev_us("evt_" + "4" * 32, target, "position", 0, 1000, {"kind": "transform", "target_x": 1}).model_dump(mode="json")
    rel_no_clip["anchor"] = {"anchor_mode": "audio_relative", "audio_clip_instance_id": None, "offset_us": 0}
    with pytest.raises(ValidationError):
        SaveSceneTimelineRequest(base_revision=0, command_id="cmd_stage3_3b", duration_us=2000, events=[rel_no_clip])
    with pytest.raises(ValidationError):
        SaveSceneTimelineRequest(base_revision=0, command_id="cmd_stage3_4", duration_us=2000, events=[good, good.model_copy(deep=True)])


# ---------- C/H. 纯内核与 IR ----------


def test_scene_tree_cycles_and_hierarchy_and_display_scale_rules() -> None:
    n1, n2 = _node("sno_" + "a" * 32), _node("sno_" + "b" * 32, parent="sno_" + "a" * 32)
    validate_scene_tree([n1, n2])
    n1.parent_node_id = n2.node_id  # 形成环
    with pytest.raises(DomainError):
        validate_scene_tree([n1, n2])
    with pytest.raises(DomainError):
        validate_scene_tree([_node("sno_" + "c" * 32, parent="sno_" + "d" * 32)])  # 缺父
    with pytest.raises(DomainError):
        validate_scene_tree([_node("sno_" + "e" * 32), _node("sno_" + "e" * 32)])

    # 显示宽修改只改 scale，保留负镜像与 lock_aspect_ratio，不动 base
    g = GeometrySize(base_width=100, base_height=50)
    t = Transform2D(scale_x=-2.0, scale_y=2.0, lock_aspect_ratio=True)
    sx = tf.scale_for_display_width(g, t, 300)
    assert sx == -3.0 and g.base_width == 100 and t.scale_x == -2.0
    sx_pair, sy_pair = tf.scales_for_display_size(g, t, new_display_width=300)
    assert sx_pair == -3.0 and sy_pair == 3.0 and g.base_width == 100 and g.base_height == 50
    t_nolock = Transform2D(scale_x=-2.0, scale_y=2.0, lock_aspect_ratio=False)
    sx_nolock, sy_nolock = tf.scales_for_display_size(g, t_nolock, new_display_width=300)
    assert sx_nolock == -3.0 and sy_nolock == 2.0


def test_timeline_eval_vectors_python_side_and_input_immutability() -> None:
    data = json.loads((ROOT / "contracts/vectors/timeline_eval_vectors.json").read_text(encoding="utf-8"))
    assert len(data["vectors"]) >= 8
    for v in data["vectors"]:
        events = [EV_ADAPTER.validate_python(e) for e in v["events"]]
        nodes = [SceneNode.model_validate(n) for n in v["nodes"]]
        cam = CameraState.model_validate(v["camera"])
        before = json.dumps({"e": [e.model_dump(mode="json") for e in events], "n": [n.model_dump(mode="json") for n in nodes], "c": cam.model_dump(mode="json")}, sort_keys=True)
        kw = dict(time_us=v["time_us"], fps_num=v["fps_num"], fps_den=v["fps_den"], seed=v.get("seed", 0))
        if v.get("frame_index") is not None:
            kw["frame_index"] = v["frame_index"]
        res = evaluate_timeline_at(events, nodes, cam, **kw)
        after = json.dumps({"e": [e.model_dump(mode="json") for e in events], "n": [n.model_dump(mode="json") for n in nodes], "c": cam.model_dump(mode="json")}, sort_keys=True)
        assert before == after, f"输入被修改: {v['name']}"
        exp = v["expected"]
        assert (res.t_numerator, res.t_denominator) == (exp["t_numerator"], exp["t_denominator"])
        assert len(res.motions) == len(exp["motions"])
        for got, want in zip(res.motions, exp["motions"]):
            assert got.node_id == want["node_id"]
            for f in ("x", "y", "scale_x", "scale_y", "rotation", "opacity"):
                assert abs(getattr(got, f) - want[f]) < 1e-6, (v["name"], f, getattr(got, f), want[f])
        for got_e, want_e in zip(res.expressions, exp["expressions"]):
            assert got_e.expression == want_e["expression"] and got_e.node_id == want_e["node_id"]
        for f in ("x", "y", "zoom", "rotation_deg"):
            assert abs(getattr(res.camera, f) - exp["camera"][f]) < 1e-6, (v["name"], f)


def test_scene_ir_vectors_determinism_and_pinned_asset_and_hierarchy() -> None:
    data = json.loads((ROOT / "contracts/vectors/scene_eval_vectors.json").read_text(encoding="utf-8"))
    for v in data["vectors"]:
        scene = SceneDefinition.model_validate(v["scene"])
        chars = {c.id: c for c in (CharacterDefinition.model_validate(c) for c in v["characters"])}
        emaps = {e["character_id"]: [ExpressionMapping.model_validate(m) for m in e["mappings"]] for e in v["expression_maps"]}
        evs = [EV_ADAPTER.validate_python(e) for e in v["timeline_events"]]
        media = ProjectMediaSettings.model_validate(v["media"])
        snap0 = scene.model_dump_json()
        ir1 = compile_scene_ir(scene, chars, evs, emaps, media, time_us=v["time_us"], frame_index=v["frame_index"], seed=v["seed"])
        ir2 = compile_scene_ir(scene, chars, evs, emaps, media, time_us=v["time_us"], frame_index=v["frame_index"], seed=v["seed"])
        assert scene.model_dump_json() == snap0
        assert ir1.model_dump_json(by_alias=True) == ir2.model_dump_json(by_alias=True)
        exp = v["expected"]
        assert ir1.time_us == exp["time_us"] and len(ir1.nodes) == len(exp["nodes"])
        assert ir1.nodes[0].kind == "background" and ir1.nodes[0].color is not None and ir1.nodes[0].layer_path == []
        for rn, en in zip(ir1.nodes, exp["nodes"]):
            assert rn.id == en["id"] and rn.kind == en["kind"] and rn.visible == en["visible"]
            assert rn.layer_path == en["layer_path"] and abs(rn.opacity - en["opacity"]) < 1e-6
            got_m = [rn.world_matrix.a, rn.world_matrix.b, rn.world_matrix.c, rn.world_matrix.d, rn.world_matrix.e, rn.world_matrix.f]
            assert all(abs(a - b) < 1e-6 for a, b in zip(got_m, en["world_matrix"]))
            assert (rn.asset_ref.asset_id if rn.asset_ref else None) == en["asset_id"]
            assert (rn.asset_ref.asset_revision if rn.asset_ref else None) == en["asset_revision"]
        if v["name"] == "hidden_parent_scene_layer_and_frame_cursor":
            child_nodes = [n for n in ir1.nodes if n.id.endswith((":cmp_" + "2" * 32)) or n.parent_node_id == "sno_" + "a" * 32] if False else [n for n in ir1.nodes if n.layer_path[:1] == [1] and n.kind != "character_part"]
            # 找到子道具（父路径下 layer_order=0 的第二个道具子项）：直接通过 ID 检查全部非实例可见性
            child_id = [n.node_id for n in scene.nodes if n.parent_node_id == "sno_" + "a" * 32][0]
            rn_child = next(n for n in ir1.nodes if n.id == child_id)
            assert rn_child.visible is False
        if v["name"] == "timeline_motion_and_expression_override_ir":
            # 表情覆盖换图应指向 revision=2
            c2_nodes = [n for n in ir1.nodes if n.id.endswith("cmp_" + "2" * 32)]
            assert len(c2_nodes) == 1 and c2_nodes[0].asset_ref.asset_revision == 2 and abs(c2_nodes[0].opacity - 0.5) < 1e-6


def test_scene_timeline_target_overlap_and_ntsc_validation() -> None:
    n_prop = _node("sno_" + "1" * 32, kind="prop_image")
    n_char = _node("sno_" + "2" * 32, kind="character_instance")
    # expression 目标为道具 -> 类型不匹配
    ev_bad_target = _ev_us("evt_" + "1" * 32, n_prop.node_id, "expression", 0, 1000, {"kind": "expression", "expression": "happy"}, kind="expression")
    with pytest.raises(DomainError) as ei:
        validate_scene_timeline_events(None, [n_prop, n_char], [ev_bad_target], 30, 1)
    assert ei.value.code == "TIMELINE_TARGET_TYPE_MISMATCH"
    # camera 目标非 scene_camera
    ev_bad_cam = _ev_us("evt_" + "2" * 32, n_char.node_id, "camera", 0, 1000, {"kind": "camera_zoom", "target_zoom": 2.0}, kind="camera")
    with pytest.raises(DomainError) as ei2:
        validate_scene_timeline_events(None, [n_prop, n_char], [ev_bad_cam], 30, 1)
    assert ei2.value.code == "TIMELINE_TARGET_TYPE_MISMATCH"

    # 硬重叠拒绝、软重叠允许并返回 warnings
    e1 = _ev_us("evt_" + "3" * 32, n_char.node_id, "position", 0, 1_000_000, {"kind": "transform", "target_x": 10})
    e2 = _ev_us("evt_" + "4" * 32, n_char.node_id, "position", 500_000, 1_000_000, {"kind": "transform", "target_x": 20})
    with pytest.raises(DomainError) as ei3:
        validate_scene_timeline_events(None, [n_prop, n_char], [e1, e2], 30, 1)
    assert ei3.value.code == "TIMELINE_OVERLAP_CONFLICT"
    e1.allow_overlap = True
    e2.allow_overlap = True
    validate_scene_timeline_events(None, [n_prop, n_char], [e1, e2], 30, 1)
    assert len(soft_overlap_conflicts([e1, e2], 30, 1)) == 1
    # 不同 channel（position vs rotation）重叠不冲突
    e3 = _ev_us("evt_" + "5" * 32, n_char.node_id, "rotation", 0, 1_000_000, {"kind": "transform", "target_rotation": 45})
    e1.allow_overlap = False
    validate_scene_timeline_events(None, [n_prop, n_char], [e1, e3], 30, 1)

    # NTSC 精确边界：帧事件 [0, 100100/3 us)，微秒事件从 33367us 开始 -> 不重叠
    f1 = EV_ADAPTER.validate_python({
        "id": "evt_" + "6" * 32, "target_instance_id": n_char.node_id, "track_id": "t", "channel": "position",
        "span": {"mode": "frame", "start_frame": 0, "duration_frames": 1},
        "event_kind": "motion", "params": {"kind": "transform", "target_x": 1},
    })
    m1 = _ev_us("evt_" + "7" * 32, n_char.node_id, "position", 33367, 1000, {"kind": "transform", "target_x": 2})
    validate_scene_timeline_events(None, [n_char], [f1, m1], 30000, 1001)


def test_expression_overrides_pure_and_action_presets_pure() -> None:
    aid1, aid2 = "ast_" + "1" * 32, "ast_" + "2" * 32
    cid1 = "cmp_" + "1" * 32
    c = CharacterComponent(
        component_id=cid1, part_type="mouth", name="嘴", asset_id=aid1, asset_revision=1,
        geometry={"base_width": 20, "base_height": 10}, transform={"x": 5, "y": 10}, opacity=1.0,
    )
    comps = [c]
    snap = [x.model_dump_json() for x in comps]
    merged = apply_expression_overrides(comps, [ExpressionPartOverride(component_id=cid1, asset_id=aid2, asset_revision=3, override_opacity=0.4)])
    assert [x.model_dump_json() for x in comps] == snap, "输入部件列表被污染"
    assert merged[0].asset_id == aid2 and merged[0].asset_revision == 3 and merged[0].opacity == 0.4
    assert merged[0].transform.x == 5 and merged[0].geometry.base_width == 20

    # 内置模板 ≥6 且全部合法可铺入
    presets = builtin_action_presets()
    assert len(presets) >= 6
    assert len({p.action_id for p in presets}) == len(presets)
    target_nid = "sno_" + "a" * 32
    for p in presets:
        validate_action_preset_span_bounds(p.events, p.duration_us, 30, 1)
        psnap = p.model_dump_json()
        out1 = instantiate_action_preset(p, target_nid, offset_us=500_000, offset_frames=15, track_id="trk_a")
        out2 = instantiate_action_preset(p, target_nid, offset_us=500_000, offset_frames=15, track_id="trk_a")
        assert p.model_dump_json() == psnap
        ids = {e.id for e in out1}
        assert len(ids) == len(p.events) and not (ids & {e.id for e in out2})
        for e in out1:
            assert e.anchor.anchor_mode == "absolute" and e.track_id == "trk_a"
            if e.event_kind == "camera":
                assert e.target_instance_id == "scene_camera"
            else:
                assert e.target_instance_id == target_nid

    # 混合 motion + camera 模板铺入的目标分流与 frame/us 偏移域
    mixed = ActionPreset(
        action_id=new_id("act"), name="混合", duration_us=1_000_000,
        events=[
            _motion_action_ev(span=MicrosecondSpan(start_us=100_000, duration_us=200_000)),
            ActionPresetCameraEvent(span=MicrosecondSpan(start_us=0, duration_us=500_000), params=CameraMotionParams(kind="camera_zoom", target_zoom=1.5)),
        ],
    )
    m_out = instantiate_action_preset(mixed, target_nid, offset_us=2_000_000, track_id="t2")
    assert m_out[0].span.start_us == 2_100_000 and m_out[0].target_instance_id == target_nid
    assert m_out[1].target_instance_id == "scene_camera"

    # 片段另存为模板：最早起点归零、时长精确覆盖
    evs = [
        _ev_us("evt_" + "a" * 32, target_nid, "position", 1_000_000, 500_000, {"kind": "transform", "target_x": 10}),
        _ev_us("evt_" + "b" * 32, target_nid, "expression", 1_200_000, 600_000, {"kind": "expression", "expression": "happy"}, kind="expression"),
    ]
    evs[1].channel = "expression"
    custom = preset_from_timeline_events(evs, 30, 1, name="片段模板")
    assert custom.duration_us == 800_000 and custom.builtin is False
    assert custom.events[0].span.start_us == 0 and custom.events[1].span.start_us == 200_000
    # 时长小于内部事件终点拒绝
    with pytest.raises((DomainError, ValidationError)):
        bad = ActionPreset.model_construct(action_id=new_id("act"), name="坏模板", duration_us=100_000, events=mixed.events)
        validate_action_preset_span_bounds(bad.events, 100_000, 30, 1)


def _motion_action_ev(span):
    from app.schemas.motion import ActionPresetMotionEvent

    return ActionPresetMotionEvent(channel="position", span=span, params=TransformMotionParams(target_x=50.0))
