"""阶段 3-T3 动作与表情服务：场景时间轴、角色表情映射与自定义动作模板。

纪律：
- 时间轴 revision、表情映射 revision、动作模板 revision、场景/角色/项目 revision 各自独立；
- 时间轴快照（object_type='scene_timeline'）在提交后原子写出，失败返回 committed=true/snapshot_synced=false + 警告；
- 表情映射与动作模板仅存 SQLite，随库级备份/恢复/另存为完整迁移；
- 所有多表写入在 BEGIN IMMEDIATE 单事务内完成，command_id 幂等账本在同一事务写入。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from app.core.action_presets import (
    builtin_action_presets,
    validate_action_preset_span_bounds,
)
from app.core.atomic_io import content_sha256_hex
from app.core.dsl_compiler import canonical_json_sha256, compile_animation_dsl
from app.core.dpapi import redact_secrets
from app.core.errors import DomainError
from app.core.timeline_eval import soft_overlap_conflicts, validate_scene_timeline_events
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.schemas.api import ApiWarning
from app.schemas.base import new_id, utc_now
from app.schemas.model_adapter import (
    AiAudioClipRefSummary,
    AiGenerationContextSummary,
    AiGenerationRecord,
    AiNodeRefSummary,
)
from app.schemas.motion import (
    ActionPreset,
    ActionPresetDeleteResult,
    ActionPresetEvent,
    ActionPresetListResponse,
    CreateActionPresetRequest,
    ExpressionMapPayload,
    ExpressionMapView,
    ExpressionMapping,
    SaveActionPresetRequest,
    SaveExpressionMapRequest,
    SaveSceneTimelineRequest,
    SaveSceneTimelineResult,
    SceneTimelineView,
)
from app.schemas.scene import scene_timeline_snapshot_relative_path
from app.schemas.timeline import TimelineEventEntity
from app.services import scene_service, scene_snapshot_service as ssnap
from app.services.project_service import ProjectService

_EVENTS_ADAPTER: TypeAdapter = TypeAdapter(list[TimelineEventEntity])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _root, db_path = service.require_open_paths()
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _ensure_schema4(conn: sqlite3.Connection) -> None:
    if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 4:
        raise DomainError(
            "SCENE_SCHEMA_NOT_READY",
            "项目数据库尚未升级到阶段 3 表结构（0004）",
            category="conflict",
            source="motion_service",
        )


def _check_prior_command(
    tx: sqlite3.Connection,
    command_id: str,
    expected_op: str,
    fingerprint: str,
):
    prior = tx.execute(
        "SELECT operation_type, request_fingerprint, result_json FROM operation_journal WHERE command_id=?",
        (command_id,),
    ).fetchone()
    if prior is None:
        return None
    if prior["operation_type"] != expected_op or prior["request_fingerprint"] != fingerprint:
        raise DomainError(
            "COMMAND_CONFLICT",
            f"command_id={command_id} 已用于另一笔不同操作/不同目标的请求",
            category="idempotency",
            source="motion_service",
        )
    return prior["result_json"]


def _insert_journal(
    tx: sqlite3.Connection,
    command_id: str,
    op: str,
    fingerprint: str,
    result_json: str,
    revision_after: int,
    now_str: str,
) -> None:
    tx.execute(
        "INSERT INTO operation_journal (command_id, operation_type, request_fingerprint, result_json, revision_after, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (command_id, op, fingerprint, result_json, revision_after, now_str),
    )


# ==================== 1. 场景时间轴 ====================


def _timeline_view_from_row(scene_id: str, r: sqlite3.Row | None) -> SceneTimelineView:
    if r is None:
        return SceneTimelineView(scene_id=scene_id, exists=False, duration_us=0, events=[], revision=0, updated_at=None)
    events = _EVENTS_ADAPTER.validate_json(str(r["events_json"]))
    events = sorted(events, key=lambda e: e.id)
    return SceneTimelineView(
        scene_id=scene_id,
        exists=True,
        duration_us=int(r["duration_us"]),
        events=events,
        revision=int(r["revision"]),
        updated_at=datetime.fromisoformat(str(r["updated_at"])),
    )


def get_scene_timeline(service: ProjectService, scene_id: str) -> SceneTimelineView:
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_schema4(conn)
        scene_service._get_defn_or_404(conn, scene_id)
        r = conn.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
        return _timeline_view_from_row(scene_id, r)


def _soft_overlap_warnings(events, fps_num: int, fps_den: int, audio_anchor_starts_us=None) -> list[ApiWarning]:
    out: list[ApiWarning] = []
    for c in soft_overlap_conflicts(events, fps_num, fps_den, audio_anchor_starts_us):
        out.append(
            ApiWarning(
                code="TIMELINE_OVERLAP_WARNING",
                message=(
                    f"软重叠提示：目标 {c.target_instance_id} 的通道 {c.channel} 中事件 {c.event_a_id} 与 {c.event_b_id} "
                    f"区间重叠（allow_overlap=True，求值按优先级确定性裁决）"
                ),
                suggestion="如非有意叠加表现，可错开事件时间或调整 priority",
            )
        )
    return out


def save_scene_timeline(service: ProjectService, scene_id: str, req: SaveSceneTimelineRequest) -> SaveSceneTimelineResult:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)

    with service.operation_lock:
        root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"scene_id": scene_id, "op": "save_scene_timeline", **req.model_dump(mode="json")})
        replay_view: SceneTimelineView | None = None
        out_view: SceneTimelineView | None = None
        ai_record_out: AiGenerationRecord | None = None
        soft_warns: list[ApiWarning] = []

        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_schema4(tx)
                scene_defn = scene_service._get_defn_or_404(tx, scene_id)
                audio_map = ssnap.read_audio_anchor_map_conn(tx, scene_id)

                prior_json = _check_prior_command(tx, req.command_id, "save_scene_timeline", fingerprint)
                if prior_json is not None:
                    stored = SaveSceneTimelineResult.model_validate_json(prior_json)
                    replay_view = stored.timeline
                    ai_record_out = stored.ai_generation_record
                    soft_warns = _soft_overlap_warnings(stored.timeline.events, fps_num, fps_den, audio_map)
                else:
                    trow = tx.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
                    current_rev = int(trow["revision"]) if trow is not None else 0
                    if req.base_revision != current_rev:
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"场景时间轴保存被拒绝：当前 revision={current_rev}，请求 base_revision={req.base_revision}",
                            category="conflict",
                            source="motion_service",
                            suggestion="请重新读取最新时间轴后再保存",
                            details={"scene_id": scene_id, "base_revision": req.base_revision, "current_revision": current_rev},
                        )
                    # 强校验：事件类型/锚点/目标类型匹配/硬重叠（失败抛 DomainError 回滚整事务，不消耗 command_id）
                    validate_scene_timeline_events(scene_defn, scene_defn.nodes, req.events, fps_num, fps_den, audio_anchor_starts_us=audio_map)
                    soft_warns = _soft_overlap_warnings(req.events, fps_num, fps_den, audio_map)

                    now_str = _now_iso()
                    next_rev = current_rev + 1
                    canon_events = sorted(req.events, key=lambda e: e.id)
                    events_json = json.dumps([ev.model_dump(mode="json") for ev in canon_events], ensure_ascii=False)
                    if trow is None:
                        tx.execute(
                            "INSERT INTO scene_timelines (scene_id, duration_us, events_json, revision, updated_at) VALUES (?, ?, ?, ?, ?)",
                            (scene_id, req.duration_us, events_json, next_rev, now_str),
                        )
                    else:
                        tx.execute(
                            "UPDATE scene_timelines SET duration_us=?, events_json=?, revision=?, updated_at=? WHERE scene_id=?",
                            (req.duration_us, events_json, next_rev, now_str, scene_id),
                        )
                    ssnap.upsert_timeline_snapshot_row(
                        tx, scene_id=scene_id, revision=next_rev,
                        content_sha=ssnap.expected_timeline_content_sha(
                            ssnap.SceneTimelineSnapshotData(scene_id=scene_id, duration_us=req.duration_us, events=canon_events)
                        ),
                        status="pending_export", now_str=now_str,
                    )
                    ai_rec: AiGenerationRecord | None = None
                    ai_journal_cid: str | None = None
                    if req.ai_origin is not None:
                        origin = req.ai_origin
                        if origin.prompt_text:
                            calc_p_sha = hashlib.sha256(origin.prompt_text.encode("utf-8")).hexdigest()
                            if calc_p_sha != origin.prompt_sha256:
                                raise DomainError(
                                    "AI_PROPOSAL_INTEGRITY_MISMATCH",
                                    "ai_origin.prompt_sha256 与 prompt_text 内容不一致（拒绝落库）",
                                    source="motion_service",
                                    details={"expected": calc_p_sha, "got": origin.prompt_sha256},
                                )
                        calc_doc_sha = canonical_json_sha256(origin.dsl_document.model_dump(mode="json"))
                        if calc_doc_sha != origin.proposal_sha256:
                            raise DomainError(
                                "AI_PROPOSAL_INTEGRITY_MISMATCH",
                                "ai_origin.proposal_sha256 与规范化 dsl_document 摘要不一致（可能提案被手工改动，拒绝落库）",
                                source="motion_service",
                                details={"expected": calc_doc_sha, "got": origin.proposal_sha256},
                            )
                        recompiled = compile_animation_dsl(
                            origin.dsl_document, nodes=scene_defn.nodes, fps_num=fps_num, fps_den=fps_den,
                            audio_clip_starts_us=audio_map, semantic_check=True,
                        )
                        compiled_id_set = {e.id for e in recompiled.events}
                        req_id_set = {e.id for e in req.events}
                        cand_set = set(origin.candidate_event_ids)
                        bad_ids = sorted(cid for cid in cand_set if cid not in compiled_id_set or cid not in req_id_set)
                        if bad_ids:
                            raise DomainError(
                                "AI_PROPOSAL_EVENT_MISMATCH",
                                f"ai_origin.candidate_event_ids 中有 {len(bad_ids)} 个事件未通过 DSL 重编译对账或不在本次保存事件中（拒绝落库）",
                                source="motion_service",
                                suggestion="请先在「AI/DSL」弹窗重新执行「应用到草稿」并保持提案事件在草稿中，再点击保存时间轴",
                                details={"mismatch_count": len(bad_ids), "sample_ids": bad_ids[:8]},
                            )
                        applied_ids = list(dict.fromkeys(cid for cid in origin.candidate_event_ids if cid in req_id_set))
                        # 密钥脱敏兜底（即使提示词被用户粘贴了已配置密钥也不入库）
                        from app.services import model_config_service as _mcs
                        known_secrets = _mcs.collect_redacted_known_secrets(service.app_db.db_path.parent)
                        safe_prompt = redact_secrets(origin.prompt_text, known_secrets) if origin.prompt_text else ""
                        safe_prompt_sha = hashlib.sha256(safe_prompt.encode("utf-8")).hexdigest()

                        used_target_ids = sorted({ev.target_instance_id for ev in canon_events if ev.id in cand_set and ev.target_instance_id != "scene_camera"})
                        node_kind_map = {n.node_id: n.node_kind for n in scene_defn.nodes}
                        node_refs = [AiNodeRefSummary(node_id=nid, node_kind=str(node_kind_map[nid])) for nid in used_target_ids if nid in node_kind_map]
                        audio_rows = tx.execute(
                            "SELECT clip_instance_id, asset_id, asset_revision, start_us FROM scene_audio_clips WHERE scene_id=? ORDER BY start_us, clip_instance_id",
                            (scene_id,),
                        ).fetchall()
                        audio_refs = [
                            AiAudioClipRefSummary(clip_instance_id=str(ar["clip_instance_id"]), asset_id=str(ar["asset_id"]), asset_revision=int(ar["asset_revision"]), start_us=int(ar["start_us"]))
                            for ar in audio_rows
                        ]
                        ctx_summary = AiGenerationContextSummary(
                            scene_id=scene_id, scene_revision=int(scene_defn.revision), fps_num=fps_num, fps_den=fps_den,
                            node_refs=node_refs, audio_clip_refs=audio_refs,
                        )
                        record_id = "agr_" + hashlib.sha256(f"ai_gen_record:{req.command_id}".encode("utf-8")).hexdigest()[:32]
                        ai_journal_cid = "ai_" + hashlib.sha256(f"ai_gen:{req.command_id}".encode("utf-8")).hexdigest()[:32]
                        ai_rec = AiGenerationRecord(
                            record_id=record_id, scene_id=scene_id, origin_kind=origin.origin_kind,
                            profile_key=origin.profile_key, plugin_name=origin.plugin_name, provider=origin.provider,
                            model_name=origin.model_name, mock=origin.mock, device_used=origin.device_used,
                            seed=origin.seed, prompt_text=safe_prompt, prompt_sha256=safe_prompt_sha,
                            dsl_document=origin.dsl_document, proposal_sha256=origin.proposal_sha256,
                            applied_event_ids=applied_ids, context_summary=ctx_summary,
                            timeline_revision_before=current_rev, timeline_revision=next_rev,
                            command_id=req.command_id, created_at=now_str,
                        )
                        ai_record_out = ai_rec
                    view = SceneTimelineView(
                        scene_id=scene_id, exists=True, duration_us=req.duration_us, events=canon_events,
                        revision=next_rev, updated_at=datetime.fromisoformat(now_str),
                    )
                    res_for_journal = SaveSceneTimelineResult(
                        committed=True, snapshot_synced=False, revision=next_rev, timeline=view, warnings=[],
                        ai_generation_record=ai_rec,
                    )
                    _insert_journal(tx, req.command_id, "save_scene_timeline", fingerprint, res_for_journal.model_dump_json(), next_rev, now_str)
                    if ai_rec is not None and ai_journal_cid is not None:
                        # 合成独立 command_id（^ai_[0-9a-f]{32}$），绝不与普通时间轴 command_id 冲突；同一事务提交/回滚
                        _insert_journal(tx, ai_journal_cid, "ai_generation_record", fingerprint, ai_rec.model_dump_json(), next_rev, now_str)
                    out_view = view

        if replay_view is not None:
            twarns = ssnap.sync_timeline_snapshot(
                root, db_path, scene_id, replay_view.duration_us, replay_view.events, replay_view.revision, service._config.sqlite_busy_timeout_ms
            )
            synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in twarns)
            return SaveSceneTimelineResult(
                committed=True, snapshot_synced=synced, idempotent_replay=True,
                revision=replay_view.revision, timeline=replay_view, warnings=[*twarns, *soft_warns],
                ai_generation_record=ai_record_out,
            )

        assert out_view is not None
        twarns = ssnap.sync_timeline_snapshot(
            root, db_path, scene_id, out_view.duration_us, out_view.events, out_view.revision, service._config.sqlite_busy_timeout_ms
        )
        synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in twarns)
        return SaveSceneTimelineResult(
            committed=True, snapshot_synced=synced, idempotent_replay=False,
            revision=out_view.revision, timeline=out_view, warnings=[*twarns, *soft_warns],
            ai_generation_record=ai_record_out,
        )


# ==================== 2. 角色表情映射 ====================


def get_expression_map(service: ProjectService, character_id: str) -> ExpressionMapView:
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_schema4(conn)
        if conn.execute("SELECT 1 FROM characters WHERE character_id=?", (character_id,)).fetchone() is None:
            raise DomainError("CHARACTER_NOT_FOUND", f"角色不存在：{character_id}", category="not_found", source="motion_service")
        r = conn.execute("SELECT * FROM character_expression_maps WHERE character_id=?", (character_id,)).fetchone()
        if r is None:
            return ExpressionMapView(character_id=character_id, exists=False, revision=0, expressions=[], updated_at=None)
        payload = ExpressionMapPayload.model_validate_json(str(r["payload_json"]))
        return ExpressionMapView(
            character_id=character_id, exists=True, revision=int(r["revision"]),
            expressions=payload.expressions, updated_at=datetime.fromisoformat(str(r["updated_at"])),
        )


def save_expression_map(service: ProjectService, character_id: str, req: SaveExpressionMapRequest) -> ExpressionMapView:
    # Schema 层已完成：8 表情白名单/不重复、component_id 不重复、换图成对、非空覆盖、opacity 0..1
    payload = ExpressionMapPayload(expressions=req.expressions)
    canon_exprs = sorted(payload.expressions, key=lambda e: e.expression)
    canon_overrides = {
        m.expression: sorted(m.overrides, key=lambda o: o.component_id) for m in canon_exprs
    }
    canonical_payload = ExpressionMapPayload(
        expressions=[ExpressionMapping(expression=m.expression, overrides=canon_overrides[m.expression]) for m in canon_exprs]
    )

    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"character_id": character_id, "op": "save_expression_map", **req.model_dump(mode="json")})

        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_schema4(tx)
                if tx.execute("SELECT 1 FROM characters WHERE character_id=?", (character_id,)).fetchone() is None:
                    raise DomainError("CHARACTER_NOT_FOUND", f"角色不存在：{character_id}", category="not_found", source="motion_service")

                prior_json = _check_prior_command(tx, req.command_id, "save_expression_map", fingerprint)
                if prior_json is not None:
                    stored = ExpressionMapView.model_validate_json(prior_json)
                    return stored.model_copy(update={"idempotent_replay": True})

                r = tx.execute("SELECT revision FROM character_expression_maps WHERE character_id=?", (character_id,)).fetchone()
                current_rev = int(r["revision"]) if r is not None else 0
                if req.base_revision != current_rev:
                    raise DomainError(
                        "REVISION_CONFLICT",
                        f"表情映射保存被拒绝：当前 revision={current_rev}，请求 base_revision={req.base_revision}",
                        category="conflict",
                        source="motion_service",
                        details={"character_id": character_id, "base_revision": req.base_revision, "current_revision": current_rev},
                    )

                comp_ids = {
                    str(row["component_id"])
                    for row in tx.execute("SELECT component_id FROM character_components WHERE character_id=?", (character_id,)).fetchall()
                }
                asset_cache: dict[tuple[str, int], str] = {}
                for m in canonical_payload.expressions:
                    for ov in m.overrides:
                        if ov.component_id not in comp_ids:
                            raise DomainError(
                                "EXPRESSION_COMPONENT_NOT_FOUND",
                                f"表情 {m.expression} 覆盖的 component_id 不属于该角色：{ov.component_id}",
                                source="motion_service",
                                details={"component_id": ov.component_id, "character_id": character_id, "expression": m.expression},
                            )
                        if ov.asset_id is not None and ov.asset_revision is not None:
                            key = (ov.asset_id, ov.asset_revision)
                            if key not in asset_cache:
                                ar = tx.execute(
                                    "SELECT a.asset_type FROM asset_revisions rv JOIN assets a ON a.asset_id=rv.asset_id "
                                    "WHERE rv.asset_id=? AND rv.asset_revision=?",
                                    (ov.asset_id, ov.asset_revision),
                                ).fetchone()
                                if ar is None:
                                    raise DomainError(
                                        "ASSET_VERSION_NOT_FOUND",
                                        f"表情映射引用的素材版本不存在：asset_id={ov.asset_id}, asset_revision={ov.asset_revision}",
                                        category="not_found",
                                        source="motion_service",
                                        details={"asset_id": ov.asset_id, "asset_revision": ov.asset_revision},
                                    )
                                asset_cache[key] = str(ar["asset_type"])
                            if asset_cache[key] != "image":
                                raise DomainError(
                                    "ASSET_TYPE_NOT_IMAGE",
                                    f"表情映射只能绑定图片素材版本，素材 {ov.asset_id} 类型为 {asset_cache[key]}",
                                    source="motion_service",
                                    details={"asset_id": ov.asset_id, "asset_type": asset_cache[key]},
                                )

                now_dt = utc_now()
                now_str = now_dt.isoformat()
                next_rev = current_rev + 1
                payload_json = canonical_payload.model_dump_json()

                # 精确重建该角色的 expression_part 引用（先按旧部件集合删，再按新映射去重后 INSERT OR IGNORE，绝不触碰 character_component）
                tx.execute(
                    "DELETE FROM asset_references WHERE source_type='expression_part' AND source_id IN "
                    "(SELECT component_id FROM character_components WHERE character_id=?)",
                    (character_id,),
                )
                unique_refs: set[tuple[str, str, int]] = set()
                for m in canonical_payload.expressions:
                    for ov in m.overrides:
                        if ov.asset_id is not None and ov.asset_revision is not None:
                            unique_refs.add((ov.component_id, ov.asset_id, ov.asset_revision))
                for cid_comp, aid_img, rev_img in sorted(unique_refs):
                    tx.execute(
                        "INSERT OR IGNORE INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                        "VALUES ('expression_part', ?, ?, ?, 'component_image', ?)",
                        (cid_comp, aid_img, rev_img, now_str),
                    )

                if r is None:
                    tx.execute(
                        "INSERT INTO character_expression_maps (character_id, payload_json, revision, updated_at) VALUES (?, ?, ?, ?)",
                        (character_id, payload_json, next_rev, now_str),
                    )
                else:
                    tx.execute(
                        "UPDATE character_expression_maps SET payload_json=?, revision=?, updated_at=? WHERE character_id=?",
                        (payload_json, next_rev, now_str, character_id),
                    )
                view = ExpressionMapView(
                    character_id=character_id, exists=True, revision=next_rev,
                    expressions=canonical_payload.expressions, updated_at=now_dt, idempotent_replay=False,
                )
                _insert_journal(tx, req.command_id, "save_expression_map", fingerprint, view.model_dump_json(), next_rev, now_str)
                return view


# ==================== 3. 动作模板（内置只读 + 自定义 CRUD） ====================


def _builtin_map() -> dict[str, ActionPreset]:
    return {p.action_id: p for p in builtin_action_presets()}


def _row_to_preset(r: sqlite3.Row) -> ActionPreset:
    ev_raw = json.loads(str(r["events_json"]))
    events: list[ActionPresetEvent] = TypeAdapter(list[ActionPresetEvent]).validate_python(ev_raw)
    return ActionPreset(
        action_id=str(r["action_id"]),
        builtin=False,
        name=str(r["name"]),
        description=str(r["description"] or ""),
        duration_us=int(r["duration_us"]),
        events=events,
        schema_version=int(r["schema_version"]),
        revision=int(r["revision"]),
        created_at=datetime.fromisoformat(str(r["created_at"])),
        updated_at=datetime.fromisoformat(str(r["updated_at"])),
    )


def _validate_preset_events(events: list[ActionPresetEvent], duration_us: int, fps_num: int, fps_den: int) -> list[ActionPresetEvent]:
    # 构造 ActionPreset 触发模型内 span.end_us 边界与 params 校验
    validate_action_preset_span_bounds(events, duration_us, fps_num, fps_den)
    probe = ActionPreset(action_id=new_id("act"), builtin=False, name="probe", duration_us=duration_us, events=events)
    return probe.events


def list_action_presets(service: ProjectService) -> ActionPresetListResponse:
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_schema4(conn)
        rows = conn.execute("SELECT * FROM action_presets ORDER BY updated_at DESC, action_id ASC").fetchall()
        custom = [_row_to_preset(r) for r in rows]
        return ActionPresetListResponse(builtin_items=builtin_action_presets(), custom_items=custom)


def get_action_preset(service: ProjectService, action_id: str) -> ActionPreset:
    bm = _builtin_map()
    if action_id in bm:
        return bm[action_id]
    with closing(_open_conn(service)) as conn:
        _ensure_schema4(conn)
        r = conn.execute("SELECT * FROM action_presets WHERE action_id=?", (action_id,)).fetchone()
        if r is None:
            raise DomainError("ACTION_PRESET_NOT_FOUND", f"自定义动作模板不存在：{action_id}", category="not_found", source="motion_service")
        return _row_to_preset(r)


def create_action_preset(service: ProjectService, req: CreateActionPresetRequest) -> ActionPreset:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    events = _validate_preset_events(req.events, req.duration_us, fps_num, fps_den)

    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"op": "create_action_preset", **req.model_dump(mode="json")})
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_schema4(tx)
                prior_json = _check_prior_command(tx, req.command_id, "create_action_preset", fingerprint)
                if prior_json is not None:
                    return ActionPreset.model_validate_json(prior_json)

                now_dt = utc_now()
                now_str = now_dt.isoformat()
                preset = ActionPreset(
                    action_id=new_id("act"), builtin=False, name=req.name, description=req.description,
                    duration_us=req.duration_us, events=events, schema_version=1, revision=1,
                    created_at=now_dt, updated_at=now_dt,
                )
                tx.execute(
                    "INSERT INTO action_presets (action_id, name, description, duration_us, events_json, schema_version, revision, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)",
                    (
                        preset.action_id, preset.name, preset.description, preset.duration_us,
                        json.dumps([ev.model_dump(mode="json") for ev in events], ensure_ascii=False),
                        now_str, now_str,
                    ),
                )
                _insert_journal(tx, req.command_id, "create_action_preset", fingerprint, preset.model_dump_json(), 1, now_str)
                return preset


def save_action_preset(service: ProjectService, action_id: str, req: SaveActionPresetRequest) -> ActionPreset:
    if action_id in _builtin_map():
        raise DomainError(
            "BUILTIN_PRESET_READONLY", f"内置动作模板为只读预设，不可直接修改（请另存为自定义模板）：{action_id}",
            category="conflict", source="motion_service",
        )
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    events = _validate_preset_events(req.events, req.duration_us, fps_num, fps_den)

    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"action_id": action_id, "op": "save_action_preset", **req.model_dump(mode="json")})
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_schema4(tx)
                prior_json = _check_prior_command(tx, req.command_id, "save_action_preset", fingerprint)
                if prior_json is not None:
                    return ActionPreset.model_validate_json(prior_json)
                r = tx.execute("SELECT * FROM action_presets WHERE action_id=?", (action_id,)).fetchone()
                if r is None:
                    raise DomainError("ACTION_PRESET_NOT_FOUND", f"自定义动作模板不存在：{action_id}", category="not_found", source="motion_service")
                cur_rev = int(r["revision"])
                if req.base_revision != cur_rev:
                    raise DomainError(
                        "REVISION_CONFLICT",
                        f"动作模板保存被拒绝：当前 revision={cur_rev}，请求 base_revision={req.base_revision}",
                        category="conflict", source="motion_service",
                        details={"action_id": action_id, "base_revision": req.base_revision, "current_revision": cur_rev},
                    )
                now_dt = utc_now()
                now_str = now_dt.isoformat()
                preset = ActionPreset(
                    action_id=action_id, builtin=False, name=req.name, description=req.description,
                    duration_us=req.duration_us, events=events, schema_version=int(r["schema_version"]), revision=cur_rev + 1,
                    created_at=datetime.fromisoformat(str(r["created_at"])), updated_at=now_dt,
                )
                tx.execute(
                    "UPDATE action_presets SET name=?, description=?, duration_us=?, events_json=?, revision=?, updated_at=? WHERE action_id=?",
                    (
                        preset.name, preset.description, preset.duration_us,
                        json.dumps([ev.model_dump(mode="json") for ev in events], ensure_ascii=False),
                        preset.revision, now_str, action_id,
                    ),
                )
                _insert_journal(tx, req.command_id, "save_action_preset", fingerprint, preset.model_dump_json(), preset.revision, now_str)
                return preset


def delete_action_preset(service: ProjectService, action_id: str) -> ActionPresetDeleteResult:
    if action_id in _builtin_map():
        raise DomainError(
            "BUILTIN_PRESET_READONLY", f"内置动作模板为只读预设，不可删除：{action_id}",
            category="conflict", source="motion_service",
        )
    with service.operation_lock:
        _root, db_path = service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_schema4(tx)
                r = tx.execute("SELECT 1 FROM action_presets WHERE action_id=?", (action_id,)).fetchone()
                if r is None:
                    raise DomainError("ACTION_PRESET_NOT_FOUND", f"自定义动作模板不存在：{action_id}", category="not_found", source="motion_service")
                tx.execute("DELETE FROM action_presets WHERE action_id=?", (action_id,))
        # 铺入到时间轴的事件是独立拷贝，绝不随模板删除而改动
        return ActionPresetDeleteResult(deleted=True, action_id=action_id)
