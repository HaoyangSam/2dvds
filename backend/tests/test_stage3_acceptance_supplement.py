"""阶段 3-T5 细分子项补充验收测试（D.3 / E.5 / H.1 直接断言，不改任何既有测试）。"""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter

from app.core.timeline_eval import evaluate_timeline_at
from app.schemas.base import new_id
from app.schemas.scene import CameraState, SceneNode
from app.schemas.timeline import TimelineEventEntity
from app.services import scene_snapshot_service as ssnap

from test_stage3_scenes import _close, _create_char, _img_bytes, _node, _open_client, _upload_img


def test_d3_scene_ref_labels_roles_asset_in_use_and_remove_keeps_disk(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "d3_sup")
    try:
        bg = _upload_img(client, pid, "bg_sup.png", (10, 20, 30))
        pr = _upload_img(client, pid, "prop_sup.png", (200, 30, 40))
        bg_id, pr_id = bg["asset_id"], pr["asset_id"]
        n_bg, n_pr = new_id("sno"), new_id("sno")
        nodes = [
            _node(n_bg, "background_image", name="主背景层", aid=bg_id, arev=1),
            _node(n_pr, "prop_image", name="蓝色方块道具", aid=pr_id, arev=1),
        ]
        rc = client.post(
            f"/api/v1/projects/{pid}/scenes",
            json={"name": "街角咖啡馆场景", "command_id": new_id("cmd"), "nodes": nodes},
        )
        assert rc.status_code == 200, rc.text
        sid = rc.json()["scene"]["id"]

        bg_refs = client.get(f"/api/v1/projects/{pid}/assets/{bg_id}/references").json()
        bg_items = bg_refs.get("items") or bg_refs.get("references") or []
        pr_refs = client.get(f"/api/v1/projects/{pid}/assets/{pr_id}/references").json()
        pr_items = pr_refs.get("items") or pr_refs.get("references") or []
        bg_rows = [r for r in bg_items if r["source_type"] == "scene_background"]
        pr_rows = [r for r in pr_items if r["source_type"] == "scene_prop"]
        assert len(bg_rows) == 1 and len(pr_rows) == 1, (bg_items, pr_items)
        assert "街角咖啡馆场景" in bg_rows[0]["label"] and "主背景层" in bg_rows[0]["label"]
        assert "背景" in bg_rows[0]["label"]
        assert "街角咖啡馆场景" in pr_rows[0]["label"] and "蓝色方块道具" in pr_rows[0]["label"]
        assert "道具" in pr_rows[0]["label"]
        assert bg_rows[0]["ref_role"] == "background_image" and pr_rows[0]["ref_role"] == "prop_image"

        # 被引用时删除登记返回 409 ASSET_IN_USE
        del_bg = client.delete(f"/api/v1/projects/{pid}/assets/{bg_id}")
        assert del_bg.status_code == 409 and del_bg.json()["error"]["code"] == "ASSET_IN_USE"
        del_pr = client.delete(f"/api/v1/projects/{pid}/assets/{pr_id}")
        assert del_pr.status_code == 409 and del_pr.json()["error"]["code"] == "ASSET_IN_USE"

        # 删除场景释放引用；随后移除资产登记不物理删除磁盘不可变文件
        ds = client.delete(f"/api/v1/projects/{pid}/scenes/{sid}")
        assert ds.status_code == 200, ds.text
        rel_bg = bg["versions"][0]["relative_path"] if "versions" in bg else None
        if rel_bg is None:
            vr = client.get(f"/api/v1/projects/{pid}/assets/{bg_id}/versions")
            # 场景已删仍可查版本
            rel_bg = vr.json()["items"][0]["relative_path"]
        disk_before = (proj_dir / rel_bg).resolve()
        rm = client.delete(f"/api/v1/projects/{pid}/assets/{bg_id}")
        assert rm.status_code == 200, rm.text
        assert disk_before.is_file(), f"移除登记后磁盘文件必须保留：{disk_before}"
        rm_pr = client.delete(f"/api/v1/projects/{pid}/assets/{pr_id}")
        assert rm_pr.status_code == 200, rm_pr.text
    finally:
        _close(client)


def test_e5_delete_scene_quarantines_both_scene_and_timeline_json_and_cleans_db(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "e5_sup")
    try:
        aid = _upload_img(client, pid, "bg_e5.png", (50, 60, 70))["asset_id"]
        nid = new_id("sno")
        rc = client.post(
            f"/api/v1/projects/{pid}/scenes",
            json={"name": "隔离验证场景", "command_id": new_id("cmd"), "nodes": [_node(nid, "prop_image", aid=aid, arev=1)]},
        )
        assert rc.status_code == 200, rc.text
        sid = rc.json()["scene"]["id"]
        # 先保存场景 r2 使节点引用落表，再保存时间轴 r1
        sget = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()
        sc = sget.get("scene") or sget
        ssave = client.post(
            f"/api/v1/projects/{pid}/scenes/{sid}/save",
            json={
                "base_revision": sc["revision"], "command_id": new_id("cmd"), "name": sc["name"],
                "description": sc.get("description", ""), "width": sc["width"], "height": sc["height"],
                "background_color": sc["background_color"], "camera": sc["camera"], "nodes": sc["nodes"],
            },
        )
        assert ssave.status_code == 200, ssave.text
        ts_save = client.put(
            f"/api/v1/projects/{pid}/scenes/{sid}/timeline",
            json={"base_revision": 0, "command_id": new_id("cmd"), "duration_us": 2_000_000, "events": []},
        )
        assert ts_save.status_code == 200, ts_save.text

        sc_rel = ssnap.scene_snapshot_relative_path(sid)
        tl_rel = ssnap.scene_timeline_snapshot_relative_path(sid)
        sc_file, tl_file = proj_dir / sc_rel, proj_dir / tl_rel
        assert sc_file.is_file() and tl_file.is_file()
        sc_snap_rev = json.loads(sc_file.read_text(encoding="utf-8"))["_snapshot"]["revision"]
        tl_snap_rev = json.loads(tl_file.read_text(encoding="utf-8"))["_snapshot"]["revision"]

        ds = client.delete(f"/api/v1/projects/{pid}/scenes/{sid}")
        assert ds.status_code == 200, ds.text
        assert not sc_file.exists() and not tl_file.exists(), "原位置 JSON 必须移走，不得在 scenes/ 残留"

        q_dir = proj_dir / "backups" / "orphan_quarantine"
        assert q_dir.is_dir()
        q_files = [p for p in q_dir.rglob("*.json") if sc_file.name in p.name or tl_file.name in p.name or sid in p.name]
        # 兼容隔离目录按原名或重命名落盘：同时按内容 _snapshot.object_id 匹配
        matched_sc = matched_tl = False
        for p in q_files:
            data = json.loads(p.read_text(encoding="utf-8"))  # 内容仍可读取且为合法 JSON
            hdr = data.get("_snapshot", {})
            if hdr.get("object_type") == "scene" and hdr.get("object_id") == sid:
                assert hdr.get("revision") == sc_snap_rev
                matched_sc = True
            if hdr.get("object_type") == "scene_timeline" and hdr.get("object_id") == sid:
                assert hdr.get("revision") == tl_snap_rev
                matched_tl = True
        assert matched_sc and matched_tl, [p.name for p in q_files]

        import sqlite3
        from app.db.connection import DB_FILENAME
        with sqlite3.connect(proj_dir / DB_FILENAME) as conn:
            assert conn.execute("SELECT COUNT(*) FROM scenes WHERE scene_id=?", (sid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM scene_nodes WHERE scene_id=?", (sid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM scene_timelines WHERE scene_id=?", (sid,)).fetchone()[0] == 0
            assert conn.execute(
                "SELECT COUNT(*) FROM json_snapshots WHERE (object_type='scene' OR object_type='scene_timeline') AND object_id=?",
                (sid,),
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT COUNT(*) FROM asset_references WHERE (source_type='scene_background' OR source_type='scene_prop') AND source_id=?",
                (nid,),
            ).fetchone()[0] == 0
    finally:
        _close(client)


def test_h1_camera_shake_seed_determinism_canonical_sha256_and_purity() -> None:
    root = Path(__file__).resolve().parents[2]
    vecs = json.loads((root / "contracts" / "vectors" / "timeline_eval_vectors.json").read_text(encoding="utf-8"))["vectors"]
    shake_v = [v for v in vecs if "shake" in v["name"]][0]
    ev_ta = TypeAdapter(TimelineEventEntity)
    events = [ev_ta.validate_python(e) for e in shake_v["events"]]
    nodes = [SceneNode.model_validate(n) for n in shake_v["nodes"]]
    cam = CameraState.model_validate(shake_v["camera"])
    kw = dict(time_us=shake_v["time_us"], fps_num=shake_v["fps_num"], fps_den=shake_v["fps_den"], seed=shake_v.get("seed", 0))
    if shake_v.get("frame_index") is not None:
        kw["frame_index"] = shake_v["frame_index"]

    def canon(r) -> str:
        return json.dumps(r.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    import hashlib
    before_inputs = json.dumps([e.model_dump(mode="json") for e in events], sort_keys=True)
    r1, r2 = evaluate_timeline_at(events, nodes, cam, **kw), evaluate_timeline_at(events, nodes, cam, **kw)
    h1 = hashlib.sha256(canon(r1).encode("utf-8")).hexdigest()
    h2 = hashlib.sha256(canon(r2).encode("utf-8")).hexdigest()
    assert h1 == h2
    assert before_inputs == json.dumps([e.model_dump(mode="json") for e in events], sort_keys=True)
    kw_diff = dict(kw, seed=int(kw["seed"]) + 99991)
    r3 = evaluate_timeline_at(events, nodes, cam, **kw_diff)
    assert canon(r1) != canon(r3), "camera_shake 不同 seed 必须产生不同偏移输出"


def test_d4_scene_referenced_image_moved_or_tampered_integrity_report(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "d4_sup")
    try:
        bg = _upload_img(client, pid, "bg_integrity.png", (80, 90, 100))
        aid = bg["asset_id"]
        rel_path = client.get(f"/api/v1/projects/{pid}/assets/{aid}/versions").json()["items"][0]["relative_path"]
        p = proj_dir / rel_path
        orig_bytes = p.read_bytes()
        nid = new_id("sno")
        rc = client.post(
            f"/api/v1/projects/{pid}/scenes",
            json={"name": "完整性场景", "command_id": new_id("cmd"), "nodes": [_node(nid, "background_image", aid=aid, arev=1)]},
        )
        assert rc.status_code == 200, rc.text

        # 移走场景引用图片 -> missing_file 指向该 asset_id
        moved = p.with_suffix(".moved_bak")
        p.replace(moved)
        try:
            rep1 = client.get(f"/api/v1/projects/{pid}/assets/integrity").json()
            kinds1 = {i["asset_id"]: i["issue_kind"] for i in rep1["issues"]}
            assert kinds1.get(aid) == "missing_file", rep1
        finally:
            moved.replace(p)

        # 篡改场景引用图片字节（同尺寸有效 PNG 但颜色不同导致哈希改变）-> sha256_mismatch
        p.write_bytes(_img_bytes(120, 80, (1, 2, 3)))
        try:
            rep2 = client.get(f"/api/v1/projects/{pid}/assets/integrity").json()
            kinds2 = {i["asset_id"]: i["issue_kind"] for i in rep2["issues"]}
            assert kinds2.get(aid) == "sha256_mismatch", rep2
        finally:
            p.write_bytes(orig_bytes)
        rep3 = client.get(f"/api/v1/projects/{pid}/assets/integrity").json()
        assert rep3["issue_count"] == 0
    finally:
        _close(client)


def test_i1_multilod_scene_full_backup_restore_exact_five_tables_and_ghost_quarantine(tmp_path: Path) -> None:
    import sqlite3
    from app.db.connection import DB_FILENAME
    from test_stage3_motion import _ap_ev, _char_node, _create_char_with_2parts, _img_node, _save_tl_body, _tl_ev

    client, proj_dir, pid = _open_client(tmp_path, "i1_ml")
    try:
        a_bg = _upload_img(client, pid, "ml_bg.png", (11, 22, 33))
        a_p1 = _upload_img(client, pid, "ml_p1.png", (44, 55, 66))
        a_b2 = _upload_img(client, pid, "ml_b2.png", (77, 88, 99))
        ch_lod0 = _create_char_with_2parts(client, pid, a_p1["asset_id"], a_b2["asset_id"])
        # derive-lod 需要角色已保存 r2 状态（derive-lod 自服务端已提交角色派生）
        ch_get = client.get(f"/api/v1/projects/{pid}/characters/{ch_lod0['id']}").json()
        cs = ch_get.get("character") or ch_get
        lod0_id = cs["id"]
        fam = cs["family_id"]
        dl = client.post(f"/api/v1/projects/{pid}/characters/{lod0_id}/derive-lod", json={"name": "低模LOD1", "lod_label": "lod1"})
        assert dl.status_code == 200, dl.text
        lod1 = dl.json()["character"]
        lod1_id = lod1["id"]
        assert lod1["family_id"] == fam and lod1_id != lod0_id

        # 表情映射 r1（引用部件覆盖旋转）
        comp0_id = cs["components"][0]["component_id"]
        em_body = {
            "base_revision": 0, "command_id": new_id("cmd"),
            "expressions": [{"expression": "happy", "overrides": [{"component_id": comp0_id, "override_rotation": 12}]}],
        }
        rem = client.put(f"/api/v1/projects/{pid}/characters/{lod0_id}/expression-map", json=em_body)
        assert rem.status_code == 200, rem.text

        # 自定义动作模板
        cap = client.post(
            f"/api/v1/projects/{pid}/action-presets",
            json={"name": "自定义推镜模板", "description": "I1验收", "duration_us": 1_000_000, "events": [_ap_ev("camera")], "command_id": new_id("cmd")},
        )
        assert cap.status_code == 200, cap.text
        ap_body = cap.json()
        action_id = (ap_body.get("preset") or ap_body.get("action") or ap_body)["action_id"]

        n_bg = _img_node(new_id("sno"), "background_image", a_bg["asset_id"], 1, "主背景")
        n_prop = _img_node(new_id("sno"), "prop_image", a_p1["asset_id"], 1, "前景道具")
        n_lod0 = _char_node(new_id("sno"), lod0_id, "normal")
        n_lod1 = _char_node(new_id("sno"), lod1_id, "happy")
        sc = client.post(
            f"/api/v1/projects/{pid}/scenes",
            json={"name": "多LOD场景", "command_id": new_id("cmd"), "nodes": [n_bg, n_prop, n_lod0, n_lod1]},
        ).json()["scene"]
        sid = sc["id"]
        evs = [
            _tl_ev("motion", n_lod0["node_id"], start_us=0, dur_us=600_000, channel="position"),
            _tl_ev("motion", n_lod1["node_id"], start_frame=30, dur_frames=20, channel="rotation"),
            _tl_ev("expression", n_lod0["node_id"], start_us=700_000, dur_us=400_000),
            _tl_ev("camera", "scene_camera", start_us=0, dur_us=800_000),
        ]
        stl = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, new_id("cmd"), evs))
        assert stl.status_code == 200, stl.text

        def snap_db() -> dict[str, list[tuple]]:
            tables = ["scenes", "scene_nodes", "scene_timelines", "character_expression_maps", "action_presets", "asset_references"]
            with sqlite3.connect(proj_dir / DB_FILENAME) as conn:
                out = {}
                for t in tables:
                    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()]
                    rows = [tuple(r) for r in conn.execute(f"SELECT * FROM {t}").fetchall()]
                    # 排除时间戳非业务字段？备份恢复应完整保留全部字段——按排序后的全行元组比较
                    out[t] = sorted(rows, key=repr)
                return out

        db_before = snap_db()
        bk = client.post("/api/v1/projects/backup")
        assert bk.status_code == 200, bk.text
        bid = bk.json()["backup_id"]

        # 备份后破坏数据：删 LOD1 实例并确认清理事件、改时间轴、覆盖表情映射 r2、删自定义模板、新建幽灵场景与幽灵时间轴
        sc_now = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()
        sc_data = sc_now.get("scene") or sc_now
        nodes_after = [n for n in sc_data["nodes"] if n["node_id"] != n_lod1["node_id"]]
        rmod = client.post(
            f"/api/v1/projects/{pid}/scenes/{sid}/save",
            json={
                "base_revision": sc_data["revision"], "command_id": new_id("cmd"), "name": sc_data["name"],
                "description": sc_data.get("description", ""), "width": sc_data["width"], "height": sc_data["height"],
                "background_color": sc_data["background_color"], "camera": sc_data["camera"],
                "nodes": nodes_after, "remove_orphan_timeline_events": True,
            },
        )
        assert rmod.status_code == 200, rmod.text
        tl_now = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
        tl_data = tl_now.get("timeline") or tl_now
        utl = client.put(
            f"/api/v1/projects/{pid}/scenes/{sid}/timeline",
            json={"base_revision": tl_data["revision"], "command_id": new_id("cmd"), "duration_us": 5_000_000, "events": tl_data["events"]},
        )
        assert utl.status_code == 200, utl.text
        rem2 = client.put(
            f"/api/v1/projects/{pid}/characters/{lod0_id}/expression-map",
            json={"base_revision": 1, "command_id": new_id("cmd"), "expressions": [{"expression": "sad", "overrides": [{"component_id": comp0_id, "override_y": -33}]}]},
        )
        assert rem2.status_code == 200, rem2.text
        assert client.delete(f"/api/v1/projects/{pid}/action-presets/{action_id}").status_code == 200
        s_new = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "备份后幽灵场景", "command_id": new_id("cmd"), "nodes": []}).json()["scene"]
        snew_id = s_new["id"]
        assert client.put(
            f"/api/v1/projects/{pid}/scenes/{snew_id}/timeline",
            json={"base_revision": 0, "command_id": new_id("cmd"), "duration_us": 1_000_000, "events": []},
        ).status_code == 200
        assert (proj_dir / f"scenes/{snew_id}.json").is_file() and (proj_dir / f"scenes/{snew_id}.timeline.json").is_file()
        assert snap_db() != db_before

        rr = client.post("/api/v1/projects/restore", json={"backup_id": bid, "confirm": True})
        assert rr.status_code == 200, rr.text

        # 1) 五张新表与 asset_references 全行精确回到备份态
        db_after = snap_db()
        for t in db_before:
            assert db_after[t] == db_before[t], f"恢复后表 {t} 未精确回到备份态"

        # 2) pre_restore 保护备份存在
        bks = client.get("/api/v1/projects/backups").json()
        b_items = bks.get("items") or bks.get("backups") or (bks if isinstance(bks, list) else [])
        assert any(str(x.get("kind") or x.get("backup_kind") or "") == "pre_restore" for x in b_items), bks

        # 3) 项目/角色/场景/时间轴全部软件 JSON 与 DB 一致
        proj_json = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
        with sqlite3.connect(proj_dir / DB_FILENAME) as conn:
            proj_rev_db = conn.execute("SELECT revision FROM project_meta LIMIT 1").fetchone()[0]
        assert proj_json["_snapshot"]["revision"] == proj_rev_db
        for cid in (lod0_id, lod1_id):
            cj = json.loads((proj_dir / f"characters/{cid}.json").read_text(encoding="utf-8"))
            with sqlite3.connect(proj_dir / DB_FILENAME) as conn:
                crev = conn.execute("SELECT revision FROM characters WHERE character_id=?", (cid,)).fetchone()[0]
            assert cj["_snapshot"]["revision"] == crev
        for srow in db_after["scenes"]:
            s_id = srow[0]
            sj = json.loads((proj_dir / f"scenes/{s_id}.json").read_text(encoding="utf-8"))
            with sqlite3.connect(proj_dir / DB_FILENAME) as conn:
                srev = conn.execute("SELECT revision FROM scenes WHERE scene_id=?", (s_id,)).fetchone()[0]
            assert sj["_snapshot"]["revision"] == srev
            for tlrow in db_after["scene_timelines"]:
                if tlrow[0] == s_id:
                    tj = json.loads((proj_dir / f"scenes/{s_id}.timeline.json").read_text(encoding="utf-8"))
                    # scene_timelines 列顺序：(scene_id, duration_us, events_json, revision, updated_at)
                    assert tj["_snapshot"]["revision"] == tlrow[3]

        # 4) 备份后新建场景与时间轴 JSON 不在 scenes/ 残留（幽灵已隔离移走且内容保留可读）
        assert not (proj_dir / f"scenes/{snew_id}.json").exists()
        assert not (proj_dir / f"scenes/{snew_id}.timeline.json").exists()
        q_dir = proj_dir / "backups" / "orphan_quarantine"
        assert q_dir.is_dir()
        q_txt = "\n".join(p.read_text(encoding="utf-8") for p in q_dir.rglob("*.json"))
        assert snew_id in q_txt, "备份后新建场景的 JSON 应移入隔离目录保留可读副本"
    finally:
        _close(client)


def test_c1_non_default_1280x720_project_default_scene_dims_and_field_guards(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "c1_720p")
    try:
        cur = client.get("/api/v1/projects/current").json()["project"]
        settings = dict(cur["settings"])
        settings["width"] = 1280
        settings["height"] = 720
        sv = client.put(
            "/api/v1/projects/current",
            json={"base_revision": cur["revision"], "command_id": new_id("cmd"), "settings": settings},
        )
        assert sv.status_code == 200, sv.text

        # 不传 width/height：默认严格继承 1280x720 项目尺寸
        r1 = client.post("/api/v1/projects/" + pid + "/scenes", json={"name": "720p默认场景", "command_id": new_id("cmd")})
        assert r1.status_code == 200, r1.text
        s1 = r1.json()["scene"]
        assert s1["width"] == 1280 and s1["height"] == 720, s1
        assert s1["revision"] == 1

        # 显式正偶数尺寸允许；奇数宽/高与非正尺寸拒绝且零新增行
        r2 = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "显式尺寸", "width": 1920, "height": 1080, "command_id": new_id("cmd")})
        assert r2.status_code == 200 and r2.json()["scene"]["width"] == 1920
        for bad in ({"width": 1279}, {"height": 721}, {"width": 0}, {"height": -10}):
            rb = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "坏尺寸", "command_id": new_id("cmd"), **bad})
            assert rb.status_code in (400, 422), (bad, rb.text)

        # 跨字段非法节点（角色实例带图片字段、图片节点带 character_id）422 且零写库
        aid = _upload_img(client, pid, "c1_body.png", (30, 40, 50))["asset_id"]
        ch = _create_char(client, pid, aid, name="c1角色")
        bad_node1 = _node(new_id("sno"), "character_instance", char_id=ch["id"])
        bad_node1["asset_id"] = aid
        bad_node1["asset_revision"] = 1
        bad_node2 = _node(new_id("sno"), "prop_image", aid=aid, arev=1)
        bad_node2["character_id"] = ch["id"]
        for bn in (bad_node1, bad_node2):
            rbn = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "坏节点", "command_id": new_id("cmd"), "nodes": [bn]})
            assert rbn.status_code == 422, (rbn.status_code, rbn.text)
        rlist = client.get(f"/api/v1/projects/{pid}/scenes")
        items = rlist.json().get("items") or rlist.json().get("scenes") or []
        assert len(items) == 2, items
    finally:
        _close(client)


def test_e6_character_in_use_keeps_character_components_em_map_and_json_unchanged(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "e6_sup")
    try:
        aid = _upload_img(client, pid, "e6_face.png", (70, 80, 90))["asset_id"]
        ch = _create_char(client, pid, aid, name="受保护角色")
        cid = ch["id"]
        comp_id = ch["components"][0]["component_id"]

        # 保存表情映射 r1 与含该角色实例的场景
        em = client.put(f"/api/v1/projects/{pid}/characters/{cid}/expression-map", json={
            "base_revision": 0, "command_id": new_id("cmd"),
            "expressions": [{"expression": "happy", "overrides": [{"component_id": comp_id, "override_x": 7}]}],
        })
        assert em.status_code == 200 and em.json()["revision"] == 1, em.text
        nd = _node(new_id("sno"), "character_instance", char_id=cid, base_expression="happy")
        sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "保护场景", "command_id": new_id("cmd"), "nodes": [nd]})
        assert sc.status_code == 200, sc.text
        sid = sc.json()["scene"]["id"]

        before_char = client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()
        before_em = client.get(f"/api/v1/projects/{pid}/characters/{cid}/expression-map").json()
        char_json_path = proj_dir / f"characters/{cid}.json"
        before_bytes = char_json_path.read_bytes()

        # 两次删除均被 409 CHARACTER_IN_USE 拦截
        for attempt in range(2):
            d = client.delete(f"/api/v1/projects/{pid}/characters/{cid}")
            assert d.status_code == 409 and d.json()["error"]["code"] == "CHARACTER_IN_USE", d.text
            det_str = json.dumps(d.json()["error"]["details"], ensure_ascii=False)
            assert sid in det_str and "保护场景" in det_str

        assert client.get(f"/api/v1/projects/{pid}/characters/{cid}").json() == before_char
        assert client.get(f"/api/v1/projects/{pid}/characters/{cid}/expression-map").json() == before_em
        assert char_json_path.read_bytes() == before_bytes
    finally:
        _close(client)
