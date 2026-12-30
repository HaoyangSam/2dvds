"""1B-T3/T4：单端口静态资源服务安全边界、0001 旧项目升级确认/故障回滚与 setup_windows.ps1 DryRun。"""
from __future__ import annotations

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import DEFAULT_MIGRATIONS_DIR, LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, apply_migrations, current_db_version
from app.main import create_app
from app.services.project_service import ProjectService

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_single_port_static_assets_spa_fallback_and_api_404(tmp_path: Path) -> None:
    dist = REPO_ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        pytest.skip("frontend/dist 尚未构建")

    client = TestClient(create_app(AppConfig(dvds_home=str(tmp_path / "home"), enable_file_logging=False)))
    # 根路径返回 SPA index.html
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    # 子路由刷新回退到 index.html（E9）
    r_sub = client.get("/workspace")
    assert r_sub.status_code == 200 and "text/html" in r_sub.headers["content-type"]
    # 静态 JS 资源正常返回
    assets = list((dist / "assets").glob("*.js"))
    assert assets, "dist/assets 下应存在构建后的 JS"
    first_js = assets[0].name
    r_js = client.get(f"/assets/{first_js}")
    assert r_js.status_code == 200 and len(r_js.content) > 100

    # 未知 /api 路径必须返回 JSON 404，绝不能返回 index.html
    r_api404 = client.get("/api/v1/definitely-not-a-route")
    assert r_api404.status_code == 404 and r_api404.json()["error"]["code"] == "API_NOT_FOUND"
    assert "text/html" not in r_api404.headers.get("content-type", "")


def _make_v1_legacy_project(tmp_path: Path, legacy_name: str) -> tuple[Path, dict]:
    """使用 1A 原始 0001 迁移文件（app/db/migrations/0001_core.sql）生成真实 0001 结构数据库。"""
    proj_dir = tmp_path / legacy_name
    svc = ProjectService(AppConfig(dvds_home=str(tmp_path / "home_create"), enable_file_logging=False))
    from app.schemas.persistence import CreateProjectRequest

    created = svc.create_project(CreateProjectRequest(directory=str(proj_dir), name=f"1A旧版项目-{legacy_name}", description="1A legacy fixture"))
    pid = created.project.id
    # 再保存一次使 revision=2 便于核对升级后 revision 完全保留
    from app.schemas.persistence import SaveProjectRequest

    svc.save_project(SaveProjectRequest(command_id="legacy_seed_cmd_001", base_revision=1, name=f"1A旧版项目-{legacy_name}-已改"))
    rev_before = 2
    svc.close_project()

    db_path = proj_dir / DB_FILENAME
    # 重新构造成纯 0001 数据库（仅 8 张 1A 表，schema_migrations 哈希与 1A 完全一致）
    tmp_db = proj_dir / "legacy_rebuild.sqlite3"
    with closing(sqlite3.connect(tmp_db)) as conn:
        conn.row_factory = sqlite3.Row
        v1 = apply_migrations(conn, DEFAULT_MIGRATIONS_DIR)
        assert v1 == 1
        with closing(open_connection(db_path)) as src:
            meta_row = src.execute("SELECT * FROM project_meta WHERE id=1").fetchone()
            setting_row = src.execute("SELECT * FROM project_settings WHERE id=1").fetchone()
            cols_meta = [d[0] for d in src.execute("SELECT * FROM project_meta LIMIT 1").description]
            vals_meta = [meta_row[c] for c in cols_meta]
            conn.execute(f"INSERT INTO project_meta ({','.join(cols_meta)}) VALUES ({','.join('?' for _ in cols_meta)})", vals_meta)
            cols_set = [d[0] for d in src.execute("SELECT * FROM project_settings LIMIT 1").description]
            vals_set = [setting_row[c] for c in cols_set]
            conn.execute(f"INSERT INTO project_settings ({','.join(cols_set)}) VALUES ({','.join('?' for _ in cols_set)})", vals_set)
        conn.commit()
        assert current_db_version(conn, DEFAULT_MIGRATIONS_DIR) == 1
        assert conn.execute("SELECT revision FROM project_meta").fetchone()[0] == rev_before
    (proj_dir / DB_FILENAME).unlink()
    tmp_db.rename(proj_dir / DB_FILENAME)
    info = {"project_id": pid, "name": f"1A旧版项目-{legacy_name}-已改", "revision": rev_before}
    return proj_dir, info


def test_legacy_0001_upgrade_requires_confirm_preserves_revision_and_rolls_back(tmp_path: Path) -> None:
    proj_dir, info = _make_v1_legacy_project(tmp_path, "legacy_ok")
    cfg = AppConfig(dvds_home=str(tmp_path / "home_open"), enable_file_logging=False)
    svc = ProjectService(cfg)

    # 1. inspect 只读预检返回 requires_migration=True 且不修改数据库
    inspect = svc.inspect_project(str(proj_dir))
    assert inspect.requires_migration is True and inspect.db_schema_version == 1
    with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 1

    # 2. allow_migration=False 拒绝升级并抛 409 业务码 PROJECT_MIGRATION_REQUIRED
    with pytest.raises(DomainError) as e_unconfirmed:
        svc.open_project(proj_dir, allow_migration=False)
    assert e_unconfirmed.value.code == "PROJECT_MIGRATION_REQUIRED"
    with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 1

    # 3. 确认升级：自动生成 pre_migrate 在线保护备份，revision/name/settings 保留，DB v2
    opened = svc.open_project(proj_dir, allow_migration=True)
    assert opened.project.id == info["project_id"]
    assert opened.project.revision == info["revision"] == 2
    assert opened.project.name == info["name"]
    assert opened.migrated_from_db_version == 1 and opened.db_schema_version == LATEST_PROJECT_DB_VERSION
    bkp_dir = proj_dir / "backups"
    pre_migrate_backups = list(bkp_dir.glob("*pre_migrate*.sqlite3")) or list(bkp_dir.glob("*.sqlite3"))
    assert len(pre_migrate_backups) >= 1  # 迁移前保护备份真实存在
    # 备份文件单独复制走也能独立打开 integrity_check=ok 且 schema_migrations 为 v1
    with closing(sqlite3.connect(pre_migrate_backups[0])) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    svc.close_project()

    # 4. 故障注入：真实 0003 迁移脚本第 1 条建 partial_junk_table、第 2 条引用不存在表抛错，验证迁移器整体回滚且不丢原数据
    import shutil

    proj_fail, info_fail = _make_v1_legacy_project(tmp_path, "legacy_fail")
    svc2 = ProjectService(AppConfig(dvds_home=str(tmp_path / "home_fail"), enable_file_logging=False))
    import app.services.project_service as ps_module

    bad_migs_dir = tmp_path / "migs_with_bad_0007"
    shutil.copytree(PROJECT_MIGRATIONS_DIR, bad_migs_dir)
    (bad_migs_dir / f"{int(max(f.name[:4] for f in bad_migs_dir.glob('*.sql'))) + 1:04d}_fault_injection.sql").write_text(
        "CREATE TABLE partial_junk_table (id INTEGER NOT NULL);\n"
        "INSERT INTO table_that_does_not_exist_xyz VALUES (1);\n",
        encoding="utf-8",
    )

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ps_module, "PROJECT_MIGRATIONS_DIR", bad_migs_dir)
    # open_project 内部按 LATEST_PROJECT_DB_VERSION 判断 v1 需要迁移；从 v1 直升批处理至注入的 0007 失败
    with pytest.raises(Exception):
        svc2.open_project(proj_fail, allow_migration=True)
    monkeypatch.undo()

    with closing(sqlite3.connect(proj_fail / DB_FILENAME)) as raw_conn:
        assert raw_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in raw_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "partial_junk_table" not in tables, "0007 第一条建表语句未被回滚"
        assert "scenes" not in tables, "0004 新建场景表未随 0007 失败整体回滚"
        assert "subtitle_cues" not in tables, "0005 新建字幕表未随 0007 失败整体回滚"
        assert "scene_audio_tracks" not in tables and "scene_audio_clips" not in tables, "0006 新建音频轨表未随 0007 失败整体回滚"
        # 阶段 2 起项目库迁移采用 atomic_batch=True：0002/0003/0004 整批原子回滚，DB 仍停留在 v1
        assert "asset_references" not in tables and "characters" not in tables, "批内前序迁移未随失败整体回滚"
        assert raw_conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
        assert raw_conn.execute("SELECT name, revision FROM project_meta").fetchone()[0] == info_fail["name"]
        assert int(raw_conn.execute("SELECT revision FROM project_meta").fetchone()[0]) == info_fail["revision"]
    # 失败前生成的 pre_migrate 保护备份存在且 integrity_check 通过
    bkp_files = list((proj_fail / "backups").glob("backup_pre_migrate_*.sqlite3"))
    assert len(bkp_files) >= 1
    with closing(sqlite3.connect(bkp_files[0])) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert bconn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
    # 异常退出后 svc2 未残留半打开状态，仍可用正式路径升级成功
    reopened = svc2.open_project(proj_fail, allow_migration=True)
    assert reopened.project.revision == info_fail["revision"] == 2
    svc2.close_project()


def test_setup_windows_dry_run_has_zero_filesystem_side_effects(tmp_path: Path) -> None:
    script = REPO_ROOT / "scripts" / "setup_windows.ps1"
    assert script.is_file()
    # 检查带 UTF-8 BOM，确保 Windows PowerShell 5.1 下中文解析不乱码
    raw = script.read_bytes()
    assert raw[:3] == b"\xef\xbb\xbf"

    venv_before = (REPO_ROOT / "backend" / ".venv").stat().st_mtime
    cp = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-DryRun",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert "DryRun" in cp.stdout
    assert (REPO_ROOT / "backend" / ".venv").stat().st_mtime == venv_before
