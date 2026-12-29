"""阶段 2 角色装配服务：CRUD、LOD 变体派生、乐观锁、幂等、快照与预览 IR。

纪律：
- 角色聚合 revision 与项目 project_meta.revision 各自独立，互不改写；
- 所有多表写入（角色行、部件行、asset_references 镜像、json_snapshots pending 状态、operation_journal）在同一 BEGIN IMMEDIATE 事务内原子提交；
- JSON 快照在事务提交后原子导出，失败返回 committed=true / snapshot_synced=false + SNAPSHOT_EXPORT_FAILED，不重抛 500。
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.core.atomic_io import content_sha256_hex, read_json_file
from app.core.errors import DomainError
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.renderers.character_ir import compile_character_ir, validate_component_tree
from app.renderers.ir import RenderSceneSnapshot
from app.repositories import character_repo
from app.schemas.api import ApiWarning
from app.schemas.base import new_id, utc_now
from app.schemas.character import (
    CharacterDefinition,
    CharacterDeleteResult,
    CharacterListItem,
    CharacterPage,
    CharacterPreviewRequest,
    CharacterSnapshotStatusResponse,
    CreateCharacterRequest,
    DeriveLodRequest,
    SaveCharacterRequest,
    SaveCharacterResult,
    character_snapshot_relative_path,
)
from app.services import character_snapshot_service as csnap
from app.services.project_service import ProjectService


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _root, db_path = service.require_open_paths()
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _ensure_char_schema(conn: sqlite3.Connection) -> None:
    if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 3:
        raise DomainError(
            "CHARACTER_SCHEMA_NOT_READY",
            "项目数据库尚未升级到角色表结构（0003），请先完成迁移",
            category="conflict",
            source="character_service",
        )


def _topological_order(components) -> list:
    """父先子后、同级按 component_id 字典序的确定性拓扑序（调用前须已 validate_component_tree）。"""
    by_parent: dict[str | None, list] = {}
    for c in components:
        by_parent.setdefault(c.parent_component_id, []).append(c)
    for k in by_parent:
        by_parent[k].sort(key=lambda x: x.component_id)
    out: list = []

    def visit(c) -> None:
        out.append(c)
        for child in by_parent.get(c.component_id, []):
            visit(child)

    for root_c in by_parent.get(None, []):
        visit(root_c)
    return out


def _validate_component_assets(conn: sqlite3.Connection, components) -> None:
    seen: set[tuple[str, int]] = set()
    for c in components:
        key = (c.asset_id, c.asset_revision)
        if key in seen:
            continue
        seen.add(key)
        r = conn.execute(
            "SELECT a.asset_type FROM asset_revisions rv JOIN assets a ON a.asset_id=rv.asset_id "
            "WHERE rv.asset_id=? AND rv.asset_revision=?",
            (c.asset_id, c.asset_revision),
        ).fetchone()
        if r is None:
            raise DomainError(
                "ASSET_VERSION_NOT_FOUND",
                f"部件 {c.name} 引用的素材版本不存在：asset_id={c.asset_id}, asset_revision={c.asset_revision}",
                category="not_found",
                source="character_service",
                details={"asset_id": c.asset_id, "asset_revision": c.asset_revision, "component_id": c.component_id},
            )
        if r["asset_type"] != "image":
            raise DomainError(
                "ASSET_TYPE_NOT_IMAGE",
                f"角色部件只能绑定图片素材，素材 {c.asset_id} 当前类型为 {r['asset_type']}",
                source="character_service",
                details={"asset_id": c.asset_id, "asset_type": str(r["asset_type"])},
            )


def _get_defn_or_404(conn: sqlite3.Connection, character_id: str) -> CharacterDefinition:
    try:
        return csnap.read_character_definition_conn(conn, character_id)
    except KeyError:
        raise DomainError("CHARACTER_NOT_FOUND", f"角色不存在：{character_id}", category="not_found", source="character_service") from None


def _export_after_commit(service: ProjectService, defn: CharacterDefinition) -> tuple[bool, list[ApiWarning]]:
    root, db_path = service.require_open_paths()
    warns = csnap.sync_character_snapshot(root, db_path, defn, service._config.sqlite_busy_timeout_ms)
    synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in warns)
    return synced, warns


def get_character(service: ProjectService, character_id: str) -> CharacterDefinition:
    with service.operation_lock:
        with closing(_open_conn(service)) as conn:
            _ensure_char_schema(conn)
            return _get_defn_or_404(conn, character_id)


def list_characters(
    service: ProjectService,
    *,
    family_id: str | None = None,
    q: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> CharacterPage:
    with closing(_open_conn(service)) as conn:
        _ensure_char_schema(conn)
        rows, total = character_repo.list_character_rows(
            conn, family_id=family_id, q=q, offset=max(0, int(offset)), limit=max(1, min(int(limit), 200))
        )
        items = [
            CharacterListItem(
                character_id=str(r["character_id"]),
                family_id=str(r["family_id"]),
                lod_label=str(r["lod_label"]),
                name=str(r["name"]),
                description=str(r["description"] or ""),
                view_key=str(r["view_key"]),
                schema_version=int(r["schema_version"]),
                revision=int(r["revision"]),
                component_count=int(r["component_count"]),
                created_at=datetime.fromisoformat(str(r["created_at"])),
                updated_at=datetime.fromisoformat(str(r["updated_at"])),
            )
            for r in rows
        ]
        return CharacterPage(items=items, total=total, offset=max(0, int(offset)), limit=max(1, min(int(limit), 200)))


def create_character(service: ProjectService, req: CreateCharacterRequest) -> SaveCharacterResult:
    validate_component_tree(req.components)
    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        now_dt = utc_now()
        now_str = now_dt.isoformat()
        defn = CharacterDefinition(
            id=new_id("chr"),
            name=req.name,
            type="character",
            family_id=req.family_id or new_id("fam"),
            lod_label=req.lod_label,
            description=req.description,
            view_key=req.view_key,
            schema_version=1,
            revision=1,
            created_at=now_dt,
            updated_at=now_dt,
            components=csnap.canonical_components_sorted(req.components),
        )
        expected_sha = csnap.expected_character_content_sha(defn)
        ordered = _topological_order(defn.components)
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_char_schema(tx)
                _validate_component_assets(tx, defn.components)
                try:
                    character_repo.insert_character_row(
                        tx,
                        character_id=defn.id,
                        family_id=defn.family_id,
                        lod_label=defn.lod_label,
                        name=defn.name,
                        description=defn.description,
                        view_key=defn.view_key,
                        revision=1,
                        created_at=defn.created_at.isoformat(),
                        updated_at=now_str,
                    )
                except sqlite3.IntegrityError as exc:
                    raise DomainError(
                        "CHARACTER_VARIANT_EXISTS",
                        f"同一角色身份 family_id={defn.family_id} 下已存在精细度版本 lod_label={defn.lod_label}",
                        category="conflict",
                        source="character_service",
                        suggestion="请换一个 lod_label（如 lod1）或选择已有变体",
                    ) from exc
                character_repo.insert_component_rows(tx, defn.id, ordered)
                character_repo.insert_component_references(tx, defn.components, now_str)
                csnap.upsert_snapshot_row(
                    tx, character_id=defn.id, revision=1, content_sha=expected_sha, status="pending_export", now_str=now_str
                )
        synced, warns = _export_after_commit(service, defn)
        return SaveCharacterResult(
            committed=True, snapshot_synced=synced, idempotent_replay=False, revision=1, character=defn, warnings=warns
        )


def save_character(service: ProjectService, character_id: str, req: SaveCharacterRequest) -> SaveCharacterResult:
    validate_component_tree(req.components)
    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"character_id": character_id, **req.model_dump(mode="json")})

        replay_defn: CharacterDefinition | None = None
        committed_defn: CharacterDefinition | None = None

        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_char_schema(tx)
                prior = tx.execute(
                    "SELECT operation_type, request_fingerprint, result_json FROM operation_journal WHERE command_id=?",
                    (req.command_id,),
                ).fetchone()
                if prior is not None:
                    if prior["operation_type"] != "save_character" or prior["request_fingerprint"] != fingerprint:
                        raise DomainError(
                            "COMMAND_CONFLICT",
                            f"command_id={req.command_id} 已用于另一笔不同内容/不同角色的请求，已拒绝执行",
                            category="idempotency",
                            source="character_service",
                        )
                    stored = SaveCharacterResult.model_validate_json(prior["result_json"])
                    replay_defn = stored.character
                    new_rev = stored.revision
                else:
                    row = tx.execute("SELECT * FROM characters WHERE character_id=?", (character_id,)).fetchone()
                    if row is None:
                        raise DomainError(
                            "CHARACTER_NOT_FOUND", f"角色不存在：{character_id}", category="not_found", source="character_service"
                        )
                    current_rev = int(row["revision"])
                    if req.base_revision != current_rev:
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"角色保存被拒绝：当前角色 revision={current_rev}，请求的 base_revision={req.base_revision} 已过期",
                            category="conflict",
                            source="character_service",
                            suggestion="请重新读取最新角色数据，确认合并后再保存",
                            details={"character_id": character_id, "base_revision": req.base_revision, "current_revision": current_rev},
                        )
                    _validate_component_assets(tx, req.components)
                    now_dt = utc_now()
                    now_str = now_dt.isoformat()
                    next_rev = current_rev + 1
                    next_defn = CharacterDefinition(
                        id=character_id,
                        type="character",
                        name=req.name,
                        family_id=str(row["family_id"]),
                        lod_label=str(row["lod_label"]),
                        description=req.description,
                        view_key=req.view_key,
                        schema_version=int(row["schema_version"]),
                        revision=next_rev,
                        created_at=datetime.fromisoformat(str(row["created_at"])),
                        updated_at=now_dt,
                        components=csnap.canonical_components_sorted(req.components),
                    )
                    # 先读旧部件拓扑序，再清引用、按子先父后删旧部件、插入新部件与精确版本引用
                    old_crows = character_repo.list_component_rows(tx, character_id)
                    old_comps = [csnap.row_to_component(cr) for cr in old_crows]
                    old_topo_ids = [c.component_id for c in _topological_order(old_comps)]
                    character_repo.delete_component_references_for_character(tx, character_id)
                    character_repo.delete_all_character_components(tx, character_id, old_topo_ids)
                    character_repo.update_character_row(
                        tx,
                        character_id=character_id,
                        name=next_defn.name,
                        description=next_defn.description,
                        view_key=next_defn.view_key,
                        revision=next_rev,
                        updated_at=now_str,
                    )
                    new_ordered = _topological_order(next_defn.components)
                    character_repo.insert_component_rows(tx, character_id, new_ordered)
                    character_repo.insert_component_references(tx, next_defn.components, now_str)
                    expected_sha = csnap.expected_character_content_sha(next_defn)
                    csnap.upsert_snapshot_row(
                        tx, character_id=character_id, revision=next_rev, content_sha=expected_sha, status="pending_export", now_str=now_str
                    )
                    stored_result = SaveCharacterResult(
                        committed=True, snapshot_synced=False, idempotent_replay=False, revision=next_rev, character=next_defn, warnings=[]
                    )
                    tx.execute(
                        "INSERT INTO operation_journal (command_id, operation_type, request_fingerprint, result_json, revision_after, created_at) "
                        "VALUES (?, 'save_character', ?, ?, ?, ?)",
                        (req.command_id, fingerprint, stored_result.model_dump_json(), next_rev, now_str),
                    )
                    committed_defn = next_defn

        if replay_defn is not None:
            synced, warns = _export_after_commit(service, replay_defn)
            return SaveCharacterResult(
                committed=True, snapshot_synced=synced, idempotent_replay=True, revision=replay_defn.revision, character=replay_defn, warnings=warns
            )

        assert committed_defn is not None
        synced, warns = _export_after_commit(service, committed_defn)
        return SaveCharacterResult(
            committed=True, snapshot_synced=synced, idempotent_replay=False, revision=committed_defn.revision, character=committed_defn, warnings=warns
        )


def derive_lod_variant(service: ProjectService, source_character_id: str, req: DeriveLodRequest) -> SaveCharacterResult:
    with service.operation_lock:
        with closing(_open_conn(service)) as conn:
            _ensure_char_schema(conn)
            src = _get_defn_or_404(conn, source_character_id)
            exist = conn.execute(
                "SELECT 1 FROM characters WHERE family_id=? AND lod_label=?", (src.family_id, req.lod_label)
            ).fetchone()
            if exist is not None:
                raise DomainError(
                    "CHARACTER_VARIANT_EXISTS",
                    f"角色身份 {src.family_id} 下精细度标签 {req.lod_label} 已存在",
                    category="conflict",
                    source="character_service",
                )
        copied: list = []
        if req.copy_components:
            id_map = {c.component_id: new_id("cmp") for c in src.components}
            for c in src.components:
                copied.append(
                    c.model_copy(
                        update={
                            "component_id": id_map[c.component_id],
                            "parent_component_id": id_map[c.parent_component_id] if c.parent_component_id else None,
                        }
                    )
                )
        create_req = CreateCharacterRequest(
            name=req.name,
            description=src.description,
            family_id=src.family_id,
            lod_label=req.lod_label,
            view_key=src.view_key,
            components=copied,
        )
        return create_character(service, create_req)


def delete_character(service: ProjectService, character_id: str) -> CharacterDeleteResult:
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_char_schema(tx)
                row = tx.execute("SELECT character_id FROM characters WHERE character_id=?", (character_id,)).fetchone()
                if row is None:
                    raise DomainError("CHARACTER_NOT_FOUND", f"角色不存在：{character_id}", category="not_found", source="character_service")
                if current_db_version(tx, PROJECT_MIGRATIONS_DIR) >= 4:
                    ref_scenes = tx.execute(
                        "SELECT s.scene_id, s.name AS scene_name, COUNT(n.node_id) AS cnt "
                        "FROM scene_nodes n JOIN scenes s ON s.scene_id=n.scene_id "
                        "WHERE n.character_id=? GROUP BY s.scene_id, s.name ORDER BY s.scene_id ASC",
                        (character_id,),
                    ).fetchall()
                    if ref_scenes:
                        desc = "、".join(f"「{r['scene_name']}」({r['cnt']} 个实例)" for r in ref_scenes)
                        raise DomainError(
                            "CHARACTER_IN_USE",
                            f"角色仍被 {len(ref_scenes)} 个场景引用，无法删除：{desc}",
                            category="conflict",
                            source="character_service",
                            suggestion="请先在场景中移除这些角色实例或删除对应场景后再删除角色",
                            details={
                                "character_id": character_id,
                                "scenes": [f"{r['scene_id']}:{r['scene_name']}({r['cnt']})" for r in ref_scenes],
                                "scene_count": len(ref_scenes),
                            },
                        )
                old_crows = character_repo.list_component_rows(tx, character_id)
                old_comps = [csnap.row_to_component(cr) for cr in old_crows]
                old_topo_ids = [c.component_id for c in _topological_order(old_comps)]
                if current_db_version(tx, PROJECT_MIGRATIONS_DIR) >= 4:
                    tx.execute(
                        "DELETE FROM asset_references WHERE source_type='expression_part' AND source_id IN "
                        "(SELECT component_id FROM character_components WHERE character_id=?)",
                        (character_id,),
                    )
                    tx.execute("DELETE FROM character_expression_maps WHERE character_id=?", (character_id,))
                character_repo.delete_component_references_for_character(tx, character_id)
                character_repo.delete_all_character_components(tx, character_id, old_topo_ids)
                tx.execute("DELETE FROM json_snapshots WHERE object_type='character' AND object_id=?", (character_id,))
                tx.execute("DELETE FROM characters WHERE character_id=?", (character_id,))
        q_rel = csnap.move_file_to_quarantine(root, character_snapshot_relative_path(character_id))
        return CharacterDeleteResult(deleted=True, character_id=character_id, quarantined_snapshot=q_rel)


def get_character_snapshot_status(service: ProjectService, character_id: str) -> CharacterSnapshotStatusResponse:
    with closing(_open_conn(service)) as conn:
        _ensure_char_schema(conn)
        row = conn.execute("SELECT revision FROM characters WHERE character_id=?", (character_id,)).fetchone()
        if row is None:
            raise DomainError("CHARACTER_NOT_FOUND", f"角色不存在：{character_id}", category="not_found", source="character_service")
        db_rev = int(row["revision"])
        snap = conn.execute(
            "SELECT revision, status, content_sha256, last_error FROM json_snapshots WHERE object_type='character' AND object_id=?",
            (character_id,),
        ).fetchone()
        root, _ = service.require_open_paths()
    file_rev: int | None = None
    try:
        raw = read_json_file(root / character_snapshot_relative_path(character_id))
        hdr = raw.get("_snapshot", {}) if isinstance(raw, dict) else {}
        if isinstance(hdr.get("revision"), int):
            file_rev = hdr["revision"]
    except Exception:
        file_rev = None
    status = snap["status"] if snap is not None else "pending_export"
    return CharacterSnapshotStatusResponse(
        character_id=character_id,
        relative_path=character_snapshot_relative_path(character_id),
        db_revision=db_rev,
        snapshot_revision=int(snap["revision"]) if snap is not None else None,
        file_revision=file_rev,
        status=status,
        content_sha256=str(snap["content_sha256"]) if snap is not None and snap["content_sha256"] is not None else None,
        last_error=str(snap["last_error"]) if snap is not None and snap["last_error"] is not None else None,
    )


def list_character_snapshot_statuses(service: ProjectService) -> list[CharacterSnapshotStatusResponse]:
    with closing(_open_conn(service)) as conn:
        _ensure_char_schema(conn)
        ids = [str(r[0]) for r in conn.execute("SELECT character_id FROM characters ORDER BY character_id ASC").fetchall()]
    return [get_character_snapshot_status(service, cid) for cid in ids]


def retry_character_snapshot(service: ProjectService, character_id: str) -> SaveCharacterResult:
    """按数据库当前已提交角色重新导出快照，绝不递增 revision。"""
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_char_schema(tx)
                defn = _get_defn_or_404(tx, character_id)
                csnap.upsert_snapshot_row(
                    tx,
                    character_id=character_id,
                    revision=defn.revision,
                    content_sha=csnap.expected_character_content_sha(defn),
                    status="pending_export",
                    now_str=_now_iso(),
                )
        synced, warns = _export_after_commit(service, defn)
        return SaveCharacterResult(
            committed=True, snapshot_synced=synced, idempotent_replay=True, revision=defn.revision, character=defn, warnings=warns
        )


def preview_ir_from_draft(service: ProjectService, req: CharacterPreviewRequest) -> RenderSceneSnapshot:
    media = service.get_current().project.settings
    return compile_character_ir(req.definition, media, time_us=req.time_us, seed=req.seed)


def preview_ir_saved(service: ProjectService, character_id: str, time_us: int = 0, seed: int = 0) -> RenderSceneSnapshot:
    defn = get_character(service, character_id)
    media = service.get_current().project.settings
    return compile_character_ir(defn, media, time_us=time_us, seed=seed)
