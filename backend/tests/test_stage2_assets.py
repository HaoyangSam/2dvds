"""阶段 2-T2：素材库后端测试（真实 multipart 上传、不可变版本、引用保护与沙箱安全）。"""
from __future__ import annotations

import hashlib
import io
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import AppConfig
from app.db.connection import DB_FILENAME, open_connection
from app.main import create_app
from app.services import asset_service


def _img_bytes(w: int, h: int, color: tuple[int, int, int] | tuple[int, int, int, int], fmt: str = "PNG") -> bytes:
    mode = "RGBA" if len(color) == 4 else "RGB"
    img = Image.new(mode, (w, h), color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _open_client(tmp_path: Path, name: str = "assets_p") -> tuple[TestClient, Path, str]:
    cfg = AppConfig(dvds_home=str(tmp_path / f"home_{name}"), enable_file_logging=False)
    client = TestClient(create_app(cfg))
    client.__enter__()
    proj_dir = tmp_path / name
    r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "素材库测试项目"})
    assert r.status_code == 200, r.text
    pid = r.json()["project"]["id"]
    return client, proj_dir, pid


def _close(client: TestClient) -> None:
    try:
        client.post("/api/v1/projects/close")
    finally:
        client.__exit__(None, None, None)


def _upload(client: TestClient, pid: str, filename: str, content: bytes, *, tags: str = "", contains_text: bool | None = None):
    data: dict[str, str] = {}
    if tags:
        data["tags"] = tags
    if contains_text is not None:
        data["contains_text"] = "true" if contains_text else "false"
    return client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": (filename, content)}, data=data)


def _assert_no_leftovers(proj_dir: Path, db_path: Path) -> None:
    inc = proj_dir / "cache" / ".incoming"
    if inc.exists():
        assert list(inc.glob("*.tmp")) == [], "失败后 cache/.incoming 不得残留 .tmp 临时文件"
    img_dir = proj_dir / "assets" / "images"
    files = list(img_dir.iterdir()) if img_dir.exists() else []
    with closing(open_connection(db_path)) as conn:
        pending = conn.execute("SELECT COUNT(*) FROM file_operation_journal WHERE status='pending'").fetchone()[0]
    assert pending == 0, "不得残留 pending 账本记录"
    return files


def test_import_png_jpeg_webp_multipart_and_dimensions(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "imp")
    try:
        cases = [
            ("立绘 部件.png", _img_bytes(120, 80, (255, 0, 0, 200), "PNG"), "image/png", 120, 80),
            ("body.JPG", _img_bytes(64, 32, (0, 200, 0), "JPEG"), "image/jpeg", 64, 32),
            ("head.webp", _img_bytes(50, 40, (0, 0, 255), "WEBP"), "image/webp", 50, 40),
        ]
        for fname, raw, mime, w, h in cases:
            r = _upload(client, pid, fname, raw, tags="角色,基础,角色", contains_text=True)
            assert r.status_code == 200, r.text
            a = r.json()["asset"]
            assert r.json()["deduplicated"] is False
            assert a["width"] == w and a["height"] == h and a["mime_type"] == mime
            assert a["sha256"] == _sha(raw) and a["byte_size"] == len(raw)
            assert a["asset_type"] == "image" and a["contains_text"] is True
            assert a["tags"] == ["角色", "基础"]
            assert a["relative_path"].startswith("assets/images/") and "\\" not in a["relative_path"]
            assert (proj_dir / a["relative_path"]).is_file()
        files = list((proj_dir / "assets" / "images").iterdir())
        assert len(files) == 3
        _assert_no_leftovers(proj_dir, proj_dir / DB_FILENAME)
    finally:
        _close(client)


def test_deduplicate_same_sha256_no_duplicate_files_or_rows(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "dedup")
    try:
        raw = _img_bytes(80, 80, (10, 20, 30))
        r1 = _upload(client, pid, "a.png", raw)
        r2 = _upload(client, pid, "另一个名字.png", raw)
        assert r1.status_code == 200 and r2.status_code == 200
        assert r2.json()["deduplicated"] is True
        assert r1.json()["asset"]["asset_id"] == r2.json()["asset"]["asset_id"]
        assert len(list((proj_dir / "assets" / "images").iterdir())) == 1
        lst = client.get(f"/api/v1/projects/{pid}/assets").json()
        assert lst["total"] == 1
    finally:
        _close(client)


def test_reject_fake_truncated_mismatched_reserved_and_oversize(tmp_path: Path, monkeypatch) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "reject")
    db_path = proj_dir / DB_FILENAME
    try:
        bad_cases = [
            ("fake.png", b"this is plain text pretending to be png" * 20, "IMAGE_FILE_INVALID"),
            ("trunc.jpg", _img_bytes(200, 200, (12, 34, 56), "JPEG")[:900], "IMAGE_FILE_INVALID"),
            ("wrong.webp", _img_bytes(40, 40, (1, 2, 3), "PNG"), "IMAGE_FILE_INVALID"),
            ("vector.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "IMAGE_EXTENSION_UNSUPPORTED"),
            ("font.ttf", b"\x00\x01\x00\x00fakefont", "IMAGE_EXTENSION_UNSUPPORTED"),
            ("CON.png", _img_bytes(10, 10, (1, 1, 1)), "IMAGE_FILENAME_INVALID"),
        ]
        for fname, content, expected_code in bad_cases:
            r = _upload(client, pid, fname, content)
            assert r.status_code == 422, f"{fname}: {r.status_code} {r.text}"
            assert r.json()["error"]["code"] == expected_code
        # 文件名带 Windows 路径与保留/穿越字符时只取安全 basename，不落上级目录
        r_path = _upload(client, pid, "../../../../evil.png", _img_bytes(15, 15, (5, 5, 5)))
        assert r_path.status_code == 200
        assert r_path.json()["asset"]["original_filename"] == "evil.png"
        assert not (tmp_path / "evil.png").exists()
        assert not (proj_dir / "evil.png").exists()
        assert (proj_dir / r_path.json()["asset"]["relative_path"]).is_file()

        # 超大文件限制（将上限调到极小触发超限）
        monkeypatch.setattr(asset_service, "MAX_IMAGE_UPLOAD_MB", 0)
        r_big = _upload(client, pid, "big.png", _img_bytes(60, 60, (99, 99, 99)))
        assert r_big.status_code == 413 and r_big.json()["error"]["code"] == "ASSET_FILE_TOO_LARGE"
        monkeypatch.undo()

        # 超单边尺寸（17000x10 仅 680KB 像素缓冲，安全）
        r_dim = _upload(client, pid, "wide.png", _img_bytes(17000, 10, (7, 7, 7)))
        assert r_dim.status_code == 422 and r_dim.json()["error"]["code"] == "IMAGE_DIMENSIONS_TOO_LARGE"

        with closing(open_connection(db_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 1  # 仅 evil.png 那 1 张有效图
        _assert_no_leftovers(proj_dir, db_path)
    finally:
        _close(client)


def test_pagination_search_tags_and_sql_injection_safety(tmp_path: Path) -> None:
    client, _proj_dir, pid = _open_client(tmp_path, "search")
    try:
        for i in range(5):
            r = _upload(client, pid, f"part_{i:02d}.png", _img_bytes(20 + i, 10, (i * 20, 0, 0)), tags="ui" if i % 2 == 0 else "ui_old", contains_text=False)
            assert r.status_code == 200
        assert client.get(f"/api/v1/projects/{pid}/assets", params={"tag": "ui"}).json()["total"] == 3
        assert client.get(f"/api/v1/projects/{pid}/assets", params={"q": "part_03"}).json()["total"] == 1
        # % 通配符按字面量转义
        pct = _upload(client, pid, "100%.png", _img_bytes(12, 12, (1, 1, 1)))
        assert pct.status_code == 200
        assert client.get(f"/api/v1/projects/{pid}/assets", params={"q": "100%"}).json()["total"] == 1
        # SQL 注入尝试不破坏查询与数据
        inj = client.get(f"/api/v1/projects/{pid}/assets", params={"q": "' OR 1=1 --"})
        assert inj.status_code == 200 and inj.json()["total"] == 0
        assert client.get(f"/api/v1/projects/{pid}/assets", params={"limit": 999}).status_code == 422
        assert client.get(f"/api/v1/projects/{pid}/assets", params={"asset_type": "bogus"}).status_code == 400
    finally:
        _close(client)


def test_metadata_patch_preserves_or_clears_fields_explicitly(tmp_path: Path) -> None:
    client, _p, pid = _open_client(tmp_path, "meta")
    try:
        aid = _upload(client, pid, "n.png", _img_bytes(20, 20, (1, 2, 3)), tags="a", contains_text=True).json()["asset"]["asset_id"]
        r1 = client.patch(f"/api/v1/projects/{pid}/assets/{aid}", json={"tags": [" 新标签 ", "新标签", "b"]})
        assert r1.status_code == 200 and r1.json()["tags"] == ["新标签", "b"]
        assert r1.json()["contains_text"] is True  # 未传 contains_text 保持原值
        r2 = client.patch(f"/api/v1/projects/{pid}/assets/{aid}", json={"contains_text": None})
        assert r2.status_code == 200 and r2.json()["contains_text"] is None  # 显式 null 清空
        r3 = client.patch(f"/api/v1/projects/{pid}/assets/{aid}", json={"name": "改名部件"})
        assert r3.json()["name"] == "改名部件" and r3.json()["tags"] == ["新标签", "b"]
    finally:
        _close(client)


def test_immutable_version_replace_pins_old_refs_and_etag_content(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "ver")
    try:
        raw1 = _img_bytes(100, 50, (200, 10, 10), "PNG")
        raw2 = _img_bytes(200, 80, (10, 200, 10), "PNG")
        aid = _upload(client, pid, "body.png", raw1).json()["asset"]["asset_id"]

        # 建立钉住版本 1 的引用记录（模拟角色部件引用）
        db_path = proj_dir / DB_FILENAME
        cid = "cmp_" + "7" * 32
        with closing(open_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                    "VALUES ('character_component', ?, ?, 1, 'component_image', '2026-01-01T00:00:00+00:00')",
                    (cid, aid),
                )

        rr = client.post(
            f"/api/v1/projects/{pid}/assets/{aid}/replace",
            files={"file": ("body_new.png", raw2)},
            data={"expected_asset_revision": "1"},
        )
        assert rr.status_code == 200, rr.text
        body = rr.json()
        assert body["previous_revision"] == 1 and body["new_revision"] == 2 and body["asset"]["current_revision"] == 2
        assert body["asset"]["width"] == 200 and body["asset"]["height"] == 80

        # 引用仍钉在 v1
        refs = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()
        assert refs["references"][0]["target_asset_revision"] == 1
        assert refs["removable"] is False

        # 按指定不可变版本读取内容与 ETag/304
        c1 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content", params={"asset_revision": 1})
        assert c1.status_code == 200 and c1.content == raw1
        etag1 = c1.headers["etag"]
        assert etag1 == f'"{_sha(raw1)}"'
        assert client.get(f"/api/v1/projects/{pid}/assets/{aid}/content", params={"asset_revision": 1}, headers={"If-None-Match": etag1}).status_code == 304
        assert client.get(f"/api/v1/projects/{pid}/assets/{aid}/content", params={"asset_revision": 1}, headers={"If-None-Match": f"W/{etag1}"}).status_code == 304
        c2 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content")
        assert c2.status_code == 200 and c2.content == raw2
        assert client.get(f"/api/v1/projects/{pid}/assets/{aid}/content", params={"asset_revision": 99}).status_code == 404

        # 版本历史完整保留两个不可变版本与两个物理文件
        vers = client.get(f"/api/v1/projects/{pid}/assets/{aid}/versions").json()
        assert vers["current_revision"] == 2 and [v["asset_revision"] for v in vers["items"]] == [2, 1]
        assert all((proj_dir / v["relative_path"]).is_file() for v in vers["items"])

        # expected_asset_revision 过期冲突 → 409 REVISION_CONFLICT
        rconf = client.post(
            f"/api/v1/projects/{pid}/assets/{aid}/replace",
            files={"file": ("again.png", _img_bytes(10, 10, (1, 1, 1)))},
            data={"expected_asset_revision": "1"},
        )
        assert rconf.status_code == 409 and rconf.json()["error"]["code"] == "REVISION_CONFLICT"

        # 与当前内容相同 → 不生成冗余新版本
        rsame = client.post(
            f"/api/v1/projects/{pid}/assets/{aid}/replace",
            files={"file": ("same.png", raw2)},
        )
        assert rsame.status_code == 200 and rsame.json()["reused_existing_version"] is True and rsame.json()["new_revision"] == 2
    finally:
        _close(client)


def test_reference_protection_blocks_delete_and_removes_only_unreferenced(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "refguard")
    try:
        r_used = _upload(client, pid, "used.png", _img_bytes(30, 30, (5, 5, 5))).json()["asset"]
        r_free = _upload(client, pid, "free.png", _img_bytes(30, 30, (9, 9, 9))).json()["asset"]
        used_id, free_id = r_used["asset_id"], r_free["asset_id"]

        cid = "cmp_" + "1" * 32
        with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                    "VALUES ('character_component', ?, ?, 1, 'component_image', '2026-01-01T00:00:00+00:00')",
                    (cid, used_id),
                )
        del_used = client.delete(f"/api/v1/projects/{pid}/assets/{used_id}")
        assert del_used.status_code == 409 and del_used.json()["error"]["code"] == "ASSET_IN_USE"
        assert client.get(f"/api/v1/projects/{pid}/assets/{used_id}").status_code == 200

        del_free = client.delete(f"/api/v1/projects/{pid}/assets/{free_id}")
        assert del_free.status_code == 200 and del_free.json()["removed"] is True
        assert del_free.json()["retained_relative_paths"]
        for rel in del_free.json()["retained_relative_paths"]:
            assert (proj_dir / rel).is_file(), "移除登记绝不物理删除用户磁盘文件"
        assert client.get(f"/api/v1/projects/{pid}/assets/{free_id}").status_code == 404
        assert client.delete(f"/api/v1/projects/{pid}/assets/{free_id}").status_code == 404
    finally:
        _close(client)


def test_component_rows_references_resolved_with_labels(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "compref")
    try:
        a = _upload(client, pid, "eye.png", _img_bytes(24, 12, (1, 3, 5))).json()["asset"]
        aid = a["asset_id"]
        cid = "chr_" + "2" * 32
        comp_id = "cmp_" + "3" * 32
        db_path = proj_dir / DB_FILENAME
        with closing(open_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO characters (character_id, family_id, lod_label, name, description, view_key, schema_version, revision, created_at, updated_at) "
                    "VALUES (?, ?, 'lod0', '女主角', '', 'front', 1, 1, '2026-01-01', '2026-01-01')",
                    (cid, "fam_" + "4" * 32),
                )
                conn.execute(
                    "INSERT INTO character_components (component_id, character_id, part_type, name, asset_id, asset_revision, base_width, base_height) "
                    "VALUES (?, ?, 'eye_left', '左眼', ?, 1, 24, 12)",
                    (comp_id, cid, aid),
                )
        refs = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()
        assert refs["removable"] is False and len(refs["references"]) >= 1
        item = next(x for x in refs["references"] if x["source_type"] == "character_component")
        assert item["character_name"] == "女主角" and item["component_name"] == "左眼"
        d = client.delete(f"/api/v1/projects/{pid}/assets/{aid}")
        assert d.status_code == 409 and d.json()["error"]["code"] == "ASSET_IN_USE"
    finally:
        _close(client)


def test_integrity_report_missing_and_tampered_and_health_item(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "integrity")
    try:
        a1 = _upload(client, pid, "m1.png", _img_bytes(32, 32, (11, 11, 11))).json()["asset"]
        a2 = _upload(client, pid, "m2.png", _img_bytes(32, 32, (22, 22, 22))).json()["asset"]
        # 干净状态下项目健康检查整体 ok
        hc0 = client.get("/api/v1/projects/health-check").json()
        assert hc0["overall_status"] == "ok"

        p1 = proj_dir / a1["relative_path"]
        p2 = proj_dir / a2["relative_path"]
        backup_bytes = p1.read_bytes()
        p1.unlink()  # 测试临时目录内删除自建文件
        with open(p2, "ab") as fh:
            fh.write(b"tampered")

        rep = client.get(f"/api/v1/projects/{pid}/assets/integrity").json()
        assert rep["issue_count"] == 2 and rep["checked_count"] == 2
        kinds = {i["asset_id"]: i["issue_kind"] for i in rep["issues"]}
        assert kinds[a1["asset_id"]] == "missing_file"
        assert kinds[a2["asset_id"]] == "sha256_mismatch"

        # 恢复文件后检测回到 0
        p1.write_bytes(backup_bytes)
        p2.write_bytes(_img_bytes(32, 32, (22, 22, 22)))
        rep2 = client.get(f"/api/v1/projects/{pid}/assets/integrity").json()
        assert rep2["issue_count"] == 0
    finally:
        _close(client)


def test_content_sandbox_rejects_junction_and_traversal_escape(tmp_path: Path) -> None:
    client, proj_dir, pid = _open_client(tmp_path, "sandbox")
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    secret_file = outside / "secret.png"
    secret_file.write_bytes(_img_bytes(10, 10, (255, 0, 255)))
    link = proj_dir / "assets" / "images" / "escape_link"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, text=True)
        assert res.returncode == 0, f"mklink /J 失败：{res.stdout} {res.stderr}"

        db_path = proj_dir / DB_FILENAME
        aid = "asset_" + "9" * 32
        with closing(open_connection(db_path)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO assets (asset_id, asset_type, current_revision, sha256, byte_size, mime_type, source, tags_json, name, created_at, updated_at) "
                    "VALUES (?, 'image', 1, ?, 10, 'image/png', 'user_import', '[]', 'junction_test', '2026-01-01', '2026-01-01')",
                    (aid, hashlib.sha256(secret_file.read_bytes()).hexdigest()),
                )
                conn.execute(
                    "INSERT INTO asset_revisions (asset_id, asset_revision, relative_path, sha256, byte_size, created_at) "
                    "VALUES (?, 1, ?, ?, 10, '2026-01-01')",
                    (aid, "assets/images/escape_link/secret.png", hashlib.sha256(secret_file.read_bytes()).hexdigest()),
                )
        r = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content")
        assert r.status_code == 403 and r.json()["error"]["code"] == "PATH_ESCAPE_FORBIDDEN"
    finally:
        # 拆除 junction 只用非递归 rmdir（绝不递归删除目标目录内容）
        if link.exists():
            import os

            os.rmdir(link)
        assert secret_file.is_file()
        _close(client)


def test_project_id_mismatch_rejected_on_assets_routes(tmp_path: Path) -> None:
    client, _p, pid = _open_client(tmp_path, "pid")
    try:
        r = client.get("/api/v1/projects/wrong_pid/assets")
        assert r.status_code == 409 and r.json()["error"]["code"] == "PROJECT_ID_MISMATCH"
        r2 = client.post("/api/v1/projects/wrong_pid/assets/import", files={"file": ("x.png", _img_bytes(4, 4, (0, 0, 0)))})
        assert r2.status_code == 409 and r2.json()["error"]["code"] == "PROJECT_ID_MISMATCH"
        assert pid != "wrong_pid"
    finally:
        _close(client)
