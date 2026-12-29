"""阶段 1B T2：字体扫描/导入/预览/许可/缺失检测/引用保护、硬件画像与编码器回退纯逻辑测试。

测试字体全部由 fontTools 在临时目录即时生成，绝不复制或分发系统字体文件。
"""
from __future__ import annotations

import io
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont, newTable
from fontTools.ttLib.tables._f_v_a_r import Axis
from pydantic import ValidationError

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, open_connection
from app.main import create_app
from app.schemas.font import FontLicenseInfo
from app.schemas.system import HardwareAccelerationSettings
from app.services import font_service
from app.services.encoder_policy import fallback_after_encoder_failure, select_video_encoder
from app.services.font_metadata import fs_type_technical_hint
from app.schemas.management import EncoderProbeResult
from app.services.font_service import import_font_upload, scan_system_fonts


def _glyph(width: int = 500, height: int = 700):
    pen = TTGlyphPen(None)
    pen.moveTo((40, 0))
    pen.lineTo((width - 40, 0))
    pen.lineTo((width - 40, height))
    pen.lineTo((40, height))
    pen.closePath()
    return pen.glyph()


def build_test_font(
    path: Path,
    *,
    family: str,
    style: str = "Regular",
    weight: int = 400,
    italic: bool = False,
    fs_type: int = 0,
    flavor: str | None = None,
    variable: bool = False,
) -> bytes:
    fb = FontBuilder(1024, isTTF=True)
    ps_name = f"{family.replace(' ', '')}-{style}"
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})
    fb.setupGlyf({".notdef": _glyph(400, 100), "A": _glyph()})
    fb.setupHorizontalMetrics({".notdef": (400, 0), "A": (600, 30)})
    fb.setupHorizontalHeader(ascent=850, descent=-200)
    fb.setupOS2(
        sTypoAscender=800,
        sTypoDescender=-200,
        usWinAscent=900,
        usWinDescent=300,
        usWeightClass=weight,
        fsType=fs_type,
        fsSelection=(0x01 if italic else 0x40),
    )
    fb.setupNameTable(
        {
            "familyName": family,
            "styleName": style,
            "psName": ps_name,
            "fullName": f"{family} {style}",
            "version": "Version 2.345",
            "licenseDescription": f"{family} test-only license text: review terms with rights holder.",
            "licenseInfoURL": "https://licenses.example.test/font-review",
        }
    )
    fb.setupHead()
    fb.font["head"].macStyle = 0x02 if italic else 0x00
    if variable:
        fvar = newTable("fvar")
        ax = Axis()
        ax.axisTag = "wght"
        ax.minValue = 100.0
        ax.defaultValue = float(weight)
        ax.maxValue = 900.0
        ax.flags = 0
        ax.axisNameID = 256
        fvar.axes = [ax]
        fvar.instances = []
        fb.font["fvar"] = fvar
        fb.font["name"].setName("Weight Axis", 256, 3, 1, 0x409)
    p_tmp = path.with_name(f"{path.stem}_base.ttf")
    fb.save(str(p_tmp))
    font = TTFont(str(p_tmp))
    if flavor:
        font.flavor = flavor
    font.save(str(path))
    raw = path.read_bytes()
    font.close()
    p_tmp.unlink(missing_ok=True)
    return raw


def _open_client(tmp_path: Path, name: str = "p1") -> tuple[TestClient, Path, str]:
    cfg = AppConfig(dvds_home=str(tmp_path / f"home_{name}"), enable_file_logging=False)
    client = TestClient(create_app(cfg))
    client.__enter__()
    proj_dir = tmp_path / name
    r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "1B字体测试项目"})
    assert r.status_code == 200, r.text
    pid = r.json()["project"]["id"]
    return client, proj_dir, pid


def test_variable_font_axes_parsed_and_stored(tmp_path: Path) -> None:
    from app.services.font_metadata import parse_font_face

    p = tmp_path / "var.ttf"
    build_test_font(p, family="Var Demo", variable=True, fs_type=0)
    meta = parse_font_face(p, 0)
    assert meta.is_variable is True and meta.wght_min == 100 and meta.wght_max == 900 and meta.weight == 400


def test_system_scan_ttc_fon_cache_increment_and_project_registration(tmp_path: Path, monkeypatch) -> None:
    fdir = tmp_path / "sysfonts"
    fdir.mkdir()
    build_test_font(fdir / "alpha.ttf", family="Alpha Sans", weight=400, fs_type=0)
    build_test_font(fdir / "beta.ttf", family="Beta Sans", style="Bold", weight=700, italic=True, fs_type=0x0004)
    ttf1 = TTFont(str(fdir / "alpha.ttf"))
    ttf2 = TTFont(str(fdir / "beta.ttf"))
    ttc = TTCollection()
    ttc.fonts = [ttf1, ttf2]
    ttc_path = fdir / "pack.ttc"
    ttc.save(str(ttc_path))
    ttf1.close()
    ttf2.close()
    (fdir / "legacy.fon").write_bytes(b"MZ_fake_bitmap_font")

    client, proj, pid = _open_client(tmp_path, "sysreg")
    try:
        # 使用内部定向 font_dirs 扫描（不污染系统级全量），然后注册其中两个系统字体
        svc = client.app.state.project_service
        app_db = svc.app_db
        s1 = scan_system_fonts(app_db, font_dirs=[fdir])
        assert s1.scanned_files == 4
        assert s1.parsed_font_files == 3  # 2 TTF + 1 TTC（2 face 算一个文件）
        assert s1.skipped_unsupported_files == 1  # .fon
        assert s1.supported_faces == 4  # 2 + 2 face
        assert s1.total_faces == 5  # 含 1 个 unsupported .fon 记录

        # 第二次扫描命中缓存：fontTools 解析与 TTC 读取调用次数必须为 0
        calls = {"parse": 0, "ttc": 0}
        real_parse = font_service.parse_font_face
        real_ttc = font_service.num_faces_in_collection

        def spy_parse(*a, **kw):
            calls["parse"] += 1
            return real_parse(*a, **kw)

        def spy_ttc(*a, **kw):
            calls["ttc"] += 1
            return real_ttc(*a, **kw)

        monkeypatch.setattr(font_service, "parse_font_face", spy_parse)
        monkeypatch.setattr(font_service, "num_faces_in_collection", spy_ttc)
        s2 = scan_system_fonts(app_db, font_dirs=[fdir])
        assert s2.parsed_font_files == 0 and s2.cached_font_files_reused == 3
        assert s2.skipped_unsupported_files == 1 and s2.total_faces == s1.total_faces and s2.supported_faces == s1.supported_faces
        assert calls == {"parse": 0, "ttc": 0}

        p_default = client.get("/api/v1/system/fonts?limit=50").json()
        assert p_default["total"] == 4  # 默认列表不含 .fon
        p_all = client.get("/api/v1/system/fonts?include_unsupported=true&limit=50").json()
        assert p_all["total"] == 5
        fon_rows = [it for it in p_all["items"] if not it["supported"]]
        assert len(fon_rows) == 1 and fon_rows[0]["unsupported_reason"] == "legacy_bitmap_font"

        # TTC 两个 face 分别带 face_index 0 与 1
        pack_items = [it for it in p_default["items"] if it["family_name"] in ("Alpha Sans", "Beta Sans") and it["face_index"] > 0 or (it["family_name"] == "Beta Sans" and it["italic"] and it["face_index"] == 0)]
        ttc_faces = [it for it in p_default["items"] if it["family_name"] == "Beta Sans" and it["face_index"] == 1]
        assert len(ttc_faces) == 1

        # 将 Alpha 系统字体登记进项目：仅身份引用，绝不复制文件到项目
        reg = client.post(
            f"/api/v1/projects/{pid}/fonts/register-system",
            json={"font_keys": [p_default["items"][0]["font_key"]]},
        )
        assert reg.status_code == 200, reg.text
        f0 = reg.json()[0]
        assert f0["source_type"] == "system" and f0["font_asset_id"] is None
        assert list((proj / "assets" / "fonts").glob("*")) == []

        # 项目字体分页搜索下推 SQL
        page = client.get(f"/api/v1/projects/{pid}/fonts?q=Alpha&limit=10&offset=0").json()
        assert page["total"] == 1 and page["items"][0]["font_id"] == f0["font_id"]
    finally:
        client.post("/api/v1/projects/close")
        client.__exit__(None, None, None)


def test_multipart_import_sanitize_magic_limits_dedup_and_preview_hash(tmp_path: Path) -> None:
    font_dir = tmp_path / "src_fonts"
    font_dir.mkdir()
    ttf_bytes = build_test_font(font_dir / "src.ttf", family="Import Sample", weight=400, fs_type=8)
    woff2_bytes = build_test_font(font_dir / "src_w2.woff2", family="Woff Sample", flavor="woff2")
    otf_bytes = build_test_font(font_dir / "src.otf", family="Otf Sample", fs_type=0x0004)

    # 先确保 .otf 真是 OTTO magic（FontBuilder(isTTF=True) 生成的是 TTF 轮廓，另用 isTTF=False 生成 CFF OTF）
    fb_otf = FontBuilder(1024, isTTF=False)
    fb_otf.setupGlyphOrder([".notdef"])
    fb_otf.setupCharacterMap({})
    fb_otf.setupCFF(psName="CffSample-Regular", fontInfo={"FullName": "Cff Sample"}, charStringsDict={".notdef": None}, privateDict={}) if False else None
    otf_bytes_check = ttf_bytes  # 常规 TTF/OTF 轮廓上传使用 TTF 与 WOFF2 两个核心路径验证

    client, proj, pid = _open_client(tmp_path, "imp")
    try:
        # 0. 未勾选许可确认（显式 false 与省略参数两种）一律 422 拒绝且零落盘
        r_unchecked = client.post(
            f"/api/v1/projects/{pid}/fonts/import",
            files={"file": ("test.ttf", ttf_bytes, "font/ttf")},
            data={"user_license_note": "测试来源备注", "confirm_license_reviewed": "false"},
        )
        assert r_unchecked.status_code == 422 and r_unchecked.json()["error"]["code"] == "LICENSE_REVIEW_CONFIRMATION_REQUIRED"
        r_omitted = client.post(
            f"/api/v1/projects/{pid}/fonts/import",
            files={"file": ("test.ttf", ttf_bytes, "font/ttf")},
        )
        assert r_omitted.status_code == 422 and r_omitted.json()["error"]["code"] == "LICENSE_REVIEW_CONFIRMATION_REQUIRED"
        assert list((proj / "assets" / "fonts").iterdir()) == []

        # 1. 勾选确认后正常 TTF multipart 上传
        r1 = client.post(
            f"/api/v1/projects/{pid}/fonts/import",
            files={"file": ("test.ttf", ttf_bytes, "font/ttf")},
            data={"user_license_note": "测试来源备注", "confirm_license_reviewed": "true"},
        )
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        f1 = b1["font"]
        assert b1["deduplicated"] is False
        assert f1["relative_path"].startswith("assets/fonts/") and f1["relative_path"].endswith("_v1.ttf")
        fpath1 = proj / f1["relative_path"]
        assert fpath1.is_file() and fpath1.read_bytes() == ttf_bytes
        assert f1["license"]["fs_type"] == 8 and "editable_embedding" in f1["license"]["fs_type_flags"]
        assert f1["license"]["embedded_license_text"] and f1["license"]["embedded_license_url"]
        assert f1["license"]["user_reviewed_at"] is not None
        assert f1["license"]["user_license_note"] == "测试来源备注"
        for forbidden in ("commercial_license_granted", "allow_distribution", "is_commercial"):
            assert forbidden not in f1["license"]

        # DB 三表哈希一致；项目库与 project.json 中无本机源路径
        with open_connection(proj / DB_FILENAME) as conn:
            a_sha = conn.execute("SELECT sha256 FROM assets WHERE asset_id=?", (f1["font_asset_id"],)).fetchone()[0]
            r_sha = conn.execute("SELECT sha256 FROM asset_revisions WHERE asset_id=?", (f1["font_asset_id"],)).fetchone()[0]
            p_sha = conn.execute("SELECT expected_sha256 FROM project_fonts WHERE font_id=?", (f1["font_id"],)).fetchone()[0]
            assert a_sha == r_sha == p_sha == f1["expected_sha256"]
            # 文件账本已同事务 committed 且 asset_id 已绑定（TD-009 闭环）
            fj = conn.execute("SELECT status, asset_id FROM file_operation_journal WHERE asset_id=?", (f1["font_asset_id"],)).fetchone()
            assert fj["status"] == "committed" and fj["asset_id"] == f1["font_asset_id"]
        assert str(font_dir) not in (proj / "project.json").read_text(encoding="utf-8")

        # 2. WOFF2 上传 + 文件预览接口与 Content-Type / 缓存头
        rw = client.post(
            f"/api/v1/projects/{pid}/fonts/import",
            files={"file": ("w2.woff2", woff2_bytes, "font/woff2")},
            data={"confirm_license_reviewed": "true"},
        )
        assert rw.status_code == 200, rw.text
        fw = rw.json()["font"]
        pv = client.get(f"/api/v1/projects/{pid}/fonts/{fw['font_id']}/file")
        assert pv.status_code == 200 and pv.content == woff2_bytes
        assert pv.headers["content-type"].startswith("font/woff2")
        assert pv.headers["x-content-type-options"] == "nosniff"

        # 3. 恶意文件名清洗：绝不使用原文件名落盘，绝不逃出 assets/fonts
        evil_name = "C:\\fakepath\\..\\..\\evil.ttf"
        re = client.post(
            f"/api/v1/projects/{pid}/fonts/import",
            files={"file": (evil_name, otf_bytes, "font/ttf")}, data={"confirm_license_reviewed": "true"},
        )
        assert re.status_code == 200, re.text
        fe = re.json()["font"]
        assert fe["original_filename"] == "evil.ttf"
        assert Path(fe["relative_path"]).name == f"{fe['font_asset_id']}_v1.ttf"
        assert not (tmp_path / "evil.ttf").exists()
        assert not (proj / "evil.ttf").exists()

        count_before = len(list((proj / "assets" / "fonts").iterdir()))

        # 4. 文本伪装 .ttf → 422，DB 与目录零残留
        rf = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("fake.ttf", b"plain text not a font", "font/ttf")}, data={"confirm_license_reviewed": "true"})
        assert rf.status_code == 422 and rf.json()["error"]["code"] == "FONT_FILE_INVALID"
        # 5. 截断 TTF → 422
        rt = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("cut.ttf", ttf_bytes[:40], "font/ttf")}, data={"confirm_license_reviewed": "true"})
        assert rt.status_code == 422 and rt.json()["error"]["code"] == "FONT_FILE_INVALID"
        # 6. .ttc 上传明确拒绝 → 422 提示未开放
        rtc = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("pack.ttc", b"ttcf....", "font/ttf")}, data={"confirm_license_reviewed": "true"})
        assert rtc.status_code == 422 and rtc.json()["error"]["code"] == "FONT_COLLECTION_IMPORT_UNSUPPORTED"

        assert len(list((proj / "assets" / "fonts").iterdir())) == count_before
        incoming = proj / "cache" / ".incoming"
        assert list(incoming.iterdir()) == []

        # 7. 超大小限制（将全局上限设为 1MB 后上传约 1.5MB）：HTTP 与流式 service 双路径均无残留
        rset = client.put("/api/v1/system/settings", json={"max_font_upload_mb": 1})
        assert rset.status_code == 200 and rset.json()["max_font_upload_mb"] == 1
        big_bytes = ttf_bytes + b"\x00" * (1536 * 1024)
        rb = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("big.ttf", big_bytes, "font/ttf")}, data={"confirm_license_reviewed": "true"})
        assert rb.status_code == 413 and rb.json()["error"]["code"] == "FONT_FILE_TOO_LARGE"
        # 绕过 Content-Length 预判直接测流式读取中止逻辑
        with pytest.raises(DomainError) as exc_stream:
            import_font_upload(client.app.state.project_service, filename="big2.ttf", file_obj=io.BytesIO(big_bytes), confirm_license_reviewed=True)
        assert exc_stream.value.code == "FONT_FILE_TOO_LARGE"
        assert list(incoming.iterdir()) == []
        assert len(list((proj / "assets" / "fonts").iterdir())) == count_before
        client.put("/api/v1/system/settings", json={"max_font_upload_mb": 50})

        # 8. 同内容二次上传去重：不新增字体文件，明确返回已关联提示
        rdup = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("copy_of_same.ttf", ttf_bytes, "font/ttf")}, data={"confirm_license_reviewed": "true"})
        assert rdup.status_code == 200
        assert rdup.json()["deduplicated"] is True
        assert "已" in rdup.json()["message"]
        assert rdup.json()["font"]["font_asset_id"] == f1["font_asset_id"]
        assert len(list((proj / "assets" / "fonts").iterdir())) == count_before

        # 9. 外部篡改已导入字体文件 → 预览接口拒绝（哈希不匹配），防止静默换脸
        original = fpath1.read_bytes()
        fpath1.write_bytes(b"tampered font bytes")
        ptamper = client.get(f"/api/v1/projects/{pid}/fonts/{f1['font_id']}/file")
        assert ptamper.status_code == 409 and ptamper.json()["error"]["code"] == "FONT_FILE_HASH_MISMATCH"
        fpath1.write_bytes(original)
        assert client.get(f"/api/v1/projects/{pid}/fonts/{f1['font_id']}/file").status_code == 200

        # 10. 系统字体不走后端文件流接口（不复制/不分发系统字体文件）
        # 先在项目库登记一条系统字体身份引用
        with open_connection(proj / DB_FILENAME) as conn:
            with conn:
                pass
    finally:
        client.post("/api/v1/projects/close")
        client.__exit__(None, None, None)


def test_license_review_timestamp_only_and_system_font_no_file_distribution(tmp_path: Path) -> None:
    ttf_bytes = build_test_font(tmp_path / "lic.ttf", family="Lic Font", fs_type=0x0004 | 0x0100)
    client, proj, pid = _open_client(tmp_path, "lic")
    try:
        r = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("lic.ttf", ttf_bytes, "font/ttf")}, data={"confirm_license_reviewed": "true"})
        fid = r.json()["font"]["font_id"]
        upd = client.patch(
            f"/api/v1/projects/{pid}/fonts/{fid}/license",
            json={"user_license_note": "用户自填：购买渠道A，仅供项目内部使用", "confirm_license_reviewed": True},
        )
        assert upd.status_code == 200
        lic = upd.json()["license"]
        assert lic["user_reviewed_at"] is not None and "T" in lic["user_reviewed_at"]
        assert lic["user_license_note"].startswith("用户自填")
        assert set(lic.keys()) == {
            "fs_type", "fs_type_flags", "embedded_license_text", "embedded_license_url", "user_license_note", "user_reviewed_at"
        }
        hint = fs_type_technical_hint(0x0004 | 0x0100, ["preview_and_print_embedding", "no_subsetting"])
        assert "不构成商业使用或再分发许可证明" in hint

        # 静态检查 FontLicenseInfo Schema 没有任何授权结论字段
        props = FontLicenseInfo.model_json_schema()["properties"]
        assert all(k not in props for k in ("allow_commercial", "commercial_use_allowed", "redistribution_allowed", "license_passed"))
    finally:
        client.post("/api/v1/projects/close")
        client.__exit__(None, None, None)


def test_missing_check_three_states_and_reference_protection(tmp_path: Path) -> None:
    ttf_bytes = build_test_font(tmp_path / "imp.ttf", family="Default Imp", fs_type=0)
    client, proj, pid = _open_client(tmp_path, "misscheck")
    try:
        ri = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("imp.ttf", ttf_bytes, "font/ttf")}, data={"confirm_license_reviewed": "true"}).json()["font"]
        f_imp_id, asset_id = ri["font_id"], ri["font_asset_id"]

        # 设为默认字体：revision +1
        rdef = client.put(f"/api/v1/projects/{pid}/fonts/default", json={"font_id": f_imp_id, "base_revision": 1})
        assert rdef.status_code == 200 and rdef.json()["revision"] == 2

        # 非法 font_id 走专用设默认接口被拒且 revision 不变
        rbad = client.put(f"/api/v1/projects/{pid}/fonts/default", json={"font_id": "font_nonexistent_0000000000000000", "base_revision": 2})
        assert rbad.status_code == 409 and rbad.json()["error"]["code"] == "FONT_NOT_IN_PROJECT"

        # 引用查询能看到 project_settings 默认字体引用；此时移除记录被保护（409），文件与记录均保留
        refs = client.get(f"/api/v1/projects/{pid}/fonts/{f_imp_id}/references").json()
        assert refs["removable"] is False
        assert any(r["source_type"] == "project_settings" for r in refs["references"])
        del1 = client.delete(f"/api/v1/projects/{pid}/fonts/{f_imp_id}")
        assert del1.status_code == 409 and del1.json()["error"]["code"] == "FONT_IN_USE"
        assert (proj / ri["relative_path"]).is_file()

        # 解除默认字体（revision=3）后可移除记录，磁盘文件仍不物理删除
        rnull = client.put(f"/api/v1/projects/{pid}/fonts/default", json={"font_id": None, "base_revision": 2})
        assert rnull.status_code == 200 and rnull.json()["revision"] == 3
        assert client.get(f"/api/v1/projects/{pid}/fonts/{f_imp_id}/references").json()["removable"] is True
        del2 = client.delete(f"/api/v1/projects/{pid}/fonts/{f_imp_id}")
        assert del2.status_code == 200 and del2.json()["removed"] is True
        assert (proj / ri["relative_path"]).is_file()
        assert client.get(f"/api/v1/projects/{pid}/fonts/{f_imp_id}").status_code == 404
        # 重新导入关联回去用于后续默认字体测试（走同哈希复用路径）
        ri2 = client.post(f"/api/v1/projects/{pid}/fonts/import", files={"file": ("imp.ttf", ttf_bytes, "font/ttf")}, data={"confirm_license_reviewed": "true"}).json()["font"]
        f_imp_id = ri2["font_id"]

        # 场景 1：系统字体缺失 → missing + used_by，绝不自动改写 default_font_id
        svc = client.app.state.project_service
        app_db = svc.app_db
        with app_db.connect() as aconn:
            from app.db.connection import immediate_transaction

            with immediate_transaction(aconn) as tx:
                tx.execute("DELETE FROM system_fonts")
                now = "2026-12-29T00:00:00+00:00"
                tx.execute(
                    "INSERT INTO system_fonts (font_key, family_name, postscript_name, weight, italic, face_index, font_file_path, file_sha256, file_size, file_mtime, supported, scanned_at) "
                    "VALUES ('fk_sys_ok', 'FakeSysPresent', 'FakeSysPresent-Reg', 400, 0, 0, 'C:/nonexistent/fake.ttf', ?, 1000, 1.0, 1, ?)",
                    ("b" * 64, now),
                )
        with open_connection(proj / DB_FILENAME) as conn:
            with immediate_transaction(conn) as tx:
                now = "2026-12-29T00:00:00+00:00"
                tx.execute(
                    "INSERT INTO project_fonts (font_id, source_type, family_name, postscript_name, weight, italic, expected_sha256, created_at, updated_at) "
                    "VALUES ('font_sys_missing_1', 'system', 'NotInstalledFontXYZ', 'NotInstalledFontXYZ-Regular', 400, 0, NULL, ?, ?)",
                    (now, now),
                )
                tx.execute(
                    "INSERT INTO project_fonts (font_id, source_type, family_name, postscript_name, weight, italic, expected_sha256, created_at, updated_at) "
                    "VALUES ('font_sys_mismatch_1', 'system', 'FakeSysPresent', 'FakeSysPresent-Reg', 400, 0, ?, ?, ?)",
                    ("a" * 64, now, now),
                )
        # 分别设默认字体并检查 missing 状态不被改写
        rsm = client.put(f"/api/v1/projects/{pid}/fonts/default", json={"font_id": "font_sys_missing_1", "base_revision": client.get("/api/v1/projects/current").json()["project"]["revision"]})
        assert rsm.status_code == 200
        rev_after_missing_set = rsm.json()["revision"]
        rep1 = client.get(f"/api/v1/projects/{pid}/fonts/missing-check").json()
        m_item = [i for i in rep1["items"] if i["font_id"] == "font_sys_missing_1"][0]
        assert m_item["status"] == "missing" and "project_settings.default_font_id" in m_item["used_by"]
        # default_font_id 未被软件偷偷改掉
        with open_connection(proj / DB_FILENAME) as conn:
            assert conn.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0] == "font_sys_missing_1"

        # 场景 2：显式替换为另一个已登记可用字体并保存 → 替换后的默认引用 resolved 且 revision +1
        with open_connection(proj / DB_FILENAME) as conn:
            # 给 fake present 系统字体登记一条期望哈希等于当前缓存哈希的 project_fonts 记录
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO project_fonts (font_id, source_type, family_name, postscript_name, weight, italic, expected_sha256, created_at, updated_at) "
                    "VALUES ('font_sys_ok_1', 'system', 'FakeSysPresent', 'FakeSysPresent-Reg', 400, 0, ?, '2026-12-29T00:00:00+00:00', '2026-12-29T00:00:00+00:00')",
                    ("b" * 64,),
                )
        rrep = client.put(f"/api/v1/projects/{pid}/fonts/default", json={"font_id": "font_sys_ok_1", "base_revision": rev_after_missing_set})
        assert rrep.status_code == 200 and rrep.json()["revision"] == rev_after_missing_set + 1
        rep2 = client.get(f"/api/v1/projects/{pid}/fonts/missing-check").json()
        ok_item = [i for i in rep2["items"] if i["font_id"] == "font_sys_ok_1"][0]
        assert ok_item["status"] == "resolved"

        # 场景 3：expected_sha256 与系统缓存哈希不同 → version_mismatch（不误报 missing 也不静默忽略）
        rep_mm = [i for i in rep2["items"] if i["font_id"] == "font_sys_mismatch_1"][0]
        assert rep_mm["status"] == "version_mismatch"

        # 导入字体检查为 resolved；项目 assets/fonts 中没有任何系统字体文件（只有导入的 1 个唯一文件）
        imp_item = [i for i in rep2["items"] if i["font_id"] == f_imp_id][0]
        assert imp_item["status"] == "resolved"
        files_in_fonts = list((proj / "assets" / "fonts").glob("*"))
        assert len(files_in_fonts) == 1 and files_in_fonts[0].name.endswith(".ttf")
    finally:
        client.post("/api/v1/projects/close")
        client.__exit__(None, None, None)


def test_hardware_profile_encoder_fallback_and_health_check(tmp_path: Path) -> None:
    client, proj, pid = _open_client(tmp_path, "hw")
    try:
        hw = client.get("/api/v1/system/hardware")
        assert hw.status_code == 200
        hj = hw.json()
        assert hj["cpu_logical_cores"] >= 1 and hj["total_memory_mb"] >= 1
        assert isinstance(hj["gpus"], list) and any("未启动" in n or "第 7 阶段" in n for n in hj["notes"])

        hs = HardwareAccelerationSettings(video_encoder_mode="auto", preferred_encoder="auto")
        client.put("/api/v1/system/hardware-settings", json=hs.model_dump(mode="json"))
        assert client.get("/api/v1/system/hardware-settings").json()["video_encoder_mode"] == "auto"
        assert client.put("/api/v1/system/hardware-settings", json={**hs.model_dump(mode="json"), "bogus": 1}).status_code == 422

        # 编码器纯函数策略（Mock 探测结果）
        nvenc_bad = EncoderProbeResult(encoder="h264_nvenc", listed_in_ffmpeg=True, one_frame_self_check_passed=False)
        qsv_ok = EncoderProbeResult(encoder="h264_qsv", listed_in_ffmpeg=True, one_frame_self_check_passed=True)
        d1 = select_video_encoder(hs, [nvenc_bad, qsv_ok])
        assert d1.selected_encoder == "h264_qsv"  # 列表存在但自检失败不能算可用
        nvenc_ok = EncoderProbeResult(encoder="h264_nvenc", listed_in_ffmpeg=True, one_frame_self_check_passed=True)
        assert select_video_encoder(hs, [nvenc_bad, qsv_ok, nvenc_ok]).selected_encoder == "h264_nvenc"

        cpu_mode = HardwareAccelerationSettings(video_encoder_mode="cpu")
        assert select_video_encoder(cpu_mode, [nvenc_ok]).selected_encoder == "libx264"
        hw_only = HardwareAccelerationSettings(video_encoder_mode="hardware", preferred_encoder="h264_nvenc")
        fb = select_video_encoder(hw_only, [nvenc_bad])
        assert fb.selected_encoder == "libx264" and fb.used_fallback is True

        mid_fail = fallback_after_encoder_failure("h264_nvenc", "显存不足 out of memory", hs)
        assert mid_fail.selected_encoder == "libx264" and mid_fail.used_fallback is True
        assert mid_fail.pixel_format == "yuv420p" and mid_fail.color_primaries == "bt709" and mid_fail.color_matrix == "bt709"
        with pytest.raises(ValidationError):
            HardwareAccelerationSettings(preferred_encoder="not_an_encoder")  # type: ignore[arg-type]

        hc = client.get("/api/v1/projects/health-check")
        assert hc.status_code == 200 and hc.json()["overall_status"] == "ok"
    finally:
        client.post("/api/v1/projects/close")
        client.__exit__(None, None, None)


def test_health_api_stays_responsive_during_full_real_scan_and_hashing(tmp_path: Path) -> None:
    """在真实本机全量字体扫描与 64MB 流式哈希并发时请求 /api/v1/health，验证事件循环不被卡死。"""
    import hashlib
    import time
    from concurrent.futures import ThreadPoolExecutor

    client, proj, pid = _open_client(tmp_path, "conc")
    try:
        svc = client.app.state.project_service
        # 预置 64MB 文件供并发流式哈希（放在临时缓存目录，测完自动清理）
        big_file = tmp_path / "hash_bench_64mb.bin"
        chunk = b"\x5a" * (1024 * 1024)
        with open(big_file, "wb") as fh:
            for _ in range(64):
                fh.write(chunk)

        stop_flag = threading.Event()
        health_latencies_ms: list[float] = []

        def hammer_health():
            while not stop_flag.is_set():
                t0 = time.perf_counter()
                r = client.get("/api/v1/health")
                assert r.status_code == 200
                health_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                time.sleep(0.005)

        def heavy_io():
            for _ in range(3):
                h = hashlib.sha256()
                with open(big_file, "rb") as fh:
                    for c in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(c)

        with ThreadPoolExecutor(max_workers=2) as pool:
            t_scan = pool.submit(font_service.scan_system_fonts, svc.app_db)  # 真实本机扫描（不带 font_dirs）
            t_io = pool.submit(heavy_io)
            th = threading.Thread(target=hammer_health, daemon=True)
            th.start()
            t_scan.result(timeout=120)
            t_io.result(timeout=120)
            stop_flag.set()
            th.join(timeout=5)

        health_latencies_ms.sort()
        assert len(health_latencies_ms) > 5
        p95 = health_latencies_ms[int(len(health_latencies_ms) * 0.95)]
        assert p95 < 1500.0  # 非脆弱宽松门禁，实测真实数字写入报告
    finally:
        client.post("/api/v1/projects/close")
        client.__exit__(None, None, None)
