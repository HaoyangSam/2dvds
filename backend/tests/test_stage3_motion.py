"""阶段 3-T3 动作与表情后端测试（时间轴、表情映射、动作模板、跨版本全生命周期）。"""
from __future__ import annotations

import io
import json
import math
import shutil
from contextlib import closing
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.action_presets import instantiate_action_preset, preset_from_timeline_events
from app.core.config import AppConfig
from app.core.errors import DomainError
from app.core.timeline_eval import validate_scene_timeline_events
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, apply_migrations
from app.main import create_app
from app.schemas.base import new_id
from app.schemas.motion import ActionPreset, ActionPresetMotionEvent
from app.schemas.project import ProjectMediaSettings
from app.schemas.reliability import BackupManifestData
from app.schemas.timeline import TimelineEventEntity
from app.services import scene_snapshot_service as ssnap
from app.services.project_service import _upsert_settings_row
from pydantic import TypeAdapter


def _img_bytes(w: int, h: int, color: tuple[int, int, int]) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, format="PNG")
    return b.getvalue()


def _open_client(tmp_path: Path, name: str = "motion_p", width: int = 1280, height: int = 720) -> tuple[TestClient, Path, str]:
    cfg = AppConfig(dvds_home=str(tmp_path / f"home_{name}"), enable_file_logging=False)
    client = TestClient(create_app(cfg))
    client.__enter__()
    proj_dir = tmp_path / name
    r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": f"动作项目_{name}", "width": width, "height": height})
    if r.status_code != 200:
        r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": f"动作项目_{name}"})
        if r.status_code == 200 and (width != 1920 or height != 1080):
            cur = client.get("/api/v1/projects/current").json()["project"]
            st = {**cur["settings"], "width": width, "height": height}
            sr = client.put("/api/v1/projects/current", json={"base_revision": cur["revision"], "command_id": "cmd_init_media_sz", "settings": st})
            assert sr.status_code == 200, sr.text
    assert r.status_code == 200, r.text
    return client, proj_dir, r.json()["project"]["id"]


def _close(client: TestClient) -> None:
    try:
        client.post("/api/v1/projects/close")
    finally:
        client.__exit__(None, None, None)


def _upload_img(client: TestClient, pid: str, name: str, color: tuple[int, int, int], size: tuple[int, int] = (100, 80)) -> str:
    r = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": (name, _img_bytes(size[0], size[1], color))})
    assert r.status_code == 200, r.text
    return r.json()["asset"]["asset_id"]


def _create_char_with_2parts(client: TestClient, pid: str, aid1: str, aid2: str) -> dict:
    c1 = new_id("cmp")
    c2 = new_id("cmp")
    comps = [
        {
            "component_id": c1, "part_type": "body", "name": "身体", "parent_component_id": None,
            "asset_id": aid1, "asset_revision": 1,
            "geometry": {"base_width": 100, "base_height": 80},
            "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
            "layer": {"layer_order": 0, "visible": True, "locked": False}, "opacity": 1.0,
        },
        {
            "component_id": c2, "part_type": "eye", "name": "左眼", "parent_component_id": c1,
            "asset_id": aid2, "asset_revision": 1,
            "geometry": {"base_width": 30, "base_height": 20},
            "transform": {"x": 10, "y": -20, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
            "layer": {"layer_order": 1, "visible": True, "locked": False}, "opacity": 1.0,
        },
    ]
    r = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "表情角色", "components": comps})
    assert r.status_code == 200, r.text
    return r.json()["character"]


def _scene(client: TestClient, pid: str, nodes: list[dict]) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "时间轴场景", "command_id": "cmd_tl_scene_c1", "nodes": nodes})
    assert r.status_code == 200, r.text
    return r.json()["scene"]


def _img_node(nid: str, kind: str, aid: str, arev: int = 1, name: str = "图片节点") -> dict:
    return {
        "node_id": nid, "node_kind": kind, "name": name, "parent_node_id": None,
        "asset_id": aid, "asset_revision": arev, "character_id": None, "base_expression": "normal",
        "geometry": {"base_width": 100, "base_height": 80},
        "transform": {"x": 100, "y": 100, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True, "locked": False}, "opacity": 1.0,
    }


def _char_node(nid: str, char_id: str, base_expr: str = "normal") -> dict:
    return {
        "node_id": nid, "node_kind": "character_instance", "name": "角色实例", "parent_node_id": None,
        "asset_id": None, "asset_revision": None, "character_id": char_id, "base_expression": base_expr,
        "geometry": {"base_width": 120, "base_height": 120},
        "transform": {"x": 300, "y": 240, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True, "locked": False}, "opacity": 1.0,
    }


def _tl_ev(kind: str, target: str, *, start_us: int = 0, dur_us: int = 1_000_000, start_frame: int | None = None, dur_frames: int | None = None,
           channel: str | None = None, allow_overlap: bool = False, priority: int = 0, anchor_mode: str = "absolute") -> dict:
    if start_frame is not None:
        span = {"mode": "frame", "start_frame": start_frame, "duration_frames": dur_frames or 15}
    else:
        span = {"mode": "microsecond", "start_us": start_us, "duration_us": dur_us}
    base = {
        "id": new_id("evt"), "target_instance_id": target, "track_id": f"trk_{channel or kind}",
        "channel": channel or (kind if kind != "motion" else "position"),
        "span": span,
        "anchor": {"anchor_mode": anchor_mode, "audio_clip_instance_id": "aclip_1" if anchor_mode == "audio_relative" else None},
        "priority": priority, "allow_overlap": allow_overlap, "easing": "linear",
    }
    if kind == "motion":
        base["event_kind"] = "motion"
        base["params"] = {"kind": "transform", "target_x": 500.0}
        if base["channel"] == "rotation":
            base["params"] = {"kind": "transform", "target_rotation": 45.0}
    elif kind == "expression":
        base["event_kind"] = "expression"
        base["channel"] = "expression"
        base["params"] = {"kind": "expression", "expression": "happy"}
    elif kind == "camera":
        base["event_kind"] = "camera"
        base["channel"] = "camera"
        base["params"] = {"kind": "camera_zoom", "target_zoom": 1.5}
    elif kind == "lip_sync":
        base["event_kind"] = "lip_sync"
        base["channel"] = "lip_sync"
        base["params"] = {"kind": "lip_sync", "viseme": "A"}
    return base


def _save_tl_body(rev: int, cmd: str, events: list[dict], duration_us: int = 3_000_000) -> dict:
    return {"base_revision": rev, "command_id": cmd, "duration_us": duration_us, "events": events}


# ==================== 表情映射（标准 F） ====================


def test_expression_map_validation_zero_write_and_command_id_not_consumed(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "emval")
    try:
        a1 = _upload_img(client, pid, "b1.png", (100, 20, 20))
        a2 = _upload_img(client, pid, "b2.png", (20, 100, 20))
        ch = _create_char_with_2parts(client, pid, a1, a2)
        cid = ch["id"]
        comp1 = ch["components"][0]["component_id"]
        char_rev0 = client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()["revision"]

        bad_cases = [
            [{"expression": "sadness", "overrides": [{"component_id": comp1, "override_x": 5}]}],  # 非法表情名
            [{"expression": "happy", "overrides": [{"component_id": comp1, "asset_id": a2}]}],  # 换图不成对
            [{"expression": "happy", "overrides": [{"component_id": comp1}]}],  # 空覆盖
            [{"expression": "happy", "overrides": [{"component_id": comp1, "override_opacity": 1.4}]}],  # opacity 越界
            [{"expression": "happy", "overrides": [{"component_id": comp1, "override_x": 1}, {"component_id": comp1, "override_y": 2}]}],  # 同表情重复部件
        ]
        cmd_shared = "cmd_em_invalid_fixed01"
        for exprs in bad_cases:
            r = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={"base_revision": 0, "command_id": cmd_shared, "expressions": exprs})
            assert r.status_code == 422, r.text
            assert client.get(f"/api/v1/projects/{pid}/characters/{cid}/expression-map").json()["exists"] is False

        # 业务错误：component_id 不属于角色 / 素材版本不存在
        r_foreign = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={
            "base_revision": 0, "command_id": cmd_shared,
            "expressions": [{"expression": "happy", "overrides": [{"component_id": new_id("cmp"), "override_x": 5}]}],
        })
        assert r_foreign.status_code == 422 and r_foreign.json()["error"]["code"] == "EXPRESSION_COMPONENT_NOT_FOUND"
        r_badasset = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={
            "base_revision": 0, "command_id": cmd_shared,
            "expressions": [{"expression": "happy", "overrides": [{"component_id": comp1, "asset_id": a2, "asset_revision": 99}]}],
        })
        assert r_badasset.status_code == 404 and r_badasset.json()["error"]["code"] == "ASSET_VERSION_NOT_FOUND"

        # 上述失败均未消耗 command_id：用同一 command_id 提交合法载荷立即成功
        ok = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={
            "base_revision": 0, "command_id": cmd_shared,
            "expressions": [{"expression": "happy", "overrides": [{"component_id": comp1, "override_rotation": 15}]}],
        })
        assert ok.status_code == 200 and ok.json()["revision"] == 1
        assert client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()["revision"] == char_rev0
    finally:
        _close(client)


def test_expression_map_lifecycle_refs_dedup_lock_and_char_delete_cleanup(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "emref")
    try:
        a1 = _upload_img(client, pid, "body.png", (10, 30, 50))
        a2 = _upload_img(client, pid, "eye_a.png", (200, 50, 50))
        a3 = _upload_img(client, pid, "eye_b.png", (50, 50, 200))
        # 给 a2 替换出 v2 版本
        rp = client.post(f"/api/v1/projects/{pid}/assets/{a2}/replace", files={"file": ("eye_a_v2.png", _img_bytes(30, 20, (250, 250, 0)))}, data={"expected_asset_revision": "1"})
        assert rp.status_code == 200 and rp.json()["new_revision"] == 2

        ch = _create_char_with_2parts(client, pid, a1, a2)
        cid = ch["id"]
        comp1 = ch["components"][0]["component_id"]
        comp2 = ch["components"][1]["component_id"]
        char_rev0 = ch["revision"]

        # happy 用 a2_v2 + comp1，sad 也用 a2_v2（不同表情共享同一换图版本 → expression_part 只存 1 行）
        body1 = {
            "base_revision": 0, "command_id": "cmd_em_save_rev1_aaa",
            "expressions": [
                {"expression": "happy", "overrides": [{"component_id": comp2, "asset_id": a2, "asset_revision": 2}, {"component_id": comp1, "override_y": -5}]},
                {"expression": "sad", "overrides": [{"component_id": comp2, "asset_id": a2, "asset_revision": 2}]},
            ],
        }
        # 注意上面 happy 里两个 override 都是不同 component（comp2 与 comp1），合法
        r1 = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json=body1)
        assert r1.status_code == 200, r1.text
        assert r1.json()["revision"] == 1 and r1.json()["exists"] is True

        refs1 = client.get(f"/api/v1/projects/{pid}/assets/{a2}/references").json()["references"]
        expr_refs1 = [x for x in refs1 if x["source_type"] == "expression_part" and x["target_asset_revision"] == 2]
        assert len(expr_refs1) == 1, f"两个表情共享同一图片版本时 expression_part 应按 PK 去重为 1 行：{expr_refs1}"
        assert "表情映射" in expr_refs1[0]["label"] and "表情角色" in expr_refs1[0]["label"]
        # character_component 行不受影响
        assert any(x["source_type"] == "character_component" and x["target_asset_revision"] == 1 for x in refs1)

        # 只去掉 sad 的换图（happy 仍引用 a2_v2）→ 引用行保留
        body2 = {
            "base_revision": 1, "command_id": "cmd_em_save_rev2_bbb",
            "expressions": [
                {"expression": "happy", "overrides": [{"component_id": comp2, "asset_id": a2, "asset_revision": 2}, {"component_id": comp1, "override_y": -5}]},
                {"expression": "sad", "overrides": [{"component_id": comp2, "override_rotation": 5}]},
            ],
        }
        assert client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json=body2).status_code == 200
        refs2 = client.get(f"/api/v1/projects/{pid}/assets/{a2}/references").json()["references"]
        assert len([x for x in refs2 if x["source_type"] == "expression_part" and x["target_asset_revision"] == 2]) == 1

        # 再去掉 happy 的换图 → a2_v2 的 expression_part 行清除，而 a2_v1 的 character_component 行仍在
        body3 = {
            "base_revision": 2, "command_id": "cmd_em_save_rev3_ccc",
            "expressions": [{"expression": "happy", "overrides": [{"component_id": comp2, "asset_id": a3, "asset_revision": 1}]}],
        }
        # 给 a3 只测 a3_v1；把 happy 改为仅旋转（不再换图）测试清理
        body3["expressions"] = [{"expression": "happy", "overrides": [{"component_id": comp2, "override_x": 3}]}]
        assert client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json=body3).status_code == 200
        refs3 = client.get(f"/api/v1/projects/{pid}/assets/{a2}/references").json()["references"]
        assert [x for x in refs3 if x["source_type"] == "expression_part"] == []
        assert any(x["source_type"] == "character_component" and x["target_asset_revision"] == 1 for x in refs3)
        assert client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()["revision"] == char_rev0

        # 乐观锁与幂等
        stale = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={**body3, "command_id": "cmd_em_stale_999"})
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
        replay = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={**body3, "base_revision": 2, "command_id": "cmd_em_save_rev3_ccc"})
        # 注意 body3 base_revision=2 的请求首次已执行到 revision=3 → 同 command_id 同内容重放返回首次结果
        assert replay.status_code == 200 and replay.json()["idempotent_replay"] is True and replay.json()["revision"] == 3

        # 备份 → 修改 → 恢复 精确回到备份态；另存为保留；删除角色清理映射与引用
        bk = client.post("/api/v1/projects/backup").json()
        before_em = client.get(f"/api/v1/projects/{pid}/characters/{cid}/expression-map").json()
        client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={
            "base_revision": before_em["revision"], "command_id": "cmd_em_mod_after_bk1",
            "expressions": [{"expression": "angry", "overrides": [{"component_id": comp1, "override_x": 99}]}],
        })
        rr = client.post("/api/v1/projects/restore", json={"backup_id": bk["backup_id"], "confirm": True})
        assert rr.status_code == 200, rr.text
        after_em = client.get(f"/api/v1/projects/{pid}/characters/{cid}/expression-map").json()
        assert after_em["revision"] == before_em["revision"] and after_em["expressions"] == before_em["expressions"]

        # 删除角色后 character_expression_maps 与 expression_part 清理（先加一条换图引用）
        client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={
            "base_revision": after_em["revision"], "command_id": "cmd_em_for_del_0001",
            "expressions": [{"expression": "happy", "overrides": [{"component_id": comp2, "asset_id": a3, "asset_revision": 1}]}],
        })
        refs_before_del = client.get(f"/api/v1/projects/{pid}/assets/{a3}/references").json()["references"]
        assert any(x["source_type"] == "expression_part" for x in refs_before_del)
        dl = client.delete(f"/api/v1/projects/{pid}/characters/{cid}")
        assert dl.status_code == 200, dl.text
        refs_after_del = client.get(f"/api/v1/projects/{pid}/assets/{a3}/references").json()["references"]
        assert refs_after_del == []

        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM character_expression_maps WHERE character_id=?", (cid,)).fetchone()[0] == 0
    finally:
        _close(client)


# ==================== 时间轴（标准 G） ====================


def test_timeline_event_kind_anchor_and_target_type_guards(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "tlguard")
    try:
        a_bg = _upload_img(client, pid, "bg.png", (30, 30, 30))
        a_p = _upload_img(client, pid, "p.png", (80, 80, 10))
        a_b = _upload_img(client, pid, "b.png", (10, 80, 10))
        ch = _create_char_with_2parts(client, pid, a_b, a_p)
        n_bg = _img_node(new_id("sno"), "background_image", a_bg)
        n_prop = _img_node(new_id("sno"), "prop_image", a_p)
        n_ch = _char_node(new_id("sno"), ch["id"])
        sc = _scene(client, pid, [n_bg, n_prop, n_ch])
        sid = sc["id"]

        init_view = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
        assert init_view["exists"] is False and init_view["revision"] == 0

        # 阶段 5 新边界：lip_sync 对角色实例合法（在独立场景验证正向，保持本场景 base_revision=0 供下方既有断言）；lip_sync 对道具 422；未解析 audio_relative 409
        tl_rev_sc = int(client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"])
        r_lip_prop = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(tl_rev_sc, "cmd_tl_lip_prop_01", [_tl_ev("lip_sync", n_prop["node_id"])]))
        assert r_lip_prop.status_code == 422 and r_lip_prop.json()["error"]["code"] == "TIMELINE_TARGET_TYPE_MISMATCH", r_lip_prop.text
        r_ar_unresolved = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(tl_rev_sc, "cmd_tl_audiorel_1", [_tl_ev("motion", n_prop["node_id"], anchor_mode="audio_relative")]))
        assert r_ar_unresolved.status_code == 409 and r_ar_unresolved.json()["error"]["code"] == "AUDIO_ANCHOR_UNRESOLVED", r_ar_unresolved.text
        n_ch2 = _char_node(new_id("sno"), ch["id"])
        r_scl = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "嘴型时间轴场景", "command_id": "cmd_tl_scene_lip5", "nodes": [n_ch2]})
        assert r_scl.status_code == 200, r_scl.text
        sc_lip = r_scl.json()["scene"]
        tl_rev_lip = int(client.get(f"/api/v1/projects/{pid}/scenes/{sc_lip['id']}/timeline").json()["revision"])
        r_lip_ok = client.put(f"/api/v1/projects/{pid}/scenes/{sc_lip['id']}/timeline", json=_save_tl_body(tl_rev_lip, "cmd_tl_lipsync_01", [_tl_ev("lip_sync", n_ch2["node_id"])]))
        assert r_lip_ok.status_code == 200 and r_lip_ok.json()["revision"] == tl_rev_lip + 1, r_lip_ok.text
        assert r_lip_ok.json()["timeline"]["events"][0]["event_kind"] == "lip_sync" and r_lip_ok.json()["timeline"]["events"][0]["channel"] == "lip_sync"

        # 目标校验：motion 不存在节点 / expression 对 prop / expression 不存在节点 / camera 目标错误
        bad_targets = [
            (_tl_ev("motion", new_id("sno")), "TIMELINE_TARGET_NOT_FOUND"),
            (_tl_ev("expression", n_prop["node_id"]), "TIMELINE_TARGET_TYPE_MISMATCH"),
            (_tl_ev("expression", new_id("sno")), "TIMELINE_TARGET_NOT_FOUND"),
            (_tl_ev("camera", "wrong_camera_id"), "TIMELINE_TARGET_TYPE_MISMATCH"),
        ]
        for ev, expected_code in bad_targets:
            r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_tl_badtarget1", [ev]))
            assert r.status_code == 422 and r.json()["error"]["code"] == expected_code, r.text
        assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["exists"] is False

        # 合法三类目标同时保存
        ok_evs = [
            _tl_ev("motion", n_prop["node_id"], start_us=0, dur_us=500_000, channel="position"),
            _tl_ev("expression", n_ch["node_id"], start_us=0, dur_us=500_000),
            _tl_ev("camera", "scene_camera", start_us=0, dur_us=500_000),
        ]
        ok = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_tl_valid_0001", ok_evs))
        assert ok.status_code == 200 and ok.json()["revision"] == 1 and ok.json()["snapshot_synced"], ok.text
        # 场景 revision 与项目 revision 不变
        assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()["revision"] == 1
    finally:
        _close(client)


def test_timeline_hard_and_soft_overlap_and_2997_exact_boundary(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "tlover")
    try:
        a_p = _upload_img(client, pid, "p.png", (80, 80, 10))
        n1 = _img_node(new_id("sno"), "prop_image", a_p)
        n2 = _img_node(new_id("sno"), "prop_image", a_p)
        sid = _scene(client, pid, [n1, n2])["id"]

        # 同目标同通道硬重叠 → 409 且不建表行、不消耗 command_id
        e1 = _tl_ev("motion", n1["node_id"], start_us=0, dur_us=1_000_000, channel="position")
        e2 = _tl_ev("motion", n1["node_id"], start_us=500_000, dur_us=1_000_000, channel="position")
        rj = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_tl_overlap_cmd1", [e1, e2]))
        assert rj.status_code == 409 and rj.json()["error"]["code"] == "TIMELINE_OVERLAP_CONFLICT"
        det_vals = json.dumps(rj.json()["error"]["details"], ensure_ascii=False)
        assert e1["id"] in det_vals and e2["id"] in det_vals
        assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["exists"] is False

        # 不同 channel 重叠合法；不同目标重叠合法 → 同 command_id 直接可用（未消耗）
        e3 = _tl_ev("motion", n1["node_id"], start_us=500_000, dur_us=500_000, channel="rotation")
        r_ok = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_tl_overlap_cmd1", [e1, e2 if False else e3, _tl_ev("motion", n2["node_id"], start_us=200_000, dur_us=500_000, channel="position")]))
        assert r_ok.status_code == 200 and r_ok.json()["revision"] == 1, r_ok.text
        assert not any(w["code"] == "TIMELINE_OVERLAP_WARNING" for w in r_ok.json()["warnings"])

        # 软重叠：双方 allow_overlap=True → 200 + TIMELINE_OVERLAP_WARNING
        s1 = _tl_ev("motion", n1["node_id"], start_us=0, dur_us=1_000_000, channel="position", allow_overlap=True, priority=1)
        s2 = _tl_ev("motion", n1["node_id"], start_us=200_000, dur_us=1_000_000, channel="position", allow_overlap=True, priority=2)
        rs = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(1, "cmd_tl_soft_ov_001", [s1, s2]))
        assert rs.status_code == 200 and rs.json()["revision"] == 2
        assert any(w["code"] == "TIMELINE_OVERLAP_WARNING" for w in rs.json()["warnings"]), rs.json()["warnings"]

        # 29.97fps (30000/1001) 精确分数边界：帧 0 终点精确为 100100/3 = 33366.666... us
        # 微秒事件从 33366 起 → 与帧 0 末尾仍有 2/3 us 重叠（若整数截断成 33366 就会误判相邻）
        f0 = _tl_ev("motion", n1["node_id"], start_frame=0, dur_frames=1, channel="position")
        m_edge_overlap = _tl_ev("motion", n1["node_id"], start_us=33366, dur_us=1000, channel="position")
        m_exact_adjacent = _tl_ev("motion", n1["node_id"], start_us=33367, dur_us=1000, channel="position")
        with pytest.raises(DomainError) as ei:
            validate_scene_timeline_events(None, [type("N", (), {"node_id": n1["node_id"], "node_kind": "prop_image"})()], [f0 and _parse_ev(f0), _parse_ev(m_edge_overlap)], 30000, 1001)
        assert ei.value.code == "TIMELINE_OVERLAP_CONFLICT"
        # 半开相邻不误报
        validate_scene_timeline_events(None, [type("N", (), {"node_id": n1["node_id"], "node_kind": "prop_image"})()], [_parse_ev(f0), _parse_ev(m_exact_adjacent)], 30000, 1001)

        # 时间轴 JSON 快照损坏后重开项目自动从 DB 重建
        tl_file = proj_dir / "scenes" / f"{sid}.timeline.json"
        assert tl_file.is_file() and json.loads(tl_file.read_text(encoding="utf-8"))["_snapshot"]["revision"] == 2
        client.post("/api/v1/projects/close")
        tl_file.write_text("!!! broken timeline json", encoding="utf-8")
        ob = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)}).json()
        assert ob["scene_snapshots_repaired"] >= 1
        assert json.loads(tl_file.read_text(encoding="utf-8"))["_snapshot"]["revision"] == 2
    finally:
        _close(client)


def _parse_ev(d: dict) -> TimelineEventEntity:
    return TypeAdapter(TimelineEventEntity).validate_python(d)


def test_timeline_mixed_microsecond_and_frame_via_api(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "tlmix")
    try:
        cur = client.get("/api/v1/projects/current").json()["project"]
        st = {**cur["settings"], "fps_num": 30000, "fps_den": 1001}
        sr = client.put("/api/v1/projects/current", json={"base_revision": cur["revision"], "command_id": "cmd_set_ntsc_fps", "settings": st})
        assert sr.status_code == 200, sr.text

        a_p = _upload_img(client, pid, "p.png", (80, 80, 10))
        n1 = _img_node(new_id("sno"), "prop_image", a_p)
        sid = _scene(client, pid, [n1])["id"]
        f0 = _tl_ev("motion", n1["node_id"], start_frame=0, dur_frames=1, channel="position")
        m_adj = _tl_ev("motion", n1["node_id"], start_us=33367, dur_us=33366, channel="position")
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_tl_mix_ntsc_01", [f0, m_adj], duration_us=1_000_000))
        assert r.status_code == 200 and r.json()["revision"] == 1, r.text
        modes = {ev["span"]["mode"] for ev in r.json()["timeline"]["events"]}
        assert modes == {"frame", "microsecond"}
        # duration_us 外的区间允许保存（不强制禁止）
        r_long = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(1, "cmd_tl_long_ev_001", [f0, _tl_ev("motion", n1["node_id"], start_us=5_000_000, dur_us=1_000_000, channel="position")], duration_us=2_000_000))
        assert r_long.status_code == 200, r_long.text
    finally:
        _close(client)


# ==================== 动作模板（标准 H.6） ====================


def _ap_ev(kind: str, *, start_us: int = 0, dur_us: int = 500_000, start_frame: int | None = None, dur_frames: int | None = None) -> dict:
    span = {"mode": "frame", "start_frame": start_frame, "duration_frames": dur_frames or 10} if start_frame is not None else {"mode": "microsecond", "start_us": start_us, "duration_us": dur_us}
    if kind == "motion":
        return {"kind": "motion", "channel": "position", "span": span, "easing": "ease_in_out", "params": {"kind": "transform", "target_y": 60.0}}
    if kind == "expression":
        return {"kind": "expression", "channel": "expression", "span": span, "params": {"kind": "expression", "expression": "happy"}}
    return {"kind": "camera", "channel": "camera", "span": span, "params": {"kind": "camera_zoom", "target_zoom": 1.4}}


def test_action_presets_crud_bounds_instantiate_and_fragment_to_preset(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "ap")
    try:
        lst = client.get(f"/api/v1/projects/{pid}/action-presets").json()
        builtin = lst["builtin_items"]
        assert len(builtin) >= 6 and len({p["action_id"] for p in builtin}) == len(builtin)
        assert any("camera" in ev["kind"] for p in builtin for ev in p["events"])
        assert any("expression" in ev["kind"] for p in builtin for ev in p["events"])

        # 内置只读
        b0 = builtin[0]["action_id"]
        assert client.put(f"/api/v1/projects/{pid}/action-presets/{b0}", json={"base_revision": 1, "command_id": "cmd_builtin_edit", "name": "改名", "duration_us": 100000, "events": []}).status_code == 409
        assert client.delete(f"/api/v1/projects/{pid}/action-presets/{b0}").status_code == 409

        # 时长边界：microsecond 超界 / frame 按项目 fps 精确超界（模板 duration_us=30000 < 1 帧 33333.33us）
        r_oob1 = client.post(f"/api/v1/projects/{pid}/action-presets", json={"name": "越界微秒", "duration_us": 400_000, "events": [_ap_ev("motion", dur_us=500_000)], "command_id": "cmd_ap_oob_us_0001"})
        assert r_oob1.status_code == 422 and r_oob1.json()["error"]["code"] == "ACTION_PRESET_EVENT_OUT_OF_RANGE"
        r_oob2 = client.post(f"/api/v1/projects/{pid}/action-presets", json={"name": "越界帧", "duration_us": 30_000, "events": [_ap_ev("motion", start_frame=0, dur_frames=1)], "command_id": "cmd_ap_oob_fr_0001"})
        assert r_oob2.status_code == 422 and r_oob2.json()["error"]["code"] == "ACTION_PRESET_EVENT_OUT_OF_RANGE"
        assert client.get(f"/api/v1/projects/{pid}/action-presets").json()["custom_items"] == []

        # 正常创建（含 motion+expression+camera 混合，frame+microsecond 混合）
        events = [_ap_ev("motion", start_us=0, dur_us=800_000), _ap_ev("expression", start_us=100_000, dur_us=600_000), _ap_ev("camera", start_frame=0, dur_frames=20)]
        c = client.post(f"/api/v1/projects/{pid}/action-presets", json={"name": "组合登场", "description": "自定义", "duration_us": 1_500_000, "events": events, "command_id": "cmd_ap_create_0001"})
        assert c.status_code == 200, c.text
        custom = c.json()
        assert custom["builtin"] is False and custom["revision"] == 1 and custom["action_id"].startswith("act_")

        # 幂等与乐观锁
        replay = client.post(f"/api/v1/projects/{pid}/action-presets", json={"name": "组合登场", "description": "自定义", "duration_us": 1_500_000, "events": events, "command_id": "cmd_ap_create_0001"})
        assert replay.status_code == 200 and replay.json()["action_id"] == custom["action_id"]
        assert client.put(f"/api/v1/projects/{pid}/action-presets/{custom['action_id']}", json={"base_revision": 99, "command_id": "cmd_ap_stale_001", "name": "x", "duration_us": 1_500_000, "events": []}).status_code == 409

        # 纯函数 instantiate：两次铺入 ID 唯一、camera 路由 scene_camera、不修改模板
        preset_model = ActionPreset.model_validate(custom)
        preset_json_before = preset_model.model_dump_json()
        inst1 = instantiate_action_preset(preset_model, "sno_target_node", offset_us=1_000_000, offset_frames=5)
        inst2 = instantiate_action_preset(preset_model, "sno_target_node", offset_us=2_000_000, offset_frames=30)
        assert preset_model.model_dump_json() == preset_json_before, "instantiate 不得修改模板"
        all_ids = [e.id for e in inst1 + inst2]
        assert len(set(all_ids)) == len(all_ids) and len(all_ids) == 6
        for e in inst1:
            if e.event_kind == "camera":
                assert e.target_instance_id == "scene_camera" and e.span.start_frame == 5 and e.span.duration_frames == 20
            else:
                assert e.target_instance_id == "sno_target_node"
        assert inst1[0].span.start_us == 1_000_000 and inst2[0].span.start_us == 2_000_000

        # 内置「开心登场」模板铺入角色实例节点并通过时间轴保存校验
        happy_preset = next(p for p in builtin if "开心" in p["name"])
        inst_happy = instantiate_action_preset(ActionPreset.model_validate(happy_preset), new_id("sno"))
        assert len(inst_happy) > 0

        # 删除自定义模板不影响已铺入时间轴的事件（先铺入保存，再删除模板）
        a_p = _upload_img(client, pid, "tprop.png", (10, 10, 200))
        n_ch_inst = _char_node(new_id("sno"), new_id("chr"))  # 仅用于非 char 校验？改用 prop 节点避免 FK
        n_t = _img_node(new_id("sno"), "prop_image", a_p)
        sid = _scene(client, pid, [n_t])["id"]
        # 用只含 motion 的自定义模板铺入 prop 节点
        motion_preset = ActionPreset(
            action_id=custom["action_id"], name="纯位移", duration_us=1_000_000,
            events=[ActionPresetMotionEvent(**_ap_ev("motion", dur_us=500_000))],
        )
        inst_tl = instantiate_action_preset(motion_preset, n_t["node_id"], offset_us=0)
        rsave = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_tl_from_preset1", [e.model_dump(mode="json") for e in inst_tl], duration_us=1_000_000))
        assert rsave.status_code == 200, rsave.text
        assert client.delete(f"/api/v1/projects/{pid}/action-presets/{custom['action_id']}").status_code == 200
        after_del_tl = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
        assert len(after_del_tl["events"]) == len(inst_tl), "删除动作模板绝不删除已铺入时间轴的事件"
        assert client.delete(f"/api/v1/projects/{pid}/action-presets/{custom['action_id']}").status_code == 404

        # 片段另存为模板纯函数：最早起点归零、时长不变、duration_us 向上取整覆盖最晚终点
        tl_evs = [_parse_ev(_tl_ev("motion", "sno_x", start_us=1_000_000, dur_us=333_333, channel="position")),
                  _parse_ev(_tl_ev("camera", "scene_camera", start_us=1_500_000, dur_us=200_000))]
        pfrag = preset_from_timeline_events(tl_evs, 30, 1, name="片段模板")
        starts = [ev.span.start_us for ev in pfrag.events]
        assert min(starts) == 0 and pfrag.duration_us == 700_000

        # NTSC 帧区间片段转模板 duration_us 精确向上取整
        f_ev = _parse_ev(_tl_ev("motion", "sno_x", start_frame=2, dur_frames=2))
        pf2 = preset_from_timeline_events([f_ev], 30000, 1001, name="NTSC片段")
        exact_dur = Fraction(2 * 1001 * 1_000_000, 30000)  # 2 帧精确时长 = 2002000/30
        assert pf2.duration_us == math.ceil(exact_dur) and pf2.events[0].span.start_frame == 0 and pf2.events[0].span.duration_frames == 2
    finally:
        _close(client)


# ==================== 全生命周期（标准 I） ====================


def test_full_lifecycle_five_tables_exact_restore_and_v3_backup_migration_and_save_as(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "life3")
    try:
        a_bg = _upload_img(client, pid, "bg.png", (12, 34, 56))
        a_p = _upload_img(client, pid, "prop.png", (78, 90, 12))
        rp = client.post(f"/api/v1/projects/{pid}/assets/{a_p}/replace", files={"file": ("prop2.png", _img_bytes(100, 80, (1, 2, 3)))}, data={"expected_asset_revision": "1"})
        assert rp.status_code == 200 and rp.json()["new_revision"] == 2
        a_b = _upload_img(client, pid, "body.png", (50, 50, 50))
        ch = _create_char_with_2parts(client, pid, a_b, a_p)

        n_bg = _img_node(new_id("sno"), "background_image", a_bg, 1, "背景")
        n_p1 = _img_node(new_id("sno"), "prop_image", a_p, 1, "钉v1道具")
        n_p2 = _img_node(new_id("sno"), "prop_image", a_p, 2, "钉v2道具")
        n_ch1 = _char_node(new_id("sno"), ch["id"], "normal")
        n_ch2 = {**_char_node(new_id("sno"), ch["id"], "happy"), "transform": {"x": 600, "y": 300, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False}}
        sc = _scene(client, pid, [n_bg, n_p1, n_p2, n_ch1, n_ch2])
        sid = sc["id"]

        tl_evs = [
            _tl_ev("motion", n_p1["node_id"], start_us=0, dur_us=600_000, channel="position"),
            _tl_ev("motion", n_p2["node_id"], start_frame=0, dur_frames=20, channel="rotation"),
            _tl_ev("expression", n_ch1["node_id"], start_us=100_000, dur_us=400_000),
            _tl_ev("camera", "scene_camera", start_us=0, dur_us=800_000),
        ]
        assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_life_tl_save1", tl_evs)).status_code == 200
        comp0 = ch["components"][0]["component_id"]
        em_body = {"base_revision": 0, "command_id": "cmd_life_em_save1", "expressions": [{"expression": "happy", "overrides": [{"component_id": comp0, "asset_id": a_p, "asset_revision": 2}]}]}
        assert client.put(f"/api/v1/projects/{pid}/characters/{ch['id']}/expression-map", json=em_body).status_code == 200
        ap = client.post(f"/api/v1/projects/{pid}/action-presets", json={"name": "生命周期模板", "duration_us": 1_000_000, "events": [_ap_ev("motion", dur_us=500_000)], "command_id": "cmd_life_ap_c_0001"}).json()

        # 记录备份时刻五表与引用快照
        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            snap_tables_before = {
                t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("scenes", "scene_nodes", "scene_timelines", "character_expression_maps", "action_presets")
            }
            refs_before = conn.execute("SELECT source_type, source_id, target_asset_id, target_asset_revision, ref_role FROM asset_references ORDER BY 1,2,3,4,5").fetchall()

        bk = client.post("/api/v1/projects/backup").json()["backup_id"]
        bk_ids = [bk]

        # 备份后做破坏性修改
        sv_mod = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/save", json={
            "base_revision": 1, "command_id": "cmd_life_scene_del", "name": "破坏后场景", "width": 1280, "height": 720,
            "nodes": [], "remove_orphan_timeline_events": True,
        })
        assert sv_mod.status_code == 200 and sv_mod.json()["removed_timeline_event_count"] >= 2
        assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(2, "cmd_life_tl_overw", [], 1000)).status_code == 200
        client.put(f"/api/v1/projects/{pid}/characters/{ch['id']}/expression-map", json={"base_revision": 1, "command_id": "cmd_life_em_overw", "expressions": []})
        client.delete(f"/api/v1/projects/{pid}/action-presets/{ap['action_id']}")
        # 新建一个场景（备份中不存在）
        ghost_sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "备份后场景", "command_id": "cmd_life_ghost_sc"}).json()["scene"]

        rr = client.post("/api/v1/projects/restore", json={"backup_id": bk, "confirm": True})
        assert rr.status_code == 200, rr.text
        assert any(b["kind"] == "pre_restore" for b in client.get("/api/v1/projects/backups").json()["backups"])

        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            for t in ("scenes", "scene_nodes", "scene_timelines", "character_expression_maps", "action_presets"):
                rows = conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                # 比较除 updated_at 外全部内容一致（restore 不改业务表行）
                assert [tuple(r) for r in rows] == [tuple(r) for r in snap_tables_before[t]], f"{t} 恢复后与备份不一致"
            refs_after = conn.execute("SELECT source_type, source_id, target_asset_id, target_asset_revision, ref_role FROM asset_references ORDER BY 1,2,3,4,5").fetchall()
            assert [tuple(r) for r in refs_after] == [tuple(r) for r in refs_before]
            db_ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            assert db_ver == 6

        # JSON 与 DB 一致，幽灵场景 JSON 被隔离
        assert json.loads((proj_dir / "scenes" / f"{sid}.json").read_text(encoding="utf-8"))["data"]["name"] == "时间轴场景"
        assert json.loads((proj_dir / "scenes" / f"{sid}.timeline.json").read_text(encoding="utf-8"))["data"]["events"] and True
        assert not (proj_dir / "scenes" / f"{ghost_sc['id']}.json").exists()
        assert client.get(f"/api/v1/projects/{pid}/characters/{ch['id']}/expression-map").json()["revision"] == 1
        assert client.get(f"/api/v1/projects/{pid}/action-presets/{ap['action_id']}").status_code == 200

        # 另存为：五表、资产历史版本 v1/v2 完整复制、JSON 与副本 DB 一致
        dst = tmp_path / "full_copy"
        rs = client.post("/api/v1/projects/save-as", json={"new_directory": str(dst), "new_name": "完整副本"})
        assert rs.status_code == 200, rs.text
        with closing(open_connection(dst / DB_FILENAME)) as cconn:
            assert cconn.execute("SELECT project_id FROM project_meta WHERE id=1").fetchone()[0] != pid
            assert cconn.execute("SELECT origin_project_id FROM project_meta WHERE id=1").fetchone()[0] == pid
            for t in ("scene_timelines", "character_expression_maps", "action_presets"):
                assert cconn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] > 0
        imgs_dir = dst / "assets" / "images"
        assert imgs_dir.is_dir() and len(list(imgs_dir.glob("*"))) >= 3, "v1/v2 不可变图片文件都应完整复制"

        # I.2：构造同 project_id 的真实 v3 备份文件（无 0004 表），恢复到 v4 项目自动迁移升级
        v3_db = tmp_path / "legacy_v3_only.sqlite3"
        mig_v3_dir = tmp_path / "migs_v3_only"
        mig_v3_dir.mkdir()
        for fn in ("0001_core.sql", "0002_assets_fonts.sql", "0003_characters.sql"):
            shutil.copy2(PROJECT_MIGRATIONS_DIR / fn, mig_v3_dir / fn)
        with closing(open_connection(v3_db)) as vc:
            assert apply_migrations(vc, mig_v3_dir) == 3
            with immediate_transaction(vc) as tx:
                now_iso = datetime.now(timezone.utc).isoformat()
                tx.execute(
                    "INSERT INTO project_meta (id, project_id, name, description, schema_version, revision, created_at, updated_at, last_opened_at, closed_cleanly) "
                    "VALUES (1, ?, 'V3备份原项目名', 'v3 desc', 1, 9, ?, ?, ?, 1)",
                    (pid, now_iso, now_iso, now_iso),
                )
                media_now = ProjectMediaSettings.model_validate(client.get("/api/v1/projects/current").json()["project"]["settings"])
                _upsert_settings_row(tx, media_now, None)
            vc.execute("PRAGMA journal_mode=DELETE")
        # 复制现有备份 manifest 作模板，替换 backup_id/path/sha256/revision
        import hashlib
        import sqlite3 as _s3

        v3_bytes = v3_db.read_bytes()
        # 确保无 WAL 残留（已切 DELETE）
        target_v3 = proj_dir / "backups" / "manual_v3_fixture.sqlite3"
        target_v3.write_bytes(v3_bytes)
        some_manifest_p = next((proj_dir / "backups").glob("*.manifest.json"))
        mdict = json.loads(some_manifest_p.read_text(encoding="utf-8"))
        mdict["backup_id"] = "backup_manual_v3_fixture"
        mdict["kind"] = "manual"
        mdict["relative_path"] = "backups/manual_v3_fixture.sqlite3"
        mdict["sha256"] = hashlib.sha256(v3_bytes).hexdigest()
        mdict["revision"] = 9
        valid_m = BackupManifestData.model_validate(mdict)
        mpath = proj_dir / "backups" / "manual_v3_fixture.manifest.json"
        mpath.write_text(valid_m.model_dump_json(), encoding="utf-8")

        rr3 = client.post("/api/v1/projects/restore", json={"backup_id": "backup_manual_v3_fixture", "confirm": True})
        assert rr3.status_code == 200, rr3.text
        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 6
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert client.get(f"/api/v1/projects/{pid}/scenes").status_code == 200
        assert client.get(f"/api/v1/projects/{pid}/action-presets").status_code == 200
    finally:
        _close(client)
