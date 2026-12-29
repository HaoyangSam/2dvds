"""场景定义与场景时间轴 JSON 快照导出、校验与打开对账服务。

协议与 1A/2 完全一致：SQLite 是唯一事实源，JSON 是导出快照；
信封 `_snapshot` 记录 revision 与 content_sha256（对 data.model_dump(mode='json') 计算）。
磁盘扫描 `scenes/*.json` 时只处理 `_snapshot.object_type` 属于 `'scene'` 或 `'scene_timeline'` 的文件，
绝不触碰或隔离用户自己放在 scenes/ 下的普通 JSON 文件。
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from pydantic import TypeAdapter

from app.core.atomic_io import content_sha256_hex, read_json_file, write_json_atomic
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.schemas.api import ApiWarning
from app.schemas.geometry import GeometrySize, LayerState, Transform2D
from app.schemas.persistence import ProjectSnapshotHeader
from app.schemas.scene import (
    CameraState,
    SceneDefinition,
    SceneNode,
    SceneSnapshotFile,
    scene_snapshot_relative_path,
    scene_timeline_snapshot_relative_path,
)
from app.schemas.motion import SceneTimelineSnapshotData, SceneTimelineSnapshotFile
from app.schemas.subtitle import (
    SubtitleCue,
    SubtitleTrackSnapshotData,
    SubtitleTrackSnapshotFile,
    SubtitleTrackView,
    subtitle_snapshot_relative_path,
)
from app.schemas.audio import (
    AudioClip,
    AudioTrackSnapshotData,
    AudioTrackSnapshotFile,
    AudioTrackView,
    audio_snapshot_relative_path,
)
from app.schemas.text import ColorValue, TextNodeContent
from app.schemas.timeline import TimelineEventEntity
from app.services.character_snapshot_service import move_file_to_quarantine

OBJECT_TYPE_SCENE = "scene"
OBJECT_TYPE_SCENE_TIMELINE = "scene_timeline"
OBJECT_TYPE_SCENE_SUBTITLE = "scene_subtitle"
OBJECT_TYPE_SCENE_AUDIO = "scene_audio"

_EVENTS_ADAPTER: TypeAdapter = TypeAdapter(list[TimelineEventEntity])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---- 行 -> 模型转换 ----


def row_to_scene_node(r: sqlite3.Row) -> SceneNode:
    return SceneNode(
        node_id=str(r["node_id"]),
        node_kind=str(r["node_kind"]),
        name=str(r["name"]),
        parent_node_id=r["parent_node_id"],
        asset_id=r["asset_id"],
        asset_revision=int(r["asset_revision"]) if r["asset_revision"] is not None else None,
        character_id=r["character_id"],
        base_expression=str(r["base_expression"]),
        geometry=GeometrySize(base_width=float(r["base_width"]), base_height=float(r["base_height"])),
        transform=Transform2D(
            x=float(r["pos_x"]), y=float(r["pos_y"]),
            scale_x=float(r["scale_x"]), scale_y=float(r["scale_y"]),
            rotation=float(r["rotation_deg"]),
            anchor_x=float(r["anchor_x"]), anchor_y=float(r["anchor_y"]),
            lock_aspect_ratio=bool(r["lock_aspect_ratio"]),
        ),
        layer=LayerState(
            layer_order=int(r["layer_order"]),
            visible=bool(r["visible"]),
            locked=bool(r["locked"]),
        ),
        opacity=float(r["opacity"]),
        text=TextNodeContent.model_validate_json(str(r["text_json"])) if ("text_json" in r.keys() and r["text_json"] is not None) else None,
    )


def canonical_nodes_sorted(nodes: list[SceneNode]) -> list[SceneNode]:
    """聚合 nodes 列表统一按 node_id 排序，保证相同内容哈希与输入列表顺序无关。"""
    return sorted(nodes, key=lambda n: n.node_id)


def read_scene_definition_conn(conn: sqlite3.Connection, scene_id: str) -> SceneDefinition:
    row = conn.execute("SELECT * FROM scenes WHERE scene_id=?", (scene_id,)).fetchone()
    if row is None:
        raise KeyError(scene_id)
    nrows = conn.execute("SELECT * FROM scene_nodes WHERE scene_id=? ORDER BY node_id ASC", (scene_id,)).fetchall()
    return SceneDefinition(
        id=str(row["scene_id"]),
        name=str(row["name"]),
        type="scene",
        description=str(row["description"] or ""),
        width=int(row["width"]),
        height=int(row["height"]),
        background_color=ColorValue(r=float(row["bg_r"]), g=float(row["bg_g"]), b=float(row["bg_b"]), a=float(row["bg_a"])),
        camera=CameraState(
            x=float(row["camera_x"]), y=float(row["camera_y"]),
            zoom=float(row["camera_zoom"]), rotation_deg=float(row["camera_rotation"]),
        ),
        schema_version=int(row["schema_version"]),
        revision=int(row["revision"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
        nodes=[row_to_scene_node(r) for r in nrows],
    )


def read_scene_timeline_row_dict(r: sqlite3.Row) -> dict:
    events = _EVENTS_ADAPTER.validate_json(str(r["events_json"]))
    # canonical 事件顺序：按 (start 计算由调用方定；此处按 id 排序与 sha 稳定一致)
    ev_sorted = sorted(events, key=lambda e: e.id)
    return {
        "scene_id": str(r["scene_id"]),
        "duration_us": int(r["duration_us"]),
        "events": ev_sorted,
        "revision": int(r["revision"]),
        "updated_at": datetime.fromisoformat(str(r["updated_at"])),
    }


# ---- 内容哈希与信封 ----


def expected_scene_content_sha(defn: SceneDefinition) -> str:
    canonical = defn.model_copy(update={"nodes": canonical_nodes_sorted(defn.nodes)})
    return content_sha256_hex(canonical.model_dump(mode="json"))


def expected_timeline_content_sha(data: SceneTimelineSnapshotData) -> str:
    canonical = data.model_copy(update={"events": sorted(data.events, key=lambda e: e.id)})
    return content_sha256_hex(canonical.model_dump(mode="json"))


def export_scene_snapshot_file(project_dir: Path, defn: SceneDefinition) -> str:
    canonical = defn.model_copy(update={"nodes": canonical_nodes_sorted(defn.nodes)})
    sha = expected_scene_content_sha(canonical)
    envelope = SceneSnapshotFile(
        snapshot_info=ProjectSnapshotHeader(
            object_type=OBJECT_TYPE_SCENE,
            object_id=canonical.id,
            schema_version=canonical.schema_version,
            revision=canonical.revision,
            content_sha256=sha,
        ),
        data=canonical,
    )
    write_json_atomic(project_dir / scene_snapshot_relative_path(canonical.id), envelope.model_dump(mode="json", by_alias=True))
    return sha


def export_timeline_snapshot_file(project_dir: Path, scene_id: str, duration_us: int, events: list[TimelineEventEntity], revision: int) -> str:
    data = SceneTimelineSnapshotData(scene_id=scene_id, duration_us=duration_us, events=sorted(events, key=lambda e: e.id))
    sha = expected_timeline_content_sha(data)
    envelope = SceneTimelineSnapshotFile(
        snapshot_info=ProjectSnapshotHeader(
            object_type=OBJECT_TYPE_SCENE_TIMELINE,
            object_id=scene_id,
            schema_version=1,
            revision=revision,
            content_sha256=sha,
        ),
        data=data,
    )
    write_json_atomic(
        project_dir / scene_timeline_snapshot_relative_path(scene_id),
        envelope.model_dump(mode="json", by_alias=True),
    )
    return sha


def upsert_scene_snapshot_row(
    conn: sqlite3.Connection,
    *,
    scene_id: str,
    revision: int,
    content_sha: str,
    status: str,
    now_str: str,
    last_error: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at, last_error) "
        "VALUES ('scene', ?, ?, 1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_type, object_id) DO UPDATE SET relative_path=excluded.relative_path, schema_version=excluded.schema_version, "
        "revision=excluded.revision, content_sha256=excluded.content_sha256, status=excluded.status, updated_at=excluded.updated_at, last_error=excluded.last_error",
        (scene_id, scene_snapshot_relative_path(scene_id), revision, content_sha, status, now_str, last_error),
    )


def upsert_timeline_snapshot_row(
    conn: sqlite3.Connection,
    *,
    scene_id: str,
    revision: int,
    content_sha: str,
    status: str,
    now_str: str,
    last_error: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at, last_error) "
        "VALUES ('scene_timeline', ?, ?, 1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_type, object_id) DO UPDATE SET relative_path=excluded.relative_path, schema_version=excluded.schema_version, "
        "revision=excluded.revision, content_sha256=excluded.content_sha256, status=excluded.status, updated_at=excluded.updated_at, last_error=excluded.last_error",
        (scene_id, scene_timeline_snapshot_relative_path(scene_id), revision, content_sha, status, now_str, last_error),
    )


# ---- 提交后导出 ----


def sync_scene_snapshot(project_dir: Path, db_path: Path, defn: SceneDefinition, busy_timeout_ms: int = 5000) -> list[ApiWarning]:
    now_str = _now_iso()
    try:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            row = conn.execute("SELECT revision FROM scenes WHERE scene_id=?", (defn.id,)).fetchone()
            if row is None:
                return [ApiWarning(code="SCENE_SNAPSHOT_STALE_SKIPPED", message=f"场景 {defn.id} 已被删除，跳过旧快照写出")]
            if int(row["revision"]) > defn.revision:
                return [
                    ApiWarning(
                        code="SNAPSHOT_NEWER_REVISION_PRESENT",
                        message=f"场景 {defn.id} 已有更高 revision={row['revision']} 的提交，跳过旧 revision={defn.revision} 快照覆盖",
                    )
                ]
        sha = export_scene_snapshot_file(project_dir, defn)
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE json_snapshots SET status='synced', content_sha256=?, last_error=NULL, updated_at=? "
                    "WHERE object_type='scene' AND object_id=? AND revision <= ?",
                    (sha, now_str, defn.id, defn.revision),
                )
        return []
    except Exception as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        try:
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='export_failed', last_error=?, updated_at=? WHERE object_type='scene' AND object_id=?",
                        (err_text[:2000], now_str, defn.id),
                    )
        except Exception:
            pass
        return [
            ApiWarning(
                code="SNAPSHOT_EXPORT_FAILED",
                message=f"场景 JSON 快照写出失败，但 SQLite 已成功提交（场景 {defn.id} revision={defn.revision}）：{err_text}",
                suggestion="无需重复提交以免递增版本；可用快照重试接口或重新打开项目自动重建",
            )
        ]


def sync_timeline_snapshot(
    project_dir: Path,
    db_path: Path,
    scene_id: str,
    duration_us: int,
    events: list[TimelineEventEntity],
    revision: int,
    busy_timeout_ms: int = 5000,
) -> list[ApiWarning]:
    now_str = _now_iso()
    try:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            row = conn.execute("SELECT revision FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
            if row is None:
                return [ApiWarning(code="TIMELINE_SNAPSHOT_STALE_SKIPPED", message=f"场景 {scene_id} 时间轴已不存在，跳过旧快照写出")]
            if int(row["revision"]) > revision:
                return [
                    ApiWarning(
                        code="SNAPSHOT_NEWER_REVISION_PRESENT",
                        message=f"场景 {scene_id} 时间轴已有更高 revision 提交，跳过旧版本快照覆盖",
                    )
                ]
        sha = export_timeline_snapshot_file(project_dir, scene_id, duration_us, events, revision)
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE json_snapshots SET status='synced', content_sha256=?, last_error=NULL, updated_at=? "
                    "WHERE object_type='scene_timeline' AND object_id=? AND revision <= ?",
                    (sha, now_str, scene_id, revision),
                )
        return []
    except Exception as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        try:
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='export_failed', last_error=?, updated_at=? WHERE object_type='scene_timeline' AND object_id=?",
                        (err_text[:2000], now_str, scene_id),
                    )
        except Exception:
            pass
        return [
            ApiWarning(
                code="SNAPSHOT_EXPORT_FAILED",
                message=f"场景时间轴 JSON 快照写出失败，但 SQLite 已成功提交（场景 {scene_id} revision={revision}）：{err_text}",
                suggestion="可用时间轴快照重试接口或重新打开项目自动重建",
            )
        ]


# ---- 字幕轨读取与 JSON 快照 ----


def row_to_subtitle_cue(r: sqlite3.Row) -> SubtitleCue:
    if str(r["span_mode"]) == "microsecond":
        span: object = {"mode": "microsecond", "start_us": int(r["start_us"]), "duration_us": int(r["duration_us"])}
    else:
        span = {"mode": "frame", "start_frame": int(r["start_frame"]), "duration_frames": int(r["duration_frames"])}
    anchor = {
        "anchor_mode": str(r["anchor_mode"]),
        "audio_clip_instance_id": r["audio_clip_instance_id"],
        "offset_us": int(r["offset_us"]),
    }
    return SubtitleCue(
        cue_id=str(r["cue_id"]),
        scene_id=str(r["scene_id"]),
        text_node_id=str(r["text_node_id"]),
        content=str(r["content"]),
        span=span,  # type: ignore[arg-type]
        anchor=anchor,  # type: ignore[arg-type]
        priority=int(r["priority"]),
        allow_overlap=bool(r["allow_overlap"]),
        enabled=bool(r["enabled"]),
        note=str(r["note"]),
    )


def read_subtitle_cues_conn(conn: sqlite3.Connection, scene_id: str) -> list[SubtitleCue]:
    rows = conn.execute("SELECT * FROM subtitle_cues WHERE scene_id=? ORDER BY cue_id ASC", (scene_id,)).fetchall()
    return [row_to_subtitle_cue(r) for r in rows]


def insert_subtitle_cue_row(conn: sqlite3.Connection, cue: SubtitleCue, now_str: str) -> None:
    if cue.span.mode == "microsecond":
        su, du, sf, df = cue.span.start_us, cue.span.duration_us, None, None
    else:
        su, du, sf, df = None, None, cue.span.start_frame, cue.span.duration_frames
    conn.execute(
        "INSERT INTO subtitle_cues (cue_id, scene_id, text_node_id, content, span_mode, start_us, duration_us, "
        "start_frame, duration_frames, anchor_mode, audio_clip_instance_id, offset_us, priority, allow_overlap, enabled, note, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            cue.cue_id, cue.scene_id, cue.text_node_id, cue.content, cue.span.mode,
            su, du, sf, df, cue.anchor.anchor_mode, cue.anchor.audio_clip_instance_id,
            cue.anchor.offset_us, cue.priority, int(cue.allow_overlap), int(cue.enabled), cue.note, now_str, now_str,
        ),
    )


def read_subtitle_track_view_conn(conn: sqlite3.Connection, scene_id: str) -> SubtitleTrackView:
    trow = conn.execute("SELECT revision, updated_at FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)).fetchone()
    cues = read_subtitle_cues_conn(conn, scene_id)
    if trow is None:
        return SubtitleTrackView(scene_id=scene_id, exists=False, revision=0, cues=cues if cues else [], updated_at=None)
    return SubtitleTrackView(
        scene_id=scene_id,
        exists=True,
        revision=int(trow["revision"]),
        cues=sorted(cues, key=lambda c: c.cue_id),
        updated_at=datetime.fromisoformat(str(trow["updated_at"])),
    )


def expected_subtitle_content_sha(scene_id: str, cues: list[SubtitleCue]) -> str:
    data = SubtitleTrackSnapshotData(scene_id=scene_id, cues=sorted(cues, key=lambda c: c.cue_id))
    return content_sha256_hex(data.model_dump(mode="json"))


def export_subtitle_snapshot_file(project_dir: Path, scene_id: str, cues: list[SubtitleCue], revision: int) -> str:
    canonical_cues = sorted(cues, key=lambda c: c.cue_id)
    data = SubtitleTrackSnapshotData(scene_id=scene_id, cues=canonical_cues)
    sha = content_sha256_hex(data.model_dump(mode="json"))
    envelope = SubtitleTrackSnapshotFile(
        snapshot_info=ProjectSnapshotHeader(
            object_type=OBJECT_TYPE_SCENE_SUBTITLE,
            object_id=scene_id,
            schema_version=1,
            revision=revision,
            content_sha256=sha,
        ),
        data=data,
    )
    write_json_atomic(project_dir / subtitle_snapshot_relative_path(scene_id), envelope.model_dump(mode="json", by_alias=True))
    return sha


def upsert_subtitle_snapshot_row(
    conn: sqlite3.Connection,
    *,
    scene_id: str,
    revision: int,
    content_sha: str,
    status: str,
    now_str: str,
    last_error: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at, last_error) "
        "VALUES ('scene_subtitle', ?, ?, 1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_type, object_id) DO UPDATE SET relative_path=excluded.relative_path, schema_version=excluded.schema_version, "
        "revision=excluded.revision, content_sha256=excluded.content_sha256, status=excluded.status, updated_at=excluded.updated_at, last_error=excluded.last_error",
        (scene_id, subtitle_snapshot_relative_path(scene_id), revision, content_sha, status, now_str, last_error),
    )


def sync_subtitle_snapshot(
    project_dir: Path,
    db_path: Path,
    scene_id: str,
    cues: list[SubtitleCue],
    revision: int,
    busy_timeout_ms: int = 5000,
) -> list[ApiWarning]:
    now_str = _now_iso()
    try:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            row = conn.execute("SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)).fetchone()
            if row is None:
                return [ApiWarning(code="SUBTITLE_SNAPSHOT_STALE_SKIPPED", message=f"场景 {scene_id} 字幕轨已被删除，跳过旧快照写出")]
            if int(row["revision"]) > revision:
                return [
                    ApiWarning(
                        code="SNAPSHOT_NEWER_REVISION_PRESENT",
                        message=f"场景 {scene_id} 字幕轨已有更高 revision 提交，跳过旧版本快照覆盖",
                    )
                ]
        sha = export_subtitle_snapshot_file(project_dir, scene_id, cues, revision)
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE json_snapshots SET status='synced', content_sha256=?, last_error=NULL, updated_at=? "
                    "WHERE object_type='scene_subtitle' AND object_id=? AND revision <= ?",
                    (sha, now_str, scene_id, revision),
                )
        return []
    except Exception as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        try:
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='export_failed', last_error=?, updated_at=? WHERE object_type='scene_subtitle' AND object_id=?",
                        (err_text[:2000], now_str, scene_id),
                    )
        except Exception:
            pass
        return [
            ApiWarning(
                code="SNAPSHOT_EXPORT_FAILED",
                message=f"字幕轨 JSON 快照写出失败，但 SQLite 已成功提交（场景 {scene_id} revision={revision}）：{err_text}",
                suggestion="可用字幕轨快照重试接口或重新打开项目自动重建",
            )
        ]


def _is_subtitle_file_consistent(project_dir: Path, scene_id: str, rev: int, sha: str) -> bool:
    path = project_dir / subtitle_snapshot_relative_path(scene_id)
    try:
        parsed = read_json_file(path)
        hdr = parsed.get("_snapshot", {})
        if hdr.get("object_type") != OBJECT_TYPE_SCENE_SUBTITLE or hdr.get("object_id") != scene_id:
            return False
        if int(hdr.get("revision", -1)) != rev or str(hdr.get("content_sha256")) != sha:
            return False
        v = SubtitleTrackSnapshotFile.model_validate(parsed)
        return v.data.scene_id == scene_id and content_sha256_hex(v.data.model_dump(mode="json")) == sha
    except Exception:
        return False


# ---- 一致性校验与对账 ----


def _is_scene_file_consistent(project_dir: Path, scene_id: str, rev: int, sha: str) -> bool:
    path = project_dir / scene_snapshot_relative_path(scene_id)
    if not path.is_file():
        return False
    try:
        parsed = read_json_file(path)
        hdr = parsed.get("_snapshot", {})
        if hdr.get("object_type") != OBJECT_TYPE_SCENE or hdr.get("object_id") != scene_id:
            return False
        if hdr.get("revision") != rev or hdr.get("content_sha256") != sha:
            return False
        v = SceneSnapshotFile.model_validate(parsed)
        return v.data.id == scene_id and expected_scene_content_sha(v.data) == hdr.get("content_sha256")
    except Exception:
        return False


def _is_timeline_file_consistent(project_dir: Path, scene_id: str, rev: int, sha: str) -> bool:
    path = project_dir / scene_timeline_snapshot_relative_path(scene_id)
    if not path.is_file():
        return False
    try:
        parsed = read_json_file(path)
        hdr = parsed.get("_snapshot", {})
        if hdr.get("object_type") != OBJECT_TYPE_SCENE_TIMELINE or hdr.get("object_id") != scene_id:
            return False
        if hdr.get("revision") != rev or hdr.get("content_sha256") != sha:
            return False
        v = SceneTimelineSnapshotFile.model_validate(parsed)
        return v.data.scene_id == scene_id and expected_timeline_content_sha(v.data) == hdr.get("content_sha256")
    except Exception:
        return False


# ---- 场景音频轨行读写与 JSON 快照（DB v6） ----


def canonical_audio_clips(clips: list[AudioClip]) -> list[AudioClip]:
    return sorted(clips, key=lambda c: (c.track_lane, c.start_us, c.clip_instance_id))


def row_to_audio_clip(r: sqlite3.Row) -> AudioClip:
    return AudioClip(
        clip_instance_id=str(r["clip_instance_id"]),
        scene_id=str(r["scene_id"]),
        asset_id=str(r["asset_id"]),
        asset_revision=int(r["asset_revision"]),
        track_lane=int(r["track_lane"]),
        start_us=int(r["start_us"]),
        duration_us=int(r["duration_us"]),
        source_offset_sample=int(r["source_offset_sample"]),
        sample_rate=int(r["sample_rate"]),
        sample_count=int(r["sample_count"]),
        volume=float(r["volume"]),
        muted=bool(r["muted"]),
        label=str(r["label"]),
    )


def read_audio_clips_conn(conn: sqlite3.Connection, scene_id: str) -> list[AudioClip]:
    rows = conn.execute(
        "SELECT * FROM scene_audio_clips WHERE scene_id=? ORDER BY track_lane ASC, start_us ASC, clip_instance_id ASC",
        (scene_id,),
    ).fetchall()
    return [row_to_audio_clip(r) for r in rows]


def insert_audio_clip_row(conn: sqlite3.Connection, clip: AudioClip) -> None:
    conn.execute(
        "INSERT INTO scene_audio_clips (clip_instance_id, scene_id, asset_id, asset_revision, track_lane, start_us, duration_us, "
        "source_offset_sample, sample_rate, sample_count, volume, muted, label) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            clip.clip_instance_id, clip.scene_id, clip.asset_id, clip.asset_revision, clip.track_lane, clip.start_us, clip.duration_us,
            clip.source_offset_sample, clip.sample_rate, clip.sample_count, clip.volume, 1 if clip.muted else 0, clip.label,
        ),
    )


def read_audio_anchor_map_conn(conn: sqlite3.Connection, scene_id: str) -> dict[str, int]:
    has_tbl = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scene_audio_clips'").fetchone()
    if not has_tbl:
        return {}
    return {
        str(r["clip_instance_id"]): int(r["start_us"])
        for r in conn.execute("SELECT clip_instance_id, start_us FROM scene_audio_clips WHERE scene_id=?", (scene_id,)).fetchall()
    }


def read_audio_track_view_conn(conn: sqlite3.Connection, scene_id: str) -> AudioTrackView:
    from datetime import datetime as _dt
    r = conn.execute("SELECT revision, updated_at FROM scene_audio_tracks WHERE scene_id=?", (scene_id,)).fetchone()
    clips = read_audio_clips_conn(conn, scene_id) if r is not None else []
    rev = int(r["revision"]) if r is not None else 0
    updated_at = _dt.fromisoformat(str(r["updated_at"])) if r is not None and r["updated_at"] else None
    dur_hint = max((c.start_us + c.duration_us for c in clips), default=0)
    return AudioTrackView(
        scene_id=scene_id, exists=r is not None, revision=rev, clips=clips,
        duration_hint_us=dur_hint, updated_at=updated_at,
    )


def expected_audio_content_sha(scene_id: str, clips: list[AudioClip]) -> str:
    data = AudioTrackSnapshotData(scene_id=scene_id, clips=canonical_audio_clips(clips))
    return content_sha256_hex(data.model_dump(mode="json"))


def export_audio_snapshot_file(project_dir: Path, scene_id: str, clips: list[AudioClip], revision: int) -> str:
    data = AudioTrackSnapshotData(scene_id=scene_id, clips=canonical_audio_clips(clips))
    sha = content_sha256_hex(data.model_dump(mode="json"))
    envelope = AudioTrackSnapshotFile(
        snapshot_info=ProjectSnapshotHeader(
            object_type=OBJECT_TYPE_SCENE_AUDIO,
            object_id=scene_id,
            schema_version=1,
            revision=revision,
            content_sha256=sha,
        ),
        data=data,
    )
    write_json_atomic(project_dir / audio_snapshot_relative_path(scene_id), envelope.model_dump(mode="json", by_alias=True))
    return sha


def upsert_audio_snapshot_row(
    conn: sqlite3.Connection,
    *,
    scene_id: str,
    revision: int,
    content_sha: str,
    status: str,
    now_str: str,
    last_error: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at, last_error) "
        "VALUES ('scene_audio', ?, ?, 1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_type, object_id) DO UPDATE SET relative_path=excluded.relative_path, schema_version=excluded.schema_version, "
        "revision=excluded.revision, content_sha256=excluded.content_sha256, status=excluded.status, updated_at=excluded.updated_at, last_error=excluded.last_error",
        (scene_id, audio_snapshot_relative_path(scene_id), revision, content_sha, status, now_str, last_error),
    )


def sync_audio_snapshot(
    project_dir: Path,
    db_path: Path,
    scene_id: str,
    clips: list[AudioClip],
    revision: int,
    busy_timeout_ms: int = 5000,
) -> list[ApiWarning]:
    now_str = _now_iso()
    try:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            row = conn.execute("SELECT revision FROM scene_audio_tracks WHERE scene_id=?", (scene_id,)).fetchone()
            if row is None:
                return [ApiWarning(code="AUDIO_SNAPSHOT_STALE_SKIPPED", message=f"场景 {scene_id} 音频轨已被删除，跳过旧快照写出")]
            if int(row["revision"]) > revision:
                return [
                    ApiWarning(
                        code="SNAPSHOT_NEWER_REVISION_PRESENT",
                        message=f"场景 {scene_id} 音频轨已有更高 revision 提交，跳过旧版本快照覆盖",
                    )
                ]
        sha = export_audio_snapshot_file(project_dir, scene_id, clips, revision)
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE json_snapshots SET status='synced', content_sha256=?, last_error=NULL, updated_at=? "
                    "WHERE object_type='scene_audio' AND object_id=? AND revision <= ?",
                    (sha, now_str, scene_id, revision),
                )
        return []
    except Exception as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        try:
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='export_failed', last_error=?, updated_at=? WHERE object_type='scene_audio' AND object_id=?",
                        (err_text[:2000], now_str, scene_id),
                    )
        except Exception:
            pass
        return [
            ApiWarning(
                code="SNAPSHOT_EXPORT_FAILED",
                message=f"音频轨 JSON 快照写出失败，但 SQLite 已成功提交（场景 {scene_id} revision={revision}）：{err_text}",
                suggestion="可用音频轨快照重试接口或重新打开项目自动重建",
            )
        ]


def _is_audio_file_consistent(root: Path, scene_id: str, rev: int, content_sha: str) -> bool:
    try:
        raw = read_json_file(root / audio_snapshot_relative_path(scene_id))
        if not isinstance(raw, dict):
            return False
        parsed = AudioTrackSnapshotFile.model_validate(raw)
        if parsed.snapshot_info.object_type != OBJECT_TYPE_SCENE_AUDIO or parsed.snapshot_info.object_id != scene_id:
            return False
        if parsed.snapshot_info.revision != rev:
            return False
        return content_sha256_hex(parsed.data.model_dump(mode="json")) == content_sha == parsed.snapshot_info.content_sha256
    except Exception:
        return False


def reconcile_scene_snapshots(project_dir: Path, db_path: Path, busy_timeout_ms: int = 5000) -> tuple[int, list[ApiWarning]]:
    """打开项目/恢复/另存为后对账 scene 与 scene_timeline 快照：缺失/过期/损坏由 DB 重建，孤儿移入隔离区。

    返回 (repaired_count, warnings)，其中 repaired_count 包含被重建的场景与时间轴快照数。
    """
    with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
        if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 4:
            return 0, []
        db_ver = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
        srows = conn.execute("SELECT scene_id, revision FROM scenes ORDER BY scene_id ASC").fetchall()
        live_scene_ids = {str(r["scene_id"]) for r in srows}
        trows = conn.execute("SELECT scene_id, revision, duration_us, events_json FROM scene_timelines ORDER BY scene_id ASC").fetchall()
        live_tl = {str(r["scene_id"]): r for r in trows}
        live_tl_ids = set(live_tl.keys())
        live_sub: dict[str, int] = {}
        if db_ver >= 5:
            for sr in conn.execute("SELECT scene_id, revision FROM scene_subtitle_tracks ORDER BY scene_id ASC").fetchall():
                live_sub[str(sr["scene_id"])] = int(sr["revision"])
        live_sub_ids = set(live_sub.keys())
        live_aud: dict[str, int] = {}
        if db_ver >= 6:
            for ar in conn.execute("SELECT scene_id, revision FROM scene_audio_tracks ORDER BY scene_id ASC").fetchall():
                live_aud[str(ar["scene_id"])] = int(ar["revision"])
        live_aud_ids = set(live_aud.keys())
        tracked = conn.execute(
            "SELECT object_type, object_id, relative_path FROM json_snapshots WHERE object_type IN ('scene', 'scene_timeline', 'scene_subtitle', 'scene_audio')"
        ).fetchall()
        stale_tracked = [
            (str(t["object_type"]), str(t["object_id"]), str(t["relative_path"]))
            for t in tracked
            if (str(t["object_type"]) == OBJECT_TYPE_SCENE and str(t["object_id"]) not in live_scene_ids)
            or (str(t["object_type"]) == OBJECT_TYPE_SCENE_TIMELINE and str(t["object_id"]) not in live_tl_ids)
            or (str(t["object_type"]) == OBJECT_TYPE_SCENE_SUBTITLE and (db_ver < 5 or str(t["object_id"]) not in live_sub_ids))
            or (str(t["object_type"]) == OBJECT_TYPE_SCENE_AUDIO and (db_ver < 6 or str(t["object_id"]) not in live_aud_ids))
        ]

    warnings: list[ApiWarning] = []
    if stale_tracked:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                for otype, oid, _rel in stale_tracked:
                    tx.execute("DELETE FROM json_snapshots WHERE object_type=? AND object_id=?", (otype, oid))
        for _ot, _oid, rel in stale_tracked:
            move_file_to_quarantine(project_dir, rel)

    # 扫描 scenes/*.json：严格按 _snapshot.object_type 白名单处理，其他文件（含用户 JSON）绝不触碰
    sc_dir = project_dir / "scenes"
    if sc_dir.is_dir():
        for p in sorted(sc_dir.glob("*.json")):
            try:
                parsed = read_json_file(p)
                if not isinstance(parsed, dict):
                    continue
                hdr = parsed.get("_snapshot")
                if not isinstance(hdr, dict):
                    continue
                otype = hdr.get("object_type")
                oid = str(hdr.get("object_id") or "")
                rel = p.relative_to(project_dir).as_posix()
                if otype == OBJECT_TYPE_SCENE and oid and oid not in live_scene_ids:
                    move_file_to_quarantine(project_dir, rel)
                elif otype == OBJECT_TYPE_SCENE_TIMELINE and oid and oid not in live_tl_ids:
                    move_file_to_quarantine(project_dir, rel)
                elif otype == OBJECT_TYPE_SCENE_SUBTITLE and oid and oid not in live_sub_ids:
                    move_file_to_quarantine(project_dir, rel)
                elif otype == OBJECT_TYPE_SCENE_AUDIO and oid and (db_ver < 6 or oid not in live_aud_ids):
                    move_file_to_quarantine(project_dir, rel)
            except Exception:
                continue

    repaired = 0
    for r in srows:
        sid, rev = str(r["scene_id"]), int(r["revision"])
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            defn = read_scene_definition_conn(conn, sid)
            expected_sha = expected_scene_content_sha(defn)
            snap_row = conn.execute(
                "SELECT status, revision, content_sha256 FROM json_snapshots WHERE object_type='scene' AND object_id=?", (sid,)
            ).fetchone()
        consistent = _is_scene_file_consistent(project_dir, sid, rev, expected_sha)
        row_ok = (
            snap_row is not None
            and snap_row["status"] == "synced"
            and int(snap_row["revision"]) == rev
            and str(snap_row["content_sha256"]) == expected_sha
        )
        if not (consistent and row_ok):
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    upsert_scene_snapshot_row(
                        tx, scene_id=sid, revision=rev, content_sha=expected_sha, status="pending_export", now_str=_now_iso()
                    )
            warns = sync_scene_snapshot(project_dir, db_path, defn, busy_timeout_ms)
            if warns:
                warnings.extend(warns)
            else:
                repaired += 1

    for sid, r in live_tl.items():
        rev = int(r["revision"])
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            trow = conn.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (sid,)).fetchone()
            if trow is None:
                continue
            td = read_scene_timeline_row_dict(trow)
            tdata = SceneTimelineSnapshotData(scene_id=sid, duration_us=td["duration_us"], events=td["events"])
            expected_sha = expected_timeline_content_sha(tdata)
            snap_row = conn.execute(
                "SELECT status, revision, content_sha256 FROM json_snapshots WHERE object_type='scene_timeline' AND object_id=?",
                (sid,),
            ).fetchone()
        consistent = _is_timeline_file_consistent(project_dir, sid, rev, expected_sha)
        row_ok = (
            snap_row is not None
            and snap_row["status"] == "synced"
            and int(snap_row["revision"]) == rev
            and str(snap_row["content_sha256"]) == expected_sha
        )
        if not (consistent and row_ok):
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    upsert_timeline_snapshot_row(
                        tx, scene_id=sid, revision=rev, content_sha=expected_sha, status="pending_export", now_str=_now_iso()
                    )
            warns = sync_timeline_snapshot(
                project_dir, db_path, sid, tdata.duration_us, tdata.events, rev, busy_timeout_ms
            )
            if warns:
                warnings.extend(warns)
            else:
                repaired += 1


    for sid, srev in live_sub.items():
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            sub_cues = read_subtitle_cues_conn(conn, sid)
            expected_sha = expected_subtitle_content_sha(sid, sub_cues)
            snap_row = conn.execute(
                "SELECT status, revision, content_sha256 FROM json_snapshots WHERE object_type='scene_subtitle' AND object_id=?",
                (sid,),
            ).fetchone()
        consistent = _is_subtitle_file_consistent(project_dir, sid, srev, expected_sha)
        row_ok = (
            snap_row is not None
            and snap_row["status"] == "synced"
            and int(snap_row["revision"]) == srev
            and str(snap_row["content_sha256"]) == expected_sha
        )
        if not (consistent and row_ok):
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    upsert_subtitle_snapshot_row(
                        tx, scene_id=sid, revision=srev, content_sha=expected_sha, status="pending_export", now_str=_now_iso()
                    )
            warns = sync_subtitle_snapshot(project_dir, db_path, sid, sub_cues, srev, busy_timeout_ms)
            if warns:
                warnings.extend(warns)
            else:
                repaired += 1

    if db_ver >= 6 and live_aud:
        for sid in sorted(live_aud.keys()):
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                clips = read_audio_clips_conn(conn, sid)
                srow = conn.execute(
                    "SELECT revision, content_sha256, status FROM json_snapshots WHERE object_type='scene_audio' AND object_id=?",
                    (sid,),
                ).fetchone()
            rev = live_aud[sid]
            expected_sha = expected_audio_content_sha(sid, clips)
            need = (
                srow is None
                or int(srow["revision"]) != rev
                or str(srow["content_sha256"]) != expected_sha
                or str(srow["status"]) != "synced"
                or not _is_audio_file_consistent(project_dir, sid, rev, expected_sha)
            )
            if need:
                with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                    with immediate_transaction(conn) as tx:
                        upsert_audio_snapshot_row(
                            tx, scene_id=sid, revision=rev, content_sha=expected_sha, status="pending_export", now_str=_now_iso()
                        )
                w_list = sync_audio_snapshot(project_dir, db_path, sid, clips, rev, busy_timeout_ms=busy_timeout_ms)
                if w_list:
                    warnings.extend(w_list)
                else:
                    repaired += 1

    if repaired > 0:
        warnings.append(
            ApiWarning(
                code="SCENE_SNAPSHOT_REPAIRED",
                message=f"检测到 {repaired} 个场景、场景时间轴或字幕轨 JSON 快照缺失、过期或与数据库不一致，已根据 SQLite 事实数据自动重建",
                suggestion="JSON 仅为导出快照，请勿手工编辑 scenes/*.json 代替软件保存",
            )
        )
    return repaired, warnings
