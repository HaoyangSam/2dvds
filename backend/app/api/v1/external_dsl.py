"""外部剧本 Animation DSL 纯预览/预检 API（绝不写时间轴、不推进 revision、不改文件）。"""
from __future__ import annotations

from contextlib import closing

from fastapi import APIRouter, Request

from app.core.errors import DomainError
from app.core.external_dsl import canonical_json_sha256, compile_external_dsl, compile_external_script_to_dsl
from app.db.connection import open_connection
from app.schemas.external_dsl import DslPreflightIssue, DslPreviewRequest, DslPreviewResponse, DslScriptPreviewRequest
from app.services import scene_service, scene_snapshot_service as ssnap

router = APIRouter()


def _service(request: Request):
    return request.app.state.project_service


def _assert_project_id(request: Request, project_id: str) -> None:
    cur = _service(request).get_current()
    if cur.project.id != project_id:
        raise DomainError("PROJECT_ID_MISMATCH", f"请求 project_id={project_id} 与当前打开项目 {cur.project.id} 不一致", category="conflict", source="external_dsl_api")


def _run_preview(service, scene_id: str, dsl_doc, base_revision: int, duration_us: int | None) -> DslPreviewResponse:
    service.require_open_paths()
    root, db_path = service.require_open_paths()
    _ = root
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    with service.operation_lock, closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
        scene_defn = scene_service._get_defn_or_404(conn, scene_id)
        audio_map = ssnap.read_audio_anchor_map_conn(conn, scene_id)
        trow = conn.execute("SELECT revision FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
        current_rev = int(trow["revision"]) if trow is not None else 0

    canon, final_duration, softs = compile_external_dsl(
        dsl_doc, nodes=scene_defn.nodes, fps_num=fps_num, fps_den=fps_den,
        audio_anchor_starts_us=audio_map, duration_us=duration_us, scene=scene_defn,
    )
    issues: list[DslPreflightIssue] = []
    if base_revision != current_rev:
        issues.append(DslPreflightIssue(code="REVISION_CONFLICT", message=f"时间轴版本已变化：base_revision={base_revision}，当前 revision={current_rev}；保存前请重新预检合并"))
    if not canon:
        issues.append(DslPreflightIssue(code="DSL_EMPTY_RESULT", message="DSL 未产生任何有效事件"))
    dsl_json = dsl_doc.model_dump(mode="json")
    return DslPreviewResponse(
        scene_id=scene_id, fps_num=fps_num, fps_den=fps_den,
        base_revision=base_revision, current_revision=current_rev, revision_matches=(base_revision == current_rev),
        preflight_ok=(len(issues) == 0), duration_us=final_duration, event_count=len(canon), events=canon,
        dsl_document=dsl_json, dsl_sha256=canonical_json_sha256(dsl_json), issues=issues,
        soft_overlaps=softs, persisted=False,
    )


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/dsl/preview", response_model=DslPreviewResponse)
def api_dsl_preview(request: Request, project_id: str, scene_id: str, body: DslPreviewRequest) -> DslPreviewResponse:
    _assert_project_id(request, project_id)
    _service(request).require_open_paths()
    return _run_preview(_service(request), scene_id, body.dsl, body.base_revision, body.duration_us)


@router.post("/api/v1/projects/{project_id}/scenes/{scene_id}/dsl/from-script", response_model=DslPreviewResponse)
def api_dsl_from_script(request: Request, project_id: str, scene_id: str, body: DslScriptPreviewRequest) -> DslPreviewResponse:
    _assert_project_id(request, project_id)
    _service(request).require_open_paths()
    dsl_doc = compile_external_script_to_dsl(body.script)
    return _run_preview(_service(request), scene_id, dsl_doc, body.base_revision, body.duration_us)
