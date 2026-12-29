"""阶段 2-T3：角色装配后端全链路测试（真实 HTTP、SQLite、JSON 快照、备份恢复与旧库迁移）。"""
from __future__ import annotations

import io
import json
import shutil
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import AppConfig
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import DEFAULT_MIGRATIONS_DIR, PROJECT_MIGRATIONS_DIR, apply_migrations, LATEST_PROJECT_DB_VERSION
from app.main import create_app
from app.schemas.base import new_id
from app.schemas.geometry import GeometrySize, LayerState, Transform2D
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.persistence import OpenProjectRequest
from app.schemas.project import ProjectMediaSettings
from app.services import character_snapshot_service as csnap
from app.services.project_service import ProjectService, _upsert_settings_row
from app.services.snapshot_service import OBJECT_TYPE_PROJECT, PROJECT_SNAPSHOT_FILENAME, expected_project_content_sha, export_project_snapshot


def _img_bytes(w: int, h: int, color: tuple[int, int, int]) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, format="PNG")
    return b.getvalue()


def _open_client(tmp_path: Path, name: str = "char_p") -> tuple[TestClient, Path, str]:
    cfg = AppConfig(dvds_home=str(tmp_path / f"home_{name}"), enable_file_logging=False)
    client = TestClient(create_app(cfg))
    client.__enter__()
    proj_dir = tmp_path / name
    r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "角色测试项目"})
    assert r.status_code == 200, r.text
    return client, proj_dir, r.json()["project"]["id"]


def _close(client: TestClient) -> None:
    try:
        client.post("/api/v1/projects/close")
    finally:
        client.__exit__(None, None, None)


def _upload_img(client: TestClient, pid: str, name: str, color: tuple[int, int, int], size: tuple[int, int] = (100, 80)) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": (name, _img_bytes(size[0], size[1], color))})
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _part(cid: str, aid: str, *, name: str = "部件", part_type: str = "body", parent_id: str | None = None, layer_order: int = 0,
          anchor_x: float = 0.5, scale_x: float = 1.0, rotation: float = 0.0, x: float = 100.0, y: float = 200.0,
          asset_revision: int = 1, lock_aspect_ratio: bool = False, base_w: float = 100.0, base_h: float = 80.0) -> dict:
    return CharacterComponent(
        component_id=cid,
        part_type=part_type,
        name=name,
        parent_component_id=parent_id,
        asset_id=aid,
        asset_revision=asset_revision,
        geometry=GeometrySize(base_width=base_w, base_height=base_h),
        transform=Transform2D(x=x, y=y, scale_x=scale_x, rotation=rotation, anchor_x=anchor_x, anchor_y=0.5, lock_aspect_ratio=lock_aspect_ratio),
        layer=LayerState(layer_order=layer_order, visible=True, locked=False),
        opacity=0.95,
    ).model_dump(mode="json")


def _save_body(rev: int, cmd: str, name: str = "主角", desc: str = "", components: list | None = None) -> dict:
    return {"base_revision": rev, "command_id": cmd, "name": name, "description": desc, "view_key": "front", "components": components or []}


def _build_legacy_project(tmp_path: Path, name: str, target_ver: int, with_font_asset: bool = False) -> tuple[Path, str]:
    proj = tmp_path / name
    proj.mkdir(parents=True)
    db_path = proj / DB_FILENAME
    now_iso = datetime.now(timezone.utc).isoformat()
    pid = new_id("proj")
    if target_ver == 1:
        mig_dir = DEFAULT_MIGRATIONS_DIR
    else:
        mig_dir = tmp_path / f"migs_v{target_ver}_{name}"
        mig_dir.mkdir()
        for fname in ("0001_core.sql", "0002_assets_fonts.sql")[:target_ver]:
            shutil.copy2(PROJECT_MIGRATIONS_DIR / fname, mig_dir / fname)
    with closing(open_connection(db_path)) as conn:
        assert apply_migrations(conn, mig_dir) == target_ver
        with immediate_transaction(conn) as tx:
            tx.execute(
                "INSERT INTO project_meta (id, project_id, name, description, schema_version, revision, created_at, updated_at, last_opened_at, closed_cleanly) "
                "VALUES (1, ?, ?, '历史遗留描述', 1, 3, ?, ?, ?, 1)",
                (pid, f"旧版V{target_ver}项目", now_iso, now_iso, now_iso),
            )
            media = ProjectMediaSettings(width=1280, height=720, fps_num=30000, fps_den=1001)
            _upsert_settings_row(tx, media, None)
            tx.execute(
                "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at) "
                "VALUES (?, ?, ?, 1, 3, ?, 'synced', ?)",
                (OBJECT_TYPE_PROJECT, pid, PROJECT_SNAPSHOT_FILENAME, "", now_iso),
            )
        if with_font_asset and target_ver >= 2:
            font_aid = "asset_" + "a" * 32
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO assets (asset_id, asset_type, current_revision, sha256, byte_size, mime_type, source, tags_json, name, created_at, updated_at) "
                    "VALUES (?, 'font', 1, ?, 100, 'font/ttf', 'user_import', '[]', '已有字体资产', ?, ?)",
                    (font_aid, "0" * 64, now_iso, now_iso),
                )
        svc_tmp = ProjectService(AppConfig(dvds_home=str(tmp_path / f"cfg_{name}"), enable_file_logging=False))
        entity = svc_tmp._read_entity_locked(conn)[0]
        sha = export_project_snapshot(proj, entity)
        conn.execute("UPDATE json_snapshots SET content_sha256=? WHERE object_id=?", (sha, pid))
        conn.commit()
    return proj, pid


def test_create_save_get_ref_sync_and_revision_isolation(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "crud")
    try:
        a_body = _upload_img(client, pid, "body.png", (200, 0, 0), (120, 200))
        a_head = _upload_img(client, pid, "head.png", (0, 200, 0), (80, 80))
        b1 = _part("cmp_" + "1" * 32, a_body["asset_id"], name="躯干", base_w=120, base_h=200)
        b2 = _part("cmp_" + "2" * 32, a_head["asset_id"], name="头部", part_type="head", parent_id=b1["component_id"], anchor_x=0.3, layer_order=2)

        # 逆序提交 components，读回按 component_id 规范排序
        r = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "小红", "lod_label": "lod0", "components": [b2, b1]})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["revision"] == 1 and body["snapshot_synced"] is True and body["committed"] is True
        defn = body["character"]
        char_id = defn["id"]
        assert [c["component_id"] for c in defn["components"]] == sorted([b1["component_id"], b2["component_id"]])

        json_file = proj_dir / "characters" / f"{char_id}.json"
        assert json_file.is_file()
        env = json.loads(json_file.read_text(encoding="utf-8"))
        assert env["_snapshot"]["object_type"] == "character" and env["_snapshot"]["revision"] == 1
        assert env["_snapshot"]["content_sha256"] == csnap.expected_character_content_sha(CharacterDefinition.model_validate(defn))

        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            refs = conn.execute("SELECT * FROM asset_references WHERE source_type='character_component'").fetchall()
            assert len(refs) == 2 and all(r["ref_role"] == "component_image" for r in refs)
            assert conn.execute("SELECT status, revision FROM json_snapshots WHERE object_type='character' AND object_id=?", (char_id,)).fetchone()["status"] == "synced"
            proj_rev_before = conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0]
        assert proj_rev_before == 1

        # 素材引用面板能看到角色与部件名
        ref_api = client.get(f"/api/v1/projects/{pid}/assets/{a_head['asset_id']}/references").json()
        assert ref_api["removable"] is False
        assert "小红" in ref_api["references"][0]["label"] and "头部" in ref_api["references"][0]["label"]

        # 保存角色 rev→2（删掉头部部件后 asset_references 只剩躯干）
        save1 = client.post(
            f"/api/v1/projects/{pid}/characters/{char_id}/save",
            json=_save_body(1, "cmd_save_char_01", name="小红改", components=[b1]),
        )
        assert save1.status_code == 200 and save1.json()["revision"] == 2
        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            refs2 = conn.execute("SELECT source_id FROM asset_references WHERE source_type='character_component'").fetchall()
            assert [x[0] for x in refs2] == [b1["component_id"]]
            assert conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0] == 1

        # 保存项目设置 project revision 1→2，角色 revision 仍保持 2
        psave = client.put(f"/api/v1/projects/current", json={"base_revision": 1, "command_id": "cmd_save_proj_01", "description": "改项目描述"})
        assert psave.status_code == 200 and psave.json()["revision"] == 2
        assert client.get(f"/api/v1/projects/{pid}/characters/{char_id}").json()["revision"] == 2

        # 过期 base_revision 冲突
        stale = client.post(f"/api/v1/projects/{pid}/characters/{char_id}/save", json=_save_body(1, "cmd_stale_0001", components=[b1]))
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
        det = {d["key"]: d["value"] for d in stale.json()["error"]["details"]}
        assert det.get("current_revision") == "2"

        # 关闭再打开数据完整一致
        client.post("/api/v1/projects/close")
        ro = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
        assert ro.status_code == 200, ro.text
        opened = ro.json()
        assert opened["character_snapshots_repaired"] == 0 and opened["snapshots_repaired"] is False
        got = client.get(f"/api/v1/projects/{pid}/characters/{char_id}").json()
        assert got["name"] == "小红改" and got["revision"] == 2 and len(got["components"]) == 1
    finally:
        _close(client)


def test_command_id_idempotency_replay_and_conflict(tmp_path: Path) -> None:
    client, _p, pid = _open_client(tmp_path, "idem")
    try:
        a = _upload_img(client, pid, "a.png", (1, 2, 3))["asset_id"]
        comp = _part("cmp_" + "3" * 32, a)
        cid = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "幂等角色", "components": [comp]}).json()["character"]["id"]
        body = _save_body(1, "idem_cmd_00001", name="第一次保存", components=[comp])
        r1 = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=body)
        assert r1.status_code == 200 and r1.json()["revision"] == 2

        r2 = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=body)
        assert r2.status_code == 200 and r2.json()["idempotent_replay"] is True and r2.json()["revision"] == 2
        assert client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()["revision"] == 2

        bad = {**body, "name": "不同内容"}
        rc = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=bad)
        assert rc.status_code == 409 and rc.json()["error"]["code"] == "COMMAND_CONFLICT"
    finally:
        _close(client)


def test_asset_version_pin_upgrade_and_character_delete_cleans_refs(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "pin")
    try:
        raw1 = _img_bytes(100, 80, (255, 0, 0))
        asset = _upload_img(client, pid, "hair.png", (255, 0, 0))
        aid = asset["asset_id"]
        p1 = _part("cmp_" + "4" * 32, aid, name="前发", asset_revision=1)
        c = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "换装测试", "components": [p1]}).json()["character"]
        cid = c["id"]

        # 素材库替换为新文件 → current_revision=2，部件仍固定 v1
        raw2 = _img_bytes(140, 90, (0, 255, 0))
        rr = client.post(f"/api/v1/projects/{pid}/assets/{aid}/replace", files={"file": ("hair_v2.png", raw2)})
        assert rr.status_code == 200 and rr.json()["new_revision"] == 2
        got_c = client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()
        assert got_c["components"][0]["asset_revision"] == 1
        content_v1 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content", params={"asset_revision": 1})
        assert content_v1.content == raw1 and content_v1.content != raw2
        refs = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()["references"]
        assert len(refs) == 1 and refs[0]["target_asset_revision"] == 1 and refs[0]["component_name"] == "前发"

        # 部件显式升级到最新素材版本 asset_revision=2 后保存 → asset_references 同步到 2
        upgraded_part = {**p1, "asset_revision": 2}
        sv = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=_save_body(1, "cmd_upgrade_pin1", components=[upgraded_part]))
        assert sv.status_code == 200
        refs2 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()["references"]
        assert len(refs2) == 1 and refs2[0]["target_asset_revision"] == 2
        assert client.get(f"/api/v1/projects/{pid}/assets/{aid}/versions").json()["items"][-1]["asset_revision"] == 1

        # 删除角色：同事务清理 asset_references，角色 JSON 移入隔离区
        before_files = list((proj_dir / "characters").glob("*.json"))
        assert len(before_files) == 1
        d = client.delete(f"/api/v1/projects/{pid}/characters/{cid}")
        assert d.status_code == 200 and d.json()["deleted"] is True
        q_rel = d.json()["quarantined_snapshot"]
        assert q_rel and (proj_dir / q_rel).is_file() and q_rel.startswith("backups/orphan_quarantine/")
        assert list((proj_dir / "characters").glob("*.json")) == []
        # 删除角色后素材不再被部件引用，可移除登记（磁盘文件仍保留）
        after_refs = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()
        assert after_refs["removable"] is True and after_refs["references"] == []
    finally:
        _close(client)


def test_invalid_tree_and_missing_asset_version_rejected_without_partial_write_or_burning_cmd(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "badtree")
    try:
        a = _upload_img(client, pid, "ok.png", (7, 7, 7))["asset_id"]
        c1_id, c2_id = "cmp_" + "1" * 32, "cmp_" + "2" * 32
        p1 = _part(c1_id, a)
        p2 = _part(c2_id, a, parent_id=c1_id)
        cid = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "原角色", "components": [p1, p2]}).json()["character"]["id"]

        # A -> B -> A 环（用同一个 command_id 先失败，随后同 command_id 合法重试应成功，证明失败未写入账本）
        cmd = "cmd_tree_fail_01"
        cyc_p1 = {**p1, "parent_component_id": c2_id}
        bad_cycle = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=_save_body(1, cmd, name="坏环", components=[cyc_p1, p2]))
        assert bad_cycle.status_code == 400 and bad_cycle.json()["error"]["code"] == "HIERARCHY_CYCLE"

        bad_asset = _part(c1_id, "asset_" + "e" * 32)
        r_bad_a = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=_save_body(1, "cmd_missing_asset", components=[bad_asset]))
        assert r_bad_a.status_code == 404 and r_bad_a.json()["error"]["code"] == "ASSET_VERSION_NOT_FOUND"

        # 非图片类型资产拒绝作为部件图
        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO assets (asset_id, asset_type, current_revision, sha256, byte_size, mime_type, source, tags_json, name, created_at, updated_at) "
                    "VALUES (?, 'font', 1, ?, 10, 'font/ttf', 'user_import', '[]', '伪字体', '2026-01-01', '2026-01-01')",
                    ("asset_" + "d" * 32, "a" * 64),
                )
                conn.execute(
                    "INSERT INTO asset_revisions (asset_id, asset_revision, relative_path, sha256, byte_size, created_at) "
                    "VALUES (?, 1, 'assets/fonts/fake.ttf', ?, 10, '2026-01-01')",
                    ("asset_" + "d" * 32, "a" * 64),
                )
        r_font = client.post(
            f"/api/v1/projects/{pid}/characters/{cid}/save",
            json=_save_body(1, "cmd_font_part_01", components=[_part(c1_id, "asset_" + "d" * 32)]),
        )
        assert r_font.status_code == 422 and r_font.json()["error"]["code"] == "ASSET_TYPE_NOT_IMAGE"

        # 库内原角色数据完全未受影响
        cur = client.get(f"/api/v1/projects/{pid}/characters/{cid}").json()
        assert cur["name"] == "原角色" and cur["revision"] == 1 and len(cur["components"]) == 2

        # 复用刚才失败的 command_id 合法保存 → 正常成功且 revision 只 +1
        ok_retry = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=_save_body(1, cmd, name="合法新名", components=[p1, p2]))
        assert ok_retry.status_code == 200 and ok_retry.json()["revision"] == 2
    finally:
        _close(client)


def test_lod_variants_share_family_and_independent_trees(tmp_path: Path) -> None:
    client, _p, pid = _open_client(tmp_path, "lod")
    try:
        a = _upload_img(client, pid, "t.png", (9, 9, 9))["asset_id"]
        p1 = _part("cmp_" + "5" * 32, a)
        p2 = _part("cmp_" + "6" * 32, a, parent_id=p1["component_id"])
        lod0 = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "机甲", "lod_label": "lod0", "components": [p1, p2]}).json()["character"]
        fam = lod0["family_id"]

        d = client.post(f"/api/v1/projects/{pid}/characters/{lod0['id']}/derive-lod", json={"name": "机甲低模", "lod_label": "lod1"})
        assert d.status_code == 200, d.text
        lod1 = d.json()["character"]
        assert lod1["family_id"] == fam and lod1["id"] != lod0["id"] and lod1["revision"] == 1
        assert len(lod1["components"]) == 2
        new_ids = {c["component_id"] for c in lod1["components"]}
        old_ids = {c["component_id"] for c in lod0["components"]}
        assert new_ids.isdisjoint(old_ids)
        for c in lod1["components"]:
            if c["parent_component_id"] is not None:
                assert c["parent_component_id"] in new_ids

        # 重复 lod_label 拒绝
        dup = client.post(f"/api/v1/projects/{pid}/characters/{lod0['id']}/derive-lod", json={"name": "重复低模", "lod_label": "lod1"})
        assert dup.status_code == 409 and dup.json()["error"]["code"] == "CHARACTER_VARIANT_EXISTS"

        # 修改 lod1 不影响 lod0
        lod1_roots = [c for c in lod1["components"] if c["parent_component_id"] is None]
        assert len(lod1_roots) == 1
        lod1_new = _save_body(1, "cmd_lod1_save_1", name="低模改名", components=lod1_roots)
        assert client.post(f"/api/v1/projects/{pid}/characters/{lod1['id']}/save", json=lod1_new).status_code == 200
        l0_now = client.get(f"/api/v1/projects/{pid}/characters/{lod0['id']}").json()
        assert l0_now["name"] == "机甲" and l0_now["revision"] == 1 and len(l0_now["components"]) == 2

        page = client.get(f"/api/v1/projects/{pid}/characters", params={"family_id": fam}).json()
        assert page["total"] == 2 and [x["lod_label"] for x in page["items"]] == ["lod0", "lod1"]
    finally:
        _close(client)


def test_snapshot_export_failure_and_retry_without_revision_bump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "snapfail")
    orig_writer = csnap.write_json_atomic
    try:
        cid = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "快照角色", "components": []}).json()["character"]["id"]
        disk_before = (proj_dir / "characters" / f"{cid}.json").read_text(encoding="utf-8")

        def failing_writer(path, payload):
            if str(path).endswith(f"{cid}.json"):
                raise OSError("注入模拟磁盘写满错误")
            return orig_writer(path, payload)

        monkeypatch.setattr(csnap, "write_json_atomic", failing_writer)
        r = client.post(f"/api/v1/projects/{pid}/characters/{cid}/save", json=_save_body(1, "cmd_snapfail_01", name="已入库但快照失败"))
        assert r.status_code == 200, r.text
        rb = r.json()
        assert rb["committed"] is True and rb["snapshot_synced"] is False and rb["revision"] == 2
        assert any(w["code"] == "SNAPSHOT_EXPORT_FAILED" for w in rb["warnings"])
        assert (proj_dir / "characters" / f"{cid}.json").read_text(encoding="utf-8") == disk_before
        st = client.get(f"/api/v1/projects/{pid}/characters/{cid}/snapshot-status").json()
        assert st["status"] == "export_failed" and st["db_revision"] == 2 and st["last_error"]

        monkeypatch.setattr(csnap, "write_json_atomic", orig_writer)
        rt = client.post(f"/api/v1/projects/{pid}/characters/{cid}/snapshot-retry")
        assert rt.status_code == 200 and rt.json()["snapshot_synced"] is True and rt.json()["revision"] == 2
        st2 = client.get(f"/api/v1/projects/{pid}/characters/{cid}/snapshot-status").json()
        assert st2["status"] == "synced" and st2["file_revision"] == 2
    finally:
        monkeypatch.setattr(csnap, "write_json_atomic", orig_writer)
        _close(client)


def test_open_project_auto_repairs_corrupted_and_missing_character_json(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "openrep")
    try:
        c1 = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "角色1", "components": []}).json()["character"]["id"]
        c2 = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "角色2", "components": []}).json()["character"]["id"]
        client.post("/api/v1/projects/close")

        f1 = proj_dir / "characters" / f"{c1}.json"
        f2 = proj_dir / "characters" / f"{c2}.json"
        f1.write_text("{not valid json", encoding="utf-8")
        f2.unlink()
        # 故意让 json_snapshots 仍写 synced，验证磁盘一致性校验同样能发现损坏
        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            with conn:
                conn.execute("UPDATE json_snapshots SET status='synced' WHERE object_type='character'")

        ro = client.post("/api/v1/projects/open", json=OpenProjectRequest(directory=str(proj_dir)).model_dump())
        assert ro.status_code == 200, ro.text
        ob = ro.json()
        assert ob["character_snapshots_repaired"] == 2 and ob["snapshots_repaired"] is False
        assert any(w["code"] == "CHARACTER_SNAPSHOT_REPAIRED" for w in ob["warnings"])
        assert json.loads(f1.read_text(encoding="utf-8"))["_snapshot"]["revision"] == 1
        assert json.loads(f2.read_text(encoding="utf-8"))["_snapshot"]["object_id"] == c2
        assert client.get(f"/api/v1/projects/{pid}/characters/{c1}").json()["name"] == "角色1"
    finally:
        _close(client)


def test_backup_restore_save_as_carry_characters_and_clean_ghost_snapshots(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "bkchar")
    try:
        a = _upload_img(client, pid, "p.png", (33, 66, 99), (64, 48))
        p1 = _part("cmp_" + "7" * 32, a["asset_id"], name="身体", base_w=64, base_h=48)
        ca = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "备份前角色", "lod_label": "lod0", "components": [p1]}).json()["character"]
        ca1 = client.post(f"/api/v1/projects/{pid}/characters/{ca['id']}/derive-lod", json={"name": "备份前低模", "lod_label": "lod1"}).json()["character"]

        bk = client.post("/api/v1/projects/backup")
        assert bk.status_code == 200, bk.text
        backup_id = bk.json()["backup_id"]

        # 备份后：修改 ca、新建 cb（其 JSON 会留在磁盘，恢复后应从 characters/ 移走并隔离）
        p_mod = {**p1, "name": "改名身体备份后"}
        assert client.post(f"/api/v1/projects/{pid}/characters/{ca['id']}/save", json=_save_body(1, "cmd_bk_mod_01", components=[p_mod])).status_code == 200
        cb = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "备份后新建角色", "components": []}).json()["character"]
        cb_json = proj_dir / "characters" / f"{cb['id']}.json"
        assert cb_json.is_file()
        # cache 放标记文件，验证另存为不复制 cache
        (proj_dir / "cache" / "do_not_copy_marker.txt").write_text("temp", encoding="utf-8")

        rr = client.post("/api/v1/projects/restore", json={"backup_id": backup_id, "confirm": True})
        assert rr.status_code == 200, rr.text
        ca_restored = client.get(f"/api/v1/projects/{pid}/characters/{ca['id']}").json()
        assert ca_restored["components"][0]["name"] == "身体" and ca_restored["revision"] == ca["revision"]
        assert client.get(f"/api/v1/projects/{pid}/characters/{cb['id']}").status_code == 404
        assert not cb_json.exists(), "恢复旧备份后，备份后才创建的软件角色 JSON 不应作为幽灵文件留在 characters/ 下"
        assert (proj_dir / "characters" / f"{ca['id']}.json").is_file()
        st_a = client.get(f"/api/v1/projects/{pid}/characters/{ca['id']}/snapshot-status").json()
        assert st_a["status"] == "synced" and st_a["file_revision"] == st_a["db_revision"]
        # pre_restore 保护备份已生成
        bks = client.get("/api/v1/projects/backups").json()["backups"]
        assert any(b["kind"] == "pre_restore" for b in bks)

        # 另存为
        dst = tmp_path / "saved_as_char"
        rs = client.post("/api/v1/projects/save-as", json={"new_directory": str(dst), "new_name": "角色副本项目"})
        assert rs.status_code == 200, rs.text
        assert rs.json()["origin_project_id"] == pid
        assert not (dst / "cache" / "do_not_copy_marker.txt").exists()
        # 关闭当前项目并打开另存为项目验证角色与素材完整
        client.post("/api/v1/projects/close")
        ro2 = client.post("/api/v1/projects/open", json={"directory": str(dst)})
        assert ro2.status_code == 200, ro2.text
        assert ro2.json()["project"]["id"] == rs.json()["new_project_id"]
        assert ro2.json()["project"]["provenance"]["origin_project_id"] == pid
        chars_dst = client.get(f"/api/v1/projects/{rs.json()['new_project_id']}/characters").json()
        assert chars_dst["total"] == 2
        ca_dst = client.get(f"/api/v1/projects/{rs.json()['new_project_id']}/characters/{ca['id']}").json()
        assert ca_dst["components"][0]["name"] == "身体"
        assert (dst / "characters" / f"{ca['id']}.json").is_file()
        part_img_rel = client.get(f"/api/v1/projects/{rs.json()['new_project_id']}/assets/{a['asset_id']}").json()["relative_path"]
        assert (dst / part_img_rel).is_file()
    finally:
        _close(client)


def test_v1_and_v2_projects_upgrade_to_v3_preserving_business_and_font_rows(tmp_path: Path) -> None:
    for ver, label in ((1, "v1"), (2, "v2")):
        proj, pid = _build_legacy_project(tmp_path, f"legacy_{ver}", ver, with_font_asset=(ver == 2))
        cfg = AppConfig(dvds_home=str(tmp_path / f"home_mig_{ver}"), enable_file_logging=False)
        client = TestClient(create_app(cfg))
        client.__enter__()
        try:
            r_reject = client.post("/api/v1/projects/open", json={"directory": str(proj)})
            assert r_reject.status_code == 409 and r_reject.json()["error"]["code"] == "PROJECT_MIGRATION_REQUIRED"
            ro = client.post("/api/v1/projects/open", json={"directory": str(proj), "confirm_migration": True})
            assert ro.status_code == 200, ro.text
            ob = ro.json()
            assert ob["db_schema_version"] == LATEST_PROJECT_DB_VERSION and ob["migrated_from_db_version"] == ver and ob["project"]["schema_version"] == 1
            assert ob["project"]["revision"] == 3 and ob["project"]["name"] == f"旧版V{ver}项目"
            assert ob["project"]["settings"]["width"] == 1280 and ob["project"]["settings"]["fps_num"] == 30000
            assert ob["project"]["id"] == pid
            # 迁移保护备份存在且版本等于升级前版本
            bks = client.get("/api/v1/projects/backups").json()["backups"]
            assert len(bks) >= 1 and bks[0]["kind"] == "pre_migrate"
            if ver == 2:
                assert client.get(f"/api/v1/projects/{pid}/assets", params={"asset_type": "font"}).json()["total"] == 1
            # 迁移后可直接创建并保存角色
            cr = client.post(f"/api/v1/projects/{pid}/characters", json={"name": f"{label}升级后建角色", "components": []})
            assert cr.status_code == 200 and cr.json()["committed"] is True
        finally:
            _close(client)


def test_preview_ir_endpoints_deterministic_and_non_mutating(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "irprev")
    try:
        a = _upload_img(client, pid, "h.png", (12, 34, 56))["asset_id"]
        p1 = _part("cmp_" + "8" * 32, a, rotation=30, scale_x=-1.5, anchor_x=0.2)
        p2 = _part("cmp_" + "9" * 32, a, parent_id=p1["component_id"], rotation=45, anchor_x=0.8)
        cr = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "IR角色", "components": [p1, p2]}).json()["character"]

        r1 = client.get(f"/api/v1/projects/{pid}/characters/{cr['id']}/preview-ir", params={"time_us": 16666666, "seed": 7})
        r2 = client.get(f"/api/v1/projects/{pid}/characters/{cr['id']}/preview-ir", params={"time_us": 16666666, "seed": 7})
        assert r1.status_code == 200 and r1.json() == r2.json()
        assert r1.json()["scene_id"] == f"character_preview:{cr['id']}"
        assert len(r1.json()["nodes"]) == 2
        assert all(n["kind"] == "character_part" and n["asset_ref"]["asset_revision"] == 1 for n in r1.json()["nodes"])
        # 纯预览不递增角色或项目 revision，也不新增角色行
        assert client.get(f"/api/v1/projects/{pid}/characters/{cr['id']}").json()["revision"] == 1
        assert client.get(f"/api/v1/projects/{pid}/characters").json()["total"] == 1
        assert client.get("/api/v1/projects/current").json()["project"]["revision"] == 1
    finally:
        _close(client)
