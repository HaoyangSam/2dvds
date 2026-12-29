"""阶段 4 字幕轨服务：独立 revision 乐观锁、幂等账本、重叠裁决、JSON 快照状态机、shift 联动与 SRT。

纪律：
- 字幕轨 revision 与 `scenes.revision`、`scene_timelines.revision` 完全独立；
- 事实数据只写 SQLite（`scene_subtitle_tracks` / `subtitle_cues`），`scenes/<sid>.subtitles.json` 仅作提交后导出快照；
- 硬重叠 / 非字幕目标 / 乐观锁冲突 / 参数错误一律在 `immediate_transaction` 内抛 DomainError，整事务零写入且不消耗 command_id；
- `audio_anchor_starts_us` 仅用于保存时重叠/时间校验，不落入事实表（阶段 5 音频模块接入后由音频锚点实时提供）；
- shift 规则（锁定）：
  * `text_node_id=None`：平移该字幕轨全部 cue，以及场景中全部字幕节点上的 `motion`/`text` 事件；
  * `text_node_id=<id>`（须为场景内字幕文字节点）：仅平移该节点的 cue，以及该节点上的 `motion`/`text` 事件；
  * cue 的 `audio_relative` 平移 `anchor.offset_us`（`span.start_us` 保持不变），`absolute` 平移微秒 `span.start_us`；
    `absolute` cue 若为 `frame` span 抛 422 `SUBTITLE_SHIFT_SPAN_MODE_UNSUPPORTED`，负起点抛 422 `INVALID_TIME_SPAN`；
  * 事件 `audio_relative` 锚点平移 `anchor.offset_us`，其余平移微秒 `span.start_us`；受影响事件为 `frame` span 抛 422
    `SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED`，负起点抛 422 `INVALID_TIME_SPAN`；平移后复跑完整时间轴校验。
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from typing import Mapping

from app.core.atomic_io import content_sha256_hex
from app.core.errors import DomainError
from app.core.subtitle_eval import validate_subtitle_cues
from app.core.subtitle_srt import parse_srt, serialize_srt
from app.core.timeline_eval import soft_overlap_conflicts, validate_scene_timeline_events
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.schemas.api import ApiWarning
from app.schemas.subtitle import (
    SaveSubtitleTrackRequest,
    SaveSubtitleTrackResult,
    SubtitleCue,
    SubtitleShiftRequest,
    SubtitleShiftResult,
    SubtitleTrackSnapshotStatusResponse,
    SubtitleTrackView,
)
from app.schemas.time import AudioAnchor, FrameSpan, MicrosecondSpan
from app.schemas.timeline import TimelineEventEntity
from app.schemas.scene import scene_timeline_snapshot_relative_path
from app.schemas.subtitle import subtitle_snapshot_relative_path
from app.services import motion_service, scene_service
from app.services import scene_snapshot_service as ssnap
from app.services.project_service import ProjectService

SAVE_SUB_OP = "save_subtitle_track"
SHIFT_SUB_OP = "shift_subtitle_track"


def _now_iso() -> str:
    from datetime import timezone

    return datetime.now(timezone.utc).isoformat()


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _, db_path = service.require_open_paths()
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _ensure_v5(conn: sqlite3.Connection) -> None:
    if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 5:
        raise DomainError(
            "SCENE_SCHEMA_NOT_READY",
            "项目数据库尚未升级到阶段 4 表结构（0005），无法使用字幕轨",
            category="conflict",
            source="subtitle_service",
        )


def _anchor_map(items) -> dict[str, int]:
    return {it.audio_clip_instance_id: int(it.start_us) for it in (items or [])}


def _overlap_and_soft_warnings(
    overlap_res,
    *,
    soft_events=None,
    fps_num: int = 30,
    fps_den: int = 1,
) -> list[ApiWarning]:
    warns: list[ApiWarning] = []
    for p in overlap_res.soft:
        warns.append(
            ApiWarning(
                code="SUBTITLE_OVERLAP_WARNING",
                message=(
                    f"字幕软重叠提示：文字节点 {p.text_node_id} 上字幕 {p.cue_a_id} 与 {p.cue_b_id} 时间区间重叠"
                    f"（双方 allow_overlap=True，求值按优先级确定性裁决）"
                ),
                suggestion="如非有意叠加显示，请错开字幕起止时间",
            )
        )
    for p in overlap_res.unchecked_cross_domain:
        warns.append(
            ApiWarning(
                code="SUBTITLE_CROSS_DOMAIN_OVERLAP_UNCHECKED",
                message=(
                    f"跨域重叠未检查提示：字幕 {p.cue_a_id} 与 {p.cue_b_id} 分属未解析音频锚点域或绝对/相对时间域，"
                    f"当前缺少锚点起点无法精确判定是否重叠（不阻断保存）"
                ),
                suggestion="补充 audio_anchor_starts_us 映射后可进行精确重叠检查",
            )
        )
    for c in (soft_events or []):
        warns.append(
            ApiWarning(
                code="TIMELINE_OVERLAP_WARNING",
                message=f"时间轴事件软重叠提示：{c.target_instance_id} / {c.channel} 事件 {c.event_a_id} 与 {c.event_b_id} 重叠",
            )
        )
    return warns


def get_subtitle_track(service: ProjectService, scene_id: str) -> SubtitleTrackView:
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_v5(conn)
        scene_service._get_defn_or_404(conn, scene_id)
        return ssnap.read_subtitle_track_view_conn(conn, scene_id)


def save_subtitle_track(service: ProjectService, scene_id: str, req: SaveSubtitleTrackRequest) -> SaveSubtitleTrackResult:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    anchor_map = _anchor_map(req.audio_anchor_starts_us)

    with service.operation_lock:
        root, db_path = service.require_open_paths()
        # 指纹绑定规范化后的 cues 与 scene_id/base_revision（不含 command_id 自身与辅助锚点映射）
        fingerprint = content_sha256_hex(
            {
                "op": SAVE_SUB_OP,
                "scene_id": scene_id,
                "base_revision": req.base_revision,
                "cues": [c.model_dump(mode="json") for c in sorted(req.cues, key=lambda x: x.cue_id)],
            }
        )
        replay_track: SubtitleTrackView | None = None
        out_track: SubtitleTrackView | None = None
        soft_warns: list[ApiWarning] = []

        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_v5(tx)
                scene_defn = scene_service._get_defn_or_404(tx, scene_id)
                anchor_map = {**ssnap.read_audio_anchor_map_conn(tx, scene_id), **_anchor_map(req.audio_anchor_starts_us)}
                prior_json = motion_service._check_prior_command(tx, req.command_id, SAVE_SUB_OP, fingerprint)
                if prior_json is not None:
                    stored = SaveSubtitleTrackResult.model_validate_json(prior_json)
                    replay_track = stored.track
                    ov = validate_subtitle_cues(scene_defn, replay_track.cues, fps_num, fps_den, anchor_map)
                    soft_warns = _overlap_and_soft_warnings(ov)
                else:
                    trow = tx.execute(
                        "SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)
                    ).fetchone()
                    current_rev = int(trow["revision"]) if trow is not None else 0
                    if req.base_revision != current_rev:
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"字幕轨保存被拒绝：当前字幕轨 revision={current_rev}，请求 base_revision={req.base_revision}",
                            category="conflict",
                            source="subtitle_service",
                            suggestion="请重新读取最新字幕轨后再保存",
                            details={"scene_id": scene_id, "base_revision": req.base_revision, "current_revision": current_rev},
                        )

                    canon_cues = [c.model_copy(update={"scene_id": scene_id}) for c in req.cues]
                    canon_cues = sorted(canon_cues, key=lambda c: c.cue_id)
                    ov = validate_subtitle_cues(scene_defn, canon_cues, fps_num, fps_den, anchor_map)
                    soft_warns = _overlap_and_soft_warnings(ov)

                    now_str = _now_iso()
                    next_rev = current_rev + 1
                    tx.execute("DELETE FROM subtitle_cues WHERE scene_id=?", (scene_id,))
                    for cue in canon_cues:
                        ssnap.insert_subtitle_cue_row(tx, cue, now_str)
                    if trow is None:
                        tx.execute(
                            "INSERT INTO scene_subtitle_tracks (scene_id, revision, updated_at) VALUES (?, ?, ?)",
                            (scene_id, next_rev, now_str),
                        )
                    else:
                        tx.execute(
                            "UPDATE scene_subtitle_tracks SET revision=?, updated_at=? WHERE scene_id=?",
                            (next_rev, now_str, scene_id),
                        )
                    ssnap.upsert_subtitle_snapshot_row(
                        tx,
                        scene_id=scene_id,
                        revision=next_rev,
                        content_sha=ssnap.expected_subtitle_content_sha(scene_id, canon_cues),
                        status="pending_export",
                        now_str=now_str,
                    )
                    out_track = SubtitleTrackView(
                        scene_id=scene_id,
                        exists=True,
                        revision=next_rev,
                        cues=canon_cues,
                        updated_at=datetime.fromisoformat(now_str),
                    )
                    res_for_journal = SaveSubtitleTrackResult(
                        committed=True,
                        snapshot_synced=False,
                        idempotent_replay=False,
                        revision=next_rev,
                        track=out_track,
                        warnings=[],
                    )
                    motion_service._insert_journal(
                        tx, req.command_id, SAVE_SUB_OP, fingerprint,
                        res_for_journal.model_dump_json(), next_rev, now_str,
                    )

        if replay_track is not None:
            sub_warns = ssnap.sync_subtitle_snapshot(
                root, db_path, scene_id, replay_track.cues, replay_track.revision, service._config.sqlite_busy_timeout_ms
            )
            synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in sub_warns)
            tr = replay_track.model_copy(update={"idempotent_replay": True})
            return SaveSubtitleTrackResult(
                committed=True, snapshot_synced=synced, idempotent_replay=True,
                revision=replay_track.revision, track=tr, warnings=[*sub_warns, *soft_warns],
            )

        assert out_track is not None
        sub_warns = ssnap.sync_subtitle_snapshot(
            root, db_path, scene_id, out_track.cues, out_track.revision, service._config.sqlite_busy_timeout_ms
        )
        synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in sub_warns)
        return SaveSubtitleTrackResult(
            committed=True, snapshot_synced=synced, idempotent_replay=False,
            revision=out_track.revision, track=out_track, warnings=[*sub_warns, *soft_warns],
        )


def get_subtitle_snapshot_status(service: ProjectService, scene_id: str) -> SubtitleTrackSnapshotStatusResponse:
    root, _ = service.require_open_paths()
    with closing(_open_conn(service)) as conn:
        _ensure_v5(conn)
        scene_service._get_defn_or_404(conn, scene_id)
        trow = conn.execute("SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)).fetchone()
        db_rev = int(trow["revision"]) if trow is not None else 0
        snap = conn.execute(
            "SELECT revision, status, content_sha256, last_error FROM json_snapshots WHERE object_type='scene_subtitle' AND object_id=?",
            (scene_id,),
        ).fetchone()
    rel_path = subtitle_snapshot_relative_path(scene_id)
    file_rev, status, sha, err, snap_rev = scene_service._snapshot_status_from_parts(
        root=root, db_rev=db_rev, snap=snap, rel_path=rel_path
    )
    return SubtitleTrackSnapshotStatusResponse(
        scene_id=scene_id,
        relative_path=rel_path,
        db_revision=db_rev,
        snapshot_revision=snap_rev,
        file_revision=file_rev,
        status=status,  # type: ignore[arg-type]
        content_sha256=sha,
        last_error=err,
    )


def retry_subtitle_snapshot(service: ProjectService, scene_id: str) -> SubtitleTrackSnapshotStatusResponse:
    """重新导出当前 DB 字幕轨快照；不递增字幕轨或其他任何 revision。"""
    root, db_path = service.require_open_paths()
    with service.operation_lock, closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            _ensure_v5(tx)
            scene_service._get_defn_or_404(tx, scene_id)
            view = ssnap.read_subtitle_track_view_conn(tx, scene_id)
            if not view.exists:
                raise DomainError(
                    "SUBTITLE_TRACK_NOT_FOUND",
                    f"场景 {scene_id} 尚未创建字幕轨，无法重试字幕快照",
                    category="not_found",
                    source="subtitle_service",
                )
            ssnap.upsert_subtitle_snapshot_row(
                tx,
                scene_id=scene_id,
                revision=view.revision,
                content_sha=ssnap.expected_subtitle_content_sha(scene_id, view.cues),
                status="pending_export",
                now_str=_now_iso(),
            )
            rev, cues = view.revision, view.cues
    warns = ssnap.sync_subtitle_snapshot(root, db_path, scene_id, cues, rev, service._config.sqlite_busy_timeout_ms)
    if warns:
        for w in warns:
            if w.code == "SNAPSHOT_EXPORT_FAILED":
                return get_subtitle_snapshot_status(service, scene_id)
    return get_subtitle_snapshot_status(service, scene_id)


def shift_subtitle_track(service: ProjectService, scene_id: str, req: SubtitleShiftRequest) -> SubtitleShiftResult:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)

    with service.operation_lock:
        root, db_path = service.require_open_paths()
        fingerprint = content_sha256_hex({"op": SHIFT_SUB_OP, "scene_id": scene_id, **req.model_dump(mode="json")})
        replay_result: SubtitleShiftResult | None = None
        out_result: SubtitleShiftResult | None = None
        out_sub_info: tuple[list[SubtitleCue], int] | None = None
        out_tl_info: tuple[int, list[TimelineEventEntity], int] | None = None

        with closing(open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_v5(tx)
                scene_defn = scene_service._get_defn_or_404(tx, scene_id)
                prior_json = motion_service._check_prior_command(tx, req.command_id, SHIFT_SUB_OP, fingerprint)
                if prior_json is not None:
                    replay_result = SubtitleShiftResult.model_validate_json(prior_json)
                else:
                    trow = tx.execute("SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)).fetchone()
                    if trow is None:
                        raise DomainError(
                            "SUBTITLE_TRACK_NOT_FOUND",
                            f"场景 {scene_id} 尚未创建字幕轨",
                            category="not_found",
                            source="subtitle_service",
                        )
                    cur_sub_rev = int(trow["revision"])
                    if req.base_revision != cur_sub_rev:
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"字幕轨平移被拒绝：当前字幕轨 revision={cur_sub_rev}，请求 base_revision={req.base_revision}",
                            category="conflict",
                            source="subtitle_service",
                            details={"scene_id": scene_id, "base_revision": req.base_revision, "current_revision": cur_sub_rev},
                        )

                    tl_row = tx.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
                    cur_tl_rev = int(tl_row["revision"]) if tl_row is not None else 0
                    if req.timeline_base_revision is not None and req.timeline_base_revision != cur_tl_rev:
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"时间轴版本不一致：当前 scene_timelines.revision={cur_tl_rev}，请求 timeline_base_revision={req.timeline_base_revision}",
                            category="conflict",
                            source="subtitle_service",
                            details={"current_timeline_revision": cur_tl_rev, "timeline_base_revision": req.timeline_base_revision},
                        )

                    sub_node_ids = {
                        n.node_id for n in scene_defn.nodes
                        if n.node_kind == "text" and n.text is not None and n.text.text_kind == "subtitle"
                    }
                    if req.text_node_id is not None and req.text_node_id not in sub_node_ids:
                        raise DomainError(
                            "SUBTITLE_TARGET_NOT_SUBTITLE",
                            f"字幕平移指定目标 {req.text_node_id} 不是场景内 text_kind='subtitle' 的文字节点",
                            source="subtitle_service",
                            details={"text_node_id": req.text_node_id},
                        )

                    target_cue_node = req.text_node_id
                    all_cues = ssnap.read_subtitle_cues_conn(tx, scene_id)
                    new_cues: list[SubtitleCue] = []
                    shifted_cues = 0
                    for c in all_cues:
                        if target_cue_node is None or c.text_node_id == target_cue_node:
                            d = req.delta_us
                            if c.anchor.anchor_mode == "audio_relative":
                                new_anchor = c.anchor.model_copy(update={"offset_us": c.anchor.offset_us + d})
                                new_span = c.span
                            else:
                                if c.span.mode != "microsecond":
                                    raise DomainError(
                                        "SUBTITLE_SHIFT_SPAN_MODE_UNSUPPORTED",
                                        f"字幕 {c.cue_id} 为 frame span 的 absolute 字幕，不支持微秒平移",
                                        source="subtitle_service",
                                        details={"cue_id": c.cue_id, "span_mode": c.span.mode},
                                    )
                                if c.span.start_us + d < 0:
                                    raise DomainError(
                                        "INVALID_TIME_SPAN",
                                        f"字幕 {c.cue_id} 平移后起点小于 0（{c.span.start_us + d} µs）",
                                        source="subtitle_service",
                                        details={"cue_id": c.cue_id, "start_us": c.span.start_us + d},
                                    )
                                new_span = MicrosecondSpan(
                                    mode="microsecond", start_us=c.span.start_us + d, duration_us=c.span.duration_us
                                )
                                new_anchor = c.anchor
                            new_cues.append(c.model_copy(update={"span": new_span, "anchor": new_anchor}))
                            shifted_cues += 1
                        else:
                            new_cues.append(c)
                    new_cues = sorted(new_cues, key=lambda x: x.cue_id)

                    # 事件联动：先计算并完整预检，任何非法项抛错即整事务回滚
                    old_events: list[TimelineEventEntity] = []
                    old_duration_us = 0
                    if tl_row is not None:
                        td = ssnap.read_scene_timeline_row_dict(tl_row)
                        old_events, old_duration_us = td["events"], int(td["duration_us"])

                    affected_event_node_ids: set[str] = set()
                    if req.sync_timeline_events:
                        affected_event_node_ids = {target_cue_node} if target_cue_node is not None else set(sub_node_ids)
                    shifted_events_count = 0
                    new_events: list[TimelineEventEntity] = []
                    for ev in old_events:
                        if (
                            req.sync_timeline_events
                            and ev.target_instance_id in affected_event_node_ids
                            and ev.event_kind in ("motion", "text")
                        ):
                            if ev.span.mode != "microsecond":
                                raise DomainError(
                                    "SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED",
                                    f"关联时间轴事件 {ev.id} 使用 frame span，无法按微秒平移，已整体回滚",
                                    source="subtitle_service",
                                    details={"event_id": ev.id, "span_mode": ev.span.mode},
                                )
                            if ev.anchor.anchor_mode == "audio_relative":
                                new_anchor = ev.anchor.model_copy(update={"offset_us": ev.anchor.offset_us + req.delta_us})
                                new_span = ev.span
                            else:
                                ns = ev.span.start_us + req.delta_us
                                if ns < 0:
                                    raise DomainError(
                                        "INVALID_TIME_SPAN",
                                        f"关联时间轴事件 {ev.id} 平移后起点小于 0（{ns} µs）",
                                        source="subtitle_service",
                                        details={"event_id": ev.id, "start_us": ns},
                                    )
                                new_span = MicrosecondSpan(mode="microsecond", start_us=ns, duration_us=ev.span.duration_us)
                                new_anchor = ev.anchor
                            new_events.append(ev.model_copy(update={"span": new_span, "anchor": new_anchor}))
                            shifted_events_count += 1
                        else:
                            new_events.append(ev)
                    new_events = sorted(new_events, key=lambda e: e.id)
                    validate_scene_timeline_events(scene_defn, scene_defn.nodes, new_events, fps_num, fps_den, audio_anchor_starts_us=ssnap.read_audio_anchor_map_conn(tx, scene_id))
                    new_duration_us = max(old_duration_us, max((e.span.end_us for e in new_events if e.span.mode == "microsecond"), default=0))

                    now_str = _now_iso()
                    next_sub_rev = cur_sub_rev + 1
                    tx.execute("DELETE FROM subtitle_cues WHERE scene_id=?", (scene_id,))
                    for cue in new_cues:
                        ssnap.insert_subtitle_cue_row(tx, cue, now_str)
                    tx.execute(
                        "UPDATE scene_subtitle_tracks SET revision=?, updated_at=? WHERE scene_id=?",
                        (next_sub_rev, now_str, scene_id),
                    )
                    ssnap.upsert_subtitle_snapshot_row(
                        tx,
                        scene_id=scene_id,
                        revision=next_sub_rev,
                        content_sha=ssnap.expected_subtitle_content_sha(scene_id, new_cues),
                        status="pending_export",
                        now_str=now_str,
                    )

                    next_tl_rev: int | None = None
                    if shifted_events_count > 0:
                        next_tl_rev = cur_tl_rev + 1
                        import json as _json

                        events_json = _json.dumps([e.model_dump(mode="json") for e in new_events], ensure_ascii=False)
                        if tl_row is None:
                            tx.execute(
                                "INSERT INTO scene_timelines (scene_id, duration_us, events_json, revision, updated_at) VALUES (?, ?, ?, ?, ?)",
                                (scene_id, new_duration_us, events_json, next_tl_rev, now_str),
                            )
                        else:
                            tx.execute(
                                "UPDATE scene_timelines SET duration_us=?, events_json=?, revision=?, updated_at=? WHERE scene_id=?",
                                (new_duration_us, events_json, next_tl_rev, now_str, scene_id),
                            )
                        ssnap.upsert_timeline_snapshot_row(
                            tx,
                            scene_id=scene_id,
                            revision=next_tl_rev,
                            content_sha=ssnap.expected_timeline_content_sha(
                                ssnap.SceneTimelineSnapshotData(scene_id=scene_id, duration_us=new_duration_us, events=new_events)
                            ),
                            status="pending_export",
                            now_str=now_str,
                        )
                        out_tl_info = (new_duration_us, new_events, next_tl_rev)

                    out_sub_info = (new_cues, next_sub_rev)
                    out_result = SubtitleShiftResult(
                        track_revision=next_sub_rev,
                        timeline_revision=next_tl_rev,
                        shifted_cue_count=shifted_cues,
                        shifted_event_count=shifted_events_count,
                        track_snapshot_synced=False,
                        timeline_snapshot_synced=False,
                    )
                    motion_service._insert_journal(
                        tx, req.command_id, SHIFT_SUB_OP, fingerprint,
                        out_result.model_dump_json(), next_sub_rev, now_str,
                    )

        if replay_result is not None:
            return replay_result

        assert out_result is not None and out_sub_info is not None
        sub_warns = ssnap.sync_subtitle_snapshot(
            root, db_path, scene_id, out_sub_info[0], out_sub_info[1], service._config.sqlite_busy_timeout_ms
        )
        track_synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in sub_warns)
        tl_synced = True
        if out_tl_info is not None:
            tl_warns = ssnap.sync_timeline_snapshot(
                root, db_path, scene_id, out_tl_info[0], out_tl_info[1], out_tl_info[2], service._config.sqlite_busy_timeout_ms
            )
            tl_synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in tl_warns)
        return out_result.model_copy(update={"track_snapshot_synced": track_synced, "timeline_snapshot_synced": tl_synced})


def parse_srt_text(srt_text: str):
    items = parse_srt(srt_text)
    from app.schemas.subtitle import SrtParseResponse

    return SrtParseResponse(items=items, count=len(items))


def export_subtitle_track_srt(
    service: ProjectService,
    scene_id: str,
    *,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> str:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    with closing(_open_conn(service)) as conn:
        _ensure_v5(conn)
        scene_service._get_defn_or_404(conn, scene_id)
        cues = [c for c in ssnap.read_subtitle_cues_conn(conn, scene_id) if c.enabled]
        audio_map = {**ssnap.read_audio_anchor_map_conn(conn, scene_id), **dict(audio_anchor_starts_us or {})}
    return serialize_srt(cues, fps_num, fps_den, audio_map)
