"""阶段 7 导出任务执行器：整片帧管道编码 + 纯 Python 混音 AAC 混流 + 取消/回退/核验/历史账本。

线程与事务纪律：
- 启动导出前在请求线程完成预检与 pending 任务落库，后台 daemon 线程独立执行；
- 后台渲染只在开始短读一次项目只读快照（场景定义、时间轴事件、字幕、角色与部件、资产路径），
  随后渲染循环完全不访问项目 SQLite（不持 service.operation_lock，不阻塞 UI 编辑）；
- 每次编码尝试只把进度（encoded_frames / selected_encoder / attempts）节流写回 export_jobs 表；
- 成功先写同目录 .part.mp4 临时文件，全片解码自检与 MP4 box 核验通过后再原子 os.replace 到目标路径；
- 取消或失败清理 .part 文件与临时混音 WAV，绝不破坏已存在的目标旧文件。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.errors import DomainError
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.renderers.frame_renderer import FrameRasterizer
from app.renderers.scene_ir import compile_scene_ir
from app.schemas.video_export import (
    ExportAttemptRecord,
    ExportJobListResponse,
    ExportJobView,
    ExportOptions,
    ExportSourceFingerprint,
    ExportVerifyResult,
    SceneRevisionEntry,
)
from app.services import asset_service
from app.services import scene_service as scene_svc
from app.services import scene_snapshot_service as ssnap
from app.services import text_render_service as trs
from app.services.audio_mixdown_service import (
    MixClipSpec,
    decode_audio_file,
    mix_clips_to_s16le,
    write_s16le_wav,
)
from app.services.ffmpeg_runtime import probe_ffmpeg, resolve_ffmpeg_path
from app.services.export_preflight import normalized_filename, run_export_preflight
from app.services.mp4_inspect import parse_mp4, sha256_file, verify_export_file
from app.services.storyboard_service import (
    compute_master_frame_time_us,
    compute_shot_plans,
    get_storyboard,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


@dataclass
class _ActiveExport:
    export_id: str
    cancel_event: threading.Event
    thread: threading.Thread | None = None
    proc: subprocess.Popen | None = None


_REGISTRY_LOCK = threading.RLock()
_ACTIVE: dict[str, _ActiveExport] = {}


def _connect_rw(db_path: Path, timeout_ms: int = 10000) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=timeout_ms / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _connect_ro(db_path: Path, timeout_ms: int = 10000) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=timeout_ms / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
    return conn


def _ensure_v7_db(db_path: Path, timeout_ms: int = 10000) -> None:
    with closing(_connect_ro(db_path, timeout_ms)) as conn:
        ver = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
    if ver < 7:
        raise DomainError("DB_VERSION_UNSUPPORTED", "导出功能要求项目数据库版本 v7，请先迁移项目", source="export_runner")


def _row_to_job(row: sqlite3.Row) -> ExportJobView:
    return ExportJobView(
        export_id=str(row["export_id"]),
        status=str(row["status"]),  # type: ignore[arg-type]
        output_path=str(row["output_path"]),
        output_dir=str(row["output_dir"]),
        filename=str(row["filename"]),
        file_sha256=str(row["file_sha256"]) if row["file_sha256"] else None,
        file_size_bytes=int(row["file_size_bytes"]) if row["file_size_bytes"] is not None else None,
        selected_encoder=str(row["selected_encoder"]) if row["selected_encoder"] else None,
        used_fallback=bool(row["used_fallback"]),
        decision_reason=str(row["decision_reason"] or ""),
        requested_options=ExportOptions.model_validate(json.loads(str(row["requested_options_json"]))),
        source_fingerprint=ExportSourceFingerprint.model_validate(json.loads(str(row["source_fingerprint_json"]))),
        total_frames=int(row["total_frames"] or 0),
        encoded_frames=int(row["encoded_frames"] or 0),
        video_duration_us=int(row["video_duration_us"] or 0),
        audio_duration_us=int(row["audio_duration_us"] or 0),
        container_duration_us=int(row["container_duration_us"] or 0),
        error_code=str(row["error_code"]) if row["error_code"] else None,
        error_message=str(row["error_message"] or ""),
        attempts=[ExportAttemptRecord.model_validate(x) for x in json.loads(str(row["attempts_json"] or "[]"))],
        created_at=_parse_dt(row["created_at"]),  # type: ignore[arg-type]
        started_at=_parse_dt(row["started_at"]),
        finished_at=_parse_dt(row["finished_at"]),
    )


def get_export_job(service, export_id: str) -> ExportJobView:
    root, db_path = service.require_open_paths()
    _ensure_v7_db(db_path, service._config.sqlite_busy_timeout_ms)
    with closing(_connect_ro(db_path, service._config.sqlite_busy_timeout_ms)) as conn:
        row = conn.execute("SELECT * FROM export_jobs WHERE export_id=?", (export_id,)).fetchone()
    if row is None:
        raise DomainError("EXPORT_JOB_NOT_FOUND", f"导出任务不存在：{export_id}", category="not_found", source="export_runner")
    return _row_to_job(row)


def recover_interrupted_jobs(service) -> int:
    """把上次进程退出遗留的非活跃 pending/running 任务标记为失败（不碰本进程活跃任务）。"""
    _root, db_path = service.require_open_paths()
    _ensure_v7_db(db_path, service._config.sqlite_busy_timeout_ms)
    with _REGISTRY_LOCK:
        alive = set(_ACTIVE.keys())
    with closing(_connect_rw(db_path, service._config.sqlite_busy_timeout_ms)) as conn:
        rows = conn.execute("SELECT export_id FROM export_jobs WHERE status IN ('pending', 'running')").fetchall()
        stale = [str(r["export_id"]) for r in rows if str(r["export_id"]) not in alive]
        for eid in stale:
            conn.execute(
                "UPDATE export_jobs SET status='failed', error_code='EXPORT_JOB_INTERRUPTED', "
                "error_message='导出进程上次运行中断，任务已安全标记为失败，可重新发起导出', finished_at=? WHERE export_id=?",
                (_utc_now_iso(), eid),
            )
        conn.commit()
    return len(stale)


def list_export_jobs(
    service,
    *,
    limit: int = 50,
    offset: int = 0,
    status_filter: str | None = None,
    recover_stale: bool = True,
) -> ExportJobListResponse:
    if recover_stale:
        try:
            recover_interrupted_jobs(service)
        except DomainError:
            pass
    _root, db_path = service.require_open_paths()
    _ensure_v7_db(db_path, service._config.sqlite_busy_timeout_ms)
    lim = max(1, min(200, int(limit)))
    off = max(0, int(offset))
    where = "WHERE status=?" if status_filter else ""
    params: tuple = (status_filter, lim, off) if status_filter else (lim, off)
    count_params: tuple = (status_filter,) if status_filter else ()
    with closing(_connect_ro(db_path, service._config.sqlite_busy_timeout_ms)) as conn:
        total = int(conn.execute(f"SELECT COUNT(*) FROM export_jobs {where}", count_params).fetchone()[0])
        rows = conn.execute(
            f"SELECT * FROM export_jobs {where} ORDER BY created_at DESC, export_id DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
    return ExportJobListResponse(items=[_row_to_job(r) for r in rows], total=total)


def has_running_export_for_project(service) -> bool:
    root_str = str(service.require_open_paths()[0].resolve())
    with _REGISTRY_LOCK:
        for active in _ACTIVE.values():
            if active.thread is not None and active.thread.is_alive():
                # 同一进程内任务与项目根绑定由 _JOB_PROJECT_ROOTS 记录
                if _JOB_PROJECT_ROOTS.get(active.export_id) == root_str:
                    return True
    return False


_JOB_PROJECT_ROOTS: dict[str, str] = {}


def cancel_export(service, export_id: str) -> ExportJobView:
    get_export_job(service, export_id)  # 不存在则 404
    with _REGISTRY_LOCK:
        active = _ACTIVE.get(export_id)
        proc: subprocess.Popen | None = None
        if active is not None:
            active.cancel_event.set()
            proc = active.proc
    if active is None or active.thread is None or not active.thread.is_alive():
        raise DomainError(
            "EXPORT_NOT_RUNNING",
            f"导出任务 {export_id} 当前不在运行中（可能已完成、失败或已取消）",
            category="conflict",
            source="export_runner",
        )
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
    return get_export_job(service, export_id)


def build_video_encoder_args(encoder: str, crf: int) -> list[str]:
    """与真实 1 帧自检一致的 yuv420p 像素格式约束下构造编码参数。"""
    crf = max(0, min(51, int(crf)))
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-cq", str(min(crf, 51)), "-pix_fmt", "yuv420p"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", str(crf), "-pix_fmt", "yuv420p"]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-rc", "cqp", "-qp_i", str(min(crf, 51)), "-qp_p", str(min(crf, 51)), "-pix_fmt", "yuv420p"]
    raise ValueError(f"未知视频编码器：{encoder}")


def build_ffmpeg_export_command(
    *,
    ffmpeg_path: str,
    width: int,
    height: int,
    fps_num: int,
    fps_den: int,
    total_frames: int,
    encoder: str,
    crf: int,
    audio_wav_path: str | None,
    sample_rate: int,
    part_output_path: str,
) -> list[str]:
    fps_str = f"{int(fps_num)}/{int(fps_den)}"
    cmd = [
        str(ffmpeg_path),
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-nostdin",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{int(width)}x{int(height)}",
        "-framerate",
        fps_str,
        "-i",
        "pipe:0",
    ]
    if audio_wav_path:
        cmd += ["-i", str(audio_wav_path)]
    cmd += build_video_encoder_args(encoder, crf)
    cmd += [
        "-frames:v",
        str(int(total_frames)),
        "-r",
        fps_str,
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
    ]
    if audio_wav_path:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", str(int(sample_rate))]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(part_output_path)]
    return cmd


@dataclass
class _SceneBundle:
    scene_id: str
    defn: Any
    events: list[Any]
    chars: dict[str, Any]
    maps: dict[str, list[Any]]
    cues: list[Any]
    audio_map: dict[str, int]
    audio_clips: list[Any]
    audio_track_revision: int
    subtitle_managed_ids: set[str]


def _load_bundles(db_path: Path, timeout_ms: int, scene_ids: list[str]) -> dict[str, _SceneBundle]:
    out: dict[str, _SceneBundle] = {}
    with closing(_connect_ro(db_path, timeout_ms)) as conn:
        for sid in scene_ids:
            defn = ssnap.read_scene_definition_conn(conn, sid)
            trow = conn.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (sid,)).fetchone()
            tl_d = ssnap.read_scene_timeline_row_dict(trow) if trow is not None else {"events": []}
            arow = conn.execute("SELECT revision FROM scene_audio_tracks WHERE scene_id=?", (sid,)).fetchone()
            cues = ssnap.read_subtitle_cues_conn(conn, sid)
            chars, maps = scene_svc.load_characters_and_expression_maps(conn, defn.nodes)
            out[sid] = _SceneBundle(
                scene_id=sid,
                defn=defn,
                events=list(tl_d["events"]),
                chars=chars,
                maps=maps,
                cues=cues,
                audio_map=ssnap.read_audio_anchor_map_conn(conn, sid),
                audio_clips=ssnap.read_audio_clips_conn(conn, sid),
                audio_track_revision=int(arow["revision"]) if arow is not None else 0,
                subtitle_managed_ids={str(c.text_node_id) for c in cues},
            )
    return out


def _prepare_mixdown(
    *,
    service,
    bundles: dict[str, _SceneBundle],
    shots: list,
    plans: list,
    total_duration_us: int,
    total_frames: int,
    fps_num: int,
    fps_den: int,
    sample_rate: int,
    channels: int,
    ffmpeg_path: Path,
    temp_dir: Path,
    should_cancel,
) -> str | None:
    """按分镜裁剪区间把各场景音频映射到整片时间轴，纯 Python 混音后写临时 WAV。"""
    pcm_cache: dict[tuple[str, int], Any] = {}
    mix_specs: list[MixClipSpec] = []
    for shot, plan in zip(shots, plans):
        b = bundles[shot.scene_id]
        for clip in b.audio_clips:
            if clip.muted or clip.volume <= 0:
                continue
            # 音频片段在镜头局部时间轴的位置，相对裁剪起点 trim_start_us 映射
            rel_us = int(clip.start_us) - int(shot.trim_start_us)
            extra_offset_us = max(0, -rel_us)
            in_shot_start_us = max(0, rel_us)
            in_shot_end_us = min(int(shot.duration_us), rel_us + int(clip.duration_us))
            eff_dur_us = in_shot_end_us - in_shot_start_us
            if eff_dur_us <= 0:
                continue
            key = (str(clip.asset_id), int(clip.asset_revision))
            if key not in pcm_cache:
                p, _sha, _mime, _sz = asset_service.get_asset_version_content(service, key[0], key[1])
                pcm_cache[key] = decode_audio_file(Path(p), ffmpeg_path=ffmpeg_path)
            pcm = pcm_cache[key]
            extra_src_samples = int(round(extra_offset_us * int(clip.sample_rate) / 1_000_000))
            want_src_samples = int(round(eff_dur_us * int(clip.sample_rate) / 1_000_000))
            global_clip_start_us = int(plan.global_start_us) + in_shot_start_us
            cs, ce = global_clip_start_us, global_clip_start_us + eff_dur_us
            gs, ge = int(plan.global_start_us), int(plan.global_end_us)
            # 镜头淡入淡出与片段区间求交集，折算为片段自身起止淡入淡出长度
            fi_overlap = max(0, min(ce, gs + int(shot.fade_in_us)) - max(cs, gs))
            fo_overlap = max(0, min(ce, ge) - max(cs, ge - int(shot.fade_out_us)))
            mix_specs.append(
                MixClipSpec(
                    pcm=pcm,
                    start_us=global_clip_start_us,
                    duration_us=eff_dur_us,
                    source_offset_sample=int(clip.source_offset_sample) + extra_src_samples,
                    sample_count=want_src_samples,
                    volume=float(clip.volume),
                    muted=bool(clip.muted),
                    fade_in_us=fi_overlap,
                    fade_out_us=fo_overlap,
                )
            )
            if should_cancel():
                return None

    # 音频缓冲长度对齐视频末帧结束时刻与镜头总长较大者（确保片尾不截断，AAC priming 由容器层处理）
    video_span_us = int(round(total_frames * fps_den * 1_000_000 / fps_num))
    audio_buf_us = max(int(total_duration_us), video_span_us)
    pcm_bytes, audio_dur_us = mix_clips_to_s16le(
        mix_specs,
        target_sample_rate=int(sample_rate),
        target_channels=int(channels),
        total_duration_us=audio_buf_us,
    )
    if should_cancel():
        return None
    wav_path = temp_dir / "mixdown.wav"
    write_s16le_wav(wav_path, pcm_bytes, int(sample_rate), int(channels))
    return str(wav_path)


def _update_job_db(db_path: Path, timeout_ms: int, export_id: str, fields: dict[str, Any]) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [export_id]
    with closing(_connect_rw(db_path, timeout_ms)) as conn:
        conn.execute(f"UPDATE export_jobs SET {cols} WHERE export_id=?", vals)
        conn.commit()


def _terminate_proc(proc: subprocess.Popen | None, timeout_sec: float = 5.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=timeout_sec)
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass


class _CancelledSignal(Exception):
    pass


_PROGRESS_LOCK = threading.Lock()
_PROGRESS_FRAMES: dict[str, int] = {}
_PROGRESS_THREADS: dict[str, threading.Thread] = {}



def _start_progress_reader(export_id: str, stream) -> None:
    def _loop():
        try:
            for raw in iter(stream.readline, b""):
                try:
                    text = raw.decode("utf-8", errors="replace").strip()
                except Exception:
                    continue
                if text.startswith("frame="):
                    val = text.split("=", 1)[1].strip()
                    try:
                        n = int(val)
                        with _PROGRESS_LOCK:
                            _PROGRESS_FRAMES[export_id] = max(_PROGRESS_FRAMES.get(export_id, 0), n)
                    except ValueError:
                        pass
        except Exception:
            pass

    t = threading.Thread(target=_loop, name=f"dvds-ffprogress-{export_id[:10]}", daemon=True)
    with _PROGRESS_LOCK:
        _PROGRESS_THREADS[export_id] = t
    t.start()


def _drain_reader_join(export_id: str, timeout_sec: float = 5.0) -> None:
    with _PROGRESS_LOCK:
        t = _PROGRESS_THREADS.get(export_id)
    if t is not None:
        t.join(timeout=timeout_sec)


def start_export(service, options: ExportOptions) -> ExportJobView:
    """同步执行预检并落库 pending 任务，随后后台线程异步编码；预检失败直接抛 422 不落任务。"""
    root, db_path = service.require_open_paths()
    _ensure_v7_db(db_path, service._config.sqlite_busy_timeout_ms)
    with _REGISTRY_LOCK:
        running_now = [eid for eid, a in _ACTIVE.items() if a.thread is not None and a.thread.is_alive()]
        if running_now or has_running_export_for_project(service):
            raise DomainError(
                "EXPORT_JOB_RUNNING",
                f"已有导出任务正在运行（{', '.join(running_now)[:80]}），同一时刻仅允许 1 个导出任务，请等待完成或先取消",
                category="conflict",
                source="export_runner",
            )

    report = run_export_preflight(service, options, probe_capability=True)
    if not report.can_export:
        raise DomainError(
            "EXPORT_PREFLIGHT_FAILED",
            "导出预检未通过，存在阻断问题（详见 details.issues）",
            source="export_runner",
            details={"issues": [i.model_dump(mode="json") for i in report.issues if i.severity == "error"]},
        )

    sb = get_storyboard(service)
    media = service.get_current().project.settings
    with closing(_connect_ro(db_path, service._config.sqlite_busy_timeout_ms)) as conn:
        scene_rev_rows = {
            sid: int(conn.execute("SELECT revision FROM scene_timelines WHERE scene_id=?", (sid,)).fetchone()[0])
            for sid in sorted({s.scene_id for s in sb.shots})
        }
        audio_rev_rows = []
        for sid in sorted({s.scene_id for s in sb.shots}):
            r = conn.execute("SELECT revision FROM scene_audio_tracks WHERE scene_id=?", (sid,)).fetchone()
            audio_rev_rows.append(SceneRevisionEntry(scene_id=sid, revision=int(r["revision"]) if r else 0))

    fingerprint = ExportSourceFingerprint(
        storyboard_revision=int(sb.revision),
        scene_timeline_revisions=[SceneRevisionEntry(scene_id=sid, revision=rev) for sid, rev in scene_rev_rows.items()],
        audio_track_revisions=audio_rev_rows,
        total_frames=int(report.total_frames),
        total_duration_us=int(report.total_duration_us),
    )
    out_dir = Path(options.output_dir).resolve()
    filename = normalized_filename(options.filename)
    out_path = out_dir / filename
    from app.schemas.base import new_id

    export_id = new_id("exp")
    now_iso = _utc_now_iso()
    with closing(_connect_rw(db_path, service._config.sqlite_busy_timeout_ms)) as conn:
        # 事务内再次防并发双击（单进程由 _REGISTRY_LOCK 保护，这里兜底落库一致性）
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO export_jobs (export_id, status, output_path, output_dir, filename, selected_encoder, used_fallback, "
            "decision_reason, requested_options_json, source_fingerprint_json, total_frames, encoded_frames, attempts_json, created_at) "
            "VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '[]', ?)",
            (
                export_id,
                str(out_path),
                str(out_dir),
                filename,
                report.encoder_summary.selected_encoder,
                1 if report.encoder_summary.used_fallback else 0,
                "预检通过，等待编码",
                options.model_dump_json(),
                fingerprint.model_dump_json(),
                int(report.total_frames),
                now_iso,
            ),
        )
        conn.commit()

    cancel_event = threading.Event()
    active = _ActiveExport(export_id=export_id, cancel_event=cancel_event)
    with _REGISTRY_LOCK:
        _ACTIVE[export_id] = active
        _JOB_PROJECT_ROOTS[export_id] = str(root.resolve())
        _PROGRESS_FRAMES[export_id] = 0

    t = threading.Thread(
        target=_execute_job_guarded,
        args=(service, root, db_path, export_id, options, report, cancel_event),
        name=f"dvds-export-{export_id[-8:]}",
        daemon=True,
    )
    active.thread = t
    t.start()
    return get_export_job(service, export_id)


def _execute_job_guarded(service, root: Path, db_path: Path, export_id: str, options: ExportOptions, report, cancel_event: threading.Event) -> None:
    try:
        _execute_job(service, root, db_path, export_id, options, report, cancel_event)
    except Exception as exc:
        # 兜底防线程静默退出导致任务永远卡在 running
        try:
            _update_job_db(
                db_path,
                service._config.sqlite_busy_timeout_ms,
                export_id,
                {
                    "status": "failed",
                    "error_code": "EXPORT_ENCODE_FAILED",
                    "error_message": f"导出执行发生未预期异常：{type(exc).__name__}: {exc}"[:1500],
                    "finished_at": _utc_now_iso(),
                },
            )
        except Exception:
            pass
    finally:
        with _REGISTRY_LOCK:
            _ACTIVE.pop(export_id, None)
            _JOB_PROJECT_ROOTS.pop(export_id, None)
            with _PROGRESS_LOCK:
                    _PROGRESS_THREADS.pop(export_id, None)


def _execute_job(service, root: Path, db_path: Path, export_id: str, options: ExportOptions, report, cancel_event: threading.Event) -> None:
    timeout_ms = service._config.sqlite_busy_timeout_ms
    media = service.get_current().project.settings
    fps_num, fps_den = int(report.fps_num), int(report.fps_den)
    width, height = int(report.width), int(report.height)
    sr, ch = int(report.audio_sample_rate), int(report.audio_channels)
    total_frames, total_duration_us = int(report.total_frames), int(report.total_duration_us)
    sb = get_storyboard(service)
    shots = list(sb.shots)
    _dur2, plans = compute_shot_plans(shots, fps_num, fps_den)
    bundles = _load_bundles(db_path, timeout_ms, sorted({s.scene_id for s in shots}))
    ffmpeg_path = Path(report.encoder_summary.ffmpeg_path) if report.encoder_summary.ffmpeg_path else resolve_ffmpeg_path(service.app_db)

    out_dir = Path(options.output_dir).resolve()
    # 最终输出路径固定以预检规范化后的 filename 为准
    final_path = out_dir / str(get_export_job(service, export_id).filename)
    part_path = out_dir / f".{final_path.stem}.{export_id}.part.mp4"

    temp_dir = Path(tempfile.mkdtemp(prefix=f"dvds_export_{export_id[-8:]}_"))
    started_iso = _utc_now_iso()
    attempts: list[ExportAttemptRecord] = []
    video_duration_us = int(round(total_frames * fps_den * 1_000_000 / fps_num))

    try:
        _update_job_db(db_path, timeout_ms, export_id, {"status": "running", "started_at": started_iso, "encoded_frames": 0})
        hw = service.app_db.get_hardware_settings()
        upd = {}
        if options.video_encoder_mode is not None:
            upd["video_encoder_mode"] = options.video_encoder_mode
        if options.preferred_encoder is not None:
            upd["preferred_encoder"] = options.preferred_encoder
        eff_hw = hw.model_copy(update=upd) if upd else hw

        # 使用已通过真实 1 帧自检的能力报告做编码器决策（严格调用 encoder_policy 纯函数）
        from app.services.encoder_policy import fallback_after_encoder_failure

        sel = report.encoder_summary.selected_encoder
        used_fallback = bool(report.encoder_summary.used_fallback)
        decision_reason = f"编码器自检决策：{sel}（{'已回退' if used_fallback else '直接命中'}）"
        # 获取完整 decision 以驱动中途失败回退
        cap = probe_ffmpeg(service.app_db, hw_settings=eff_hw, use_cache=True)
        decision = cap.selection

        audio_wav_path: str | None = None
        if options.include_audio:
            audio_wav_path = _prepare_mixdown(
                service=service,
                bundles=bundles,
                shots=shots,
                plans=plans,
                total_duration_us=total_duration_us,
                total_frames=total_frames,
                fps_num=fps_num,
                fps_den=fps_den,
                sample_rate=sr,
                channels=ch,
                ffmpeg_path=ffmpeg_path,
                temp_dir=temp_dir,
                should_cancel=cancel_event.is_set,
            )
            if audio_wav_path is None or cancel_event.is_set():
                raise _CancelledSignal()

        asset_path_cache: dict[tuple[str, int], Path] = {}
        stderr_log = temp_dir / "ffmpeg_stderr.log"

        current_encoder = decision.selected_encoder
        tried_fallback = False
        while True:
            if cancel_event.is_set():
                raise _CancelledSignal()
            # 在每次 attempt 内部启动 stdout 进度读取线程
            rc, note = _run_encode_once_with_progress(
                export_id=export_id,
                service=service,
                db_path=db_path,
                timeout_ms=timeout_ms,
                encoder=current_encoder,
                ffmpeg_path=ffmpeg_path,
                crf=int(options.crf),
                width=width,
                height=height,
                fps_num=fps_num,
                fps_den=fps_den,
                total_frames=total_frames,
                sample_rate=sr,
                audio_wav_path=audio_wav_path,
                part_path=part_path,
                stderr_log_path=stderr_log,
                shots=shots,
                plans=plans,
                bundles=bundles,
                root=root,
                asset_path_cache=asset_path_cache,
                media=media,
                options=options,
                cancel_event=cancel_event,
            )
            attempts.append(ExportAttemptRecord(encoder=current_encoder, returncode=int(rc), note=note[:1800]))
            _update_job_db(
                db_path,
                timeout_ms,
                export_id,
                {
                    "selected_encoder": current_encoder,
                    "used_fallback": 1 if used_fallback else 0,
                    "decision_reason": decision.reason,
                    "attempts_json": json.dumps([a.model_dump(mode="json") for a in attempts], ensure_ascii=False),
                    "encoded_frames": min(total_frames, _PROGRESS_FRAMES.get(export_id, 0)),
                },
            )
            if rc == 0:
                break
            if current_encoder != "libx264" and not tried_fallback:
                decision = fallback_after_encoder_failure(current_encoder, note[:300], eff_hw)  # type: ignore[arg-type]
                current_encoder = "libx264"
                used_fallback = True
                decision_reason = decision.reason
                tried_fallback = True
                with _PROGRESS_LOCK:
                    _PROGRESS_FRAMES[export_id] = 0
                continue
            raise DomainError(
                "EXPORT_ENCODE_FAILED",
                f"编码器 {current_encoder} 编码失败：{note}",
                source="export_runner",
                details={"returncode": rc, "encoder": current_encoder, "note": note[:600]},
            )

        if cancel_event.is_set():
            raise _CancelledSignal()

        # 核验临时产物：SHA256 + MP4 box 解析 + FFmpeg 全片解码自检
        expected_dur_us = video_duration_us
        verify_res = verify_export_file(
            export_id=export_id,
            file_path=part_path,
            expected_sha256=sha256_file(part_path),
            expected_duration_us=expected_dur_us,
            ffmpeg_path=ffmpeg_path,
            expected_width=width,
            expected_height=height,
        )
        if not (verify_res.sha256_matches and verify_res.decode_self_check_passed):
            raise DomainError("EXPORT_ENCODE_FAILED", f"导出产物核验未通过：{verify_res.message}", source="export_runner")

        # 落盘覆盖保护（overwrite_existing=False 时若期间目标已出现则拒绝覆盖）
        if final_path.exists() and not options.overwrite_existing:
            raise DomainError("EXPORT_OUTPUT_EXISTS", f"目标文件已存在且未允许覆盖：{final_path}", source="export_runner")
        os.replace(part_path, final_path)
        mp4_info = parse_mp4(final_path)
        final_sha = sha256_file(final_path)
        final_size = final_path.stat().st_size
        audio_dur_us = video_duration_us if options.include_audio else 0
        container_dur_us = mp4_info.container_duration_us or max(video_duration_us, audio_dur_us)
        _update_job_db(
            db_path,
            timeout_ms,
            export_id,
            {
                "status": "succeeded",
                "selected_encoder": current_encoder,
                "used_fallback": 1 if used_fallback else 0,
                "decision_reason": decision.reason if decision.selected_encoder == current_encoder else decision_reason,
                "file_sha256": final_sha,
                "file_size_bytes": final_size,
                "encoded_frames": total_frames,
                "video_duration_us": video_duration_us,
                "audio_duration_us": audio_dur_us,
                "container_duration_us": container_dur_us,
                "error_code": None,
                "error_message": "",
                "finished_at": _utc_now_iso(),
            },
        )
    except _CancelledSignal:
        try:
            if part_path.exists():
                part_path.unlink()
        except OSError:
            pass
        _update_job_db(
            db_path,
            timeout_ms,
            export_id,
            {
                "status": "cancelled",
                "error_code": "EXPORT_CANCELLED",
                "error_message": "用户取消了本次导出，已清理临时产物，原目标文件未受影响",
                "finished_at": _utc_now_iso(),
                "attempts_json": json.dumps([a.model_dump(mode="json") for a in attempts], ensure_ascii=False),
            },
        )
    except DomainError as exc:
        try:
            if part_path.exists():
                part_path.unlink()
        except OSError:
            pass
        _update_job_db(
            db_path,
            timeout_ms,
            export_id,
            {
                "status": "failed",
                "error_code": exc.code,
                "error_message": exc.message[:1500],
                "finished_at": _utc_now_iso(),
                "attempts_json": json.dumps([a.model_dump(mode="json") for a in attempts], ensure_ascii=False),
            },
        )
    except Exception as exc:
        try:
            if part_path.exists():
                part_path.unlink()
        except OSError:
            pass
        _update_job_db(
            db_path,
            timeout_ms,
            export_id,
            {
                "status": "failed",
                "error_code": "EXPORT_ENCODE_FAILED",
                "error_message": f"{type(exc).__name__}: {exc}"[:1500],
                "finished_at": _utc_now_iso(),
            },
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def run_verify_export_job(service, export_id: str) -> ExportVerifyResult:
    """对已完成导出记录重新做文件存在性、SHA256、全片解码自检与容器解析核验。"""
    job = get_export_job(service, export_id)
    ffmpeg_path = resolve_ffmpeg_path(service.app_db)
    expected_dur = job.video_duration_us or job.source_fingerprint.total_duration_us
    opts = job.requested_options
    media = service.get_current().project.settings
    w = int(opts.width or media.width)
    h = int(opts.height or media.height)
    res = verify_export_file(
        export_id=export_id,
        file_path=Path(job.output_path),
        expected_sha256=job.file_sha256 or "",
        expected_duration_us=expected_dur,
        ffmpeg_path=ffmpeg_path,
        expected_width=w if job.selected_encoder else None,
        expected_height=h if job.selected_encoder else None,
    )
    return res


def _run_encode_once_with_progress(
    *,
    export_id: str,
    service,
    db_path: Path,
    timeout_ms: int,
    encoder: str,
    ffmpeg_path: Path,
    crf: int,
    width: int,
    height: int,
    fps_num: int,
    fps_den: int,
    total_frames: int,
    sample_rate: int,
    audio_wav_path: str | None,
    part_path: Path,
    stderr_log_path: Path,
    shots: list,
    plans: list,
    bundles: dict[str, _SceneBundle],
    root: Path,
    asset_path_cache: dict[tuple[str, int], Path],
    media: Any,
    options: ExportOptions,
    cancel_event: threading.Event,
) -> tuple[int, str]:
    """与 _encode_attempt 分离的单次执行实现，显式携带 stdout 进度读取线程，避免管道死锁。"""
    part_path.parent.mkdir(parents=True, exist_ok=True)
    if part_path.exists():
        part_path.unlink()

    def image_loader(aid: str, rev: int) -> Path:
        key = (aid, int(rev))
        if key not in asset_path_cache:
            p, _sha, _mime, _sz = asset_service.get_asset_version_content(service, aid, int(rev))
            asset_path_cache[key] = Path(p)
        return asset_path_cache[key]

    base_sizes: dict[str, tuple[float, float]] = {}
    for b in bundles.values():
        for n in b.defn.nodes:
            base_sizes[n.node_id] = (float(n.geometry.base_width), float(n.geometry.base_height))
            if n.node_kind == "character_instance" and n.character_id in b.chars:
                for comp in b.chars[n.character_id].components:
                    base_sizes[f"{n.node_id}:{comp.component_id}"] = (float(comp.geometry.base_width), float(comp.geometry.base_height))

    cmd = build_ffmpeg_export_command(
        ffmpeg_path=str(ffmpeg_path),
        width=int(width),
        height=int(height),
        fps_num=int(fps_num),
        fps_den=int(fps_den),
        total_frames=int(total_frames),
        encoder=encoder,
        crf=int(crf),
        audio_wav_path=audio_wav_path,
        sample_rate=int(sample_rate),
        part_output_path=str(part_path),
    )

    proc: subprocess.Popen | None = None
    err_fh = None
    last_db_write = time.monotonic()
    last_reported = 0
    try:
        err_fh = stderr_log_path.open("wb")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err_fh, bufsize=0)
        with _REGISTRY_LOCK:
            active = _ACTIVE.get(export_id)
            if active is not None:
                active.proc = proc
        assert proc.stdout is not None and proc.stdin is not None
        _start_progress_reader(export_id, proc.stdout)

        # 预展开帧映射（避免 O(F^2) 求和）：(frame_index, shot_idx, local_time_us)
        frame_plan: list[tuple[int, int, int]] = []
        g_idx = 0
        for shot_idx, p in enumerate(plans):
            for _j in range(int(p.frame_count)):
                t_global = compute_master_frame_time_us(g_idx, fps_num, fps_den)
                local_t = int(p.trim_start_us) + min(max(0, t_global - int(p.global_start_us)), max(0, int(p.duration_us) - 1))
                frame_plan.append((g_idx, shot_idx, local_t))
                g_idx += 1

        # 有界队列容量与机器设置 frame_buffer_count 联动（上限 8 防止 1080p RGBA 单帧 8.3MB 占用过多内存）
        try:
            fbc = int(service.app_db.get_hardware_settings().frame_buffer_count)
        except Exception:
            fbc = 4
        q_maxsize = max(1, min(fbc, 8))
        frame_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=q_maxsize)

        def _producer_loop() -> None:
            # 生产者线程使用本线程独立只读连接解析字体，绝不跨线程共用主线程 SQLite 连接
            prod_font_conn = _connect_ro(db_path, timeout_ms)
            prod_rasterizers: dict[int, FrameRasterizer] = {}

            def _put(item: tuple[str, Any]) -> bool:
                while True:
                    if cancel_event.is_set():
                        return False
                    try:
                        frame_queue.put(item, timeout=0.2)
                        return True
                    except queue.Full:
                        continue

            try:
                def get_prod_rast(s_idx: int) -> FrameRasterizer:
                    r = prod_rasterizers.get(s_idx)
                    if r is not None:
                        return r
                    b = bundles[shots[s_idx].scene_id]

                    def font_resolver(font_ref: Any, weight: int):
                        return trs._resolve_font(prod_font_conn, root, service, font_ref.font_id, font_ref.source_type, weight)

                    r = FrameRasterizer(
                        base_sizes_by_node_id=base_sizes,
                        image_path_loader=image_loader,
                        font_resolver=font_resolver,
                        subtitle_managed_node_ids=b.subtitle_managed_ids,
                        burn_subtitles=bool(options.burn_subtitles),
                    )
                    prod_rasterizers[s_idx] = r
                    return r

                for frame_idx, shot_idx, local_t in frame_plan:
                    if cancel_event.is_set():
                        break
                    shot = shots[shot_idx]
                    b = bundles[shot.scene_id]
                    r = get_prod_rast(shot_idx)
                    snapshot = compile_scene_ir(
                        b.defn, b.chars, b.events, b.maps, media,
                        time_us=int(local_t), frame_index=int(frame_idx), seed=0,
                        subtitle_cues=b.cues if b.cues else None,
                        audio_anchor_starts_us=b.audio_map,
                    )
                    # 镜头线性黑场淡入淡出系数
                    local_elapsed = int(local_t) - int(shot.trim_start_us)
                    k_bright = 1.0
                    if int(shot.fade_in_us) > 0 and local_elapsed < int(shot.fade_in_us):
                        k_bright = min(k_bright, max(0.0, local_elapsed / float(shot.fade_in_us)))
                    remain_us = int(shot.duration_us) - local_elapsed
                    if int(shot.fade_out_us) > 0 and remain_us < int(shot.fade_out_us):
                        k_bright = min(k_bright, max(0.0, remain_us / float(shot.fade_out_us)))
                    black_mix = max(0.0, min(1.0, 1.0 - k_bright))
                    rgba_bytes = r.render_rgba_bytes(snapshot, out_width=width, out_height=height, black_mix=black_mix)
                    if not _put(("frame", rgba_bytes)):
                        break
                _put(("end", None))
            except Exception as exc:
                _put(("error", exc))
            finally:
                for rr in prod_rasterizers.values():
                    rr.clear_caches()
                prod_rasterizers.clear()
                try:
                    prod_font_conn.close()
                except Exception:
                    pass

        prod_thread = threading.Thread(target=_producer_loop, name=f"dvds-render-prod-{export_id[-6:]}", daemon=True)
        prod_thread.start()
        broken_pipe = False
        while True:
            if cancel_event.is_set():
                raise _CancelledSignal()
            try:
                kind, payload = frame_queue.get(timeout=0.5)
            except queue.Empty:
                if proc.poll() is not None and broken_pipe:
                    break
                continue
            if kind == "end":
                break
            if kind == "error":
                raise payload  # type: ignore[misc]
            if kind == "frame":
                try:
                    proc.stdin.write(payload)
                except (BrokenPipeError, OSError):
                    broken_pipe = True
                    break
                now = time.monotonic()
                if now - last_db_write >= 0.4:
                    with _PROGRESS_LOCK:
                        last_reported = _PROGRESS_FRAMES.get(export_id, 0)
                    _update_job_db(
                        db_path,
                        timeout_ms,
                        export_id,
                        {"encoded_frames": min(total_frames, max(0, int(last_reported))), "selected_encoder": encoder},
                    )
                    last_db_write = now

        prod_thread.join(timeout=10.0)
        try:
            proc.stdin.close()
        except OSError:
            pass
        rc = proc.wait(timeout=900)
        _drain_reader_join(export_id, timeout_sec=5.0)
        if cancel_event.is_set():
            raise _CancelledSignal()
        lines = []
        try:
            lines = stderr_log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        except OSError:
            pass
        err_tail = " | ".join(lines[-8:])[:900]
        if rc == 0 and part_path.is_file() and part_path.stat().st_size > 0:
            return 0, err_tail or "编码完成"
        return (rc if rc != 0 else -1), err_tail or f"FFmpeg 退出码 {rc} 或未生成有效输出"
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_proc(proc, 3.0)
        if err_fh is not None:
            try:
                err_fh.close()
            except OSError:
                pass


__all__ = [
    "build_ffmpeg_export_command",
    "build_video_encoder_args",
    "cancel_export",
    "get_export_job",
    "has_running_export_for_project",
    "list_export_jobs",
    "recover_interrupted_jobs",
    "run_verify_export_job",
    "start_export",
]
