"""在线备份、确认恢复（带 pre_restore 保护）与另存为服务（1A-3）。"""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
import stat
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.core.atomic_io import read_json_file, write_json_atomic
from app.core.errors import DomainError
from app.core.paths import ensure_new_project_directory, resolve_within_root, validate_windows_segment
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, apply_migrations
from app.services.character_snapshot_service import reconcile_character_snapshots
from app.schemas.api import ApiWarning
from app.schemas.base import new_id
from app.schemas.reliability import (
    BackupListResponse,
    BackupManifestData,
    BackupResult,
    RestoreBackupRequest,
    RestoreBackupResult,
    SaveAsRequest,
    SaveAsResult,
)
from app.services.project_service import ProjectService

_BACKUP_REL_DIR = "backups"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _to_result(manifest: BackupManifestData) -> BackupResult:
    return BackupResult(**manifest.model_dump())


def _online_backup(project_service: ProjectService, root: Path, db_path: Path, kind: str) -> BackupResult:
    """使用 SQLite 官方 Connection.backup() 在线备份，并将备份库切为 DELETE 独立文件模式。"""
    backups_dir = root / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
    short = uuid.uuid4().hex[:8]
    file_name = f"backup_{kind}_{stamp}_{short}.sqlite3"
    manifest_name = f"backup_{kind}_{stamp}_{short}.manifest.json"
    target_db = backups_dir / file_name

    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as src:
        raw_target = sqlite3.connect(str(target_db), isolation_level=None)
        try:
            src.backup(raw_target)
        finally:
            raw_target.close()

    # 切回 journal_mode=DELETE 以脱离 -wal 文件独立分发，并执行 integrity_check
    standalone = sqlite3.connect(str(target_db), isolation_level=None)
    try:
        mode = standalone.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if str(mode).lower() != "delete":
            raise DomainError("BACKUP_JOURNAL_MODE_FAILED", f"备份库未能切换到 DELETE 模式：{mode}", source="backup_service")
        check = standalone.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise DomainError("BACKUP_INTEGRITY_FAILED", f"备份完整性校验失败：{check}", source="backup_service")
        fk = standalone.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            raise DomainError("BACKUP_FK_FAILED", "备份存在外键约束违规", source="backup_service")
        row = standalone.execute("SELECT project_id, revision FROM project_meta WHERE id=1").fetchone()
    finally:
        standalone.close()

    # 清理可能存在的残留 -wal/-shm 文件（切换 DELETE 后若目录中还有则移除）
    for suffix in ("-wal", "-shm"):
        side = Path(str(target_db) + suffix)
        if side.exists():
            side.unlink()

    rel_db = f"{_BACKUP_REL_DIR}/{file_name}"
    manifest = BackupManifestData(
        backup_id=f"bkp_{uuid.uuid4().hex[:16]}",
        relative_path=rel_db,
        project_id=row[0],
        revision=int(row[1]),
        created_at=_now_iso(),
        kind=kind,  # type: ignore[arg-type]
        sha256=_sha256_file(target_db),
        size_bytes=target_db.stat().st_size,
        integrity_check_ok=True,
    )
    write_json_atomic(backups_dir / manifest_name, manifest.model_dump(mode="json"))
    return _to_result(manifest)


def create_backup(project_service: ProjectService, *, kind: str = "manual") -> BackupResult:
    with project_service.operation_lock:
        root, db_path = project_service.require_open_paths()
        return _online_backup(project_service, root, db_path, kind)


def list_backups(project_service: ProjectService) -> BackupListResponse:
    with project_service.operation_lock:
        root, _ = project_service.require_open_paths()
        backups_dir = root / "backups"
        items: list[BackupResult] = []
        if backups_dir.is_dir():
            for manifest_path in sorted(backups_dir.glob("*.manifest.json")):
                try:
                    m = BackupManifestData.model_validate(read_json_file(manifest_path))
                    items.append(_to_result(m))
                except Exception:
                    continue
        items.sort(key=lambda b: b.created_at, reverse=True)
        return BackupListResponse(backups=items)


def restore_backup(project_service: ProjectService, req: RestoreBackupRequest) -> RestoreBackupResult:
    with project_service.operation_lock:
        if not req.confirm:
            raise DomainError(
                "RESTORE_CONFIRMATION_REQUIRED",
                "恢复备份会覆盖当前项目数据库，必须先由用户明确确认（confirm=true）",
                category="data_safety",
                source="backup_service",
                suggestion="确认恢复前请核对 backup_id；软件执行覆盖前会自动生成 pre_restore 保护备份",
            )

        root, db_path = project_service.require_open_paths()
        backups_dir = root / "backups"
        manifest: BackupManifestData | None = None
        if backups_dir.is_dir():
            for mp in backups_dir.glob("*.manifest.json"):
                try:
                    candidate = BackupManifestData.model_validate(read_json_file(mp))
                    if candidate.backup_id == req.backup_id:
                        manifest = candidate
                        break
                except Exception:
                    continue
        if manifest is None:
            raise DomainError("BACKUP_NOT_FOUND", f"未找到备份 {req.backup_id}", category="not_found", source="backup_service")

        backup_file = resolve_within_root(root, manifest.relative_path)
        if not backup_file.is_file():
            raise DomainError("BACKUP_FILE_MISSING", f"备份数据库文件不存在：{manifest.relative_path}", source="backup_service")
        if _sha256_file(backup_file) != manifest.sha256:
            raise DomainError("BACKUP_INTEGRITY_MISMATCH", "备份文件哈希与清单不一致，可能被损坏或篡改，已拒绝恢复", category="data_safety", source="backup_service")

        # 校验备份属于当前项目（跨项目恢复请用另存为/打开副本，防止误串数据）
        check_conn = sqlite3.connect(str(backup_file))
        try:
            b_project_id, b_revision = check_conn.execute("SELECT project_id, revision FROM project_meta WHERE id=1").fetchone()
            check_integrity = check_conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            check_conn.close()
        if check_integrity != "ok":
            raise DomainError("BACKUP_INTEGRITY_FAILED", "备份文件 integrity_check 未通过，拒绝恢复", source="backup_service")

        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as live_conn:
            current_project_id = live_conn.execute("SELECT project_id FROM project_meta WHERE id=1").fetchone()[0]
        if b_project_id != current_project_id:
            raise DomainError(
                "BACKUP_PROJECT_MISMATCH",
                f"该备份属于另一个项目（project_id={b_project_id}），不能直接覆盖当前项目（{current_project_id}）",
                category="data_safety",
                source="backup_service",
            )

        # 1. 覆盖前先为当前状态创建 pre_restore 保护备份
        pre_restore = _online_backup(project_service, root, db_path, "pre_restore")

        # 2. checkpoint 并将当前主库切到 DELETE 以清理 -wal/-shm，避免替换主文件后旧 WAL 重放污染新库
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as live_conn:
            live_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            live_conn.execute("PRAGMA journal_mode=DELETE")

        # 3. 先复制到同目录 staging 文件再原子替换主库文件
        staging = root / f"staging_restore_{uuid.uuid4().hex}.sqlite3"
        try:
            shutil.copyfile(backup_file, staging)
            with open(staging, "r+b") as fh:
                import os

                os.fsync(fh.fileno())
            import os

            os.replace(staging, db_path)
        finally:
            if staging.exists():
                staging.unlink()

        # 若恢复的备份来自更早迁移版本（v1/v2），在独立原子批事务中安全升级结构到当前版本；业务数据仍为备份时刻内容
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as mig_conn:
            apply_migrations(mig_conn, PROJECT_MIGRATIONS_DIR, atomic_batch=True)

        # 4. 恢复到 WAL 工作模式、重建当前调用方会话，并按恢复后的 revision 重同步 JSON 快照
        new_session_id = new_id("sess")
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                now_str = _now_iso()
                tx.execute("UPDATE project_sessions SET status='closed', closed_at=? WHERE status='active'", (now_str,))
                tx.execute("UPDATE project_meta SET closed_cleanly=0, last_opened_at=? WHERE id=1", (now_str,))
                tx.execute(
                    "INSERT INTO project_sessions (session_id, client_kind, status, started_at, last_heartbeat_at) VALUES (?, 'api', 'active', ?, ?)",
                    (new_session_id, now_str, now_str),
                )
                # 备份里 json_snapshots 记录的是备份时刻状态；统一置 pending 触发 _sync_snapshot 对齐磁盘 project.json
                tx.execute("UPDATE json_snapshots SET status='pending_export' WHERE object_type='project'")
        project_service._rebind_session_after_restore(new_session_id)
        sync_warnings = project_service.sync_snapshot_now()
        _char_repaired, char_warns = reconcile_character_snapshots(
            root, db_path, project_service._config.sqlite_busy_timeout_ms
        )
        from app.services.scene_snapshot_service import reconcile_scene_snapshots

        _scene_repaired, scene_warns = reconcile_scene_snapshots(
            root, db_path, project_service._config.sqlite_busy_timeout_ms
        )

        return RestoreBackupResult(
            restored=True,
            restored_revision=int(b_revision),
            restored_backup_id=manifest.backup_id,
            pre_restore_backup=pre_restore,
            warnings=[
                ApiWarning(
                    code="BACKUP_RESTORED",
                    message=f"已从备份恢复至 revision={b_revision}；覆盖前状态已另存为保护备份 {pre_restore.backup_id}（revision={pre_restore.revision}）",
                    suggestion="如需撤销本次恢复，可用 pre_restore 保护备份再执行一次恢复",
                ),
                *sync_warnings,
                *char_warns,
                *scene_warns,
            ],
        )


def _is_reparse_point(path: Path) -> bool:
    st = path.lstat()
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & reparse_flag) or path.is_symlink()


def _copy_plain_tree_no_links(src: Path, dst: Path) -> int:
    """复制普通文件子目录，跳过符号链接/junction（防越界复制外部数据），返回文件数。"""
    if not src.is_dir():
        return 0
    count = 0
    for item in sorted(src.rglob("*")):
        if _is_reparse_point(item):
            continue
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            count += 1
    return count


def save_as_project(project_service: ProjectService, req: SaveAsRequest) -> SaveAsResult:
    with project_service.operation_lock:
        root, db_path = project_service.require_open_paths()
        new_dir = Path(req.new_directory).resolve()
        validate_windows_segment(new_dir.name)
        if new_dir == root or new_dir.is_relative_to(root) or root.is_relative_to(new_dir):
            raise DomainError(
                "SAVE_AS_PATH_OVERLAP",
                "另存为目录不能与当前项目目录相同、互为父子目录，以免循环包含数据库文件",
                source="backup_service",
            )

        ensure_new_project_directory(new_dir)
        new_db_path = new_dir / DB_FILENAME
        new_project_id = new_id("proj")
        now_str = _now_iso()

        # 1. 在 SQLite 写锁静默下使用官方 backup API 导出独立数据库（绝不直接拷贝含未 checkpoint 状态的文件）
        # 注意：源句柄自身持有 BEGIN IMMEDIATE 写事务时调用 backup() 会自锁循环；SQLite 官方 backup API
        # 本身按一致性快照读取，先 checkpoint 后直接在源连接上执行 backup 即可保证一致性。
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as src_conn:
            src_conn.execute("PRAGMA wal_checkpoint(FULL)")
            target_raw = sqlite3.connect(str(new_db_path), isolation_level=None)
            try:
                src_conn.backup(target_raw)
            finally:
                target_raw.close()

        # 2. 重写新库元数据（新 project_id、origin 追溯、revision=1、清空旧会话/草稿/命令账本）
        with closing(open_connection(new_db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as tconn:
            old_meta = tconn.execute("SELECT project_id, revision FROM project_meta WHERE id=1").fetchone()
            origin_project_id = old_meta[0]
            origin_revision = int(old_meta[1])
            with immediate_transaction(tconn) as tx:
                current_name = tx.execute("SELECT name FROM project_meta WHERE id=1").fetchone()[0]
                tx.execute(
                    "UPDATE project_meta SET project_id=?, name=?, origin_project_id=?, origin_revision=?, "
                    "revision=1, created_at=?, updated_at=?, last_opened_at=NULL, closed_cleanly=0 WHERE id=1",
                    (new_project_id, req.new_name if req.new_name is not None else current_name, origin_project_id, origin_revision, now_str, now_str),
                )
                tx.execute("DELETE FROM project_sessions")
                tx.execute("DELETE FROM recovery_snapshots")
                tx.execute("DELETE FROM operation_journal")
                tx.execute("UPDATE json_snapshots SET object_id=?, revision=1, status='pending_export' WHERE object_type='project'", (new_project_id,))
                tx.execute("UPDATE json_snapshots SET status='pending_export' WHERE object_type IN ('character', 'scene', 'scene_timeline')")
            # 将新库切回独立 DELETE 模式并做完整性检查
            tconn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            tconn.execute("PRAGMA journal_mode=DELETE")
            integrity = tconn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise DomainError("SAVE_AS_INTEGRITY_FAILED", f"另存为数据库完整性检查失败：{integrity}", source="backup_service")

        for suffix in ("-wal", "-shm"):
            side = Path(str(new_db_path) + suffix)
            if side.exists():
                side.unlink()

        # 3. 复制 assets 和 scenes（不复制 cache、不复制 backups）
        copied_assets = _copy_plain_tree_no_links(root / "assets", new_dir / "assets")
        copied_scenes = _copy_plain_tree_no_links(root / "scenes", new_dir / "scenes")

        # 4. 使用标准 open_project 初始化新目录工作会话并导出一致的 project.json，随后正常关闭
        tmp_reader = ProjectService(project_service._config, snapshot_writer=project_service._snapshot_writer)
        tmp_reader.open_project(new_dir)
        tmp_reader.close_project()

        return SaveAsResult(
            new_directory=str(new_dir),
            new_project_id=new_project_id,
            origin_project_id=origin_project_id,
            origin_revision=origin_revision,
            new_revision=1,
            copied_asset_files=copied_assets,
            copied_scene_files=copied_scenes,
        )
