"""项目路径、权限、数据库与快照一致性健康检查（只读为主，权限探测临时文件自动清理）。"""
from __future__ import annotations

import shutil
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, current_db_version
from app.schemas.management import ProjectHealthCheckItem, ProjectHealthCheckResult
from app.services.project_service import ProjectService
from app.services.snapshot_service import expected_project_content_sha, is_snapshot_file_consistent


def check_project_health(service: ProjectService) -> ProjectHealthCheckResult:
    root, db_path = service.require_open_paths()
    items: list[ProjectHealthCheckItem] = []

    # 1. 目录存在与可写权限（在 cache 下建自删除临时文件，绝不触碰用户文件）
    try:
        cache_dir = root / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache_dir, prefix=".health_", suffix=".tmp", delete=True):
            pass
        items.append(ProjectHealthCheckItem(check_key="fs_writable", label="项目目录读写权限", status="ok", detail=f"目录可正常读写：{root}"))
    except Exception as exc:
        items.append(ProjectHealthCheckItem(check_key="fs_writable", label="项目目录读写权限", status="error", detail=f"目录写入探测失败：{exc}"))

    # 2. SQLite 完整性、外键与 DDL 迁移版本
    with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        ddl_ver = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
        entity, default_font_id = service._read_entity_locked(conn)
        snap = conn.execute(
            "SELECT status, revision FROM json_snapshots WHERE object_type='project' AND object_id=?", (entity.id,)
        ).fetchone()
        pending_files = int(conn.execute("SELECT COUNT(*) FROM file_operation_journal WHERE status='pending'").fetchone()[0])

    if integrity == "ok" and not fk_errors:
        items.append(ProjectHealthCheckItem(check_key="db_integrity", label="SQLite 完整性与外键检查", status="ok", detail="integrity_check=ok，foreign_key_check 无违规"))
    else:
        items.append(ProjectHealthCheckItem(check_key="db_integrity", label="SQLite 完整性与外键检查", status="error", detail=f"integrity={integrity}, fk_errors={len(fk_errors)}"))

    items.append(
        ProjectHealthCheckItem(
            check_key="db_migration_version",
            label="数据库结构迁移版本",
            status="ok" if ddl_ver == LATEST_PROJECT_DB_VERSION else "warning",
            detail=f"当前迁移版本 {ddl_ver}（当前版本目标 {LATEST_PROJECT_DB_VERSION}；业务 schema_version={entity.schema_version}）",
        )
    )

    # 3. JSON 快照状态与磁盘一致性
    expected_sha = expected_project_content_sha(entity)
    consistent = is_snapshot_file_consistent(root, entity.revision, expected_sha)
    if consistent and snap is not None and snap["status"] == "synced":
        items.append(ProjectHealthCheckItem(check_key="json_snapshot", label="project.json 快照同步状态", status="ok", detail=f"revision={entity.revision} 与 SQLite 一致（status=synced）"))
    else:
        items.append(ProjectHealthCheckItem(check_key="json_snapshot", label="project.json 快照同步状态", status="warning", detail="快照未同步或落后于数据库（可在备份/快照卡片点击“重试同步”）"))

    # 4. 文件操作账本 pending 状态
    items.append(
        ProjectHealthCheckItem(
            check_key="file_journal",
            label="文件操作账本对账",
            status="ok" if pending_files == 0 else "warning",
            detail="无未完结 pending 文件操作" if pending_files == 0 else f"存在 {pending_files} 笔 pending 文件操作，请到文件对账接口确认或隔离",
        )
    )

    # 5. 磁盘剩余空间
    free_mb = int(shutil.disk_usage(root).free // (1024 * 1024))
    items.append(
        ProjectHealthCheckItem(
            check_key="disk_space",
            label="磁盘可用空间",
            status="ok" if free_mb >= 500 else "warning",
            detail=f"项目所在磁盘剩余可用空间 {free_mb} MB",
        )
    )

    statuses = {i.status for i in items}
    overall = "error" if "error" in statuses else ("warning" if "warning" in statuses else "ok")
    return ProjectHealthCheckResult(
        project_id=entity.id,
        checked_at=datetime.now(timezone.utc),
        overall_status=overall,
        items=items,
    )
