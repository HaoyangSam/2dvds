"""阶段 3-T2 场景定义后端全链路测试（HTTP、SQLite、JSON 快照对账、版本钉住、引用保护、备份恢复与另存为）。"""
from __future__ import annotations

import io
import json
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import AppConfig
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.main import create_app
from app.schemas.base import new_id
from app.services import scene_snapshot_service as ssnap


def _img_bytes(w: int, h: int, color: tuple[int, int, int]) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, format="PNG")
    return b.getvalue()


def _open_client(tmp_path: Path, name: str = "scene_p") -> tuple[TestClient, Path, str]:
    cfg = AppConfig(dvds_home=str(tmp_path / f"home_{name}"), enable_file_logging=False)
    client = TestClient(create_app(cfg))
    client.__enter__()
    proj_dir = tmp_path / name
    r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": f"场景项目_{name}"})
    assert r.status_code == 200, r.text
    return client, proj_dir, r.json()["project"]["id"]


def _close(client: TestClient) -> None:
    try:
        client.post("/api/v1/projects/close")
    finally:
        client.__exit__(None, None, None)


def _reopen(client: TestClient, proj_dir: Path) -> dict:
    c = client.post("/api/v1/projects/close")
    assert c.status_code in (200, 409), c.text
    r = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
    assert r.status_code == 200, r.text
    return r.json()


def _upload_img(client: TestClient, pid: str, name: str, color: tuple[int, int, int], size: tuple[int, int] = (120, 80)) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": (name, _img_bytes(size[0], size[1], color))})
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _create_char(client: TestClient, pid: str, aid: str, name: str = "主角") -> dict:
    comp = {
        "component_id": new_id("cmp"),
        "part_type": "body",
        "name": "身体",
        "parent_component_id": None,
        "asset_id": aid,
        "asset_revision": 1,
        "geometry": {"base_width": 100, "base_height": 80},
        "transform": {"x": 50, "y": 60, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True, "locked": False},
        "opacity": 1.0,
    }
    r = client.post(f"/api/v1/projects/{pid}/characters", json={"name": name, "components": [comp]})
    assert r.status_code == 200, r.text
    return r.json()["character"]


def _node(
    nid: str,
    kind: str,
    *,
    name: str = "节点",
    parent: str | None = None,
    aid: str | None = None,
    arev: int | None = None,
    char_id: str | None = None,
    x: float = 100.0,
    y: float = 80.0,
    sx: float = 1.0,
    rotation: float = 0.0,
    layer_order: int = 0,
    base_w: float = 100.0,
    base_h: float = 60.0,
    base_expression: str = "normal",
) -> dict:
    return {
        "node_id": nid,
        "node_kind": kind,
        "name": name,
        "parent_node_id": parent,
        "asset_id": aid,
        "asset_revision": arev,
        "character_id": char_id,
        "base_expression": base_expression,
        "geometry": {"base_width": base_w, "base_height": base_h},
        "transform": {"x": x, "y": y, "scale_x": sx, "scale_y": sx, "rotation": rotation, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": layer_order, "visible": True, "locked": False},
        "opacity": 1.0,
    }


def _scene_body(rev: int, cmd: str, name: str = "第一幕", nodes: list | None = None) -> dict:
    return {
        "base_revision": rev,
        "command_id": cmd,
        "name": name,
        "description": "场景描述",
        "width": 1280,
        "height": 720,
        "background_color": {"r": 0.2, "g": 0.3, "b": 0.4, "a": 1.0},
        "camera": {"x": 10.0, "y": -5.0, "zoom": 1.25, "rotation_deg": 15.0},
        "nodes": nodes or [],
    }


def _motion_event(ev_id: str | None = None, target_node_id: str = "", start_us: int = 0, end_us: int = 1_000_000) -> dict:
    return {
        "id": ev_id or new_id("evt"),
        "event_kind": "motion",
        "target_instance_id": target_node_id,
        "track_id": "track_motion_main",
        "channel": "position",
        "anchor": {"anchor_mode": "absolute"},
        "span": {"mode": "microsecond", "start_us": start_us, "duration_us": end_us - start_us},
        "easing": "linear",
        "priority": 0,
        "allow_overlap": False,
        "params": {"target_x": 300.0, "target_y": 200.0},
    }


def _seed_timeline_row(proj_dir: Path, scene_id: str, events: list[dict], revision: int = 1, duration_us: int = 2_000_000) -> None:
    db_path = proj_dir / DB_FILENAME
    from datetime import datetime, timezone

    now_str = datetime.now(timezone.utc).isoformat()
    with closing(open_connection(db_path)) as conn:
        with immediate_transaction(conn) as tx:
            tx.execute(
                "INSERT INTO scene_timelines (scene_id, duration_us, events_json, revision, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(scene_id) DO UPDATE SET events_json=excluded.events_json, revision=excluded.revision, updated_at=excluded.updated_at",
                (scene_id, duration_us, json.dumps(events, ensure_ascii=False), revision, now_str),
            )


def test_scene_crud_optimistic_lock_idempotency_and_project_revision_independence(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "crud")
    try:
        proj_rev0 = client.get("/api/v1/projects/current").json()["project"]["revision"]
        body = {
            "name": "雨夜街道",
            "description": "远景背景",
            "width": 1920,
            "height": 1080,
            "command_id": "cmd_scn_create_01",
        }
        r1 = client.post(f"/api/v1/projects/{pid}/scenes", json=body)
        assert r1.status_code == 200, r1.text
        j1 = r1.json()
        sid = j1["scene"]["id"]
        assert j1["revision"] == 1 and j1["committed"] and j1["snapshot_synced"] and not j1["idempotent_replay"]

        # 幂等重放
        r2 = client.post(f"/api/v1/projects/{pid}/scenes", json=body)
        assert r2.status_code == 200 and r2.json()["idempotent_replay"] is True and r2.json()["scene"]["id"] == sid
        assert client.get(f"/api/v1/projects/{pid}/scenes").json()["total"] == 1
        rconf = client.post(f"/api/v1/projects/{pid}/scenes", json={**body, "name": "另一个名字"})
        assert rconf.status_code == 409 and rconf.json()["error"]["code"] == "COMMAND_CONFLICT"

        # save base_revision=0 仅对不存在场景有效
        s2_id = new_id("scn")
        sv0 = client.post(f"/api/v1/projects/{pid}/scenes/{s2_id}/save", json=_scene_body(0, "cmd_scn_save_base0_a"))
        assert sv0.status_code == 200 and sv0.json()["revision"] == 1
        sv0_again = client.post(f"/api/v1/projects/{pid}/scenes/{s2_id}/save", json=_scene_body(0, "cmd_scn_save_base0_b"))
        assert sv0_again.status_code == 409 and sv0_again.json()["error"]["code"] == "REVISION_CONFLICT"

        # 嵌套字段往返精确 + 过期乐观锁
        n_bg = _node(new_id("sno"), "background_image", name="底图", aid=_upload_img(client, pid, "bg.png", (10, 20, 30))["asset_id"], arev=1, x=640, y=360, rotation=12.5, layer_order=-1)
        sv1 = client.post(f"/api/v1/projects/{pid}/scenes/{s2_id}/save", json=_scene_body(1, "cmd_scn_save_rev1_a", nodes=[n_bg]))
        assert sv1.status_code == 200 and sv1.json()["revision"] == 2
        got = client.get(f"/api/v1/projects/{pid}/scenes/{s2_id}").json()
        assert got["camera"]["rotation_deg"] == 15.0 and got["nodes"][0]["transform"]["rotation"] == 12.5 and got["nodes"][0]["layer"]["layer_order"] == -1
        stale = client.post(f"/api/v1/projects/{pid}/scenes/{s2_id}/save", json=_scene_body(1, "cmd_scn_save_stale1"))
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
        det = {d["key"]: d["value"] for d in stale.json()["error"]["details"]}
        assert "current_revision" in det and det["current_revision"] == "2"

        # 奇数宽高与自环拒绝
        odd = _scene_body(2, "cmd_scn_odd_width")
        odd["width"] = 1281
        assert client.post(f"/api/v1/projects/{pid}/scenes/{s2_id}/save", json=odd).status_code == 422
        n_self = _node(n_bg["node_id"], "prop_image", aid=n_bg["asset_id"], arev=1, parent=n_bg["node_id"])
        bad_cyc = client.post(f"/api/v1/projects/{pid}/scenes/{s2_id}/save", json=_scene_body(2, "cmd_scn_self_cycle", nodes=[n_self]))
        assert bad_cyc.status_code in (400, 422)

        # 删除后 JSON 进隔离区
        p_json = proj_dir / "scenes" / f"{s2_id}.json"
        assert p_json.is_file()
        dl = client.delete(f"/api/v1/projects/{pid}/scenes/{s2_id}")
        assert dl.status_code == 200 and dl.json()["deleted"] and len(dl.json()["quarantined_files"]) == 1
        assert not p_json.exists() and client.get(f"/api/v1/projects/{pid}/scenes/{s2_id}").status_code == 404

        # 场景增删改不修改项目主 revision
        assert client.get("/api/v1/projects/current").json()["project"]["revision"] == proj_rev0
    finally:
        _close(client)


def test_scene_snapshot_consistency_reconcile_quarantine_and_user_json_untouched(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "snap")
    try:
        n = _node(new_id("sno"), "prop_image", name="箱子", aid=_upload_img(client, pid, "box.png", (99, 10, 10))["asset_id"], arev=1)
        sv = client.post(f"/api/v1/projects/{pid}/scenes", json={
            "name": "快照测试", "command_id": "cmd_snap_create_01", "nodes": [n]
        }).json()["scene"]
        sid = sv["id"]
        p_json = proj_dir / "scenes" / f"{sid}.json"
        raw = json.loads(p_json.read_text(encoding="utf-8"))
        assert raw["_snapshot"]["object_type"] == "scene" and raw["_snapshot"]["object_id"] == sid and raw["_snapshot"]["revision"] == 1
        assert len(raw["_snapshot"]["content_sha256"]) == 64
        st = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/snapshot-status").json()
        assert st["status"] == "synced" and st["db_revision"] == st["snapshot_revision"] == st["file_revision"] == 1

        # 用户自己的 JSON 和其他 object_type 的快照不能被误隔离
        user_json = proj_dir / "scenes" / "my_custom_notes.json"
        user_json.write_text('{"hello": "user", "note": [1, 2, 3]}', encoding="utf-8")
        other_json = proj_dir / "scenes" / "other_tool.json"
        other_json.write_text('{"_snapshot": {"object_type": "custom_doc", "object_id": "x"}, "data": {}}', encoding="utf-8")

        # 损坏 JSON → 重开项目从 SQLite 重建
        p_json.write_text("{corrupted json!!!", encoding="utf-8")
        # 伪造一个 DB 中已不存在场景的软件快照
        ghost_id = new_id("scn")
        ghost_json = proj_dir / "scenes" / f"{ghost_id}.json"
        ghost_json.write_text(json.dumps({
            "_snapshot": {"object_type": "scene", "object_id": ghost_id, "schema_version": 1, "revision": 1, "content_sha256": "0" * 64},
            "data": {"id": ghost_id},
        }), encoding="utf-8")

        ob = _reopen(client, proj_dir)
        assert ob["scene_snapshots_repaired"] >= 1
        assert p_json.is_file() and json.loads(p_json.read_text(encoding="utf-8"))["data"]["name"] == "快照测试"
        assert not ghost_json.exists(), "DB 不存在的场景快照应被移入隔离区"
        assert list((proj_dir / "backups" / "orphan_quarantine").glob(f"{ghost_id}.json.*.quarantined.json"))
        assert user_json.read_text(encoding="utf-8") == '{"hello": "user", "note": [1, 2, 3]}'
        assert other_json.exists(), "非 scene/scene_timeline 类型的快照不应被软件隔离"
        st2 = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/snapshot-status").json()
        assert st2["status"] == "synced" and st2["file_revision"] == 1
    finally:
        _close(client)


def test_scene_snapshot_write_failure_nonblocking_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "snapfail")
    try:
        r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "故障场景", "command_id": "cmd_snapfail_001"})
        sid = r.json()["scene"]["id"]

        def _boom(*args, **kwargs):
            raise OSError("simulated disk full for scene snapshot")

        monkeypatch.setattr(ssnap, "write_json_atomic", _boom)
        sv = client.post(
            f"/api/v1/projects/{pid}/scenes/{sid}/save",
            json=_scene_body(1, "cmd_snapfail_save1"),
        )
        assert sv.status_code == 200 and sv.json()["committed"] is True and sv.json()["snapshot_synced"] is False
        assert any(w["code"] == "SNAPSHOT_EXPORT_FAILED" for w in sv.json()["warnings"])
        assert sv.json()["revision"] == 2
        st = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/snapshot-status").json()
        assert st["status"] == "export_failed" and st["last_error"]

        monkeypatch.undo()
        rt = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/snapshot-retry")
        assert rt.status_code == 200 and rt.json()["snapshot_synced"] is True and rt.json()["revision"] == 2
        st2 = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/snapshot-status").json()
        assert st2["status"] == "synced" and st2["file_revision"] == st2["db_revision"] == 2
    finally:
        _close(client)


def test_scene_asset_version_pinning_references_and_integrity(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "pin")
    try:
        a = _upload_img(client, pid, "bg.png", (200, 30, 30), (200, 100))
        aid = a["asset_id"]
        rp = client.post(f"/api/v1/projects/{pid}/assets/{aid}/replace", files={"file": ("bg_v2.png", _img_bytes(300, 150, (30, 200, 30)))}, data={"expected_asset_revision": "1"})
        assert rp.status_code == 200 and rp.json()["new_revision"] == 2, rp.text

        n1 = _node(new_id("sno"), "background_image", name="旧背景钉v1", aid=aid, arev=1, base_w=200, base_h=100)
        n2 = _node(new_id("sno"), "prop_image", name="新道具钉v2", aid=aid, arev=2, base_w=300, base_h=150)
        r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "钉版本场景", "command_id": "cmd_pin_create_01", "nodes": [n1, n2]})
        assert r.status_code == 200, r.text
        sid = r.json()["scene"]["id"]
        got = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()
        revs = sorted((nd["node_kind"], nd["asset_revision"], nd["geometry"]["base_width"]) for nd in got["nodes"])
        assert revs == [("background_image", 1, 200.0), ("prop_image", 2, 300.0)]

        refs = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()["references"]
        stypes = {x["source_type"] for x in refs}
        assert "scene_background" in stypes and "scene_prop" in stypes, refs
        labels = " | ".join(x["label"] for x in refs)
        assert "钉版本场景" in labels and "旧背景钉v1" in labels and "新道具钉v2" in labels

        inuse = client.delete(f"/api/v1/projects/{pid}/assets/{aid}")
        assert inuse.status_code == 409 and inuse.json()["error"]["code"] == "ASSET_IN_USE"

        integ = client.get(f"/api/v1/projects/{pid}/assets/integrity").json()
        assert integ["checked_count"] >= 2 and integ["issue_count"] == 0

        # 解绑背景后再解绑道具 → 无引用后可移除登记（文件仍不物理删除）
        sv1 = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/save", json=_scene_body(1, "cmd_pin_save_onlybg", nodes=[n1])).json()
        assert sv1["committed"] is True
        assert client.delete(f"/api/v1/projects/{pid}/assets/{aid}").status_code == 409
        sv2 = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/save", json=_scene_body(2, "cmd_pin_save_empty", nodes=[]))
        assert sv2.status_code == 200
        de = client.delete(f"/api/v1/projects/{pid}/assets/{aid}")
        assert de.status_code == 200, de.text
    finally:
        _close(client)


def test_character_delete_guarded_by_scene_instance_reference(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "chguard")
    try:
        aid = _upload_img(client, pid, "body.png", (10, 120, 200))["asset_id"]
        ch = _create_char(client, pid, aid, name="守卫角色")
        nid = new_id("sno")
        nd = _node(nid, "character_instance", name="主角实例A", char_id=ch["id"], base_expression="happy")
        r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "引用角色的场景", "command_id": "cmd_chguard_sc1", "nodes": [nd]})
        assert r.status_code == 200, r.text
        sid = r.json()["scene"]["id"]

        # 第二个场景也引用同一角色 → 清单须列出全部引用场景
        sid2 = client.post(f"/api/v1/projects/{pid}/scenes", json={
            "name": "第二引用场景", "command_id": "cmd_chguard_sc2", "nodes": [_node(new_id("sno"), "character_instance", name="主角实例B", char_id=ch["id"])]
        }).json()["scene"]["id"]

        d1 = client.delete(f"/api/v1/projects/{pid}/characters/{ch['id']}")
        assert d1.status_code == 409 and d1.json()["error"]["code"] == "CHARACTER_IN_USE"
        msg_and_det = d1.json()["error"]["message"] + json.dumps(d1.json()["error"]["details"], ensure_ascii=False)
        assert "引用角色的场景" in msg_and_det and "第二引用场景" in msg_and_det and sid in msg_and_det and sid2 in msg_and_det

        # 解绑一个场景后仍被另一场景引用
        client.post(f"/api/v1/projects/{pid}/scenes/{sid2}/save", json=_scene_body(1, "cmd_chguard_unbind2", nodes=[]))
        assert client.delete(f"/api/v1/projects/{pid}/characters/{ch['id']}").status_code == 409

        # 全部解绑后删除成功，且表情映射外键无残留
        client.post(f"/api/v1/projects/{pid}/scenes/{sid}/save", json=_scene_body(1, "cmd_chguard_unbind1", nodes=[]))
        d3 = client.delete(f"/api/v1/projects/{pid}/characters/{ch['id']}")
        assert d3.status_code == 200 and client.get(f"/api/v1/projects/{pid}/characters/{ch['id']}").status_code == 404
    finally:
        _close(client)


def test_scene_timeline_orphan_event_protection_and_explicit_removal(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "orph")
    try:
        aid = _upload_img(client, pid, "prop.png", (11, 22, 33))["asset_id"]
        n1 = _node(new_id("sno"), "prop_image", name="道具A", aid=aid, arev=1)
        n2 = _node(new_id("sno"), "prop_image", name="道具B", aid=aid, arev=1)
        r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "孤儿保护场景", "command_id": "cmd_orph_sc_001", "nodes": [n1, n2]})
        sid = r.json()["scene"]["id"]
        ev = _motion_event(new_id("evt"), n1["node_id"])
        _seed_timeline_row(proj_dir, sid, [ev])

        # 默认不自动删除引用事件 → 409 且场景与节点零变化
        sv_rej = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/save", json=_scene_body(1, "cmd_orph_rej_001", nodes=[n2]))
        assert sv_rej.status_code == 409 and sv_rej.json()["error"]["code"] == "SCENE_NODE_REFERENCED_BY_TIMELINE"
        assert sv_rej.json()["error"]["message"]
        still = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()
        assert still["revision"] == 1 and len(still["nodes"]) == 2

        # 显式确认移除 → 同场景 revision 与 timeline revision 同事务更新，JSON 同步
        sv_ok = client.post(
            f"/api/v1/projects/{pid}/scenes/{sid}/save",
            json={**_scene_body(1, "cmd_orph_ok_0001", nodes=[n2]), "remove_orphan_timeline_events": True},
        )
        assert sv_ok.status_code == 200, sv_ok.text
        j = sv_ok.json()
        assert j["scene"]["revision"] == 2 and len(j["scene"]["nodes"]) == 1
        assert j["removed_timeline_event_count"] == 1 and j["timeline_revision"] == 2 and j["snapshot_synced"]
        tl_file = proj_dir / "scenes" / f"{sid}.timeline.json"
        assert tl_file.is_file()
        tl_raw = json.loads(tl_file.read_text(encoding="utf-8"))
        assert tl_raw["_snapshot"]["object_type"] == "scene_timeline" and tl_raw["_snapshot"]["revision"] == 2 and tl_raw["data"]["events"] == []
        tst = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline/snapshot-status").json()
        assert tst["status"] == "synced" and tst["db_revision"] == 2

        # 删除整个场景后时间轴 JSON 一并隔离、scene_timelines 行清理
        d = client.delete(f"/api/v1/projects/{pid}/scenes/{sid}")
        assert d.status_code == 200 and len(d.json()["quarantined_files"]) == 2 and not tl_file.exists()
    finally:
        _close(client)


def test_scene_backup_restore_and_save_as(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "bksc")
    try:
        aid = _upload_img(client, pid, "p.png", (7, 77, 177))["asset_id"]
        n = _node(new_id("sno"), "prop_image", name="备份前道具", aid=aid, arev=1)
        s_keep = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "保留场景原名", "command_id": "cmd_bk_sc_keep1", "nodes": [n]}).json()["scene"]
        s_del = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "备份后将被删除的场景", "command_id": "cmd_bk_sc_del_01", "nodes": []}).json()["scene"]
        _seed_timeline_row(proj_dir, s_keep["id"], [_motion_event(new_id("evt"), n["node_id"], 0, 500_000)], revision=1)
        # 手动同步一次 timeline 快照以便备份时 json_snapshots 记录存在
        from app.services.project_service import ProjectService  # noqa: F401
        client.post(f"/api/v1/projects/{pid}/scenes/{s_keep['id']}/timeline/snapshot-retry")
        bk = client.post("/api/v1/projects/backup")
        assert bk.status_code == 200, bk.text
        bid = bk.json()["backup_id"]

        # 备份后修改 s_keep、删除 s_del、新建幽灵场景 s_new
        s_keep_mod = client.post(
            f"/api/v1/projects/{pid}/scenes/{s_keep['id']}/save",
            json=_scene_body(1, "cmd_bk_sc_mod_01", name="备份后修改的名字", nodes=[{**n, "name": "改名道具"}]),
        ).json()["scene"]
        assert s_keep_mod["revision"] == 2
        assert client.delete(f"/api/v1/projects/{pid}/scenes/{s_del['id']}").status_code == 200
        s_new = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "备份后才创建的幽灵场景", "command_id": "cmd_bk_sc_new_01", "nodes": []}).json()["scene"]

        rr = client.post("/api/v1/projects/restore", json={"backup_id": bid, "confirm": True})
        assert rr.status_code == 200, rr.text
        keep_now = client.get(f"/api/v1/projects/{pid}/scenes/{s_keep['id']}").json()
        assert keep_now["name"] == "保留场景原名" and keep_now["revision"] == 1 and keep_now["nodes"][0]["name"] == "备份前道具"
        assert client.get(f"/api/v1/projects/{pid}/scenes/{s_del['id']}").status_code == 200
        assert client.get(f"/api/v1/projects/{pid}/scenes/{s_new['id']}").status_code == 404
        assert not (proj_dir / "scenes" / f"{s_new['id']}.json").exists(), "恢复后新建场景的 JSON 不应残留为幽灵快照"
        assert (proj_dir / "scenes" / f"{s_keep['id']}.timeline.json").is_file()

        # 另存为保留场景与快照对账
        dst = tmp_path / "scenes_copy"
        rs = client.post("/api/v1/projects/save-as", json={"new_directory": str(dst), "new_name": "场景副本项目"})
        assert rs.status_code == 200, rs.text
        assert (dst / "scenes" / f"{s_keep['id']}.json").is_file()
        assert (dst / "scenes" / f"{s_del['id']}.json").is_file()
        assert json.loads((dst / "scenes" / f"{s_keep['id']}.json").read_text(encoding="utf-8"))["data"]["name"] == "保留场景原名"
    finally:
        _close(client)


def test_scene_ir_preview_http_with_camera_and_character_instance(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "sir")
    try:
        aid = _upload_img(client, pid, "c.png", (10, 60, 90))["asset_id"]
        bg_aid = _upload_img(client, pid, "bg.png", (40, 40, 40))["asset_id"]
        ch = _create_char(client, pid, aid, name="场景主角")
        n_bg = _node(new_id("sno"), "background_image", name="背景", aid=bg_aid, arev=1, base_w=1280, base_h=720, x=640, y=360)
        n_ch = _node(new_id("sno"), "character_instance", name="角色实例", char_id=ch["id"], x=300, y=200, sx=1.5)
        r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "IR场景", "command_id": "cmd_sir_sc_001", "nodes": [n_bg, n_ch]})
        sid = r.json()["scene"]["id"]

        ir0 = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir")
        assert ir0.status_code == 200, ir0.text
        nodes0 = ir0.json()["nodes"]
        assert len(nodes0) == 3 and nodes0[0]["kind"] == "background" and len(nodes0[0]["layer_path"]) == 0

        # 草稿预览移动相机（不修改已保存场景）
        scene_doc = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()
        moved = {**scene_doc, "camera": {**scene_doc["camera"], "x": scene_doc["camera"]["x"] + 500}}
        ir1 = client.post(f"/api/v1/projects/{pid}/scenes/preview-ir", json={"scene": moved, "timeline_events": [], "time_us": 0})
        assert ir1.status_code == 200, ir1.text
        assert ir1.json()["nodes"][-1]["world_matrix"] != ir0.json()["nodes"][-1]["world_matrix"]
        assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()["camera"] == scene_doc["camera"]
    finally:
        _close(client)
