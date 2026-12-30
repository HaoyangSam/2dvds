"""阶段 7 导出预检（只读、零业务写库）：汇总所有 error/warning 供前端一次看清阻断原因。"""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from app.core.errors import DomainError
from app.core.subtitle_eval import resolve_cue_bounds_us
from app.core.timeline_eval import resolve_event_bounds_us
from app.db.connection import open_connection
from app.repositories import asset_repo
from app.schemas.video_export import (
    ExportEncoderSummary,
    ExportOptions,
    ExportPreflightIssue,
    ExportPreflightReport,
    SceneRevisionEntry,
    StoryboardShot,
)
from app.services import ffmpeg_runtime, scene_snapshot_service as ssnap
from app.services import text_render_service as trs
from app.services.project_service import ProjectService
from app.services.storyboard_service import compute_shot_plans, validate_storyboard_shots_conn

MIN_FREE_BYTES = 64 * 1024 * 1024


def _open_ro_conn(db_path: Path, timeout_ms: int) -> sqlite3.Connection:
    return open_connection(db_path, busy_timeout_ms=timeout_ms)


def suggested_output_directory() -> str:
    """推荐默认导出目录（仅作前端预填建议，不自动创建）。"""
    for candidate in (Path.home() / "Videos", Path.home() / "Desktop", Path.home() / "Documents"):
        if candidate.is_dir():
            return str(candidate.resolve())
    return str(Path.home().resolve())


def normalized_filename(filename: str) -> str:
    s = filename.strip()
    return s if s.lower().endswith(".mp4") else f"{s}.mp4"


def validate_output_dir_safety(out_dir_str: str, project_root: Path) -> tuple[Path, list[ExportPreflightIssue]]:
    issues: list[ExportPreflightIssue] = []
    out_dir = Path(out_dir_str).resolve()
    if out_dir.parent == out_dir or str(out_dir) == out_dir.anchor:
        issues.append(
            ExportPreflightIssue(
                code="EXPORT_DIR_FORBIDDEN",
                severity="error",
                message=f"输出目录不能是盘符根目录或系统根：{out_dir}",
            )
        )
        return out_dir, issues
    pr = project_root.resolve()
    if out_dir == pr or pr in out_dir.parents:
        issues.append(
            ExportPreflightIssue(
                code="EXPORT_DIR_FORBIDDEN",
                severity="error",
                message=f"为保护项目源数据安全，导出目录不能位于项目源目录内部（{pr}），请选择项目目录以外的输出文件夹",
            )
        )
    return out_dir, issues


def run_export_preflight(
    service: ProjectService,
    options: ExportOptions,
    *,
    probe_capability: bool = True,
) -> ExportPreflightReport:
    media = service.get_current().project.settings
    fps_num, fps_den = int(media.fps_num), int(media.fps_den)
    width = int(options.width or media.width)
    height = int(options.height or media.height)
    sr, channels = int(media.audio_sample_rate), int(media.audio_channels)
    root, db_path = service.require_open_paths()
    timeout_ms = service._config.sqlite_busy_timeout_ms

    issues: list[ExportPreflightIssue] = []
    width_even_ok = width % 2 == 0 and height % 2 == 0
    if not width_even_ok:
        issues.append(
            ExportPreflightIssue(code="EXPORT_DIMENSIONS_INVALID", severity="error", message="导出宽高必须为偶数")
        )

    canon_shots: list[StoryboardShot] = []
    total_duration_us, shot_plans = 0, []
    asset_file_missing_pairs: set[tuple[str, int]] = set()
    scene_audio_revs: list[SceneRevisionEntry] = []
    scene_tl_revs: list[SceneRevisionEntry] = []
    has_mp3 = False

    with closing(_open_ro_conn(db_path, timeout_ms)) as conn:
        sb_row = conn.execute("SELECT shots_json, revision FROM video_storyboards WHERE storyboard_id='default'").fetchone()
        storyboard_rev = int(sb_row["revision"]) if sb_row is not None else 0
        import json

        raw_shots = [StoryboardShot.model_validate(x) for x in json.loads(str(sb_row["shots_json"]))] if sb_row else []
        if not raw_shots:
            issues.append(
                ExportPreflightIssue(
                    code="EXPORT_STORYBOARD_EMPTY",
                    severity="error",
                    message="分镜为空：请先添加至少 1 个镜头并点击「保存分镜」（导出以数据库已保存分镜为准）",
                )
            )
        else:
            try:
                canon_shots = validate_storyboard_shots_conn(conn, raw_shots)
                total_duration_us, shot_plans = compute_shot_plans(canon_shots, fps_num, fps_den)
            except DomainError as exc:
                issues.append(
                    ExportPreflightIssue(code=exc.code, severity="error", message=exc.message)
                )

        scene_ids = sorted({s.scene_id for s in canon_shots}) if canon_shots else sorted({s.scene_id for s in raw_shots})
        checked_fonts: set[tuple[str, str, int]] = set()
        for sid in scene_ids:
            try:
                defn = ssnap.read_scene_definition_conn(conn, sid)
            except DomainError as exc:
                issues.append(
                    ExportPreflightIssue(
                        code=exc.code or "STORYBOARD_SHOT_INVALID",
                        severity="error",
                        scene_id=sid,
                        message=f"分镜镜头引用的场景不可用：{exc.message}",
                    )
                )
                continue
            trow = conn.execute("SELECT revision FROM scene_timelines WHERE scene_id=?", (sid,)).fetchone()
            tl_rev = int(trow["revision"]) if trow is not None else 0
            scene_tl_revs.append(SceneRevisionEntry(scene_id=sid, revision=tl_rev))
            arow = conn.execute("SELECT revision FROM scene_audio_tracks WHERE scene_id=?", (sid,)).fetchone()
            scene_audio_revs.append(SceneRevisionEntry(scene_id=sid, revision=int(arow["revision"]) if arow else 0))

            # 1) 音频锚点与时间跨度可解析性（与时间轴/字幕渲染内核调用同一纯函数）
            tl_d = ssnap.read_scene_timeline_row_dict(conn.execute("SELECT * FROM scene_timelines WHERE scene_id=?", (sid,)).fetchone()) if trow is not None else {"events": []}
            events = tl_d["events"]
            cues = ssnap.read_subtitle_cues_conn(conn, sid)
            anchor_map = ssnap.read_audio_anchor_map_conn(conn, sid)
            unresolved_msgs: list[str] = []
            for ev in events:
                try:
                    resolve_event_bounds_us(ev, fps_num, fps_den, anchor_map)
                except DomainError as exc:
                    if exc.code in ("AUDIO_ANCHOR_UNRESOLVED", "INVALID_TIME_SPAN"):
                        unresolved_msgs.append(f"时间轴事件 {ev.id}：{exc.message}")
            for cue in cues:
                try:
                    resolve_cue_bounds_us(cue, fps_num, fps_den, anchor_map)
                except DomainError as exc:
                    if exc.code in ("AUDIO_ANCHOR_UNRESOLVED", "INVALID_TIME_SPAN"):
                        unresolved_msgs.append(f"字幕句 {cue.id}：{exc.message}")
            for m in unresolved_msgs[:10]:
                issues.append(
                    ExportPreflightIssue(
                        code="EXPORT_ANCHOR_UNRESOLVED",
                        severity="error",
                        scene_id=sid,
                        message=f"场景「{defn.name}」存在未解析或非法的音频锚点时间：{m}",
                    )
                )

            # 2) 字体缺失/版本不一致检查（绝不静默替换）
            for n in defn.nodes:
                if n.node_kind == "text" and n.text is not None:
                    st = n.text.style
                    fkey = (st.font.font_id, str(st.font.source_type), int(st.font_weight))
                    if fkey in checked_fonts:
                        continue
                    checked_fonts.add(fkey)
                    rf = trs._resolve_font(conn, root, service, st.font.font_id, st.font.source_type, st.font_weight)
                    if rf.status != "resolved" or rf.font_path is None:
                        issues.append(
                            ExportPreflightIssue(
                                code="EXPORT_FONT_MISSING",
                                severity="error",
                                scene_id=sid,
                                message=(
                                    f"场景「{defn.name}」文字节点 {n.node_id} 的字体不可用（{rf.status}）：{rf.message or '未找到项目字体文件'}。"
                                    "导出禁止用替代字体静默替换，请先修复项目字体"
                                ),
                            )
                        )

            # 3) 场景直接引用图片素材与音频素材文件存在性
            direct_assets: set[tuple[str, int]] = set()
            for n in defn.nodes:
                if n.asset_id:
                    direct_assets.add((n.asset_id, int(n.asset_revision or 0)))
            audio_clips = ssnap.read_audio_clips_conn(conn, sid)
            for c in audio_clips:
                if not c.muted:
                    direct_assets.add((c.asset_id, int(c.asset_revision)))
            for aid, arev in sorted(direct_assets):
                ver = asset_repo.get_asset_version(conn, aid, arev)
                if ver is None:
                    issues.append(
                        ExportPreflightIssue(
                            code="EXPORT_ASSET_FILE_MISSING",
                            severity="error",
                            scene_id=sid,
                            message=f"素材版本不存在：asset_id={aid} revision={arev}",
                        )
                    )
                    continue
                rel = str(ver["relative_path"])
                fpath = (root / rel).resolve()
                if pr_root_check(fpath, root) and fpath.is_file():
                    if fpath.suffix.lower() == ".mp3" and any(
                        (not c.muted) and c.asset_id == aid for c in audio_clips
                    ):
                        has_mp3 = True
                else:
                    pair = (aid, arev)
                    if pair not in asset_file_missing_pairs:
                        asset_file_missing_pairs.add(pair)
                        issues.append(
                            ExportPreflightIssue(
                                code="EXPORT_ASSET_FILE_MISSING",
                                severity="error",
                                scene_id=sid,
                                message=f"素材文件在磁盘上缺失：{rel}（asset_id={aid}, revision={arev}）",
                            )
                        )

    # 4) 输出目录安全、写权限、覆盖保护与磁盘空间
    out_dir, dir_issues = validate_output_dir_safety(options.output_dir, root)
    issues.extend(dir_issues)
    fname = normalized_filename(options.filename)
    target = (out_dir / fname).resolve()
    if target.parent != out_dir:
        issues.append(
            ExportPreflightIssue(code="EXPORT_FILENAME_INVALID", severity="error", message="输出文件名解析后越出目标目录")
        )
    free_bytes: int | None = None
    if not dir_issues:
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix=".dvds_wtest_", dir=str(out_dir), delete=True):
                pass
            if target.exists() and not options.overwrite_existing:
                issues.append(
                    ExportPreflightIssue(
                        code="EXPORT_OUTPUT_EXISTS",
                        severity="error",
                        message=f"目标文件已存在：{target}。为避免误覆盖，请更换文件名或显式开启「允许覆盖」",
                    )
                )
            free_bytes = int(shutil.disk_usage(str(out_dir)).free)
            est_total_raw = int(width * height * 4) * compute_shot_total_frames_for_disk(total_duration_us, fps_num, fps_den)
            if free_bytes < MIN_FREE_BYTES:
                issues.append(
                    ExportPreflightIssue(
                        code="EXPORT_DISK_SPACE_INSUFFICIENT",
                        severity="error",
                        message=f"输出磁盘可用空间不足（剩余 {free_bytes // (1024*1024)} MB，低于安全下限 {MIN_FREE_BYTES // (1024*1024)} MB）",
                    )
                )
            elif free_bytes < max(128 * 1024 * 1024, est_total_raw // 20 + 64 * 1024 * 1024):
                issues.append(
                    ExportPreflightIssue(
                        code="EXPORT_DISK_SPACE_LOW",
                        severity="warning",
                        message="磁盘可用空间偏低，请留意导出中途空间占用",
                    )
                )
        except OSError as exc:
            issues.append(
                ExportPreflightIssue(
                    code="EXPORT_DIR_NOT_WRITABLE",
                    severity="error",
                    message=f"输出目录不可写：{out_dir}（{type(exc).__name__}: {exc}）",
                )
            )

    # 5) FFmpeg 配置与编码器自检决策
    enc_summary = ExportEncoderSummary(selected_encoder="libx264")
    hw = service.app_db.get_hardware_settings()
    updates = {}
    if options.video_encoder_mode is not None:
        updates["video_encoder_mode"] = options.video_encoder_mode
    if options.preferred_encoder is not None:
        updates["preferred_encoder"] = options.preferred_encoder
    eff_hw = hw.model_copy(update=updates) if updates else hw

    if probe_capability:
        try:
            cap = ffmpeg_runtime.probe_ffmpeg(service.app_db, hw_settings=eff_hw)
            sel_probe = next((p for p in cap.probes if p.encoder == cap.selection.selected_encoder), None)
            enc_summary = ExportEncoderSummary(
                ffmpeg_path=cap.ffmpeg_path,
                ffmpeg_version=cap.version_line,
                selected_encoder=str(cap.selection.selected_encoder),
                used_fallback=bool(cap.selection.used_fallback),
                listed_hardware_encoders=[p.encoder for p in cap.probes if p.encoder != "libx264" and p.listed_in_ffmpeg],
                self_check_passed_encoders=[p.encoder for p in cap.probes if p.one_frame_self_check_passed],
            )
            if sel_probe is None or not sel_probe.one_frame_self_check_passed:
                issues.append(
                    ExportPreflightIssue(
                        code="FFMPEG_UNAVAILABLE",
                        severity="error",
                        message=f"选定的编码器 {cap.selection.selected_encoder} 未通过真实 1 帧自检（{sel_probe.note if sel_probe else '无自检记录'}）",
                    )
                )
            if options.include_audio and not cap.aac_listed:
                issues.append(
                    ExportPreflightIssue(
                        code="FFMPEG_AAC_MISSING",
                        severity="error",
                        message="当前 FFmpeg 构建不包含 aac 音频编码器，无法导出 AAC 混流，请关闭音频或更换完整 FFmpeg",
                    )
                )
            if options.include_audio and has_mp3 and not cap.mp3_decoder_listed:
                issues.append(
                    ExportPreflightIssue(
                        code="EXPORT_MP3_DECODER_MISSING",
                        severity="error",
                        message="项目音频包含 MP3 源，但当前 FFmpeg 缺少 mp3 解码器，无法解码混流",
                    )
                )
        except DomainError as exc:
            issues.append(
                ExportPreflightIssue(code=exc.code, severity="error", message=exc.message)
            )

    can_export = not any(i.severity == "error" for i in issues)
    total_frames = sum(p.frame_count for p in shot_plans)
    return ExportPreflightReport(
        can_export=can_export,
        issues=issues,
        shot_plans=shot_plans,
        total_duration_us=total_duration_us,
        total_frames=total_frames,
        width=width,
        height=height,
        fps_num=fps_num,
        fps_den=fps_den,
        audio_sample_rate=sr,
        audio_channels=channels,
        estimated_video_bytes_uncompressed_per_frame=width * height * 4,
        free_disk_bytes=free_bytes,
        suggested_output_dir=suggested_output_directory(),
        encoder_summary=enc_summary,
    )


def pr_root_check(fpath: Path, root: Path) -> bool:
    return fpath == root.resolve() or root.resolve() in fpath.parents


def compute_shot_total_frames_for_disk(duration_us: int, fps_num: int, fps_den: int) -> int:
    from app.services.storyboard_service import compute_total_frames

    return compute_total_frames(duration_us, fps_num, fps_den)
