"""阶段 5 音频素材导入/版本/元数据与场景音频轨服务（SQLite 唯一事实源，JSON 为导出快照）。

纪律：
- 音频文件只落项目 `assets/audio/`，经 `resolve_within_root` 沙箱约束，绝不物理删除用户文件；
- 纯 Python 标准库解析 WAV / 逐帧解析 MP3 头（无 librosa/pydub/ffmpeg 子进程），元数据 LRU 缓存不替代完整性哈希检查；
- 音频轨独立 `scene_audio_tracks.revision`，乐观锁 + command_id 幂等日志 + BEGIN IMMEDIATE 单事务多表写入；
- 删除被字幕/时间轴引用的音频片段默认拒绝（409 AUDIO_CLIP_IN_USE），显式解锚时在同一事务内转为绝对锚点并推进被改写轨的 revision。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import uuid
from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO

from pydantic import TypeAdapter

from app.core.atomic_io import content_sha256_hex, read_json_file
from app.core.audio_inspect import AudioInspection, duration_us_from_samples, inspect_audio_bytes, normalize_audio_extension
from app.core.audio_timeline import validate_audio_clips_pure
from app.core.errors import DomainError
from app.core.subtitle_eval import resolve_cue_bounds_us
from app.core.timeline_eval import resolve_event_bounds_us
from app.core.paths import resolve_within_root
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.repositories import asset_repo
from app.schemas.api import ApiWarning
from app.schemas.asset_library import AssetImportResult, AssetLibraryItem, ReplaceAssetVersionResult
from app.schemas.audio import (
    AudioClip,
    AudioMetaView,
    AudioTrackSnapshotStatusResponse,
    AudioTrackView,
    SaveAudioTrackRequest,
    SaveAudioTrackResult,
    audio_snapshot_relative_path,
)
from app.schemas.base import new_id
from app.schemas.subtitle import SubtitleCue, SubtitleTrackSnapshotData, subtitle_snapshot_relative_path
from app.schemas.time import AudioAnchor, MicrosecondSpan
from app.schemas.timeline import TimelineEventEntity
from app.schemas.scene import scene_timeline_snapshot_relative_path
from app.schemas.motion import SceneTimelineSnapshotData
from app.services import asset_service, scene_service, scene_snapshot_service as ssnap, subtitle_service
from app.services.motion_service import _check_prior_command, _insert_journal
from app.services.project_service import ProjectService

AUDIO_SUBDIR = "assets/audio"
MAX_AUDIO_UPLOAD_MB = 200
MIME_BY_AUDIO_EXT = {".wav": "audio/wav", ".mp3": "audio/mpeg"}
OP_SAVE_AUDIO_TRACK = "save_audio_track"

_META_CACHE_MAX = 64
# (asset_id, revision, buckets, version_sha256) -> AudioMetaView（不跳过 check_assets_integrity 独立流式哈希）
_META_CACHE: OrderedDict[tuple[str, int, int, str], AudioMetaView] = OrderedDict()
# (asset_id, revision, version_sha256) -> AudioInspection（用于轨道片段源采样数核验）
_INSPECT_CACHE: OrderedDict[tuple[str, int, str], AudioInspection] = OrderedDict()
_EVENTS_ADAPTER: TypeAdapter = TypeAdapter(list[TimelineEventEntity])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _root, db_path = service.require_open_paths()
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _ensure_v6(conn: sqlite3.Connection) -> None:
    if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 6:
        raise DomainError(
            "AUDIO_TRACK_SCHEMA_NOT_READY",
            "项目数据库尚未升级到音频轨表结构（0006）",
            category="conflict",
            source="audio_service",
        )


def sanitize_audio_filename(raw: str | None) -> tuple[str, str]:
    base = (raw or "").replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in base if ord(ch) >= 32 and ch not in '<>:"|?*').strip().rstrip(". ").strip()
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    if not cleaned or len(cleaned) > 180 or cleaned.upper().split(".")[0] in reserved:
        raise DomainError("AUDIO_FILENAME_INVALID", f"上传音频文件名无效或为系统保留名：{raw!r}", source="audio_service")
    ext = normalize_audio_extension(cleaned)
    return cleaned, ext


def _stage_audio_to_temp(file_obj: BinaryIO, incoming_dir: Path, max_bytes: int) -> tuple[Path, int, str]:
    incoming_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = incoming_dir / f"{uuid.uuid4().hex}.tmp"
    h = hashlib.sha256()
    total = 0
    try:
        with open(tmp_path, "wb") as out:
            while True:
                chunk = file_obj.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise DomainError(
                        "ASSET_FILE_TOO_LARGE",
                        f"音频文件大小超过上限 {max_bytes // (1024 * 1024)}MB，已中止上传并清理临时文件",
                        source="audio_service",
                        details={"max_bytes": max_bytes},
                    )
                out.write(chunk)
                h.update(chunk)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        asset_service._unlink_quietly(tmp_path)
        raise
    if total == 0:
        asset_service._unlink_quietly(tmp_path)
        raise DomainError("AUDIO_FILE_CORRUPT", "上传音频为空文件", source="audio_service")
    return tmp_path, total, h.hexdigest()


def _inspect_tmp_or_raise(tmp_path: Path, clean_name: str, buckets: int = 128) -> AudioInspection:
    try:
        data = tmp_path.read_bytes()
    except OSError as exc:
        raise DomainError("AUDIO_FILE_CORRUPT", f"读取上传音频失败：{exc}", source="audio_service") from exc
    return inspect_audio_bytes(data, clean_name, waveform_buckets=buckets)


def _clear_audio_caches_for_asset(asset_id: str) -> None:
    for cache in (_META_CACHE, _INSPECT_CACHE):
        for k in [k for k in cache.keys() if k[0] == asset_id]:
            cache.pop(k, None)


def _audio_inspection_for_version(root: Path, ver_row: sqlite3.Row) -> AudioInspection:
    aid = str(ver_row["asset_id"])
    arev = int(ver_row["asset_revision"])
    sha = str(ver_row["sha256"])
    rel = str(ver_row["relative_path"])
    abs_path = resolve_within_root(root, rel)
    cache_key = (aid, arev, sha)
    hit = _INSPECT_CACHE.get(cache_key)
    if hit is not None and abs_path.is_file():
        _INSPECT_CACHE.move_to_end(cache_key)
        return hit
    if not abs_path.is_file():
        raise DomainError(
            "AUDIO_FILE_CORRUPT",
            f"音频素材版本对应的物理文件缺失：{rel}",
            category="data_safety",
            source="audio_service",
            details={"relative_path": rel},
        )
    data = abs_path.read_bytes()
    info = inspect_audio_bytes(data, Path(rel).name, waveform_buckets=128)
    if content_sha256_hex_file(abs_path) != sha:
        raise DomainError(
            "AUDIO_FILE_CORRUPT",
            f"音频素材文件内容与登记 sha256 不一致：{rel}",
            category="data_safety",
            source="audio_service",
            details={"relative_path": rel},
        )
    _INSPECT_CACHE[cache_key] = info
    _INSPECT_CACHE.move_to_end(cache_key)
    while len(_INSPECT_CACHE) > _META_CACHE_MAX:
        _INSPECT_CACHE.popitem(last=False)
    return info


def content_sha256_hex_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def import_audio_upload(
    service: ProjectService,
    *,
    filename: str | None,
    file_obj: BinaryIO,
    tags: list[str] | None = None,
) -> AssetImportResult:
    clean_name, ext = sanitize_audio_filename(filename)
    max_bytes = MAX_AUDIO_UPLOAD_MB * 1024 * 1024
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(_open_conn(service)) as c0:
            _ensure_v6(c0)

        incoming_tmp: Path | None = None
        final_target: Path | None = None
        operation_id: str | None = None
        placed_new_file = False
        try:
            incoming_tmp, total, sha256 = _stage_audio_to_temp(file_obj, root / "cache" / ".incoming", max_bytes)
            info = _inspect_tmp_or_raise(incoming_tmp, clean_name, 128)

            with closing(asset_service.open_connection_for(db_path, service)) as conn:
                existing = asset_repo.find_asset_by_sha256(conn, sha256, "audio")
            if existing is not None:
                item = asset_service.get_library_asset(service, str(existing["asset_id"]))
                return AssetImportResult(
                    asset=item,
                    deduplicated=True,
                    message="相同内容的音频素材已存在于项目中，已直接复用，未重复写入文件",
                )

            now = _now_iso()
            asset_id = new_id("asset")
            rel_target = f"{AUDIO_SUBDIR}/{asset_id}_v1{ext}"
            target_abs = resolve_within_root(root, rel_target)
            target_abs.parent.mkdir(parents=True, exist_ok=True)
            if target_abs.exists():
                raise DomainError("FILE_TARGET_CONFLICT", f"目标音频素材文件路径意外冲突：{rel_target}", source="audio_service")
            final_target = target_abs

            operation_id = uuid.uuid4().hex
            with closing(asset_service.open_connection_for(db_path, service)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "INSERT INTO file_operation_journal (operation_id, status, target_relative_path, expected_sha256, asset_id, created_at, updated_at) "
                        "VALUES (?, 'pending', ?, ?, ?, ?, ?)",
                        (operation_id, rel_target, sha256, asset_id, now, now),
                    )
            if asset_service.stream_sha256(incoming_tmp) != sha256:
                raise DomainError("FILE_OPERATION_HASH_MISMATCH", "临时音频在上传过程中被外部修改，已中止", category="data_safety", source="audio_service")
            os.replace(incoming_tmp, target_abs)
            placed_new_file = True

            clean_tags = asset_service._dedup_tags(tags)
            display_name = Path(clean_name).stem[:200] or clean_name
            with closing(asset_service.open_connection_for(db_path, service)) as conn:
                if asset_service.stream_sha256(target_abs) != sha256:
                    raise DomainError("FILE_OPERATION_HASH_MISMATCH", "落位后音频文件哈希校验失败", category="data_safety", source="audio_service")
                with immediate_transaction(conn) as tx:
                    asset_repo.insert_asset_with_initial_version(
                        tx,
                        asset_id=asset_id,
                        asset_type="audio",
                        name=display_name,
                        sha256=sha256,
                        byte_size=total,
                        mime_type=info.mime_type,
                        source="user_import",
                        relative_path=rel_target,
                        original_filename=clean_name,
                        created_at=now,
                        width=None,
                        height=None,
                        contains_text=None,
                        tags=clean_tags,
                        duration_us=info.duration_us,
                        sample_rate=info.sample_rate,
                        channels=info.channels,
                    )
                    tx.execute(
                        "UPDATE file_operation_journal SET status='committed', asset_id=?, updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                        (asset_id, now, now, operation_id),
                    )
            placed_new_file = False
            item = asset_service.get_library_asset(service, asset_id)
            return AssetImportResult(asset=item, deduplicated=False, message="音频素材导入成功并已登记到项目素材库")
        finally:
            if incoming_tmp is not None:
                asset_service._unlink_quietly(incoming_tmp)
            if placed_new_file and final_target is not None:
                asset_service._unlink_quietly(final_target)
            if operation_id and placed_new_file:
                try:
                    with closing(asset_service.open_connection_for(db_path, service)) as conn:
                        with immediate_transaction(conn) as tx:
                            tx.execute("UPDATE file_operation_journal SET status='rolled_back', updated_at=? WHERE operation_id=?", (_now_iso(), operation_id))
                except Exception:
                    pass


def replace_audio_file(
    service: ProjectService,
    asset_id: str,
    *,
    filename: str | None,
    file_obj: BinaryIO,
    expected_asset_revision: int | None = None,
) -> ReplaceAssetVersionResult:
    clean_name, ext = sanitize_audio_filename(filename)
    max_bytes = MAX_AUDIO_UPLOAD_MB * 1024 * 1024
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(_open_conn(service)) as c0:
            _ensure_v6(c0)
            row0 = asset_repo.get_asset(c0, asset_id)
            if row0 is None:
                raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="audio_service")
            if row0["asset_type"] != "audio":
                raise DomainError(
                    "ASSET_TYPE_MISMATCH",
                    f"音频版本替换入口仅允许替换音频素材；当前素材类型为 {row0['asset_type']}",
                    category="conflict",
                    source="audio_service",
                )
            prev_rev = int(row0["current_revision"])
            if expected_asset_revision is not None and expected_asset_revision != prev_rev:
                raise DomainError(
                    "REVISION_CONFLICT",
                    f"音频素材版本已更新：期望 current_revision={expected_asset_revision}，实际 {prev_rev}",
                    category="conflict",
                    source="audio_service",
                    details={"current_asset_revision": prev_rev},
                )
            current_sha = str(row0["sha256"])

        incoming_tmp: Path | None = None
        final_target: Path | None = None
        operation_id: str | None = None
        placed_new_file = False
        try:
            incoming_tmp, total, sha256 = _stage_audio_to_temp(file_obj, root / "cache" / ".incoming", max_bytes)
            info = _inspect_tmp_or_raise(incoming_tmp, clean_name, 128)
            if sha256 == current_sha:
                item = asset_service.get_library_asset(service, asset_id)
                return ReplaceAssetVersionResult(
                    asset=item,
                    previous_revision=prev_rev,
                    new_revision=prev_rev,
                    reused_existing_version=True,
                    message="替换音频与当前最新版本内容完全相同（SHA-256 一致），未生成冗余新版本",
                )

            now = _now_iso()
            new_rev = prev_rev + 1
            rel_target = f"{AUDIO_SUBDIR}/{asset_id}_v{new_rev}{ext}"
            target_abs = resolve_within_root(root, rel_target)
            target_abs.parent.mkdir(parents=True, exist_ok=True)
            if target_abs.exists():
                raise DomainError("FILE_TARGET_CONFLICT", f"新版本音频目标路径已存在：{rel_target}", source="audio_service")
            final_target = target_abs

            operation_id = uuid.uuid4().hex
            with closing(asset_service.open_connection_for(db_path, service)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "INSERT INTO file_operation_journal (operation_id, status, target_relative_path, expected_sha256, asset_id, created_at, updated_at) "
                        "VALUES (?, 'pending', ?, ?, ?, ?, ?)",
                        (operation_id, rel_target, sha256, asset_id, now, now),
                    )
            if asset_service.stream_sha256(incoming_tmp) != sha256:
                raise DomainError("FILE_OPERATION_HASH_MISMATCH", "临时音频在替换过程中被外部修改，已中止", category="data_safety", source="audio_service")
            os.replace(incoming_tmp, target_abs)
            placed_new_file = True

            with closing(asset_service.open_connection_for(db_path, service)) as conn:
                if asset_service.stream_sha256(target_abs) != sha256:
                    raise DomainError("FILE_OPERATION_HASH_MISMATCH", "新版本音频落位后哈希校验失败", category="data_safety", source="audio_service")
                with immediate_transaction(conn) as tx:
                    locked = asset_repo.get_asset(tx, asset_id)
                    if locked is None or int(locked["current_revision"]) != prev_rev:
                        actual = int(locked["current_revision"]) if locked is not None else prev_rev
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"音频素材版本在替换期间被其他操作修改（当前 {actual}，预期 {prev_rev}），本次替换已整体回滚",
                            category="conflict",
                            source="audio_service",
                            details={"current_asset_revision": actual},
                        )
                    asset_repo.insert_asset_version(
                        tx,
                        asset_id=asset_id,
                        asset_revision=new_rev,
                        relative_path=rel_target,
                        sha256=sha256,
                        byte_size=total,
                        width=None,
                        height=None,
                        created_at=now,
                        duration_us=info.duration_us,
                        sample_rate=info.sample_rate,
                        channels=info.channels,
                    )
                    asset_repo.update_asset_head(
                        tx,
                        asset_id=asset_id,
                        current_revision=new_rev,
                        sha256=sha256,
                        byte_size=total,
                        mime_type=info.mime_type,
                        original_filename=clean_name,
                        updated_at=now,
                    )
                    tx.execute(
                        "UPDATE file_operation_journal SET status='committed', asset_id=?, updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                        (asset_id, now, now, operation_id),
                    )
            placed_new_file = False
            _clear_audio_caches_for_asset(asset_id)
            item = asset_service.get_library_asset(service, asset_id)
            return ReplaceAssetVersionResult(
                asset=item,
                previous_revision=prev_rev,
                new_revision=new_rev,
                reused_existing_version=False,
                message="音频素材新版本已生成并切换为当前版本，已钉住旧版本的片段继续使用旧版本",
            )
        finally:
            if incoming_tmp is not None:
                asset_service._unlink_quietly(incoming_tmp)
            if placed_new_file and final_target is not None:
                asset_service._unlink_quietly(final_target)
            if operation_id and placed_new_file:
                try:
                    with closing(asset_service.open_connection_for(db_path, service)) as conn:
                        with immediate_transaction(conn) as tx:
                            tx.execute("UPDATE file_operation_journal SET status='rolled_back', updated_at=? WHERE operation_id=?", (_now_iso(), operation_id))
                except Exception:
                    pass


def get_audio_meta(
    service: ProjectService,
    asset_id: str,
    *,
    asset_revision: int | None = None,
    waveform_buckets: int = 128,
) -> AudioMetaView:
    if waveform_buckets < 1 or waveform_buckets > 4096:
        raise DomainError("AUDIO_META_BUCKETS_INVALID", "波形桶数必须在 1..4096 之间", source="audio_service")
    root, _db_path = service.require_open_paths()
    with closing(_open_conn(service)) as conn:
        _ensure_v6(conn)
        asset_row = asset_repo.get_asset(conn, asset_id)
        if asset_row is None:
            raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="audio_service")
        if str(asset_row["asset_type"]) != "audio":
            raise DomainError("ASSET_TYPE_MISMATCH", f"素材 {asset_id} 不是音频类型", category="conflict", source="audio_service")
        rev = int(asset_row["current_revision"]) if asset_revision is None else int(asset_revision)
        ver_row = asset_repo.get_asset_version(conn, asset_id, rev)
        if ver_row is None:
            raise DomainError("ASSET_VERSION_NOT_FOUND", f"音频素材版本不存在：{asset_id}@v{rev}", category="not_found", source="audio_service")
        ver_sha = str(ver_row["sha256"])
        rel = str(ver_row["relative_path"])
        ver_rev = int(ver_row["asset_revision"])

    cache_key = (asset_id, ver_rev, int(waveform_buckets), ver_sha)
    abs_path = resolve_within_root(root, rel)
    # 元数据缓存只加速峰值计算；命中前仍校验物理文件存在且 sha256 一致，绝不掩盖文件篡改
    if abs_path.is_file() and asset_service.stream_sha256(abs_path) == ver_sha:
        cached = _META_CACHE.get(cache_key)
        if cached is not None:
            _META_CACHE.move_to_end(cache_key)
            return cached

    if not abs_path.is_file():
        raise DomainError(
            "AUDIO_FILE_CORRUPT",
            f"音频物理文件缺失：{rel}",
            category="data_safety",
            source="audio_service",
            details={"relative_path": rel},
        )
    data = abs_path.read_bytes()
    info = inspect_audio_bytes(data, Path(rel).name, waveform_buckets=waveform_buckets)
    peaks = info.waveform_peaks
    view = AudioMetaView(
        asset_id=asset_id,
        asset_revision=ver_rev,
        format=info.fmt,
        mime_type=info.mime_type,
        duration_us=info.duration_us,
        duration_num=info.duration_num,
        duration_den=info.duration_den,
        total_samples=info.total_samples,
        sample_rate=info.sample_rate,
        channels=info.channels,
        bit_rate=info.bit_rate,
        waveform_peaks=peaks,
        waveform_source="backend_pcm" if info.fmt == "wav" else "browser_decode",
    )
    _META_CACHE[cache_key] = view
    _META_CACHE.move_to_end(cache_key)
    while len(_META_CACHE) > _META_CACHE_MAX:
        _META_CACHE.popitem(last=False)
    return view


# ---- 场景音频轨 ----


def get_audio_track(service: ProjectService, scene_id: str) -> AudioTrackView:
    with service.operation_lock, closing(_open_conn(service)) as conn:
        _ensure_v6(conn)
        scene_service._get_defn_or_404(conn, scene_id)
        return ssnap.read_audio_track_view_conn(conn, scene_id)


def _ceil_fraction(fr: Fraction) -> int:
    return (fr.numerator + fr.denominator - 1) // fr.denominator


def _unanchor_subtitle_cues_conn(
    tx: sqlite3.Connection,
    scene_id: str,
    removed_ids: set[str],
    db_anchor_map: dict[str, int],
    fps_num: int,
    fps_den: int,
    now_str: str,
) -> tuple[bool, list[SubtitleCue] | None]:
    all_cues = ssnap.read_subtitle_cues_conn(tx, scene_id)
    affected = [
        c for c in all_cues
        if c.anchor.anchor_mode == "audio_relative" and (c.anchor.audio_clip_instance_id or "") in removed_ids
    ]
    if not affected:
        return False, None
    out: list[SubtitleCue] = []
    for c in all_cues:
        if c.anchor.anchor_mode == "audio_relative" and (c.anchor.audio_clip_instance_id or "") in removed_ids:
            s_f, e_f = resolve_cue_bounds_us(c, fps_num, fps_den, db_anchor_map)
            s_us = math.floor(s_f)
            e_us = _ceil_fraction(e_f)
            new_c = c.model_copy(
                update={
                    "span": MicrosecondSpan(mode="microsecond", start_us=s_us, duration_us=max(1, e_us - s_us)),
                    "anchor": AudioAnchor(anchor_mode="absolute", audio_clip_instance_id=None, offset_us=0),
                }
            )
            out.append(new_c)
        else:
            out.append(c)
    tx.execute("DELETE FROM subtitle_cues WHERE scene_id=?", (scene_id,))
    for c in out:
        ssnap.insert_subtitle_cue_row(tx, c, now_str)
    row = tx.execute("SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)).fetchone()
    if row is not None:
        next_rev = int(row["revision"]) + 1
        tx.execute("UPDATE scene_subtitle_tracks SET revision=?, updated_at=? WHERE scene_id=?", (next_rev, now_str, scene_id))
        ssnap.upsert_subtitle_snapshot_row(
            tx, scene_id=scene_id, revision=next_rev,
            content_sha=ssnap.expected_subtitle_content_sha(scene_id, out),
            status="pending_export", now_str=now_str,
        )
    return True, out


def _unanchor_timeline_events_conn(
    tx: sqlite3.Connection,
    scene_id: str,
    removed_ids: set[str],
    db_anchor_map: dict[str, int],
    fps_num: int,
    fps_den: int,
    now_str: str,
) -> tuple[bool, tuple[int, list[TimelineEventEntity], int] | None]:
    trow = tx.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
    if trow is None:
        return False, None
    dur_us = int(trow["duration_us"])
    old_rev = int(trow["revision"])
    events = _EVENTS_ADAPTER.validate_python(json.loads(str(trow["events_json"])))
    out: list[TimelineEventEntity] = []
    changed = False
    for ev in events:
        anc = getattr(ev, "anchor", None)
        if anc is not None and anc.anchor_mode == "audio_relative" and (anc.audio_clip_instance_id or "") in removed_ids:
            s_f, e_f = resolve_event_bounds_us(ev, fps_num, fps_den, db_anchor_map)
            s_us = math.floor(s_f)
            e_us = _ceil_fraction(e_f)
            new_ev = ev.model_copy(
                update={
                    "span": MicrosecondSpan(mode="microsecond", start_us=s_us, duration_us=max(1, e_us - s_us)),
                    "anchor": AudioAnchor(anchor_mode="absolute", audio_clip_instance_id=None, offset_us=0),
                }
            )
            out.append(new_ev)
            changed = True
        else:
            out.append(ev)
    if not changed:
        return False, None
    next_rev = old_rev + 1
    canon = sorted(out, key=lambda e: e.id)
    ev_json = json.dumps([ev.model_dump(mode="json") for ev in canon], ensure_ascii=False)
    tx.execute(
        "UPDATE scene_timelines SET events_json=?, revision=?, updated_at=? WHERE scene_id=?",
        (ev_json, next_rev, now_str, scene_id),
    )
    tl_data = SceneTimelineSnapshotData(scene_id=scene_id, duration_us=dur_us, events=canon)
    ssnap.upsert_timeline_snapshot_row(
        tx, scene_id=scene_id, revision=next_rev,
        content_sha=ssnap.expected_timeline_content_sha(tl_data),
        status="pending_export", now_str=now_str,
    )
    return True, (dur_us, canon, next_rev)


def save_audio_track(service: ProjectService, scene_id: str, req: SaveAudioTrackRequest) -> SaveAudioTrackResult:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    root, db_path = service.require_open_paths()
    timeout_ms = service._config.sqlite_busy_timeout_ms

    fingerprint_payload = {
        "scene_id": scene_id,
        "op": OP_SAVE_AUDIO_TRACK,
        "base_revision": req.base_revision,
        "on_remove_anchor": req.on_remove_anchor,
        "clips": [
            {k: v for k, v in c.model_dump(mode="json").items() if k != "duration_us"}
            for c in req.clips
        ],
    }
    fingerprint = content_sha256_hex(fingerprint_payload)

    with service.operation_lock:
        is_replay = False
        base_result: SaveAudioTrackResult | None = None
        sub_sync_info: tuple[list[SubtitleCue], int] | None = None
        tl_sync_info: tuple[int, list[TimelineEventEntity], int] | None = None

        with closing(_open_conn(service)) as conn:
            with immediate_transaction(conn) as tx:
                _ensure_v6(tx)
                scene_defn = scene_service._get_defn_or_404(tx, scene_id)

                prior_json = _check_prior_command(tx, req.command_id, OP_SAVE_AUDIO_TRACK, fingerprint)
                if prior_json is not None:
                    is_replay = True
                    base_result = SaveAudioTrackResult.model_validate_json(prior_json)
                else:
                    trow = tx.execute("SELECT revision FROM scene_audio_tracks WHERE scene_id=?", (scene_id,)).fetchone()
                    current_rev = int(trow["revision"]) if trow is not None else 0
                    if req.base_revision != current_rev:
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"音频轨保存被拒绝：当前 revision={current_rev}，请求 base_revision={req.base_revision}",
                            category="conflict",
                            source="audio_service",
                            suggestion="请重新读取最新音频轨，确认合并后再保存",
                            details={"scene_id": scene_id, "base_revision": req.base_revision, "current_revision": current_rev},
                        )

                    now_str = _now_iso()
                    old_clips = ssnap.read_audio_clips_conn(tx, scene_id)
                    old_ids = {c.clip_instance_id for c in old_clips}
                    db_anchor_map_before = {c.clip_instance_id: int(c.start_us) for c in old_clips}

                    totals_map: dict[tuple[str, int], int] = {}
                    rates_map: dict[tuple[str, int], int] = {}
                    clips: list[AudioClip] = []
                    seen_cids: set[str] = set()
                    for item in req.clips:
                        cid = item.clip_instance_id or new_id("acl")
                        if cid in seen_cids:
                            raise DomainError(
                                "AUDIO_CLIP_RANGE_INVALID",
                                f"音频片段实例 ID 重复：{cid}",
                                source="audio_service",
                                details={"clip_instance_id": cid},
                            )
                        seen_cids.add(cid)
                        ver = asset_repo.get_asset_version(tx, item.asset_id, item.asset_revision)
                        if ver is None:
                            arow = asset_repo.get_asset(tx, item.asset_id)
                            code = "ASSET_NOT_FOUND" if arow is None else "ASSET_VERSION_NOT_FOUND"
                            raise DomainError(code, f"音频片段引用的素材或版本不存在：{item.asset_id}@{item.asset_revision}", category="not_found", source="audio_service")
                        arow = asset_repo.get_asset(tx, item.asset_id)
                        if str(arow["asset_type"]) != "audio":
                            raise DomainError(
                                "ASSET_TYPE_MISMATCH",
                                f"音频轨片段只能引用 audio 类型素材（当前 {arow['asset_type']}：{item.asset_id}）",
                                category="conflict",
                                source="audio_service",
                                details={"asset_id": item.asset_id, "asset_type": str(arow["asset_type"])},
                            )
                        info = _audio_inspection_for_version(root, ver)
                        key = (item.asset_id, int(item.asset_revision))
                        totals_map[key] = int(info.total_samples)
                        rates_map[key] = int(info.sample_rate)
                        derived_us = duration_us_from_samples(int(item.sample_count), int(item.sample_rate))[0]
                        clips.append(
                            AudioClip(
                                clip_instance_id=cid,
                                scene_id=scene_id,
                                asset_id=item.asset_id,
                                asset_revision=int(item.asset_revision),
                                track_lane=int(item.track_lane),
                                start_us=int(item.start_us),
                                duration_us=int(derived_us),
                                source_offset_sample=int(item.source_offset_sample),
                                sample_rate=int(item.sample_rate),
                                sample_count=int(item.sample_count),
                                volume=float(item.volume),
                                muted=bool(item.muted),
                                label=str(item.label),
                            )
                        )

                    canon_clips = validate_audio_clips_pure(clips, totals_map, rates_map)
                    new_ids = {c.clip_instance_id for c in canon_clips}
                    removed_ids = old_ids - new_ids

                    if removed_ids:
                        cue_refs = [
                            c.cue_id for c in ssnap.read_subtitle_cues_conn(tx, scene_id)
                            if c.anchor.anchor_mode == "audio_relative" and (c.anchor.audio_clip_instance_id or "") in removed_ids
                        ]
                        tl_ev_refs: list[str] = []
                        trow = tx.execute("SELECT events_json FROM scene_timelines WHERE scene_id=?", (scene_id,)).fetchone()
                        if trow is not None:
                            for ev in _EVENTS_ADAPTER.validate_python(json.loads(str(trow["events_json"]))):
                                anc = getattr(ev, "anchor", None)
                                if anc is not None and anc.anchor_mode == "audio_relative" and (anc.audio_clip_instance_id or "") in removed_ids:
                                    tl_ev_refs.append(ev.id)
                        cue_refs.sort()
                        tl_ev_refs.sort()
                        if cue_refs or tl_ev_refs:
                            if req.on_remove_anchor == "reject":
                                raise DomainError(
                                    "AUDIO_CLIP_IN_USE",
                                    f"音频片段仍被 {len(cue_refs)} 条字幕与 {len(tl_ev_refs)} 条时间轴事件引用，禁止移除",
                                    category="conflict",
                                    source="audio_service",
                                    suggestion="先解除引用，或显式选择「解锚转为绝对时间后移除」",
                                    details={
                                        "removed_clip_ids": sorted(removed_ids),
                                        "subtitle_cue_ids": cue_refs,
                                        "timeline_event_ids": tl_ev_refs,
                                    },
                                )
                            sub_changed, out_cues = _unanchor_subtitle_cues_conn(
                                tx, scene_id, removed_ids, db_anchor_map_before, fps_num, fps_den, now_str
                            )
                            if sub_changed and out_cues is not None:
                                sub_sync_info = (out_cues, int(tx.execute("SELECT revision FROM scene_subtitle_tracks WHERE scene_id=?", (scene_id,)).fetchone()["revision"]))
                            tl_changed, tl_info = _unanchor_timeline_events_conn(
                                tx, scene_id, removed_ids, db_anchor_map_before, fps_num, fps_den, now_str
                            )
                            if tl_changed and tl_info is not None:
                                tl_sync_info = tl_info

                    for old_cid in old_ids:
                        tx.execute(
                            "DELETE FROM asset_references WHERE source_type='timeline_audio' AND source_id=?",
                            (old_cid,),
                        )
                    for c in canon_clips:
                        tx.execute(
                            "INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                            "VALUES ('timeline_audio', ?, ?, ?, 'audio_clip', ?)",
                            (c.clip_instance_id, c.asset_id, c.asset_revision, now_str),
                        )

                    tx.execute("DELETE FROM scene_audio_clips WHERE scene_id=?", (scene_id,))
                    for c in canon_clips:
                        ssnap.insert_audio_clip_row(tx, c)
                    next_rev = current_rev + 1
                    arow = tx.execute("SELECT 1 FROM scene_audio_tracks WHERE scene_id=?", (scene_id,)).fetchone()
                    if arow is None:
                        tx.execute(
                            "INSERT INTO scene_audio_tracks (scene_id, revision, updated_at) VALUES (?, ?, ?)",
                            (scene_id, next_rev, now_str),
                        )
                    else:
                        tx.execute(
                            "UPDATE scene_audio_tracks SET revision=?, updated_at=? WHERE scene_id=?",
                            (next_rev, now_str, scene_id),
                        )
                    expected_sha = ssnap.expected_audio_content_sha(scene_id, canon_clips)
                    ssnap.upsert_audio_snapshot_row(
                        tx, scene_id=scene_id, revision=next_rev, content_sha=expected_sha, status="pending_export", now_str=now_str
                    )
                    view = ssnap.read_audio_track_view_conn(tx, scene_id)
                    base_result = SaveAudioTrackResult(
                        committed=True, snapshot_synced=False, idempotent_replay=False,
                        revision=next_rev, track=view, warnings=[],
                    )
                    _insert_journal(tx, req.command_id, OP_SAVE_AUDIO_TRACK, fingerprint, base_result.model_dump_json(), next_rev, now_str)

        assert base_result is not None
        with closing(_open_conn(service)) as conn:
            live_track = ssnap.read_audio_track_view_conn(conn, scene_id)
        sync_clips = live_track.clips if is_replay else base_result.track.clips
        sync_rev = live_track.revision if is_replay else base_result.revision
        warns = list(ssnap.sync_audio_snapshot(root, db_path, scene_id, sync_clips, sync_rev, timeout_ms))
        audio_synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in warns)
        if sub_sync_info is not None:
            sub_cues, sub_rev = sub_sync_info
            sub_warns = ssnap.sync_subtitle_snapshot(root, db_path, scene_id, sub_cues, sub_rev, timeout_ms)
            warns.extend(sub_warns)
        if tl_sync_info is not None:
            dur_us, evs, tl_rev = tl_sync_info
            warns.extend(ssnap.sync_timeline_snapshot(root, db_path, scene_id, dur_us, evs, tl_rev, timeout_ms))
        out = base_result.model_copy(
            update={
                "snapshot_synced": audio_synced,
                "idempotent_replay": is_replay,
                "track": live_track.model_copy(update={"idempotent_replay": is_replay}),
                "warnings": warns,
            }
        )
        return out


def get_audio_snapshot_status(service: ProjectService, scene_id: str) -> AudioTrackSnapshotStatusResponse:
    root, _db_path = service.require_open_paths()
    rel_path = audio_snapshot_relative_path(scene_id)
    file_rev: int | None = None
    try:
        raw = read_json_file(root / rel_path)
        hdr = raw.get("_snapshot") if isinstance(raw, dict) else None
        if isinstance(hdr, dict) and hdr.get("revision") is not None:
            file_rev = int(hdr["revision"])
    except Exception:
        file_rev = None
    with closing(_open_conn(service)) as conn:
        _ensure_v6(conn)
        scene_service._get_defn_or_404(conn, scene_id)
        trow = conn.execute("SELECT revision FROM scene_audio_tracks WHERE scene_id=?", (scene_id,)).fetchone()
        db_rev = int(trow["revision"]) if trow is not None else 0
        srow = conn.execute(
            "SELECT revision, status, content_sha256, last_error FROM json_snapshots WHERE object_type='scene_audio' AND object_id=?",
            (scene_id,),
        ).fetchone()
    if srow is None:
        return AudioTrackSnapshotStatusResponse(
            scene_id=scene_id, relative_path=rel_path, db_revision=db_rev,
            snapshot_revision=None, file_revision=file_rev, status="pending_export" if trow is not None else "synced",
        )
    return AudioTrackSnapshotStatusResponse(
        scene_id=scene_id,
        relative_path=rel_path,
        db_revision=db_rev,
        snapshot_revision=int(srow["revision"]),
        file_revision=file_rev,
        status=str(srow["status"]),
        content_sha256=str(srow["content_sha256"]) if srow["content_sha256"] is not None else None,
        last_error=str(srow["last_error"]) if srow["last_error"] is not None else None,
    )


def retry_audio_snapshot(service: ProjectService, scene_id: str) -> AudioTrackSnapshotStatusResponse:
    root, db_path = service.require_open_paths()
    timeout_ms = service._config.sqlite_busy_timeout_ms
    with service.operation_lock:
        with closing(_open_conn(service)) as conn:
            _ensure_v6(conn)
            scene_service._get_defn_or_404(conn, scene_id)
            track = ssnap.read_audio_track_view_conn(conn, scene_id)
        if not track.exists:
            raise DomainError("AUDIO_TRACK_NOT_FOUND", f"场景 {scene_id} 音频轨尚不存在，无法重试快照", category="not_found", source="audio_service")
        with closing(_open_conn(service)) as conn:
            with immediate_transaction(conn) as tx:
                ssnap.upsert_audio_snapshot_row(
                    tx, scene_id=scene_id, revision=track.revision,
                    content_sha=ssnap.expected_audio_content_sha(scene_id, track.clips),
                    status="pending_export", now_str=_now_iso(),
                )
        ssnap.sync_audio_snapshot(root, db_path, scene_id, track.clips, track.revision, timeout_ms)
    return get_audio_snapshot_status(service, scene_id)
