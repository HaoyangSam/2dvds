"""版本化 SQLite 迁移器：记录 SQL SHA-256 防篡改，应用后做完整性检查。"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.core.errors import DomainError
from app.db.connection import immediate_transaction

_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
# 1A 单测基线目录：保持仅 0001_core.sql（apply_migrations 默认参数与既有 1A 断言完全不变）
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
# 1B 完整项目库迁移目录：包含 0001_core.sql（字节一致）与 0002_assets_fonts.sql，由 ProjectService 显式传入
PROJECT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "project_migrations"
# 应用级数据库 DVDS_HOME/app.db 迁移目录
APP_MIGRATIONS_DIR = Path(__file__).resolve().parent / "app_migrations"
LATEST_KNOWN_VERSION = 1
LATEST_PROJECT_DB_VERSION = 6
LATEST_APP_DB_VERSION = 2

# 迁移文件头部注释标记：需要在事务外临时关闭 PRAGMA foreign_keys 以执行官方 12 步表重建
FK_OFF_MARKER = "-- dvds:requires-foreign-keys-off"


@dataclass(frozen=True)
class MigrationInfo:
    version: int
    name: str
    path: Path
    sha256: str


def discover_migrations(migrations_dir: Path = DEFAULT_MIGRATIONS_DIR) -> list[MigrationInfo]:
    if not migrations_dir.is_dir():
        raise DomainError("MIGRATION_DIR_MISSING", f"迁移目录不存在：{migrations_dir}", category="database", source="migrator")
    items: list[MigrationInfo] = []
    for path in migrations_dir.glob("*.sql"):
        match = _MIGRATION_FILE_RE.match(path.name)
        if not match:
            raise DomainError("MIGRATION_FILENAME_INVALID", f"迁移文件名不符合 NNNN_name.sql 规范：{path.name}", source="migrator")
        items.append(
            MigrationInfo(
                version=int(match.group(1)),
                name=path.name,
                path=path,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        )
    items.sort(key=lambda m: m.version)
    versions = [m.version for m in items]
    if len(versions) != len(set(versions)):
        raise DomainError("MIGRATION_VERSION_DUPLICATE", "迁移版本号重复", source="migrator")
    return items


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            applied_at TEXT NOT NULL,
            checksum_sha256 TEXT NOT NULL
        )
        """
    )


def verify_applied_migrations(
    conn: sqlite3.Connection,
    migrations: list[MigrationInfo],
    *,
    allow_newer_than_code: bool = False,
) -> int:
    """校验已应用迁移的哈希与完整性，返回当前数据库版本。"""
    row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
    if row is None:
        return 0
    known_by_version = {m.version: m for m in migrations}
    latest_known = max(known_by_version.keys(), default=0)
    max_version = 0
    for applied in conn.execute("SELECT version, name, checksum_sha256 FROM schema_migrations ORDER BY version").fetchall():
        version = int(applied["version"])
        max_version = max(max_version, version)
        known = known_by_version.get(version)
        if known is None:
            if not allow_newer_than_code and version > latest_known:
                raise DomainError(
                    "UNSUPPORTED_PROJECT_VERSION",
                    f"该项目数据库版本 {version} 高于当前软件支持的版本 {latest_known}，为防止数据损坏已拒绝打开",
                    category="compatibility",
                    source="migrator",
                    suggestion="请使用更新版本的软件打开此项目，不要降级覆盖",
                )
            raise DomainError("MIGRATION_RECORD_ORPHAN", f"数据库记录了未知迁移版本 {version}（{applied['name']}）", source="migrator")
        if applied["checksum_sha256"] != known.sha256:
            raise DomainError(
                "MIGRATION_CHECKSUM_MISMATCH",
                f"迁移 {known.name} 的哈希与已应用记录不一致，疑似迁移文件被篡改",
                category="security",
                source="migrator",
            )
    return max_version


def current_db_version(conn: sqlite3.Connection, migrations_dir: Path = DEFAULT_MIGRATIONS_DIR) -> int:
    """只读返回当前已应用迁移版本（不建表、不写库）；未知高版本或哈希篡改抛 DomainError。"""
    row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
    if row is None:
        return 0
    return verify_applied_migrations(conn, discover_migrations(migrations_dir))


def _apply_one_migration_in_tx(conn: sqlite3.Connection, mig: MigrationInfo) -> None:
    """在当前已打开的事务内逐语句执行单个迁移文件并登记版本（不自行 BEGIN/COMMIT）。"""
    sql_script = mig.path.read_text(encoding="utf-8")
    # sqlite3 executescript 会隐式提交当前事务，因此逐语句 execute，由外层 immediate_transaction 保证原子性
    for statement in _split_sql_statements(sql_script):
        conn.execute(statement)
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at, checksum_sha256) VALUES (?, ?, ?, ?)",
        (mig.version, mig.name, datetime.now(timezone.utc).isoformat(), mig.sha256),
    )


def _verify_db_health(conn: sqlite3.Connection) -> None:
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise DomainError("DB_FOREIGN_KEY_VIOLATION", f"数据库外键约束检查失败：{fk_errors[:3]}", category="database", source="migrator")
    check_row = conn.execute("PRAGMA integrity_check").fetchone()
    if not check_row or check_row[0] != "ok":
        raise DomainError("DB_INTEGRITY_CHECK_FAILED", "数据库 integrity_check 未通过", category="database", source="migrator")


def apply_migrations(
    conn: sqlite3.Connection,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
    *,
    atomic_batch: bool = False,
) -> int:
    """应用待执行迁移。

    atomic_batch=False（默认，保持 1A 原语义）：每个迁移文件各自一个事务，前序文件已提交不回滚。
    atomic_batch=True（项目库 ProjectService 使用）：本次所有待执行文件在同一外层 BEGIN IMMEDIATE
    事务内执行并先做完整性检查再提交；任一文件失败或校验失败整批回滚，库版本与数据保持不变。
    """
    migrations = discover_migrations(migrations_dir)
    _ensure_migrations_table(conn)
    current_version = verify_applied_migrations(conn, migrations)
    applied_rows = {int(r["version"]) for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}

    pending: list[MigrationInfo] = []
    expected_next = current_version
    for mig in migrations:
        if mig.version in applied_rows:
            continue
        if mig.version != expected_next + 1:
            raise DomainError("MIGRATION_GAP_DETECTED", f"迁移版本存在缺口或乱序：{mig.version}（当前 {expected_next}）", source="migrator")
        pending.append(mig)
        expected_next = mig.version

    current_version = _execute_pending_with_fk_guard(conn, pending, atomic_batch=atomic_batch, initial_version=current_version)
    _verify_db_health(conn)
    return current_version


def _migration_requires_fk_off(path: Path) -> bool:
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("--"):
            if FK_OFF_MARKER in line:
                return True
            continue
        break
    return False


def _execute_pending_in_tx_modes(conn: sqlite3.Connection, pending: list[MigrationInfo], *, atomic_batch: bool, initial_version: int) -> int:
    current_version = initial_version
    if atomic_batch:
        with immediate_transaction(conn):
            for mig in pending:
                _apply_one_migration_in_tx(conn, mig)
                current_version = mig.version
            if pending:
                _verify_db_health(conn)
    else:
        for mig in pending:
            with immediate_transaction(conn) as tx:
                _apply_one_migration_in_tx(tx, mig)
            current_version = mig.version
    return current_version


def _execute_pending_with_fk_guard(
    conn: sqlite3.Connection, pending: list[MigrationInfo], *, atomic_batch: bool, initial_version: int
) -> int:
    """对普通迁移保持原 foreign_keys=ON 路径；仅对显式 FK-off 标记迁移在事务外切换并在提交前做外键校验。"""
    needs_fk_off = any(_migration_requires_fk_off(m.path) for m in pending)
    if not needs_fk_off:
        return _execute_pending_in_tx_modes(conn, pending, atomic_batch=atomic_batch, initial_version=initial_version)

    if conn.in_transaction:
        raise DomainError(
            "DB_MIGRATION_FK_GUARD_BUSY",
            "含 foreign_keys 关闭标记的迁移要求进入前连接无未提交事务",
            category="database",
            source="migrator",
        )
    original_fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    toggled = False
    try:
        if original_fk == 1:
            conn.execute("PRAGMA foreign_keys=OFF")
            toggled = True
        if original_fk == 1 and int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
            raise DomainError("DB_MIGRATION_FK_OFF_FAILED", "事务外关闭 PRAGMA foreign_keys 未生效", category="database", source="migrator")

        current_version = initial_version
        if atomic_batch:
            with immediate_transaction(conn):
                for mig in pending:
                    _apply_one_migration_in_tx(conn, mig)
                    current_version = mig.version
                if pending:
                    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
                    if fk_errors:
                        raise DomainError(
                            "DB_FOREIGN_KEY_VIOLATION",
                            f"迁移提交前外键约束检查失败（{len(fk_errors)} 处违规）：{[list(r) for r in fk_errors[:3]]}",
                            category="database",
                            source="migrator",
                        )
                    _verify_db_health(conn)
        else:
            for mig in pending:
                with immediate_transaction(conn) as tx:
                    _apply_one_migration_in_tx(tx, mig)
                    fk_errors = tx.execute("PRAGMA foreign_key_check").fetchall()
                    if fk_errors:
                        raise DomainError(
                            "DB_FOREIGN_KEY_VIOLATION",
                            f"迁移 {mig.name} 提交前外键检查失败：{[list(r) for r in fk_errors[:3]]}",
                            category="database",
                            source="migrator",
                        )
                current_version = mig.version
        return current_version
    finally:
        if toggled and not conn.in_transaction:
            conn.execute("PRAGMA foreign_keys=ON")
        restored_fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
        if restored_fk != original_fk:
            raise DomainError(
                "DB_MIGRATION_FK_RESTORE_FAILED",
                f"迁移结束后未能恢复原始 PRAGMA foreign_keys={original_fk}（当前 {restored_fk}）",
                category="database",
                source="migrator",
            )


def _split_sql_statements(script: str) -> list[str]:
    """按 sqlite3.complete_statement 切分 SQL 语句，兼容多行与注释。"""
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if _has_non_comment_sql(buffer):
                statements.append(buffer.strip())
            buffer = ""
    if buffer.strip() and _has_non_comment_sql(buffer):
        statements.append(buffer.strip())
    return statements


def _has_non_comment_sql(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("--"):
            return True
    return False
