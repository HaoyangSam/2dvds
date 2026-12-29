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
