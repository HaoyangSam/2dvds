"""SQLite 连接工厂与显式事务上下文（每事务独立连接，WAL + FULL 同步）。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DB_FILENAME = "project.sqlite3"


def open_connection(
    db_path: Path,
    *,
    busy_timeout_ms: int = 5000,
    use_wal: bool = True,
) -> sqlite3.Connection:
    """创建独立连接并应用一致性 PRAGMA。readonly=False 时启用 WAL。"""
    uri = f"file:{db_path.resolve().as_posix()}?mode=rw"
    if not db_path.exists():
        # 新建数据库文件允许 rwc；打开已有项目必须走 mode=rw 防止误创建空库
        conn = sqlite3.connect(str(db_path), timeout=busy_timeout_ms / 1000.0, isolation_level=None)
    else:
        conn = sqlite3.connect(uri, uri=True, timeout=busy_timeout_ms / 1000.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        if use_wal:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise RuntimeError(f"无法启用 SQLite WAL 模式（当前返回 {mode}）")
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        if fk != 1:
            raise RuntimeError("SQLite foreign_keys 未生效")
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """短事务上下文：BEGIN IMMEDIATE 提前获取写锁，异常完整回滚。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def online_backup_sqlite_file(src_db: Path, dst_db: Path) -> None:
    """使用 SQLite 官方在线备份 API 将 src_db 一致备份到 dst_db（DELETE 单文件模式 + integrity_check）。"""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(src_db), isolation_level=None)
    raw_target = sqlite3.connect(str(dst_db), isolation_level=None)
    try:
        src.backup(raw_target)
    finally:
        raw_target.close()
        src.close()
    standalone = sqlite3.connect(str(dst_db), isolation_level=None)
    try:
        standalone.execute("PRAGMA journal_mode=DELETE")
        check = standalone.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"在线备份 integrity_check 未通过：{check}")
    finally:
        standalone.close()
    for suffix in ("-wal", "-shm"):
        side = Path(str(dst_db) + suffix)
        if side.exists():
            side.unlink()
