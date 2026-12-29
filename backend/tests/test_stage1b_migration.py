"""阶段 1B T1：0001→0002 旧项目兼容升级、在线保护备份、故障回滚恢复、app.db 与默认字体约束测试。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import DEFAULT_MIGRATIONS_DIR, LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, apply_migrations, current_db_version
from app.main import create_app
from app.schemas.management import AppRuntimeSettingsPatch
from app.schemas.persistence import SaveProjectRequest
from app.schemas.reliability import AutosaveDraftContent, AutosaveDraftRequest, RestoreBackupRequest
from app.schemas.system import HardwareAccelerationSettings
from app.services.app_db_service import AppDbService
from app.services.backup_service import list_backups, restore_backup
from app.services.project_service import ProjectService, _upsert_settings_row
from app.services.recovery_service import list_recovery_candidates, write_autosave_draft
from app.services.snapshot_service import OBJECT_TYPE_PROJECT, PROJECT_SNAPSHOT_FILENAME, expected_project_content_sha, export_project_snapshot


def _make_cfg(tmp_path: Path, name: str = "home") -> AppConfig:
    return AppConfig(dvds_home=str(tmp_path / name), enable_file_logging=False, session_timeout_sec=30.0)


def _build_real_v1_project(tmp_path: Path, dirname: str = "v1_project") -> tuple[Path, str]:
    """构造一个真正只含 0001_core.sql 八张表的 1A 项目目录（revision=3，含媒体设置与已同步 JSON 快照）。"""
    proj = tmp_path / dirname
    proj.mkdir(parents=True)
    db_path = proj / DB_FILENAME
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    pid = "proj_11111111111111111111111111111111"
    with closing(open_connection(db_path)) as conn:
        ver = apply_migrations(conn)  # 默认 1A 迁移目录 → 仅 v1
        assert ver == 1
        with immediate_transaction(conn) as tx:
            tx.execute(
                "INSERT INTO project_meta (id, project_id, name, description, schema_version, revision, created_at, updated_at, last_opened_at, closed_cleanly) "
                "VALUES (1, ?, '旧版1A项目', '1A 阶段留下的描述', 1, 3, ?, ?, ?, 1)",
                (pid, now_iso, now_iso, now_iso),
            )
            _upsert_settings_row(tx, __import__("app.schemas.project", fromlist=["ProjectMediaSettings"]).ProjectMediaSettings(width=1280, height=720, fps_num=30000, fps_den=1001), None)
            tx.execute(
                "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at) "
                "VALUES (?, ?, ?, 1, 3, ?, 'synced', ?)",
                (OBJECT_TYPE_PROJECT, pid, PROJECT_SNAPSHOT_FILENAME, "", now_iso),
            )
        entity = ProjectService(_make_cfg(tmp_path))._read_entity_locked(conn)[0]
        sha = export_project_snapshot(proj, entity)
        tx_sha = expected_project_content_sha(entity)
        assert sha == tx_sha
        conn.execute("UPDATE json_snapshots SET content_sha256=? WHERE object_id=?", (sha, pid))
    return proj, pid


def test_v1_upgrade_requires_confirmation_and_auto_backup_via_http(tmp_path: Path) -> None:
    proj, pid = _build_real_v1_project(tmp_path)
    cfg = _make_cfg(tmp_path)

    # 只读预检：不修改库版本
    svc_inspect = ProjectService(cfg)
    info = svc_inspect.inspect_project(proj)
    assert info.requires_migration is True and info.db_schema_version == 1 and info.target_db_schema_version == LATEST_PROJECT_DB_VERSION

    app = create_app(cfg)
    with TestClient(app) as client:
        r_refuse = client.post("/api/v1/projects/open", json={"directory": str(proj), "confirm_migration": False})
        assert r_refuse.status_code == 409
        assert r_refuse.json()["error"]["code"] == "PROJECT_MIGRATION_REQUIRED"

        # 拒绝打开后库仍为 0001，且没有 0002 新表
        with closing(open_connection(proj / DB_FILENAME)) as raw:
            assert current_db_version(raw, PROJECT_MIGRATIONS_DIR) == 1
            assert raw.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='project_fonts'").fetchone() is None

        r_ok = client.post("/api/v1/projects/open", json={"directory": str(proj), "confirm_migration": True})
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body["project"]["name"] == "旧版1A项目" and body["project"]["description"] == "1A 阶段留下的描述"
        assert body["project"]["revision"] == 3  # 原 revision 完整保留
        assert body["project"]["schema_version"] == 1  # 业务 schema_version 保持 1
        assert body["project"]["settings"]["width"] == 1280 and body["project"]["settings"]["fps_num"] == 30000
        assert body["db_schema_version"] == LATEST_PROJECT_DB_VERSION and body["migrated_from_db_version"] == 1
        assert any(w["code"] == "DB_SCHEMA_MIGRATED" for w in body["warnings"])

        # project.json 与 SQLite 一致
        import json

        snap = json.loads((proj / "project.json").read_text(encoding="utf-8"))
        assert snap["_snapshot"]["revision"] == 3 and snap["data"]["revision"] == 3

        # 迁移前自动备份存在，且是独立 DELETE 单文件（版本为 1）
        bkp_resp = client.get("/api/v1/projects/backups")
        pre_bkps = [b for b in bkp_resp.json()["backups"] if b["kind"] == "pre_migrate"]
        assert len(pre_bkps) == 1
        bfile = proj / pre_bkps[0]["relative_path"]
        raw_b = sqlite3.connect(str(bfile))
        try:
            assert raw_b.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
            assert raw_b.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
        finally:
            raw_b.close()

        # app.db 已落 DVDS_HOME，并登记了该项目
        app_db_path = Path(cfg.dvds_home) / "app.db"
        assert app_db_path.is_file()
        conn_app = sqlite3.connect(str(app_db_path))
        try:
            assert conn_app.execute("SELECT COUNT(*) FROM project_registry WHERE project_id=?", (pid,)).fetchone()[0] == 1
            assert conn_app.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 2
        finally:
            conn_app.close()
        client.post("/api/v1/projects/close")


def test_migration_mid_failure_rolls_back_and_pre_backup_can_restore(tmp_path: Path, monkeypatch) -> None:
    proj, _ = _build_real_v1_project(tmp_path, "v1_fault")
    svc = ProjectService(_make_cfg(tmp_path))

    import app.services.project_service as ps_mod

    real_apply = ps_mod.apply_migrations

    def injected_failure(conn, migrations_dir=None, **kwargs):
        with immediate_transaction(conn) as tx:
            tx.execute("CREATE TABLE injected_half_way (id INTEGER)")
            tx.execute("UPDATE project_meta SET name='SHOULD_ROLL_BACK' WHERE id=1")
            raise RuntimeError("注入迁移中途崩溃")

    monkeypatch.setattr(ps_mod, "apply_migrations", injected_failure)
    with pytest.raises(DomainError) as exc:
        svc.open_project(proj, allow_migration=True)
    assert exc.value.code == "MIGRATION_FAILED_ROLLED_BACK"
    pre_bkp_id = exc.value.details["pre_migrate_backup_id"]
    assert svc.is_open is False

    monkeypatch.setattr(ps_mod, "apply_migrations", real_apply)

    # 数据库完好回滚：表结构版本仍为 1，无半建表，原数据未变
    with closing(open_connection(proj / DB_FILENAME)) as conn:
        assert conn.execute("SELECT name FROM project_meta WHERE id=1").fetchone()[0] == "旧版1A项目"
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 1
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='injected_half_way'").fetchone() is None
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # 正常打开（升级至 v2）后，用迁移前备份恢复，验证可完整找回 1A 原状态
    assert svc.open_project(proj, allow_migration=True).migrated_from_db_version == 1
    assert list_backups(svc).backups
    res = restore_backup(svc, RestoreBackupRequest(backup_id=pre_bkp_id, confirm=True))
    assert res.restored and res.restored_revision == 3
    svc.close_project()

    check = sqlite3.connect(str(proj / DB_FILENAME))
    try:
        assert check.execute("SELECT name, revision FROM project_meta WHERE id=1").fetchone() == ("旧版1A项目", 3)
        assert check.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == LATEST_PROJECT_DB_VERSION
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()


def test_default_font_validation_and_close_discards_drafts_and_appdb_settings(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    svc = ProjectService(cfg)
    from app.schemas.persistence import CreateProjectRequest

    opened = svc.create_project(CreateProjectRequest(directory=str(tmp_path / "p"), name="P"))
    assert opened.db_schema_version == LATEST_PROJECT_DB_VERSION and opened.default_font_id is None

    # 通用 save_project 允许保存外部字体引用字符串（1A 兼容），后续由 missing-check 如实报告缺失；
    # 字体面板的“设为默认字体”严格校验由 font_service.set_default_font 负责（在 T2 测试中验证）。
    saved_ref = svc.save_project(SaveProjectRequest(command_id="setunresolved1", base_revision=1, default_font_id="font_missing_external_ref"))
    assert saved_ref.revision == 2 and saved_ref.snapshot_synced
    with closing(open_connection(tmp_path / "p" / DB_FILENAME)) as conn:
        now = datetime.now(timezone.utc).isoformat()
        with immediate_transaction(conn) as tx:
            tx.execute(
                "INSERT INTO project_fonts (font_id, source_type, family_name, created_at, updated_at) VALUES ('font_test_system_1', 'system', 'Arial', ?, ?)",
                (now, now),
            )
    saved = svc.save_project(SaveProjectRequest(command_id="setgoodfont01", base_revision=2, default_font_id="font_test_system_1"))
    assert saved.revision == 3 and saved.snapshot_synced

    # 自动保存写入草稿后正常关闭 → 草稿标 discarded 不弹出崩溃恢复，revision 与 project.json 不变
    write_autosave_draft(svc, AutosaveDraftRequest(base_revision=3, content=AutosaveDraftContent(name="崩溃草稿测试")))
    assert len(list_recovery_candidates(svc).items) == 1
    svc.close_project()

    reopened = svc.open_project(tmp_path / "p")
    assert reopened.default_font_id == "font_test_system_1" and reopened.project.revision == 3
    assert list_recovery_candidates(svc).items == []
    svc.close_project()

    # app.db 全局强类型设置持久化
    app_db = AppDbService(cfg)
    assert app_db.get_runtime_settings().include_imported_fonts_in_package is False
    upd = app_db.update_runtime_settings(AppRuntimeSettingsPatch(max_font_upload_mb=1, autosave_interval_sec=2, autosave_enabled=True))
    assert upd.max_font_upload_mb == 1 and upd.autosave_interval_sec == 2
    assert AppDbService(cfg).get_runtime_settings().max_font_upload_mb == 1
    app_db.save_hardware_settings(HardwareAccelerationSettings(video_encoder_mode="hardware", preferred_encoder="h264_nvenc"))
    assert AppDbService(cfg).get_hardware_settings().preferred_encoder == "h264_nvenc"
    assert DEFAULT_MIGRATIONS_DIR != PROJECT_MIGRATIONS_DIR
