"""阶段 3 场景定义服务：CRUD、保存乐观锁与幂等、引用保护、快照对账与 IR 预览。

纪律：
- 场景 revision、时间轴 revision 与项目 project_meta.revision 各自独立；
- 所有多表写入在同一 BEGIN IMMEDIATE 事务内完成，JSON 快照在提交后原子写出；
- 快照写出失败不抛 500，返回 committed=true / snapshot_synced=false + SNAPSHOT_EXPORT_FAILED 警告。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from app.core.atomic_io import content_sha256_hex, read_json_file
from app.core.errors import DomainError
from app.core.timeline_eval import validate_scene_timeline_events, validate_scene_tree
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.renderers.ir import RenderSceneSnapshot
from app.renderers.scene_ir import compile_scene_ir
from app.repositories import scene_repo
from app.schemas.api import ApiWarning
from app.schemas.base import new_id, utc_now
from app.schemas.character import CharacterDefinition
from app.schemas.motion import (
    ExpressionMapPayload,
    ExpressionMapping,
    SceneTimelinePreviewRequest,
    SceneTimelineSnapshotData,
    SceneTimelineSnapshotStatusResponse,
)
from app.schemas.audio import audio_snapshot_relative_path
from app.schemas.subtitle import subtitle_snapshot_relative_path
from app.schemas.scene import (
    CameraState,
    CreateSceneRequest,
    SceneDefinition,
    SceneDeleteResult,
    SceneListItem,
    SceneNode,
    ScenePage,
    SceneSnapshotStatusResponse,
    SaveSceneRequest,
    SaveSceneResult,
    scene_snapshot_relative_path,
    scene_timeline_snapshot_relative_path,
)
from app.services import character_snapshot_service as csnap
from app.services import scene_snapshot_service as ssnap
from app.services.project_service import ProjectService

_EVENTS_ADAPTER: TypeAdapter = TypeAdapter(list)
_EVENT_LIST_ADAPTER: TypeAdapter = TypeAdapter(list)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _root, db_path = service.require_open_paths()
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _ensure_scene_schema(conn: sqlite3.Connection) -> None:
    if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 4:
        raise DomainError(
            "SCENE_SCHEMA_NOT_READY",
            "项目数据库尚未升级到场景表结构（0004），请先完成迁移",
            category="conflict",
            source="scene_service",
        )


def topological_scene_nodes(nodes: list[SceneNode]) -> list[SceneNode]:
    """父先子后、同级按 node_id 升序（调用前须已通过 validate_scene_tree）。"""
    by_parent: dict[str | None, list[SceneNode]] = {}
    for n in nodes:
        by_parent.setdefault(n.parent_node_id, []).append(n)
    for k in by_parent:
        by_parent[k].sort(key=lambda x: x.node_id)
    out: list[SceneNode] = []

    def visit(n: SceneNode) -> None:
        out.append(n)
        for ch in by_parent.get(n.node_id, []):
            visit(ch)

    for root_n in by_parent.get(None, []):
        visit(root_n)
    return out


def _validate_scene_nodes_refs(conn: sqlite3.Connection, nodes: list[SceneNode]) -> None:
    seen_assets: set[tuple[str, int]] = set()
    seen_chars: set[str] = set()
    for n in nodes:
        if n.node_kind in ("background_image", "prop_image"):
            assert n.asset_id is not None and n.asset_revision is not None
            key = (n.asset_id, n.asset_revision)
            if key not in seen_assets:
                seen_assets.add(key)
                r = conn.execute(
                    "SELECT a.asset_type FROM asset_revisions rv JOIN assets a ON a.asset_id=rv.asset_id "
                    "WHERE rv.asset_id=? AND rv.asset_revision=?",
                    (n.asset_id, n.asset_revision),
                ).fetchone()
                if r is None:
                    raise DomainError(
                        "ASSET_VERSION_NOT_FOUND",
                        f"节点「{n.name}」引用的素材版本不存在：asset_id={n.asset_id}, asset_revision={n.asset_revision}",
                        category="not_found",
                        source="scene_service",
                        details={"asset_id": n.asset_id, "asset_revision": n.asset_revision, "node_id": n.node_id},
                    )
                if r["asset_type"] != "image":
                    raise DomainError(
                        "ASSET_TYPE_NOT_IMAGE",
                        f"场景背景/道具节点只能绑定图片素材，素材 {n.asset_id} 当前类型为 {r['asset_type']}",
                        source="scene_service",
                        details={"asset_id": n.asset_id, "asset_type": str(r["asset_type"])},
                    )
        elif n.node_kind == "character_instance" and n.character_id is not None:
            if n.character_id not in seen_chars:
                seen_chars.add(n.character_id)
                crow = conn.execute("SELECT 1 FROM characters WHERE character_id=?", (n.character_id,)).fetchone()
                if crow is None:
                    raise DomainError(
                        "CHARACTER_NOT_FOUND",
                        f"角色实例节点「{n.name}」引用的角色不存在：character_id={n.character_id}",
                        category="not_found",
                        source="scene_service",
                        details={"character_id": n.character_id, "node_id": n.node_id},
                    )
        elif n.node_kind == "text" and n.text is not None:
            font = n.text.style.font
            frow = conn.execute(
                "SELECT font_id, source_type FROM project_fonts WHERE font_id=?", (font.font_id,)
            ).fetchone()
            if frow is None:
                raise DomainError(
                    "FONT_NOT_IN_PROJECT",
                    f"文字节点「{n.name}」引用的字体 {font.font_id} 未在当前项目字体库中登记，禁止静默替换字体",
                    category="conflict",
                    source="scene_service",
                    details={"node_id": n.node_id, "font_id": font.font_id},
                )
            if str(frow["source_type"]) != font.source_type:
                raise DomainError(
                    "FONT_REF_SOURCE_MISMATCH",
                    f"文字节点「{n.name}」字体 source_type={font.source_type} 与项目字体登记 {frow['source_type']} 不一致",
                    source="scene_service",
                    details={"node_id": n.node_id, "font_id": font.font_id, "expected_source_type": str(frow["source_type"]), "font_source_type": font.source_type},
                )


def _get_defn_or_404(conn: sqlite3.Connection, scene_id: str) -> SceneDefinition:
    try:
        return ssnap.read_scene_definition_conn(conn, scene_id)
    except KeyError:
        raise DomainError("SCENE_NOT_FOUND", f"场景不存在：{scene_id}", category="not_found", source="scene_service") from None


def _read_timeline_row(conn: sqlite3.Connection, scene_id: str) -> tuple[int, list, int] | None:
    """返回 (duration_us, events, revision)，无时间轴行返回 None。"""
    r = scene_repo.get_scene_timeline_row(conn, scene_id)
    if r is None:
        return None
    td = ssnap.read_scene_timeline_row_dict(r)
    return (td["duration_us"], td["events"], td["revision"])


def _export_after_commit(
    service: ProjectService,
    defn: SceneDefinition,
    tl_info: tuple[int, list, int] | None = None,
) -> tuple[bool, list[ApiWarning]]:
    root, db_path = service.require_open_paths()
    warns = ssnap.sync_scene_snapshot(root, db_path, defn, service._config.sqlite_busy_timeout_ms)
    if tl_info is not None:
        warns.extend(
            ssnap.sync_timeline_snapshot(
                root, db_path, defn.id, tl_info[0], tl_info[1], tl_info[2], service._config.sqlite_busy_timeout_ms
            )
        )
    synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in warns)
    return synced, warns


def _to_save_result(
    defn: SceneDefinition,
    *,
    synced: bool,
    idempotent_replay: bool,
    warns: list[ApiWarning],
    timeline_revision: int | None,
    removed_count: int,
    removed_cue_count: int = 0,
) -> SaveSceneResult:
    return SaveSceneResult(
        committed=True,
        snapshot_synced=synced,
        idempotent_replay=idempotent_replay,
        revision=defn.revision,
        scene=defn,
        timeline_revision=timeline_revision,
        removed_timeline_event_count=removed_count,
        removed_subtitle_cue_count=removed_cue_count,
        warnings=warns,
    )


def get_scene(service: ProjectService, scene_id: str) -> SceneDefinition:
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        return _get_defn_or_404(conn, scene_id)


def list_scenes(service: ProjectService, *, q: str | None = None, offset: int = 0, limit: int = 50) -> ScenePage:
    with closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        rows, total = scene_repo.list_scene_rows(conn, q=q, offset=max(0, int(offset)), limit=max(1, min(int(limit), 200)))
        items = [
            SceneListItem(
                scene_id=str(r["scene_id"]),
                name=str(r["name"]),
                revision=int(r["revision"]),
                width=int(r["width"]),
                height=int(r["height"]),
                node_count=int(r["node_count"]),
                created_at=datetime.fromisoformat(str(r["created_at"])),
                updated_at=datetime.fromisoformat(str(r["updated_at"])),
            )
            for r in rows
        ]
        return ScenePage(items=items, total=total)


def create_scene(service: ProjectService, req: CreateSceneRequest) -> SaveSceneResult:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"op": "create_scene", **req.model_dump(mode="json")})

        replay_res: SaveSceneResult | None = None
        committed_defn: SceneDefinition | None = None
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_scene_schema(tx)
                prior = tx.execute(
                    "SELECT operation_type, request_fingerprint, result_json FROM operation_journal WHERE command_id=?",
                    (req.command_id,),
                ).fetchone()
                if prior is not None:
                    if prior["operation_type"] != "create_scene" or prior["request_fingerprint"] != fingerprint:
                        raise DomainError(
                            "COMMAND_CONFLICT",
                            f"command_id={req.command_id} 已用于另一笔不同内容请求",
                            category="idempotency",
                            source="scene_service",
                        )
                    replay_res = SaveSceneResult.model_validate_json(prior["result_json"])
                else:
                    validate_scene_tree(req.nodes)
                    _validate_scene_nodes_refs(tx, req.nodes)
                    now_dt = utc_now()
                    now_str = now_dt.isoformat()
                    w = req.width if req.width is not None else int(media.width)
                    h = req.height if req.height is not None else int(media.height)
                    defn = SceneDefinition(
                        id=new_id("scn"),
                        name=req.name,
                        type="scene",
                        description=req.description,
                        width=w if w % 2 == 0 else w - 1 if w > 1 else 2,
                        height=h if h % 2 == 0 else h - 1 if h > 1 else 2,
                        background_color=req.background_color if req.background_color is not None else SceneDefinition.model_fields["background_color"].default_factory(),
                        camera=req.camera if req.camera is not None else CameraState(),
                        schema_version=1,
                        revision=1,
                        created_at=now_dt,
                        updated_at=now_dt,
                        nodes=ssnap.canonical_nodes_sorted(req.nodes),
                    )
                    scene_repo.insert_scene_row(
                        tx, scene_id=defn.id, name=defn.name, description=defn.description,
                        width=defn.width, height=defn.height,
                        bg_r=defn.background_color.r, bg_g=defn.background_color.g, bg_b=defn.background_color.b, bg_a=defn.background_color.a,
                        camera_x=defn.camera.x, camera_y=defn.camera.y, camera_zoom=defn.camera.zoom, camera_rotation=defn.camera.rotation_deg,
                        revision=1, created_at=now_str, updated_at=now_str,
                    )
                    scene_repo.insert_scene_node_rows(tx, defn.id, topological_scene_nodes(defn.nodes))
                    scene_repo.insert_scene_node_references(tx, defn.nodes, now_str)
                    ssnap.upsert_scene_snapshot_row(
                        tx, scene_id=defn.id, revision=1,
                        content_sha=ssnap.expected_scene_content_sha(defn), status="pending_export", now_str=now_str,
                    )
                    committed_defn = defn
                    # 临时结果写 journal，最终响应在快照导出后生成（revision 与幂等关键字段不变）
                    tx.execute(
                        "INSERT INTO operation_journal (command_id, operation_type, request_fingerprint, result_json, revision_after, created_at) "
                        "VALUES (?, 'create_scene', ?, ?, 1, ?)",
                        (
                            req.command_id,
                            fingerprint,
                            SaveSceneResult(committed=True, snapshot_synced=False, revision=1, scene=defn).model_dump_json(),
                            now_str,
                        ),
                    )

        if replay_res is not None:
            synced, warns = _export_after_commit(service, replay_res.scene)
            return replay_res.model_copy(update={"snapshot_synced": synced, "idempotent_replay": True, "warnings": warns})
        assert committed_defn is not None
        synced, warns = _export_after_commit(service, committed_defn)
        return _to_save_result(committed_defn, synced=synced, idempotent_replay=False, warns=warns, timeline_revision=None, removed_count=0)


def save_scene(service: ProjectService, scene_id: str, req: SaveSceneRequest) -> SaveSceneResult:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    validate_scene_tree(req.nodes)

    with service.operation_lock:
        root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"scene_id": scene_id, "op": "save_scene", **req.model_dump(mode="json")})
        replay_res: SaveSceneResult | None = None
        out_defn: SceneDefinition | None = None
        out_tl_info: tuple[int, list, int] | None = None
        out_tl_rev: int | None = None
        out_removed = 0
        out_sub_info: tuple[list, int] | None = None
        out_removed_cues = 0

        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_scene_schema(tx)
                prior = tx.execute(
                    "SELECT operation_type, request_fingerprint, result_json FROM operation_journal WHERE command_id=?",
                    (req.command_id,),
                ).fetchone()
                if prior is not None:
                    if prior["operation_type"] != "save_scene" or prior["request_fingerprint"] != fingerprint:
                        raise DomainError(
                            "COMMAND_CONFLICT",
                            f"command_id={req.command_id} 已用于另一笔不同内容/不同场景的请求",
                            category="idempotency",
                            source="scene_service",
                        )
                    stored = SaveSceneResult.model_validate_json(prior["result_json"])
                    replay_res = stored
                else:
                    row = scene_repo.get_scene_row(tx, scene_id)
                    now_dt = utc_now()
                    now_str = now_dt.isoformat()
                    existing_tl = _read_timeline_row(tx, scene_id)
                    tl_row = scene_repo.get_scene_timeline_row(tx, scene_id)

                    if row is None:
                        if req.base_revision != 0:
                            raise DomainError(
                                "REVISION_CONFLICT",
                                f"场景 {scene_id} 尚不存在，不能按 base_revision={req.base_revision} 覆盖保存（请用 base_revision=0）",
                                category="conflict",
                                source="scene_service",
                                details={"scene_id": scene_id, "base_revision": req.base_revision, "current_revision": 0},
                            )
                        next_rev = 1
                        created_at_str = now_str
                        schema_ver = 1
                    else:
                        current_rev = int(row["revision"])
                        if req.base_revision != current_rev:
                            raise DomainError(
                                "REVISION_CONFLICT",
                                f"场景保存被拒绝：当前 revision={current_rev}，请求 base_revision={req.base_revision}",
                                category="conflict",
                                source="scene_service",
                                suggestion="请重新读取最新场景，确认合并后再保存",
                                details={"scene_id": scene_id, "base_revision": req.base_revision, "current_revision": current_rev},
                            )
                        next_rev = current_rev + 1
                        created_at_str = str(row["created_at"])
                        schema_ver = int(row["schema_version"])

                    _validate_scene_nodes_refs(tx, req.nodes)
                    new_node_ids = {n.node_id for n in req.nodes}
                    new_tl_rev: int | None = None
                    tl_info_for_export: tuple[int, list, int] | None = None
                    removed_count = 0

                    if tl_row is not None:
                        assert existing_tl is not None
                        dur_us, old_events, tl_rev = existing_tl
                        out_tl_rev = tl_rev
                        orphan_ev = [
                            ev for ev in old_events
                            if ev.event_kind in ("motion", "expression", "text") and ev.target_instance_id not in new_node_ids
                        ]
                        if orphan_ev and not req.remove_orphan_timeline_events:
                            orphan_node_ids = sorted({ev.target_instance_id for ev in orphan_ev})
                            raise DomainError(
                                "SCENE_NODE_REFERENCED_BY_TIMELINE",
                                f"场景时间轴中有 {len(orphan_ev)} 条事件引用了将被移除的节点（节点 ID：{', '.join(orphan_node_ids)}）",
                                category="conflict",
                                source="scene_service",
                                suggestion="先在时间轴清理相关事件，或显式传 remove_orphan_timeline_events=true 确认一并移除",
                                details={
                                    "node_ids": orphan_node_ids,
                                    "event_ids": [ev.id for ev in orphan_ev],
                                    "event_count": len(orphan_ev),
                                },
                            )
                        if orphan_ev and req.remove_orphan_timeline_events:
                            drop_ids = {ev.id for ev in orphan_ev}
                            kept_events = [ev for ev in old_events if ev.id not in drop_ids]
                            # 删除事件后仍须保证剩余事件满足目标与重叠约束
                            kept_nodes = req.nodes
                            validate_scene_timeline_events(None, kept_nodes, kept_events, fps_num, fps_den, audio_anchor_starts_us=ssnap.read_audio_anchor_map_conn(tx, scene_id))
                            removed_count = len(orphan_ev)
                            new_tl_rev = tl_rev + 1
                            out_tl_rev = new_tl_rev
                            ev_json = json.dumps(
                                [ev.model_dump(mode="json") for ev in sorted(kept_events, key=lambda e: e.id)],
                                ensure_ascii=False,
                            )
                            tx.execute(
                                "UPDATE scene_timelines SET events_json=?, revision=?, updated_at=? WHERE scene_id=?",
                                (ev_json, new_tl_rev, now_str, scene_id),
                            )
                            ssnap.upsert_timeline_snapshot_row(
                                tx, scene_id=scene_id, revision=new_tl_rev,
                                content_sha=ssnap.expected_timeline_content_sha(
                                    SceneTimelineSnapshotData(scene_id=scene_id, duration_us=dur_us, events=kept_events)
                                ),
                                status="pending_export", now_str=now_str,
                            )
                            tl_info_for_export = (dur_us, kept_events, new_tl_rev)

                    canonical_nodes = ssnap.canonical_nodes_sorted(req.nodes)
                    next_defn = SceneDefinition(
                        id=scene_id,
                        name=req.name,
                        type="scene",
                        description=req.description,
                        width=req.width,
                        height=req.height,
                        background_color=req.background_color,
                        camera=req.camera,
                        schema_version=schema_ver,
                        revision=next_rev,
                        created_at=datetime.fromisoformat(created_at_str),
                        updated_at=now_dt,
                        nodes=canonical_nodes,
                    )

                    old_nodes = [ssnap.row_to_scene_node(r) for r in scene_repo.list_scene_node_rows(tx, scene_id)]
                    old_node_ids = {n.node_id for n in old_nodes}
                    removed_node_ids = sorted(old_node_ids - new_node_ids)

                    # 字幕孤儿保护：被移除节点或 text_kind 不再是 subtitle 的节点若仍有 cue 引用则拒绝或显式清理
                    if current_db_version(tx, PROJECT_MIGRATIONS_DIR) >= 5:
                        new_sub_node_ids = {
                            n.node_id for n in canonical_nodes
                            if n.node_kind == "text" and n.text is not None and n.text.text_kind == "subtitle"
                        }
                        sub_orphan_cues = [
                            c for c in ssnap.read_subtitle_cues_conn(tx, scene_id)
                            if c.text_node_id not in new_sub_node_ids
                        ]
                        if sub_orphan_cues and not req.remove_orphan_subtitle_cues:
                            raise DomainError(
                                "SCENE_NODE_REFERENCED_BY_SUBTITLE",
                                f"字幕轨中有 {len(sub_orphan_cues)} 条字幕句引用了将被删除或转为非字幕的文本节点",
                                category="conflict",
                                source="scene_service",
                                suggestion="先在字幕轨中删除相关字幕句，或显式传 remove_orphan_subtitle_cues=true 确认一并清理",
                                details={
                                    "node_ids": sorted({c.text_node_id for c in sub_orphan_cues}),
                                    "cue_ids": sorted({c.cue_id for c in sub_orphan_cues}),
                                    "cue_count": len(sub_orphan_cues),
                                },
                            )
                        if sub_orphan_cues and req.remove_orphan_subtitle_cues:
                            for c in sub_orphan_cues:
                                tx.execute("DELETE FROM subtitle_cues WHERE cue_id=?", (c.cue_id,))
                            trow_sub = tx.execute(
                                "SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)
                            ).fetchone()
                            kept_sub_cues = ssnap.read_subtitle_cues_conn(tx, scene_id)
                            new_sub_rev = (int(trow_sub["revision"]) + 1) if trow_sub is not None else 1
                            if trow_sub is not None:
                                tx.execute(
                                    "UPDATE scene_subtitle_tracks SET revision=?, updated_at=? WHERE scene_id=?",
                                    (new_sub_rev, now_str, scene_id),
                                )
                            else:
                                tx.execute(
                                    "INSERT INTO scene_subtitle_tracks (scene_id, revision, updated_at) VALUES (?, ?, ?)",
                                    (scene_id, new_sub_rev, now_str),
                                )
                            ssnap.upsert_subtitle_snapshot_row(
                                tx, scene_id=scene_id, revision=new_sub_rev,
                                content_sha=ssnap.expected_subtitle_content_sha(scene_id, kept_sub_cues),
                                status="pending_export", now_str=now_str,
                            )
                            out_sub_info = (kept_sub_cues, new_sub_rev)
                            out_removed_cues = len(sub_orphan_cues)

                    # 差量节点更新：保留节点原地 upsert（行主键不动，subtitle_cues 外键不悬空），仅删除真正移除的节点
                    scene_repo.delete_scene_node_references(tx, scene_id)
                    if old_nodes:
                        old_topo_ids = [n.node_id for n in topological_scene_nodes(old_nodes)]
                        removed_set = set(removed_node_ids)
                        scene_repo.delete_all_scene_nodes(
                            tx, scene_id, [x for x in reversed(old_topo_ids) if x in removed_set]
                        )

                    bg, cam = next_defn.background_color, next_defn.camera
                    if row is None:
                        scene_repo.insert_scene_row(
                            tx, scene_id=scene_id, name=next_defn.name, description=next_defn.description,
                            width=next_defn.width, height=next_defn.height,
                            bg_r=bg.r, bg_g=bg.g, bg_b=bg.b, bg_a=bg.a,
                            camera_x=cam.x, camera_y=cam.y, camera_zoom=cam.zoom, camera_rotation=cam.rotation_deg,
                            revision=next_rev, created_at=now_str, updated_at=now_str,
                        )
                    else:
                        scene_repo.update_scene_row(
                            tx, scene_id=scene_id, name=next_defn.name, description=next_defn.description,
                            width=next_defn.width, height=next_defn.height,
                            bg_r=bg.r, bg_g=bg.g, bg_b=bg.b, bg_a=bg.a,
                            camera_x=cam.x, camera_y=cam.y, camera_zoom=cam.zoom, camera_rotation=cam.rotation_deg,
                            revision=next_rev, updated_at=now_str,
                        )
                    scene_repo.upsert_scene_node_rows(tx, scene_id, topological_scene_nodes(canonical_nodes))
                    scene_repo.insert_scene_node_references(tx, canonical_nodes, now_str)
                    ssnap.upsert_scene_snapshot_row(
                        tx, scene_id=scene_id, revision=next_rev,
                        content_sha=ssnap.expected_scene_content_sha(next_defn), status="pending_export", now_str=now_str,
                    )

                    stored_result = _to_save_result(
                        next_defn, synced=False, idempotent_replay=False,
                        warns=[], timeline_revision=out_tl_rev, removed_count=removed_count,
                        removed_cue_count=out_removed_cues,
                    )
                    tx.execute(
                        "INSERT INTO operation_journal (command_id, operation_type, request_fingerprint, result_json, revision_after, created_at) "
                        "VALUES (?, 'save_scene', ?, ?, ?, ?)",
                        (req.command_id, fingerprint, stored_result.model_dump_json(), next_rev, now_str),
                    )
                    out_defn = next_defn
                    out_tl_info = tl_info_for_export
                    out_removed = removed_count

        if replay_res is not None:
            stored = replay_res
            # 幂等重放不覆盖更高版本快照（sync 内部检查 DB revision）
            synced, warns = _export_after_commit(service, stored.scene)
            return _to_save_result(
                stored.scene, synced=synced, idempotent_replay=True, warns=warns,
                timeline_revision=stored.timeline_revision, removed_count=stored.removed_timeline_event_count,
                removed_cue_count=stored.removed_subtitle_cue_count,
            )

        assert out_defn is not None
        synced, warns = _export_after_commit(service, out_defn, out_tl_info)
        if out_sub_info is not None:
            sub_warns = ssnap.sync_subtitle_snapshot(
                root, db_path, scene_id, out_sub_info[0], out_sub_info[1], service._config.sqlite_busy_timeout_ms
            )
            warns.extend(sub_warns)
            if any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in sub_warns):
                synced = False
        if out_removed > 0:
            warns.append(
                ApiWarning(
                    code="TIMELINE_ORPHAN_EVENTS_REMOVED",
                    message=f"已按显式确认在同一事务中清理 {out_removed} 条引用已移除场景节点的时间轴事件",
                    suggestion="场景与时间轴快照均已同步更新，可在场景时间轴页核对剩余事件",
                )
            )
        if out_removed_cues > 0:
            warns.append(
                ApiWarning(
                    code="SUBTITLE_ORPHAN_CUES_REMOVED",
                    message=f"已按显式确认在同一事务中清理 {out_removed_cues} 条引用已移除或非字幕节点的孤儿字幕句，字幕轨 revision +1",
                    suggestion="字幕轨 JSON 快照已同步更新，可在字幕轨页核对",
                )
            )
        return _to_save_result(
            out_defn, synced=synced, idempotent_replay=False, warns=warns,
            timeline_revision=out_tl_rev, removed_count=out_removed,
            removed_cue_count=out_removed_cues,
        )


def delete_scene(service: ProjectService, scene_id: str) -> SceneDeleteResult:
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_scene_schema(tx)
                row = scene_repo.get_scene_row(tx, scene_id)
                if row is None:
                    raise DomainError("SCENE_NOT_FOUND", f"场景不存在：{scene_id}", category="not_found", source="scene_service")
                # 必须先删 subtitle_cues（复合外键 ON DELETE RESTRICT），再删 scene_nodes
                if current_db_version(tx, PROJECT_MIGRATIONS_DIR) >= 5:
                    tx.execute("DELETE FROM subtitle_cues WHERE scene_id=?", (scene_id,))
                    tx.execute("DELETE FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,))
                if current_db_version(tx, PROJECT_MIGRATIONS_DIR) >= 6:
                    old_clip_rows = tx.execute("SELECT clip_instance_id FROM scene_audio_clips WHERE scene_id=?", (scene_id,)).fetchall()
                    for cr in old_clip_rows:
                        tx.execute(
                            "DELETE FROM asset_references WHERE source_type='timeline_audio' AND source_id=?",
                            (str(cr["clip_instance_id"]),),
                        )
                    tx.execute("DELETE FROM scene_audio_clips WHERE scene_id=?", (scene_id,))
                    tx.execute("DELETE FROM scene_audio_tracks WHERE scene_id=?", (scene_id,))
                old_nodes = [ssnap.row_to_scene_node(r) for r in scene_repo.list_scene_node_rows(tx, scene_id)]
                if old_nodes:
                    old_topo_ids = [n.node_id for n in topological_scene_nodes(old_nodes)]
                    scene_repo.delete_scene_node_references(tx, scene_id)
                    scene_repo.delete_all_scene_nodes(tx, scene_id, list(reversed(old_topo_ids)))
                tx.execute("DELETE FROM scene_timelines WHERE scene_id=?", (scene_id,))
                tx.execute("DELETE FROM json_snapshots WHERE object_type IN ('scene', 'scene_timeline', 'scene_subtitle', 'scene_audio') AND object_id=?", (scene_id,))
                tx.execute("DELETE FROM scenes WHERE scene_id=?", (scene_id,))

        q_paths: list[str] = []
        for rel in (scene_snapshot_relative_path(scene_id), scene_timeline_snapshot_relative_path(scene_id), subtitle_snapshot_relative_path(scene_id), audio_snapshot_relative_path(scene_id)):
            qr = csnap.move_file_to_quarantine(root, rel)
            if qr is not None:
                q_paths.append(qr)
        return SceneDeleteResult(deleted=True, scene_id=scene_id, quarantined_files=q_paths)


def _snapshot_status_from_parts(
    *,
    root: Path,
    db_rev: int,
    snap: sqlite3.Row | None,
    rel_path: str,
) -> tuple[int | None, str, str | None, str | None, int | None]:
    file_rev: int | None = None
    try:
        raw = read_json_file(root / rel_path)
        hdr = raw.get("_snapshot", {}) if isinstance(raw, dict) else {}
        if isinstance(hdr.get("revision"), int):
            file_rev = hdr["revision"]
    except Exception:
        file_rev = None
    status = snap["status"] if snap is not None else "pending_export"
    snap_rev = int(snap["revision"]) if snap is not None else None
    sha = str(snap["content_sha256"]) if snap is not None and snap["content_sha256"] is not None else None
    err = str(snap["last_error"]) if snap is not None and snap["last_error"] is not None else None
    return file_rev, status, sha, err, snap_rev


def get_scene_snapshot_status(service: ProjectService, scene_id: str) -> SceneSnapshotStatusResponse:
    root, _ = service.require_open_paths()
    with closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        row = scene_repo.get_scene_row(conn, scene_id)
        if row is None:
            raise DomainError("SCENE_NOT_FOUND", f"场景不存在：{scene_id}", category="not_found", source="scene_service")
        db_rev = int(row["revision"])
        snap = conn.execute(
            "SELECT revision, status, content_sha256, last_error FROM json_snapshots WHERE object_type='scene' AND object_id=?", (scene_id,)
        ).fetchone()
    file_rev, status, sha, err, snap_rev = _snapshot_status_from_parts(
        root=root, db_rev=db_rev, snap=snap, rel_path=scene_snapshot_relative_path(scene_id)
    )
    return SceneSnapshotStatusResponse(
        scene_id=scene_id, relative_path=scene_snapshot_relative_path(scene_id), db_revision=db_rev,
        snapshot_revision=snap_rev, file_revision=file_rev, status=status, content_sha256=sha, last_error=err,
    )


def list_scene_snapshot_statuses(service: ProjectService) -> list[SceneSnapshotStatusResponse]:
    with closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        ids = [str(r[0]) for r in conn.execute("SELECT scene_id FROM scenes ORDER BY scene_id ASC").fetchall()]
    return [get_scene_snapshot_status(service, sid) for sid in ids]


def retry_scene_snapshot(service: ProjectService, scene_id: str) -> SaveSceneResult:
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_scene_schema(tx)
                defn = _get_defn_or_404(tx, scene_id)
                tl_info = _read_timeline_row(tx, scene_id)
                ssnap.upsert_scene_snapshot_row(
                    tx, scene_id=scene_id, revision=defn.revision,
                    content_sha=ssnap.expected_scene_content_sha(defn), status="pending_export", now_str=_now_iso(),
                )
                tl_rev = tl_info[2] if tl_info is not None else None
        synced, warns = _export_after_commit(service, defn, tl_info)
        return _to_save_result(defn, synced=synced, idempotent_replay=True, warns=warns, timeline_revision=tl_rev, removed_count=0)


def get_timeline_snapshot_status(service: ProjectService, scene_id: str) -> SceneTimelineSnapshotStatusResponse:
    root, _ = service.require_open_paths()
    with closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        if scene_repo.get_scene_row(conn, scene_id) is None:
            raise DomainError("SCENE_NOT_FOUND", f"场景不存在：{scene_id}", category="not_found", source="scene_service")
        trow = scene_repo.get_scene_timeline_row(conn, scene_id)
        if trow is None:
            raise DomainError(
                "TIMELINE_NOT_FOUND", f"场景 {scene_id} 尚未创建时间轴", category="not_found", source="scene_service"
            )
        db_rev = int(trow["revision"])
        snap = conn.execute(
            "SELECT revision, status, content_sha256, last_error FROM json_snapshots WHERE object_type='scene_timeline' AND object_id=?",
            (scene_id,),
        ).fetchone()
    file_rev, status, sha, err, snap_rev = _snapshot_status_from_parts(
        root=root, db_rev=db_rev, snap=snap, rel_path=scene_timeline_snapshot_relative_path(scene_id)
    )
    return SceneTimelineSnapshotStatusResponse(
        scene_id=scene_id, relative_path=scene_timeline_snapshot_relative_path(scene_id), db_revision=db_rev,
        snapshot_revision=snap_rev, file_revision=file_rev, status=status, content_sha256=sha, last_error=err,
    )


def retry_timeline_snapshot(service: ProjectService, scene_id: str) -> SaveSceneResult:
    """时间轴快照重试返回轻量 SaveSceneResult（带 timeline_revision，不递增任何 revision）。"""
    root, db_path = service.require_open_paths()
    with service.operation_lock, closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            _ensure_scene_schema(tx)
            defn = _get_defn_or_404(tx, scene_id)
            tl_info = _read_timeline_row(tx, scene_id)
            if tl_info is None:
                raise DomainError("TIMELINE_NOT_FOUND", f"场景 {scene_id} 尚未创建时间轴", category="not_found", source="scene_service")
            ssnap.upsert_timeline_snapshot_row(
                tx, scene_id=scene_id, revision=tl_info[2],
                content_sha=ssnap.expected_timeline_content_sha(
                    SceneTimelineSnapshotData(scene_id=scene_id, duration_us=tl_info[0], events=tl_info[1])
                ),
                status="pending_export", now_str=_now_iso(),
            )
            out_tl_rev = tl_info[2]
    warns = ssnap.sync_timeline_snapshot(root, db_path, scene_id, tl_info[0], tl_info[1], tl_info[2], service._config.sqlite_busy_timeout_ms)
    synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in warns)
    return _to_save_result(defn, synced=synced, idempotent_replay=True, warns=warns, timeline_revision=out_tl_rev, removed_count=0)


# ---- IR 预览 ----


def load_characters_and_expression_maps(
    conn: sqlite3.Connection, nodes: list[SceneNode]
) -> tuple[dict[str, CharacterDefinition], dict[str, list[ExpressionMapping]]]:
    char_ids = sorted({n.character_id for n in nodes if n.node_kind == "character_instance" and n.character_id is not None})
    chars: dict[str, CharacterDefinition] = {}
    maps: dict[str, list[ExpressionMapping]] = {}
    for cid in char_ids:
        try:
            chars[cid] = csnap.read_character_definition_conn(conn, cid)
        except KeyError:
            continue
        em_row = conn.execute("SELECT payload_json FROM character_expression_maps WHERE character_id=?", (cid,)).fetchone()
        if em_row is not None:
            payload = ExpressionMapPayload.model_validate_json(str(em_row["payload_json"]))
            maps[cid] = payload.expressions
    return chars, maps


def preview_ir_saved(
    service: ProjectService,
    scene_id: str,
    *,
    time_us: int = 0,
    frame_index: int | None = None,
    seed: int = 0,
) -> RenderSceneSnapshot:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        defn = _get_defn_or_404(conn, scene_id)
        tl = _read_timeline_row(conn, scene_id)
        events = tl[1] if tl is not None else []
        chars, maps = load_characters_and_expression_maps(conn, defn.nodes)
        sub_cues = (
            ssnap.read_subtitle_cues_conn(conn, scene_id)
            if current_db_version(conn, PROJECT_MIGRATIONS_DIR) >= 5 else None
        )
        audio_map = ssnap.read_audio_anchor_map_conn(conn, scene_id)
    return compile_scene_ir(
        defn, chars, events, maps, media,
        time_us=time_us, frame_index=frame_index, seed=seed,
        subtitle_cues=sub_cues,
        audio_anchor_starts_us=audio_map,
    )


def preview_ir_draft(service: ProjectService, req: SceneTimelinePreviewRequest) -> RenderSceneSnapshot:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    validate_scene_tree(req.scene.nodes)
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_scene_schema(conn)
        db_audio_map = ssnap.read_audio_anchor_map_conn(conn, req.scene.id)
        anchor_map = {**db_audio_map, **{it.audio_clip_instance_id: it.start_us for it in (req.audio_anchor_starts_us or [])}}
        validate_scene_timeline_events(req.scene, req.scene.nodes, req.timeline_events, fps_num, fps_den, audio_anchor_starts_us=anchor_map)
        chars, maps = load_characters_and_expression_maps(conn, req.scene.nodes)
    return compile_scene_ir(
        req.scene, chars, req.timeline_events, maps, media,
        time_us=req.time_us, frame_index=req.frame_index, seed=req.seed,
        subtitle_cues=req.subtitle_cues,
        audio_anchor_starts_us=anchor_map,
    )
