"""assets / asset_revisions / asset_references 数据访问层（纯 SQL，连接与事务由调用方提供）。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any


def find_asset_by_sha256(conn: sqlite3.Connection, sha256: str, asset_type: str = "font") -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM assets WHERE sha256=? AND asset_type=? ORDER BY created_at ASC LIMIT 1",
        (sha256, asset_type),
    ).fetchone()


def get_asset(conn: sqlite3.Connection, asset_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM assets WHERE asset_id=?", (asset_id,)).fetchone()


def get_asset_version(conn: sqlite3.Connection, asset_id: str, asset_revision: int | None = None) -> sqlite3.Row | None:
    if asset_revision is None:
        return conn.execute(
            "SELECT r.* FROM asset_revisions r JOIN assets a ON a.asset_id=r.asset_id "
            "WHERE r.asset_id=? AND r.asset_revision=a.current_revision",
            (asset_id,),
        ).fetchone()
    return conn.execute(
        "SELECT * FROM asset_revisions WHERE asset_id=? AND asset_revision=?",
        (asset_id, asset_revision),
    ).fetchone()


def insert_asset_with_initial_version(
    conn: sqlite3.Connection,
    *,
    asset_id: str,
    asset_type: str,
    name: str,
    sha256: str,
    byte_size: int,
    mime_type: str,
    source: str,
    relative_path: str,
    original_filename: str | None,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT INTO assets (asset_id, asset_type, owner_character_id, current_revision, sha256, byte_size, mime_type, source, "
        "contains_text, tags_json, name, original_filename, created_at, updated_at) "
        "VALUES (?, ?, NULL, 1, ?, ?, ?, ?, NULL, '[]', ?, ?, ?, ?)",
        (asset_id, asset_type, sha256, byte_size, mime_type, source, name, original_filename, created_at, created_at),
    )
    conn.execute(
        "INSERT INTO asset_revisions (asset_id, asset_revision, relative_path, sha256, byte_size, created_at) "
        "VALUES (?, 1, ?, ?, ?, ?)",
        (asset_id, relative_path, sha256, byte_size, created_at),
    )


def list_assets_page(conn: sqlite3.Connection, *, asset_type: str | None = None, offset: int = 0, limit: int = 50) -> tuple[list[sqlite3.Row], int]:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    if asset_type:
        total = int(conn.execute("SELECT COUNT(*) FROM assets WHERE asset_type=?", (asset_type,)).fetchone()[0])
        rows = conn.execute(
            "SELECT * FROM assets WHERE asset_type=? ORDER BY created_at DESC, asset_id LIMIT ? OFFSET ?",
            (asset_type, limit, offset),
        ).fetchall()
    else:
        total = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
        rows = conn.execute(
            "SELECT * FROM assets ORDER BY created_at DESC, asset_id LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return rows, total


def insert_reference(
    conn: sqlite3.Connection,
    *,
    source_type: str,
    source_id: str,
    target_asset_id: str,
    target_asset_revision: int,
    ref_role: str,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at),
    )


def list_references_for_asset(conn: sqlite3.Connection, asset_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM asset_references WHERE target_asset_id=? ORDER BY source_type, source_id",
        (asset_id,),
    ).fetchall()


def delete_self_reference_for_font(conn: sqlite3.Connection, font_id: str) -> None:
    conn.execute(
        "DELETE FROM asset_references WHERE source_type='project_font' AND source_id=?",
        (font_id,),
    )


def tags_from_row(row: sqlite3.Row) -> list[str]:
    try:
        val: Any = json.loads(row["tags_json"] or "[]")
        return [str(v) for v in val] if isinstance(val, list) else []
    except Exception:
        return []
