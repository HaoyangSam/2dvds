"""自动保存草稿、恢复分档与合并预览、会话心跳与接管服务（1A-3）。"""
from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timezone
from typing import Literal

from app.core.atomic_io import write_json_atomic
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.schemas.api import ApiWarning
from app.schemas.base import new_id
from app.schemas.reliability import (
    AutosaveDraftContent,
    AutosaveDraftRequest,
    ExportDraftCopyResult,
    HeartbeatRequest,
    RecoveryDraftInfo,
    RecoveryDraftListResponse,
    RecoveryFieldDiffItem,
    RecoveryMergePreviewRequest,
    RecoveryMergePreviewResult,
    RecoveryMergedFields,
    SessionStatusResponse,
    SessionTakeoverRequest,
)
from app.services.project_service import ProjectService


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_autosave_draft(project_service: ProjectService, req: AutosaveDraftRequest) -> RecoveryDraftInfo:
    """只写 recovery_snapshots，绝不更新 project_meta、绝不递增 revision、绝不修改 project.json。"""
    root, db_path = project_service.require_open_paths()
    draft_id = new_id("rec")
    now_str = _now_iso()
    keep = project_service._config.max_recovery_snapshots
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            current_rev = int(tx.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0])
            if req.base_revision > current_rev:
                raise DomainError(
                    "REVISION_CONFLICT",
                    f"自动保存草稿 base_revision={req.base_revision} 高于主库当前 revision={current_rev}",
                    category="state",
                    source="recovery_service",
                    details={"base_revision": req.base_revision, "current_revision": current_rev},
                )
            tx.execute(
                "INSERT INTO recovery_snapshots (snapshot_id, base_revision, payload_json, status, label, created_at) "
                "VALUES (?, ?, ?, 'active', ?, ?)",
                (draft_id, req.base_revision, req.content.model_dump_json(exclude_unset=True), req.label, now_str),
            )
            # 仅保留最近 max_recovery_snapshots 份 active 草稿（清理旧草稿记录，不涉及用户主数据与文件）
            tx.execute(
                "DELETE FROM recovery_snapshots WHERE status='active' AND snapshot_id NOT IN ("
                "  SELECT snapshot_id FROM recovery_snapshots WHERE status='active' "
                "  ORDER BY created_at DESC, rowid DESC LIMIT ?"
                ")",
                (keep,),
            )
            return RecoveryDraftInfo(
                snapshot_id=draft_id,
                base_revision=req.base_revision,
                current_revision=current_rev,
                classification="clean_recovery" if req.base_revision == current_rev else "stale_recovery_candidate",
                status="active",
                label=req.label,
                created_at=now_str,
                content=req.content,
            )


def list_recovery_candidates(project_service: ProjectService, *, include_superseded: bool = False) -> RecoveryDraftListResponse:
    _, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        current_rev = int(conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0])
        sql = "SELECT * FROM recovery_snapshots"
        params: tuple = ()
        if not include_superseded:
            sql += " WHERE status='active'"
        sql += " ORDER BY created_at DESC, rowid DESC"
        rows = conn.execute(sql, params).fetchall()
    items: list[RecoveryDraftInfo] = []
    for r in rows:
        base_rev = int(r["base_revision"])
        items.append(
            RecoveryDraftInfo(
                snapshot_id=r["snapshot_id"],
                base_revision=base_rev,
                current_revision=current_rev,
                classification="clean_recovery" if base_rev == current_rev else "stale_recovery_candidate",
                status=r["status"],
                label=r["label"] or "",
                created_at=r["created_at"],
                content=AutosaveDraftContent.model_validate_json(r["payload_json"]),
            )
        )
    return RecoveryDraftListResponse(current_revision=current_rev, items=items)


def _preview_str(value: object) -> str:
    if isinstance(value, str):
        return value
    if hasattr(value, "model_dump"):
        return json.dumps(value.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)  # type: ignore[union-attr]
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def preview_recovery_merge(
    project_service: ProjectService,
    snapshot_id: str,
    req: RecoveryMergePreviewRequest,
) -> RecoveryMergePreviewResult:
    """只读生成差异与勾选合并预览，绝不写入主表或递增 revision。

    默认 selected_fields 为空 => 不合并任何草稿字段；返回给编辑器的 base_revision 始终为当前主库 revision。
    """
    _, db_path = project_service.require_open_paths()
    if len(set(req.selected_fields)) != len(req.selected_fields):
        raise DomainError("DUPLICATE_SELECTED_FIELD", "selected_fields 中字段重复", source="recovery_service")

    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        current_rev = int(conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0])
        row = conn.execute("SELECT * FROM recovery_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()

    if row is None:
        raise DomainError("RECOVERY_DRAFT_NOT_FOUND", f"未找到恢复草稿 {snapshot_id}", category="not_found", source="recovery_service")
    if row["status"] != "active":
        raise DomainError("RECOVERY_DRAFT_NOT_ACTIVE", f"恢复草稿当前状态为 {row['status']}，不可作为待恢复草稿预览", source="recovery_service")

    draft_base = int(row["base_revision"])
    classification: Literal["clean_recovery", "stale_recovery_candidate"] = (
        "clean_recovery" if draft_base == current_rev else "stale_recovery_candidate"
    )
    content = AutosaveDraftContent.model_validate_json(row["payload_json"])

    # 从当前主库读取权威当前值（只读）
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        current_entity, default_font_id = project_service._read_entity_locked(conn)

    current_map = {
        "name": current_entity.name,
        "description": current_entity.description,
        "settings": current_entity.settings,
        "default_font_id": default_font_id,
    }
    draft_map = {
        "name": content.name,
        "description": content.description,
        "settings": content.settings,
        "default_font_id": content.default_font_id,
    }

    selected_set = set(req.selected_fields)
    merged = {
        "name": current_map["name"],
        "description": current_map["description"],
        "settings": current_map["settings"],
        "default_font_id": current_map["default_font_id"],
    }

    items: list[RecoveryFieldDiffItem] = []
    raw_payload = json.loads(row["payload_json"])
    for field_name in ("name", "description", "settings", "default_font_id"):
        d_val = draft_map[field_name]
        has_field = field_name in raw_payload
        if field_name in ("name", "description", "settings") and d_val is None:
            has_field = False

        effective_draft = d_val if has_field else current_map[field_name]
        is_selected = field_name in selected_set and has_field
        if is_selected:
            merged[field_name] = effective_draft

        items.append(
            RecoveryFieldDiffItem(
                field=field_name,  # type: ignore[arg-type]
                selected=is_selected,
                current_value=_preview_str(current_map[field_name]),
                draft_value=_preview_str(d_val) if has_field else "（草稿未包含该字段）",
                will_apply=is_selected and effective_draft != current_map[field_name],
                different=effective_draft != current_map[field_name],
            )
        )

    warnings: list[ApiWarning] = [
        ApiWarning(
            code="RECOVERY_PREVIEW_ONLY",
            message="当前仅为合并预览，未写入项目数据库；确认后需调用保存接口手动提交",
        )
    ]
    if classification == "stale_recovery_candidate":
        warnings.append(
            ApiWarning(
                code="STALE_RECOVERY_REQUIRES_SELECTION",
                message=f"草稿基于 revision={draft_base}，当前主库已是 revision={current_rev}；禁止一键覆盖，请仅勾选需要的字段",
                suggestion="核对字段差异并设置 selected_fields 后重新预览，确认无误再以当前 base_revision_for_editor 手动保存",
            )
        )

    return RecoveryMergePreviewResult(
        snapshot_id=snapshot_id,
        base_revision=draft_base,
        current_revision=current_rev,
        base_revision_for_editor=current_rev,
        classification=classification,
        fields=items,
        resulting_preview=RecoveryMergedFields.model_validate(merged),
        requires_manual_save=True,
        warnings=warnings,
    )


def export_recovery_draft_copy(project_service: ProjectService, snapshot_id: str) -> ExportDraftCopyResult:
    """把草稿导出为项目外/备份目录的参考副本 JSON（不改动主表和草稿 active 状态）。"""
    root, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        row = conn.execute("SELECT * FROM recovery_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        current_rev = int(conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0])
    if row is None:
        raise DomainError("RECOVERY_DRAFT_NOT_FOUND", f"未找到恢复草稿 {snapshot_id}", category="not_found", source="recovery_service")

    out_dir = root / "backups" / "recovery_drafts"
    out_path = out_dir / f"draft_{snapshot_id}_base{row['base_revision']}.json"
    payload = {
        "snapshot_id": snapshot_id,
        "label": row["label"],
        "created_at": row["created_at"],
        "base_revision": int(row["base_revision"]),
        "exported_at": _now_iso(),
        "exported_when_current_revision": current_rev,
        "status": row["status"],
        "content": json.loads(row["payload_json"]),
    }
    write_json_atomic(out_path, payload)
    return ExportDraftCopyResult(
        snapshot_id=snapshot_id,
        exported_relative_path=out_path.relative_to(root).as_posix(),
        exported_revision_basis=int(row["base_revision"]),
    )


def discard_recovery_draft(project_service: ProjectService, snapshot_id: str) -> RecoveryDraftInfo:
    """用户显式选择“放弃草稿”：仅将状态标记为 discarded，不物理删除数据行。"""
    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path)) as conn:
            with immediate_transaction(conn) as tx:
                row = tx.execute("SELECT * FROM recovery_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
                if row is None:
                    raise DomainError("RECOVERY_DRAFT_NOT_FOUND", f"未找到恢复草稿 {snapshot_id}", category="not_found", source="recovery_service")
                now_str = _now_iso()
                if row["status"] == "active":
                    tx.execute(
                        "UPDATE recovery_snapshots SET status='discarded', resolved_at=? WHERE snapshot_id=?",
                        (now_str, snapshot_id),
                    )
            updated = conn.execute("SELECT * FROM recovery_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            current_rev = int(conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()[0])
    from app.schemas.reliability import AutosaveDraftContent

    return RecoveryDraftInfo(
        snapshot_id=updated["snapshot_id"],
        base_revision=int(updated["base_revision"]),
        current_revision=current_rev,
        classification="clean_recovery" if int(updated["base_revision"]) == current_rev else "stale_recovery_candidate",
        status=updated["status"],
        label=updated["label"],
        created_at=updated["created_at"],
        content=AutosaveDraftContent.model_validate_json(updated["payload_json"]),
    )


def session_heartbeat(project_service: ProjectService, req: HeartbeatRequest) -> SessionStatusResponse:
    """更新活跃会话心跳；若会话已被 superseded/closed/expired 则报错并告知客户端重新接管。"""
    _, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            row = tx.execute("SELECT * FROM project_sessions WHERE session_id=?", (req.session_id,)).fetchone()
            if row is None:
                raise DomainError("SESSION_NOT_FOUND", f"会话 {req.session_id} 不存在", category="not_found", source="recovery_service")
            if row["status"] != "active":
                raise DomainError(
                    "SESSION_NOT_ACTIVE",
                    f"会话当前状态为 {row['status']}，不能继续心跳，请重新打开项目或接管会话",
                    category="state",
                    source="recovery_service",
                    details={"session_status": row["status"]},
                )
            now_str = _now_iso()
            tx.execute("UPDATE project_sessions SET last_heartbeat_at=? WHERE session_id=?", (now_str, req.session_id))
            return SessionStatusResponse(
                session_id=req.session_id,
                status="active",
                last_heartbeat_at=now_str,
                heartbeat_interval_sec=project_service._config.session_heartbeat_interval_sec,
                timeout_sec=project_service._config.session_timeout_sec,
            )


def takeover_session(project_service: ProjectService, req: SessionTakeoverRequest) -> SessionStatusResponse:
    """显式接管：把被指定的旧会话标记为 superseded，并保证当前服务会话为活跃态。"""
    _, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            row = tx.execute("SELECT * FROM project_sessions WHERE session_id=?", (req.target_session_id,)).fetchone()
            if row is None:
                raise DomainError("SESSION_NOT_FOUND", f"目标会话 {req.target_session_id} 不存在", category="not_found", source="recovery_service")
            now_str = _now_iso()
            tx.execute(
                "UPDATE project_sessions SET status='superseded', closed_at=? WHERE session_id=? AND status='active'",
                (now_str, req.target_session_id),
            )
            updated = tx.execute("SELECT status, last_heartbeat_at FROM project_sessions WHERE session_id=?", (req.target_session_id,)).fetchone()
            return SessionStatusResponse(
                session_id=req.target_session_id,
                status=updated["status"],
                last_heartbeat_at=updated["last_heartbeat_at"],
                heartbeat_interval_sec=project_service._config.session_heartbeat_interval_sec,
                timeout_sec=project_service._config.session_timeout_sec,
            )
