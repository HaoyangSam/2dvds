"""阶段 6-T2/T3：DSL 纯预览编译服务与 AI 提案生成、预检、生成记录查询与一致性核验（只读，除手动保存外绝不写项目）。"""
from __future__ import annotations

import hashlib
import json
import time
from contextlib import closing
from typing import Any

from pydantic import TypeAdapter

from app.adapters.ai.base import TextModelAdapter
from app.adapters.model.common import DisabledModelParams, MockTextParams
from app.adapters.model.registry_factory import PLUGIN_SPECS, get_model_plugin_registry
from app.core.dsl_compiler import canonical_json_sha256, collect_hard_conflicts, compile_animation_dsl, parse_dsl_document_json
from app.core.errors import DomainError
from app.db.connection import open_connection
from app.plugins.registry import PluginRegistry
from app.schemas.api import ApiWarning
from app.schemas.dsl import CompileDslRequest, DslCompileResult, DslPreflightIssue, DslPreviewResponse, HardConflictInfo
from app.schemas.model_adapter import (
    AiGenerationRecord,
    AiGenerationRecordListResponse,
    AiGenerationVerifyResult,
    AiTimelineProposalRequest,
    AiTimelineProposalResponse,
    ModelGenerationMeta,
)
from app.schemas.timeline import TimelineEventEntity
from app.services import model_config_service, motion_service, scene_service, scene_snapshot_service as ssnap
from app.services.project_service import ProjectService

_EVENTS_ADAPTER: TypeAdapter = TypeAdapter(list[TimelineEventEntity])
_OP_AI_GEN_RECORD = "ai_generation_record"


def _fps_of(service: ProjectService) -> tuple[int, int]:
    media = service.get_current().project.settings
    return int(media.fps_num), int(media.fps_den)


def compile_scene_dsl_preview(service: ProjectService, scene_id: str, req: CompileDslRequest) -> DslPreviewResponse:
    """纯预览编译：绝不写库、不推进 revision、不改任何项目文件。"""
    doc = parse_dsl_document_json(req.dsl_text) if req.dsl_text is not None else req.document
    assert doc is not None
    fps_num, fps_den = _fps_of(service)
    with closing(motion_service._open_conn(service)) as conn:
        scene_defn = scene_service._get_defn_or_404(conn, scene_id)
        audio_map = ssnap.read_audio_anchor_map_conn(conn, scene_id)
        r = conn.execute("SELECT duration_us, events_json, revision FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
        cur_rev = int(r["revision"]) if r is not None else 0
        cur_dur = int(r["duration_us"]) if r is not None else 0
        cur_events = _EVENTS_ADAPTER.validate_python(json.loads(str(r["events_json"]))) if r is not None else []

    merge_ev = cur_events if req.merge_with_existing else []
    # semantic_check=True 时编译内核直接抛对应 4xx DomainError；False 时收集冲突到 hard_conflicts
    compiled = compile_animation_dsl(
        doc, nodes=scene_defn.nodes, fps_num=fps_num, fps_den=fps_den,
        audio_clip_starts_us=audio_map, existing_events=merge_ev, semantic_check=req.semantic_check,
    )
    hards, soft_warns = collect_hard_conflicts(
        nodes=scene_defn.nodes, events=compiled.events, existing_events=cur_events,
        merge_with_existing=req.merge_with_existing, fps_num=fps_num, fps_den=fps_den, audio_clip_starts_us=audio_map,
    )
    can_merge = len(hards) == 0
    issues = [DslPreflightIssue(code=h.code, message=h.message, severity="error") for h in hards]
    for w in soft_warns:
        issues.append(DslPreflightIssue(code=w.code, message=w.message, severity="warning"))
    return DslPreviewResponse(
        compile=compiled, hard_conflicts=hards, can_merge_cleanly=can_merge,
        base_timeline_revision=cur_rev, current_event_count=len(cur_events),
        preview_event_count=(len(cur_events) if req.merge_with_existing else 0) + len(compiled.events),
        issues=issues, persisted=False,
    )


def propose_ai_timeline(
    service: ProjectService,
    scene_id: str,
    req: AiTimelineProposalRequest,
    *,
    registry: PluginRegistry | None = None,
) -> AiTimelineProposalResponse:
    """通过插件注册表创建 Mock 或外部禁用桩适配器，产出强类型 DSL 提案与本地预检报告；绝不写项目。"""
    reg = registry or get_model_plugin_registry()
    app_db = service.app_db
    prof = model_config_service.get_profile(app_db, req.profile_key)
    spec = PLUGIN_SPECS.get(prof.plugin_name)
    if spec is None or spec.capability != "text_model":
        raise DomainError("MODEL_CAPABILITY_MISMATCH", f"profile {prof.profile_key} 不是文本模型配置", source="ai_timeline_service")

    fps_num, fps_den = _fps_of(service)
    with closing(motion_service._open_conn(service)) as conn:
        scene_defn = scene_service._get_defn_or_404(conn, scene_id)
        audio_map = ssnap.read_audio_anchor_map_conn(conn, scene_id)
        r = conn.execute("SELECT duration_us, events_json, revision FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
        cur_rev = int(r["revision"]) if r is not None else 0
        cur_dur = int(r["duration_us"]) if r is not None else 0
        cur_events = _EVENTS_ADAPTER.validate_python(json.loads(str(r["events_json"]))) if r is not None else []

    if req.base_timeline_revision != cur_rev:
        raise DomainError(
            "REVISION_CONFLICT",
            f"AI 提案请求基于的时间轴 revision={req.base_timeline_revision} 已过期（当前={cur_rev}）",
            category="conflict",
            source="ai_timeline_service",
            suggestion="请刷新场景时间轴后重新生成提案",
            details={"base_revision": req.base_timeline_revision, "current_revision": cur_rev},
        )

    seed = req.seed if req.seed is not None else int(prof.seed)
    payload = json.dumps(
        {
            "prompt": req.prompt,
            "nodes": [
                {"node_id": n.node_id, "name": n.name, "node_kind": n.node_kind, "x": float(n.transform.x), "y": float(n.transform.y)}
                for n in scene_defn.nodes
            ],
            "audio_clip_starts_us": audio_map,
            "fps_num": fps_num, "fps_den": fps_den, "seed": seed,
            "default_duration_sec": "1.0",
            "anchor_audio_clip_instance_id": req.anchor_audio_clip_instance_id,
        },
        ensure_ascii=False, sort_keys=True,
    )
    params: Any = (
        DisabledModelParams(provider=spec.provider)
        if spec.runtime_kind == "disabled_stub"
        else MockTextParams(purpose="dsl", seed=seed)
    )
    adapter = reg.create("ai_adapter", prof.plugin_name, params)
    if not isinstance(adapter, TextModelAdapter):
        raise DomainError("MODEL_PLUGIN_MISMATCH", "插件工厂未返回 TextModelAdapter 实例", source="ai_timeline_service")

    t0 = time.perf_counter()
    raw_text = adapter.generate(payload, model_config_service._adapter_switch_config(prof))
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 4)
    # 外部禁用桩在上面 generate() 中已抛 503 MODEL_FEATURE_NOT_CONFIGURED，不会到达此处
    mock_flag = spec.runtime_kind == "mock"
    doc = parse_dsl_document_json(raw_text)
    dsl_text = json.dumps(doc.model_dump(mode="json"), ensure_ascii=False, indent=2)
    source_sha = canonical_json_sha256(doc.model_dump(mode="json"))
    prompt_sha = hashlib.sha256(req.prompt.encode("utf-8")).hexdigest()
    meta = ModelGenerationMeta(
        plugin_name=prof.plugin_name, provider=prof.provider, model_name=prof.model_name,
        mock=mock_flag, device_used="cpu", elapsed_ms=elapsed_ms, prompt_sha256=prompt_sha,
        notice=(model_config_service.MODEL_NOT_ENABLED_NOTICE + "（纯本地确定性规则解析，非大语言模型）") if mock_flag else model_config_service.MODEL_NOT_ENABLED_NOTICE,
    )

    try:
        compiled = compile_animation_dsl(
            doc, nodes=scene_defn.nodes, fps_num=fps_num, fps_den=fps_den,
            audio_clip_starts_us=audio_map, existing_events=(cur_events if req.merge_with_existing else []),
            semantic_check=True,
        )
    except DomainError as e:
        # 语义冲突（重叠/目标/锚点等）转为结构化 can_apply=False 报告，绝不抛 500
        if e.code in ("TIME_PRECISION_OVERFLOW", "DSL_DOCUMENT_INVALID", "DSL_FIELD_CONFLICT"):
            raise
        return AiTimelineProposalResponse(
            proposal_sha256=source_sha, dsl_text=dsl_text, document=doc, compile=None,
            proposed_events=[], base_timeline_revision=cur_rev, existing_event_count=len(cur_events),
            projected_event_count=(len(cur_events) if req.merge_with_existing else 0),
            can_apply=False,
            conflicts=[HardConflictInfo(code=e.code, message=e.message, target_instance_id=str((e.details or {}).get("target_instance_id", "") or ""))],
            warnings=[], adapter=meta, notice="Mock 模拟，未调用真实模型；仅生成候选提案，未修改任何项目数据" if mock_flag else meta.notice, persisted=False,
        )

    hards, soft_warns = collect_hard_conflicts(
        nodes=scene_defn.nodes, events=compiled.events, existing_events=cur_events,
        merge_with_existing=req.merge_with_existing, fps_num=fps_num, fps_den=fps_den, audio_clip_starts_us=audio_map,
    )
    extra_warns = list(compiled.warnings) + [w for w in soft_warns if w not in compiled.warnings]
    return AiTimelineProposalResponse(
        proposal_sha256=source_sha, dsl_text=dsl_text, document=doc, compile=compiled,
        proposed_events=compiled.events, base_timeline_revision=cur_rev, existing_event_count=len(cur_events),
        projected_event_count=(len(cur_events) if req.merge_with_existing else 0) + len(compiled.events),
        can_apply=len(hards) == 0, conflicts=hards, warnings=extra_warns,
        adapter=meta,
        notice=("Mock 模拟，未调用真实模型；仅生成候选提案，未修改任何项目数据" if mock_flag else meta.notice),
        persisted=False,
    )


def list_ai_generations(service: ProjectService, scene_id: str, limit: int = 50, offset: int = 0) -> AiGenerationRecordListResponse:
    with closing(motion_service._open_conn(service)) as conn:
        scene_service._get_defn_or_404(conn, scene_id)
        rows = conn.execute(
            "SELECT result_json FROM operation_journal WHERE operation_type=? ORDER BY created_at DESC, rowid DESC",
            (_OP_AI_GEN_RECORD,),
        ).fetchall()
    matched: list[AiGenerationRecord] = []
    for r in rows:
        rec = AiGenerationRecord.model_validate_json(str(r["result_json"]))
        if rec.scene_id == scene_id:
            matched.append(rec)
    return AiGenerationRecordListResponse(records=matched[max(0, offset):max(0, offset) + max(1, min(limit, 200))], total=len(matched))


def verify_ai_generation(service: ProjectService, scene_id: str, record_id: str) -> AiGenerationVerifyResult:
    with closing(motion_service._open_conn(service)) as conn:
        scene_defn = scene_service._get_defn_or_404(conn, scene_id)
        audio_map = ssnap.read_audio_anchor_map_conn(conn, scene_id)
        rows = conn.execute("SELECT result_json FROM operation_journal WHERE operation_type=?", (_OP_AI_GEN_RECORD,)).fetchall()
        trow = conn.execute("SELECT duration_us, events_json, revision FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()

    found: AiGenerationRecord | None = None
    for r in rows:
        rec = AiGenerationRecord.model_validate_json(str(r["result_json"]))
        if rec.record_id == record_id and rec.scene_id == scene_id:
            found = rec
            break
    if found is None:
        raise DomainError("AI_GENERATION_NOT_FOUND", f"场景 {scene_id} 下不存在生成记录 {record_id}", category="not_found", source="ai_timeline_service", details={"record_id": record_id})

    fps_num, fps_den = _fps_of(service)
    cur_events = _EVENTS_ADAPTER.validate_python(json.loads(str(trow["events_json"]))) if trow is not None else []
    cur_rev = int(trow["revision"]) if trow is not None else 0
    saved_by_id = {e.id: e for e in cur_events}

    hash_ok = canonical_json_sha256(found.dsl_document.model_dump(mode="json")) == found.proposal_sha256
    # 事件存在性：优先检查 applied_event_ids 在已保存时间轴存在，并核对其与当前 DSL 重编译事件模型是否一致（若已被用户后续编辑，提示而非报错）
    missing_ids = [eid for eid in found.applied_event_ids if eid not in saved_by_id]
    present = len(missing_ids) == 0
    modified_cnt = 0
    try:
        recompiled = compile_animation_dsl(found.dsl_document, nodes=scene_defn.nodes, fps_num=fps_num, fps_den=fps_den, audio_clip_starts_us=audio_map, semantic_check=False)
        rec_map = {e.id: e for e in recompiled.events}
        for aid in found.applied_event_ids:
            if aid in saved_by_id and aid in rec_map:
                if saved_by_id[aid].model_dump(mode="json") != rec_map[aid].model_dump(mode="json"):
                    modified_cnt += 1
    except Exception:
        pass

    detail_parts = [f"提案哈希{'一致' if hash_ok else '不一致'}"]
    if missing_ids:
        detail_parts.append(f"{len(missing_ids)} 个 AI 事件已不在当前已保存时间轴中（可能后续被撤销或删除）")
    else:
        detail_parts.append(f"{len(found.applied_event_ids)} 个 AI 事件均存在于当前已保存时间轴")
    if modified_cnt:
        detail_parts.append(f"其中 {modified_cnt} 个事件参数在后续编辑中被修改（属正常手工调整）")
    return AiGenerationVerifyResult(
        record_id=found.record_id, proposal_hash_valid=hash_ok,
        events_present_in_saved_timeline=present, current_timeline_revision=cur_rev,
        record_timeline_revision=found.timeline_revision, detail="；".join(detail_parts),
    )
