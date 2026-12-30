"""阶段 7 分镜镜头串联服务与整片时间映射纯函数（SQLite 唯一事实源，乐观锁 + command_id 幂等）。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from fractions import Fraction

from app.core.atomic_io import content_sha256_hex
from app.core.errors import DomainError
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, current_db_version
from app.schemas.video_export import (
    ExportShotPlan,
    SaveStoryboardRequest,
    SaveStoryboardResult,
    StoryboardShot,
    StoryboardView,
)
from app.services import scene_service, scene_snapshot_service as ssnap
from app.services.motion_service import _check_prior_command, _insert_journal
from app.services.project_service import ProjectService

OP_SAVE_STORYBOARD = "save_storyboard"
STORYBOARD_SINGLETON_ID = "default"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _, db_path = service.require_open_paths()
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _ensure_v7(conn: sqlite3.Connection) -> None:
    ver = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
    if ver < 7 or LATEST_PROJECT_DB_VERSION < 7:
        raise DomainError(
            "PROJECT_MIGRATION_REQUIRED",
            f"分镜与视频导出功能需要项目数据库 v7（当前 v{ver}），请先升级项目",
            category="migration",
            source="storyboard_service",
        )


def round_half_up_fraction(fr: Fraction) -> int:
    """非负有理数四舍五入（half-up）到整数，避免 Python 银行家舍入跨端差异。"""
    if fr < 0:
        raise ValueError("round_half_up_fraction 只接受非负分数")
    return int(fr + Fraction(1, 2))


def compute_total_frames(duration_us: int, fps_num: int, fps_den: int) -> int:
    """覆盖 total_duration_us 所需的最小帧数：ceil(duration_us * fps_num / (fps_den * 1_000_000))。"""
    if duration_us <= 0:
        return 0
    num = int(duration_us) * int(fps_num)
    den = int(fps_den) * 1_000_000
    return max(1, -(-num // den))


def compute_master_frame_time_us(frame_index: int, fps_num: int, fps_den: int) -> int:
    """第 frame_index 帧（0 起）的整片起点微秒（精确 Fraction 四舍五入一次）。"""
    if frame_index < 0:
        raise ValueError("frame_index 不能为负")
    return round_half_up_fraction(Fraction(int(frame_index) * int(fps_den) * 1_000_000, int(fps_num)))


def count_frames_before_us(target_us: int, total_frames: int, fps_num: int, fps_den: int) -> int:
    """在 [0, total_frames] 内二分求满足 frame_time_us(f) < target_us 的帧数（严格单调，O(log F)）。"""
    if target_us <= 0:
        return 0
    lo, hi = 0, max(0, int(total_frames))
    while lo < hi:
        mid = (lo + hi) // 2
        if compute_master_frame_time_us(mid, fps_num, fps_den) < target_us:
            lo = mid + 1
        else:
            hi = mid
    return lo


def compute_shot_plans(shots: list[StoryboardShot], fps_num: int, fps_den: int) -> tuple[int, list[ExportShotPlan]]:
    """把分镜镜头按顺序映射为整片半开区间 [global_start_us, global_end_us)，帧归属不重叠、无空洞。"""
    plans: list[ExportShotPlan] = []
    cursor_us = 0
    for idx, s in enumerate(shots):
        end_us = cursor_us + int(s.duration_us)
        plans.append(
            ExportShotPlan(
                shot_id=s.shot_id,
                scene_id=s.scene_id,
                scene_timeline_revision=s.scene_timeline_revision,
                order_index=idx,
                global_start_us=cursor_us,
                global_end_us=end_us,
                duration_us=int(s.duration_us),
                trim_start_us=int(s.trim_start_us),
                frame_count=0,
            )
        )
        cursor_us = end_us
    total_duration_us = cursor_us
    total_frames = compute_total_frames(total_duration_us, fps_num, fps_den)
    if total_frames <= 0 or not plans:
        return total_duration_us, plans
    ends_count = [count_frames_before_us(p.global_end_us, total_frames, fps_num, fps_den) for p in plans]
    prev = 0
    for i, p in enumerate(plans):
        end_c = total_frames if i == len(plans) - 1 else ends_count[i]
        if end_c < prev:
            end_c = prev
        p.frame_count = int(end_c - prev)
        prev = end_c
    # 修正极少数极短镜头导致的累计取整分配，把未分配帧补到最后一个非零或最后一个镜头
    assigned = sum(p.frame_count for p in plans)
    if assigned != total_frames:
        plans[-1].frame_count += total_frames - assigned
    assert sum(p.frame_count for p in plans) == total_frames
    return total_duration_us, plans


def locate_shot_at_us(
    shot_plans: list[ExportShotPlan], master_us: int
) -> tuple[ExportShotPlan, int]:
    """给定整片时间（微秒），定位半开区间 [global_start_us, global_end_us) 所属镜头与场景局部时间 local_us。

    越界输入（如等于总时长）夹取到最后一个镜头末尾，保证纯函数永不抛 IndexError。
    """
    if not shot_plans:
        raise ValueError("shot_plans 为空，无法定位镜头")
    t = max(0, int(master_us))
    for p in shot_plans:
        if p.global_start_us <= t < p.global_end_us:
            return p, p.trim_start_us + (t - p.global_start_us)
    last = shot_plans[-1]
    if t >= last.global_end_us:
        return last, last.trim_start_us + max(0, last.duration_us - 1)
    first = shot_plans[0]
    return first, first.trim_start_us


def _read_storyboard_row(conn: sqlite3.Connection) -> tuple[list[StoryboardShot], int, datetime | None]:
    r = conn.execute(
        "SELECT shots_json, revision, updated_at FROM video_storyboards WHERE storyboard_id=?",
        (STORYBOARD_SINGLETON_ID,),
    ).fetchone()
    if r is None:
        return [], 0, None
    raw = json.loads(str(r["shots_json"]))
    shots = [StoryboardShot.model_validate(item) for item in raw]
    return shots, int(r["revision"]), datetime.fromisoformat(str(r["updated_at"]))


def _storyboard_view(shots: list[StoryboardShot], rev: int, updated_at: datetime | None, media, replay: bool = False) -> StoryboardView:
    total_us = sum(int(s.duration_us) for s in shots)
    total_frames = compute_total_frames(total_us, int(media.fps_num), int(media.fps_den))
    return StoryboardView(
        exists=rev > 0,
        shots=shots,
        revision=rev,
        total_duration_us=total_us,
        total_frames=total_frames,
        updated_at=updated_at,
        idempotent_replay=replay,
    )


def get_storyboard(service: ProjectService) -> StoryboardView:
    media = service.get_current().project.settings
    with closing(_open_conn(service)) as conn:
        _ensure_v7(conn)
        shots, rev, updated_at = _read_storyboard_row(conn)
    return _storyboard_view(shots, rev, updated_at, media)


def validate_storyboard_shots_conn(
    conn: sqlite3.Connection, raw_shots: list[StoryboardShot]
) -> list[StoryboardShot]:
    """校验镜头场景存在、已保存时间轴、区间不超出可用源内容，并钉住当前时间轴 revision。"""
    canon: list[StoryboardShot] = []
    seen_ids: set[str] = set()
    for s in raw_shots:
        shot_id = s.shot_id
        if shot_id in seen_ids:
            raise DomainError(
                "STORYBOARD_SHOT_INVALID",
                f"分镜中存在重复的 shot_id：{shot_id}",
                source="storyboard_service",
            )
        seen_ids.add(shot_id)
        try:
            scene_service._get_defn_or_404(conn, s.scene_id)
        except DomainError as exc:
            raise DomainError(
                "STORYBOARD_SHOT_INVALID",
                f"分镜镜头 {shot_id} 引用的场景不存在：{s.scene_id}",
                source="storyboard_service",
                details={"scene_id": s.scene_id, "shot_id": shot_id},
            ) from exc

        trow = conn.execute(
            "SELECT duration_us, revision FROM scene_timelines WHERE scene_id=?", (s.scene_id,)
        ).fetchone()
        if trow is None:
            raise DomainError(
                "STORYBOARD_SHOT_INVALID",
                f"场景 {s.scene_id} 尚未保存时间轴，无法加入分镜（请先在「动作与表情」保存时间轴）",
                source="storyboard_service",
                suggestion="为该场景保存时间轴（哪怕时长为正的事件区间）后再添加镜头",
                details={"scene_id": s.scene_id, "shot_id": shot_id},
            )
        tl_dur = int(trow["duration_us"])
        tl_rev = int(trow["revision"])
        audio_clips = ssnap.read_audio_clips_conn(conn, s.scene_id)
        audio_end_us = max((int(c.start_us) + int(c.duration_us) for c in audio_clips if not c.muted), default=0)
        available_end_us = max(tl_dur, audio_end_us)

        if available_end_us > 0:
            if int(s.trim_start_us) + int(s.duration_us) > available_end_us:
                raise DomainError(
                    "STORYBOARD_SHOT_INVALID",
                    (
                        f"镜头 {shot_id} 区间越界：trim_start_us({s.trim_start_us}) + duration_us({s.duration_us}) "
                        f"超过场景可用源时长 {available_end_us} us"
                    ),
                    source="storyboard_service",
                    details={
                        "shot_id": shot_id,
                        "scene_id": s.scene_id,
                        "available_end_us": available_end_us,
                    },
                )
        else:
            if int(s.trim_start_us) != 0:
                raise DomainError(
                    "STORYBOARD_SHOT_INVALID",
                    f"纯静态空区间场景 {s.scene_id} 的 trim_start_us 必须为 0",
                    source="storyboard_service",
                    details={"shot_id": shot_id, "scene_id": s.scene_id},
                )
        if int(s.fade_in_us) + int(s.fade_out_us) > int(s.duration_us):
            raise DomainError(
                "STORYBOARD_SHOT_INVALID",
                f"镜头 {shot_id} 的淡入与淡出时长之和超过 duration_us",
                source="storyboard_service",
            )
        canon.append(
            s.model_copy(
                update={
                    "scene_timeline_revision": tl_rev,
                    "trim_start_us": int(s.trim_start_us),
                    "duration_us": int(s.duration_us),
                    "fade_in_us": int(s.fade_in_us),
                    "fade_out_us": int(s.fade_out_us),
                }
            )
        )
    return canon


def save_storyboard(service: ProjectService, req: SaveStoryboardRequest) -> SaveStoryboardResult:
    media = service.get_current().project.settings
    fingerprint = content_sha256_hex(
        {
            "op": OP_SAVE_STORYBOARD,
            "base_revision": req.base_revision,
            "shots": [s.model_dump(mode="json") for s in req.shots],
        }
    )
    now_str = _now_iso()
    with service.operation_lock, closing(_open_conn(service)) as conn:
        with immediate_transaction(conn) as tx:
            _ensure_v7(tx)
            prior_json = _check_prior_command(tx, req.command_id, OP_SAVE_STORYBOARD, fingerprint)
            if prior_json is not None:
                base = SaveStoryboardResult.model_validate_json(prior_json)
                return base.model_copy(update={"idempotent_replay": True, "storyboard": base.storyboard.model_copy(update={"idempotent_replay": True})})

            _, current_rev, _ = _read_storyboard_row(tx)
            if int(req.base_revision) != current_rev:
                raise DomainError(
                    "STORYBOARD_REVISION_CONFLICT",
                    f"分镜保存被拒绝：当前 revision={current_rev}，请求 base_revision={req.base_revision}",
                    category="conflict",
                    source="storyboard_service",
                    suggestion="请重新读取最新分镜，确认合并后再保存",
                    details={"base_revision": req.base_revision, "current_revision": current_rev},
                )
            canon = validate_storyboard_shots_conn(tx, req.shots)
            next_rev = current_rev + 1
            payload_json = json.dumps([s.model_dump(mode="json") for s in canon], ensure_ascii=False)
            tx.execute(
                "INSERT INTO video_storyboards (storyboard_id, shots_json, revision, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(storyboard_id) DO UPDATE SET shots_json=excluded.shots_json, revision=excluded.revision, updated_at=excluded.updated_at",
                (STORYBOARD_SINGLETON_ID, payload_json, next_rev, now_str),
            )
            view = _storyboard_view(canon, next_rev, datetime.fromisoformat(now_str), media, replay=False)
            result = SaveStoryboardResult(committed=True, idempotent_replay=False, revision=next_rev, storyboard=view)
            _insert_journal(tx, req.command_id, OP_SAVE_STORYBOARD, fingerprint, result.model_dump_json(), next_rev, now_str)
            return result
