"""SQLite 连接参数、表结构、迁移器与版本兼容拒绝测试。"""
from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, open_connection
from app.db.migrator import DEFAULT_MIGRATIONS_DIR, apply_migrations, discover_migrations
from app.schemas.persistence import CreateProjectRequest
from app.services.project_service import ProjectService

EXPECTED_TABLES = {
    "schema_migrations",
    "project_meta",
    "project_settings",
    "json_snapshots",
    "operation_journal",
    "project_sessions",
    "recovery_snapshots",
    "file_operation_journal",
}


def test_connection_pragmas_and_core_tables(tmp_path: Path) -> None:
    db_path = tmp_path / DB_FILENAME
    with closing(open_connection(db_path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000

        version = apply_migrations(conn)
        assert version == 1
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
        }
        assert tables == EXPECTED_TABLES

        # 外键与索引已建立，迁移重复执行幂等
        apply_migrations(conn)
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 1

        meta_cols = {r[1] for r in conn.execute("PRAGMA table_info(project_meta)").fetchall()}
        assert {"origin_project_id", "origin_revision", "revision"} <= meta_cols
        settings_cols = {r[1] for r in conn.execute("PRAGMA table_info(project_settings)").fetchall()}
        assert "default_font_id" in settings_cols and "width" in settings_cols


def test_migration_checksum_tamper_detected(tmp_path: Path) -> None:
    mig_copy = tmp_path / "migs"
    shutil.copytree(DEFAULT_MIGRATIONS_DIR, mig_copy)
    db_path = tmp_path / "mig_test.sqlite3"
    with closing(open_connection(db_path)) as conn:
        apply_migrations(conn, mig_copy)
        sql_file = mig_copy / "0001_core.sql"
        sql_file.write_text(sql_file.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")
        with pytest.raises(DomainError) as exc:
            apply_migrations(conn, mig_copy)
        assert exc.value.code == "MIGRATION_CHECKSUM_MISMATCH"


def test_newer_database_version_refused_on_open(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "dvds_home"))
    service = ProjectService(cfg)
    created = service.create_project(CreateProjectRequest(directory=str(tmp_path / "proj"), name="版本测试"))
    service.close_project()

    db_path = tmp_path / "proj" / DB_FILENAME
    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at, checksum_sha256) VALUES (999, '0999_future.sql', '2026-12-29T00:00:00+00:00', ?)",
        ("0" * 64,),
    )
    raw_conn.commit()
    raw_conn.close()

    with pytest.raises(DomainError) as exc:
        service.open_project(tmp_path / "proj")
    assert exc.value.code == "UNSUPPORTED_PROJECT_VERSION"
    assert service.is_open is False

    # 确认拒绝打开时未改动任何已有业务数据或表结构
    check = sqlite3.connect(str(db_path))
    try:
        assert check.execute("SELECT revision FROM project_meta").fetchone()[0] == 1
        assert check.execute("SELECT name FROM project_meta").fetchone()[0] == "版本测试"
    finally:
        check.close()


def test_migrator_discovers_single_v1() -> None:
    migs = discover_migrations()
    assert [m.version for m in migs] == [1]
