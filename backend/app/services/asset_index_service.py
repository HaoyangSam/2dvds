"""统一素材索引服务：登记查询、SHA-256 查重与引用方查询（删除/替换前保护）。"""
from __future__ import annotations

from contextlib import closing

from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, open_connection
from app.repositories import asset_repo
import json
from app.schemas.management import AssetReferenceItem, FontReferencesResponse
from app.services.project_service import ProjectService


def _build_font_references(conn, font_row, default_font_id: str | None) -> list[AssetReferenceItem]:
    items: list[AssetReferenceItem] = []
    font_id = font_row["font_id"]
    if default_font_id == font_id:
        items.append(
            AssetReferenceItem(
                ref_kind="default_font",
                source_type="project_settings",
                source_id="project_settings",
                label="项目默认字体（project_settings.default_font_id）",
                target_asset_id=font_row["font_asset_id"] or font_id,
                target_asset_revision=1,
            )
        )
    # 文字节点 text.style.font 引用（系统字体 font_asset_id 为空时也要覆盖；导入字体按 node_id 去重防双计数）
    text_font_node_ids: set[str] = set()
    from app.db.migrator import PROJECT_MIGRATIONS_DIR as _PM_DIR, current_db_version as _cur_ver
    if _cur_ver(conn, _PM_DIR) >= 5:
        text_node_map: dict[str, str] = {}
        for nr in conn.execute(
            "SELECT n.node_id, n.name AS node_name, n.text_json, s.name AS scene_name "
            "FROM scene_nodes n JOIN scenes s ON s.scene_id=n.scene_id WHERE n.node_kind='text' AND n.text_json IS NOT NULL"
        ).fetchall():
            try:
                payload = json.loads(str(nr["text_json"]))
                fref = ((payload.get("style") or {}).get("font") or {})
            except Exception:
                continue
            if fref.get("font_id") == font_id:
                text_font_node_ids.add(str(nr["node_id"]))
                text_node_map[str(nr["node_id"])] = f"场景「{nr['scene_name']}」文字节点「{nr['node_name']}」（文字字体）"
        for nid in sorted(text_font_node_ids):
            items.append(
                AssetReferenceItem(
                    ref_kind="scene_text_font",
                    source_type="scene_text",
                    source_id=nid,
                    label=text_node_map[nid],
                    target_asset_id=font_row["font_asset_id"] or font_id,
                    target_asset_revision=1,
                )
            )
    if font_row["font_asset_id"]:
        ver = asset_repo.get_asset_version(conn, font_row["font_asset_id"])
        arev = int(ver["asset_revision"]) if ver else 1
        for r in asset_repo.list_references_for_asset(conn, font_row["font_asset_id"]):
            if r["source_id"] in ("project_settings", font_id):
                continue
            if r["source_type"] == "scene_text" and str(r["source_id"]) in text_font_node_ids:
                continue
            items.append(
                AssetReferenceItem(
                    ref_kind="asset_reference",
                    source_type=r["source_type"],
                    source_id=r["source_id"],
                    label=f"{r['source_type']} / {r['ref_role']}（{r['source_id']}）",
                    target_asset_id=r["target_asset_id"],
                    target_asset_revision=arev,
                )
            )
    return items


def get_font_references(project_service: ProjectService, font_id: str) -> FontReferencesResponse:
    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            font_row = conn.execute("SELECT * FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
            if font_row is None:
                raise DomainError("FONT_NOT_FOUND", f"未找到项目字体 {font_id}", category="not_found", source="asset_index_service")
            default_font_id = conn.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
            refs = _build_font_references(conn, font_row, default_font_id)
            return FontReferencesResponse(font_id=font_id, references=refs, removable=len(refs) == 0)


def remove_project_font_record(project_service: ProjectService, font_id: str) -> None:
    """仅从 project_fonts 移除登记记录；被引用时拒绝并返回引用清单；绝不物理删除磁盘字体文件或 assets 记录。"""
    from app.db.connection import immediate_transaction

    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                font_row = tx.execute("SELECT * FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
                if font_row is None:
                    raise DomainError("FONT_NOT_FOUND", f"未找到项目字体 {font_id}", category="not_found", source="asset_index_service")
                default_font_id = tx.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
                refs = _build_font_references(conn, font_row, default_font_id)
                if refs:
                    raise DomainError(
                        "FONT_IN_USE",
                        f"字体「{font_row['family_name']}」仍被 {len(refs)} 处项目配置引用，请先替换或解除引用后再移除",
                        category="conflict",
                        source="asset_index_service",
                        suggestion="先在字体面板中把默认字体改为其他已登记字体或清空默认字体，再重试移除",
                        details={
                            "reference_count": len(refs),
                            "references_summary": [f"{r.ref_kind}:{r.source_type}:{r.source_id}" for r in refs],
                        },
                    )
                tx.execute("DELETE FROM project_fonts WHERE font_id=?", (font_id,))
                asset_repo.delete_self_reference_for_font(conn, font_id)
