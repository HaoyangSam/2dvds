"""场景与场景节点 SQL 数据访问层（纯 SQL，事务由调用方控制）。"""
from __future__ import annotations

import sqlite3

from app.schemas.scene import SceneNode


def get_scene_row(conn: sqlite3.Connection, scene_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM scenes WHERE scene_id=?", (scene_id,)).fetchone()


def list_scene_rows(
    conn: sqlite3.Connection,
    *,
    q: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[sqlite3.Row], int]:
    where: list[str] = []
    params: list = []
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(s.name LIKE ? ESCAPE '\\' OR s.description LIKE ? ESCAPE '\\')")
        params.extend([like, like])
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    total = int(conn.execute(f"SELECT COUNT(*) FROM scenes s{where_sql}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT s.*, (SELECT COUNT(*) FROM scene_nodes n WHERE n.scene_id=s.scene_id) AS node_count "
        f"FROM scenes s{where_sql} ORDER BY s.updated_at DESC, s.scene_id ASC LIMIT ? OFFSET ?",
        [*params, max(1, min(int(limit), 200)), max(0, int(offset))],
    ).fetchall()
    return list(rows), total


def list_scene_node_rows(conn: sqlite3.Connection, scene_id: str) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM scene_nodes WHERE scene_id=? ORDER BY node_id ASC", (scene_id,)).fetchall())


def insert_scene_row(
    conn: sqlite3.Connection,
    *,
    scene_id: str,
    name: str,
    description: str,
    width: int,
    height: int,
    bg_r: float,
    bg_g: float,
    bg_b: float,
    bg_a: float,
    camera_x: float,
    camera_y: float,
    camera_zoom: float,
    camera_rotation: float,
    revision: int,
    created_at: str,
    updated_at: str,
) -> None:
    conn.execute(
        "INSERT INTO scenes (scene_id, name, description, width, height, bg_r, bg_g, bg_b, bg_a, "
        "camera_x, camera_y, camera_zoom, camera_rotation, schema_version, revision, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
        (
            scene_id, name, description, width, height, bg_r, bg_g, bg_b, bg_a,
            camera_x, camera_y, camera_zoom, camera_rotation, revision, created_at, updated_at,
        ),
    )


def update_scene_row(
    conn: sqlite3.Connection,
    *,
    scene_id: str,
    name: str,
    description: str,
    width: int,
    height: int,
    bg_r: float,
    bg_g: float,
    bg_b: float,
    bg_a: float,
    camera_x: float,
    camera_y: float,
    camera_zoom: float,
    camera_rotation: float,
    revision: int,
    updated_at: str,
) -> None:
    conn.execute(
        "UPDATE scenes SET name=?, description=?, width=?, height=?, bg_r=?, bg_g=?, bg_b=?, bg_a=?, "
        "camera_x=?, camera_y=?, camera_zoom=?, camera_rotation=?, revision=?, updated_at=? WHERE scene_id=?",
        (
            name, description, width, height, bg_r, bg_g, bg_b, bg_a,
            camera_x, camera_y, camera_zoom, camera_rotation, revision, updated_at, scene_id,
        ),
    )


def upsert_scene_node_rows(conn: sqlite3.Connection, scene_id: str, topo_ordered_nodes: list[SceneNode]) -> None:
    """差量 upsert（父先子后）：已存在 node_id 原地 UPDATE，保留行主键不被字幕/父子外键误伤。"""
    for n in topo_ordered_nodes:
        conn.execute(
            "INSERT INTO scene_nodes (node_id, scene_id, node_kind, name, parent_node_id, asset_id, asset_revision, character_id, "
            "base_expression, base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg, anchor_x, anchor_y, "
            "lock_aspect_ratio, layer_order, visible, locked, opacity, text_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(node_id) DO UPDATE SET "
            "scene_id=excluded.scene_id, node_kind=excluded.node_kind, name=excluded.name, parent_node_id=excluded.parent_node_id, "
            "asset_id=excluded.asset_id, asset_revision=excluded.asset_revision, character_id=excluded.character_id, "
            "base_expression=excluded.base_expression, base_width=excluded.base_width, base_height=excluded.base_height, "
            "pos_x=excluded.pos_x, pos_y=excluded.pos_y, scale_x=excluded.scale_x, scale_y=excluded.scale_y, "
            "rotation_deg=excluded.rotation_deg, anchor_x=excluded.anchor_x, anchor_y=excluded.anchor_y, "
            "lock_aspect_ratio=excluded.lock_aspect_ratio, layer_order=excluded.layer_order, visible=excluded.visible, "
            "locked=excluded.locked, opacity=excluded.opacity, text_json=excluded.text_json",
            (
                n.node_id, scene_id, n.node_kind, n.name, n.parent_node_id, n.asset_id, n.asset_revision, n.character_id,
                n.base_expression, n.geometry.base_width, n.geometry.base_height,
                n.transform.x, n.transform.y, n.transform.scale_x, n.transform.scale_y, n.transform.rotation,
                n.transform.anchor_x, n.transform.anchor_y, int(n.transform.lock_aspect_ratio),
                n.layer.layer_order, int(n.layer.visible), int(n.layer.locked), n.opacity,
                n.text.model_dump_json() if (n.node_kind == "text" and n.text is not None) else None,
            ),
        )


def insert_scene_node_rows(conn: sqlite3.Connection, scene_id: str, topo_ordered_nodes: list[SceneNode]) -> None:
    upsert_scene_node_rows(conn, scene_id, topo_ordered_nodes)


def delete_scene_node_references(conn: sqlite3.Connection, scene_id: str) -> None:
    conn.execute(
        "DELETE FROM asset_references WHERE (source_type='scene_background' AND source_id IN "
        "(SELECT node_id FROM scene_nodes WHERE scene_id=? AND node_kind='background_image')) OR "
        "(source_type='scene_prop' AND source_id IN (SELECT node_id FROM scene_nodes WHERE scene_id=? AND node_kind='prop_image')) OR "
        "(source_type='scene_text' AND source_id IN (SELECT node_id FROM scene_nodes WHERE scene_id=? AND node_kind='text'))",
        (scene_id, scene_id, scene_id),
    )


def delete_all_scene_nodes(conn: sqlite3.Connection, scene_id: str, reverse_topo_node_ids: list[str]) -> None:
    for nid in reverse_topo_node_ids:
        conn.execute("DELETE FROM scene_nodes WHERE scene_id=? AND node_id=?", (scene_id, nid))


def insert_scene_node_references(conn: sqlite3.Connection, nodes: list[SceneNode], created_at: str) -> None:
    for n in nodes:
        if n.node_kind in ("background_image", "prop_image"):
            stype = "scene_background" if n.node_kind == "background_image" else "scene_prop"
            rrole = "background_image" if n.node_kind == "background_image" else "prop_image"
            conn.execute(
                "INSERT OR IGNORE INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (stype, n.node_id, n.asset_id, n.asset_revision, rrole, created_at),
            )
        elif n.node_kind == "text" and n.text is not None:
            font = n.text.style.font
            if font.source_type != "project_imported":
                continue
            pf = conn.execute(
                "SELECT font_asset_id FROM project_fonts WHERE font_id=? AND source_type='project_imported'",
                (font.font_id,),
            ).fetchone()
            fa_id = pf["font_asset_id"] if pf is not None and pf["font_asset_id"] else None
            if not fa_id:
                continue
            rev_row = conn.execute(
                "SELECT asset_revision FROM asset_revisions WHERE asset_id=? ORDER BY asset_revision DESC LIMIT 1",
                (fa_id,),
            ).fetchone()
            if rev_row is None:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                "VALUES ('scene_text', ?, ?, ?, 'font_file', ?)",
                (n.node_id, fa_id, int(rev_row["asset_revision"]), created_at),
            )


def get_scene_timeline_row(conn: sqlite3.Connection, scene_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()


def list_scenes_referencing_character(conn: sqlite3.Connection, character_id: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT s.scene_id, s.name AS scene_name, COUNT(n.node_id) AS instance_count "
            "FROM scene_nodes n JOIN scenes s ON s.scene_id=n.scene_id "
            "WHERE n.character_id=? GROUP BY s.scene_id, s.name ORDER BY s.scene_id ASC",
            (character_id,),
        ).fetchall()
    )
