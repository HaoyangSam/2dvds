"""角色与部件 SQL 数据访问层（纯 SQL，事务由调用方控制）。"""
from __future__ import annotations

import sqlite3

from app.schemas.character import CharacterComponent


def get_character_row(conn: sqlite3.Connection, character_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM characters WHERE character_id=?", (character_id,)).fetchone()


def list_character_rows(
    conn: sqlite3.Connection,
    *,
    family_id: str | None = None,
    q: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[sqlite3.Row], int]:
    where: list[str] = []
    params: list = []
    if family_id:
        where.append("c.family_id=?")
        params.append(family_id)
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(c.name LIKE ? ESCAPE '\\' OR c.description LIKE ? ESCAPE '\\')")
        params.extend([like, like])
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    total = int(conn.execute(f"SELECT COUNT(*) FROM characters c{where_sql}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT c.*, (SELECT COUNT(*) FROM character_components cc WHERE cc.character_id=c.character_id) AS component_count "
        f"FROM characters c{where_sql} ORDER BY c.family_id ASC, c.lod_label ASC, c.character_id ASC LIMIT ? OFFSET ?",
        [*params, max(1, min(int(limit), 200)), max(0, int(offset))],
    ).fetchall()
    return list(rows), total


def list_component_rows(conn: sqlite3.Connection, character_id: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM character_components WHERE character_id=? ORDER BY component_id ASC",
            (character_id,),
        ).fetchall()
    )


def insert_character_row(
    conn: sqlite3.Connection,
    *,
    character_id: str,
    family_id: str,
    lod_label: str,
    name: str,
    description: str,
    view_key: str,
    revision: int,
    created_at: str,
    updated_at: str,
) -> None:
    conn.execute(
        "INSERT INTO characters (character_id, family_id, lod_label, name, description, view_key, schema_version, revision, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
        (character_id, family_id, lod_label, name, description, view_key, revision, created_at, updated_at),
    )


def update_character_row(
    conn: sqlite3.Connection,
    *,
    character_id: str,
    name: str,
    description: str,
    view_key: str,
    revision: int,
    updated_at: str,
) -> None:
    conn.execute(
        "UPDATE characters SET name=?, description=?, view_key=?, revision=?, updated_at=? WHERE character_id=?",
        (name, description, view_key, revision, updated_at, character_id),
    )


def insert_component_rows(conn: sqlite3.Connection, character_id: str, ordered_components: list[CharacterComponent]) -> None:
    has_viseme = any(r["name"] == "viseme" for r in conn.execute("PRAGMA table_info(character_components)").fetchall())
    for c in ordered_components:
        if has_viseme:
            conn.execute(
                "INSERT INTO character_components (component_id, character_id, part_type, name, parent_component_id, asset_id, asset_revision, "
                "base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg, anchor_x, anchor_y, lock_aspect_ratio, "
                "layer_order, visible, locked, opacity, viseme) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    c.component_id, character_id, c.part_type, c.name, c.parent_component_id, c.asset_id, c.asset_revision,
                    c.geometry.base_width, c.geometry.base_height,
                    c.transform.x, c.transform.y, c.transform.scale_x, c.transform.scale_y, c.transform.rotation,
                    c.transform.anchor_x, c.transform.anchor_y, int(c.transform.lock_aspect_ratio),
                    c.layer.layer_order, int(c.layer.visible), int(c.layer.locked), c.opacity, c.viseme,
                ),
            )
        else:
            conn.execute(
                "INSERT INTO character_components (component_id, character_id, part_type, name, parent_component_id, asset_id, asset_revision, "
                "base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg, anchor_x, anchor_y, lock_aspect_ratio, "
                "layer_order, visible, locked, opacity) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    c.component_id, character_id, c.part_type, c.name, c.parent_component_id, c.asset_id, c.asset_revision,
                    c.geometry.base_width, c.geometry.base_height,
                    c.transform.x, c.transform.y, c.transform.scale_x, c.transform.scale_y, c.transform.rotation,
                    c.transform.anchor_x, c.transform.anchor_y, int(c.transform.lock_aspect_ratio),
                    c.layer.layer_order, int(c.layer.visible), int(c.layer.locked), c.opacity,
                ),
            )


def delete_component_references_for_character(conn: sqlite3.Connection, character_id: str) -> None:
    """须在删除旧 character_components 行之前调用（子查询读取旧组件 ID）。"""
    conn.execute(
        "DELETE FROM asset_references WHERE source_type='character_component' AND source_id IN "
        "(SELECT component_id FROM character_components WHERE character_id=?)",
        (character_id,),
    )


def delete_all_character_components(conn: sqlite3.Connection, character_id: str, existing_topological_order: list[str]) -> None:
    """按子先父后（拓扑逆序）逐条删除，严格满足自引用外键 RESTRICT。"""
    for cid in reversed(existing_topological_order):
        conn.execute("DELETE FROM character_components WHERE character_id=? AND component_id=?", (character_id, cid))


def insert_component_references(conn: sqlite3.Connection, components: list[CharacterComponent], created_at: str) -> None:
    for c in components:
        conn.execute(
            "INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
            "VALUES ('character_component', ?, ?, ?, 'component_image', ?)",
            (c.component_id, c.asset_id, c.asset_revision, created_at),
        )
