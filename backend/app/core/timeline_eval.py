"""时间轴事件求值、表情覆盖合并与场景时间轴纯校验内核（无 DB/网络副作用，不修改输入）。"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from fractions import Fraction

from pydantic import Field

from app.core.errors import DomainError
from app.core.timebase import (
    detect_channel_overlaps,
    frame_time_us_exact,
    span_end_us_exact,
    span_start_us_exact,
)
from app.schemas.base import BaseSchema
from app.schemas.character import CharacterComponent
from app.schemas.motion import (
    ExpressionMapping,
    ExpressionPartOverride,
    SaveSceneTimelineRequest,
)
from app.schemas.scene import CameraState, SceneNode
from app.schemas.text import ColorValue
from app.schemas.time import OverlapConflict, RationalValue, TimelineOverlapItem
from app.schemas.timeline import (
    CameraMotionParams,
    EasingName,
    TimelineEventEntity,
)

CAMERA_TARGET_ID = "scene_camera"
SHAKE_AMPLITUDE_PX = 12.0
SHAKE_BUCKET_US = 33333

_MOTION_FIELDS: tuple[tuple[str, str], ...] = (
    ("x", "target_x"),
    ("y", "target_y"),
    ("scale_x", "target_scale_x"),
    ("scale_y", "target_scale_y"),
    ("rotation", "target_rotation"),
    ("opacity", "target_opacity"),
)


class EvaluatedMotionState(BaseSchema):
    node_id: str
    x: float
    y: float
    scale_x: float
    scale_y: float
    rotation: float
    opacity: float


class EvaluatedExpressionState(BaseSchema):
    node_id: str
    expression: str  # ExpressionName 字符串值


class EvaluatedCameraState(BaseSchema):
    x: float
    y: float
    zoom: float
    rotation_deg: float


class EvaluatedVisemeState(BaseSchema):
    node_id: str
    viseme: str


class TimelineEvaluationResult(BaseSchema):
    time_us: int
    t_numerator: int
    t_denominator: int
    motions: list[EvaluatedMotionState]
    expressions: list[EvaluatedExpressionState]
    camera: EvaluatedCameraState
    visemes: list[EvaluatedVisemeState] = Field(default_factory=list)


def exact_time_us(time_us: int, fps_num: int, fps_den: int, frame_index: int | None = None) -> Fraction:
    if time_us < 0:
        raise DomainError("INVALID_TIME_SPAN", f"time_us 不能为负：{time_us}", source="timeline_eval")
    if frame_index is not None:
        if frame_index < 0:
            raise DomainError("INVALID_TIME_SPAN", f"frame_index 不能为负：{frame_index}", source="timeline_eval")
        return frame_time_us_exact(frame_index, fps_num, fps_den)
    return Fraction(int(time_us), 1)


def fraction_half_up_int(value: Fraction) -> int:
    """精确分数四舍五入（半向上）为整数，纯整数运算保证跨语言一致。"""
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def easing_factor(easing: EasingName | str, u: float) -> float:
    """三种确定性纯多项式缓动：u ∈ [0,1]。"""
    u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else float(u))
    if easing == "linear":
        return u
    if easing == "ease_in_out":
        return 3.0 * u * u - 2.0 * u * u * u
    if easing == "ease_out":
        inv = 1.0 - u
        return 1.0 - inv * inv
    raise DomainError("UNSUPPORTED_EASING", f"不支持的缓动类型：{easing}", source="timeline_eval")


def span_exact_bounds_us(span, fps_num: int, fps_den: int) -> tuple[Fraction, Fraction]:
    return (
        span_start_us_exact(span, fps_num, fps_den),
        span_end_us_exact(span, fps_num, fps_den),
    )


def resolve_event_bounds_us(
    ev: TimelineEventEntity,
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> tuple[Fraction, Fraction]:
    """解析场景时间轴事件的绝对时间区间（精确微秒分数）。

    audio_relative 模式：start = anchor_starts_us[clip_id] + anchor.offset_us（绝不叠加 span.start_us），
    时长取 span.duration_us 或帧跨度精确微秒差；映射缺失或解析后 start < 0 抛 409 AUDIO_ANCHOR_UNRESOLVED，
    时长 <= 0 抛 422 INVALID_TIME_SPAN。absolute 模式与原有 span_exact_bounds_us 完全一致。
    """
    if ev.anchor.anchor_mode == "audio_relative":
        mapping = audio_anchor_starts_us or {}
        clip_id = ev.anchor.audio_clip_instance_id or ""
        if not clip_id or clip_id not in mapping:
            raise DomainError(
                "AUDIO_ANCHOR_UNRESOLVED",
                f"时间轴事件 {ev.id} 的音频锚点 {clip_id or '(空)'} 未提供当前绝对起点，不能静默按 0 处理",
                category="conflict",
                source="timeline_eval",
                details={"event_id": ev.id, "audio_clip_instance_id": clip_id, "reason": "missing_anchor_mapping"},
            )
        start = Fraction(int(mapping[clip_id]), 1) + Fraction(int(ev.anchor.offset_us), 1)
        s_f, e_f = span_exact_bounds_us(ev.span, fps_num, fps_den)
        dur = e_f - s_f
        end = start + dur
        if start < 0:
            raise DomainError(
                "AUDIO_ANCHOR_UNRESOLVED",
                f"时间轴事件 {ev.id} 音频锚点解析后绝对起点为负（{start}µs）",
                category="conflict",
                source="timeline_eval",
                details={"event_id": ev.id, "audio_clip_instance_id": clip_id, "reason": "negative_resolved_start", "start_us": str(start)},
            )
        if end <= start:
            raise DomainError(
                "INVALID_TIME_SPAN",
                f"时间轴事件 {ev.id} 音频锚点解析后时长非正（start={start}us，end={end}us）",
                source="timeline_eval",
                details={"event_id": ev.id, "start_num": start.numerator, "start_den": start.denominator},
            )
        return start, end
    if ev.anchor.anchor_mode != "absolute":
        raise DomainError(
            "TIMELINE_EVENT_KIND_UNSUPPORTED",
            f"场景时间轴事件不支持锚点模式 {ev.anchor.anchor_mode}",
            source="timeline_eval",
            details={"event_id": ev.id},
        )
    return span_exact_bounds_us(ev.span, fps_num, fps_den)


def _event_sort_min_key(item: tuple[object, Fraction, Fraction]):
    """最小化键：priority 越大越优先，其次区间起点越大越优先，再按 id 字典序升序。"""
    ev, start, _end = item  # type: ignore[misc]
    return (-ev.priority, -start, ev.id)


def _ended_sort_min_key(item: tuple[object, Fraction, Fraction]):
    """已结束事件终值延续：结束时间越晚越优先，其次 priority 越大越优先，再按 id 升序。"""
    ev, _start, end = item  # type: ignore[misc]
    return (-end, -ev.priority, ev.id)


def evaluate_param_field(
    prepared: Sequence[tuple[object, Fraction, Fraction]],
    param_attr: str,
    base_val: float,
    t: Fraction,
) -> float:
    """按单目标字段求值：活跃区间插值 + 已结束终值状态延续（帧/微秒精确比较，纯多项式缓动）。"""
    specifying = [
        (ev, s, e)
        for (ev, s, e) in prepared
        if e > s and getattr(ev.params, param_attr) is not None  # type: ignore[attr-defined]
    ]
    active = [item for item in specifying if item[1] <= t < item[2]]
    if active:
        winner_ev, win_s, win_e = min(active, key=_event_sort_min_key)  # type: ignore[misc]
        prior_ended = [item for item in specifying if item[2] <= win_s]
        start_val = base_val
        if prior_ended:
            prev_ev = min(prior_ended, key=_ended_sort_min_key)[0]  # type: ignore[misc]
            start_val = float(getattr(prev_ev.params, param_attr))  # type: ignore[attr-defined]
        target_val = float(getattr(winner_ev.params, param_attr))  # type: ignore[attr-defined]
        u_frac = (t - win_s) / (win_e - win_s)
        u = float(u_frac)
        if u < 0.0:
            u = 0.0
        elif u > 1.0:
            u = 1.0
        k = easing_factor(winner_ev.easing, u)  # type: ignore[attr-defined]
        return start_val + (target_val - start_val) * k

    ended = [item for item in specifying if item[2] <= t]
    if ended:
        last_ev = min(ended, key=_ended_sort_min_key)[0]  # type: ignore[misc]
        return float(getattr(last_ev.params, param_attr))  # type: ignore[attr-defined]
    return float(base_val)


def _shake_offset(
    active_shake: list[tuple[object, Fraction, Fraction]],
    t: Fraction,
    seed: int,
) -> tuple[float, float]:
    if not active_shake:
        return (0.0, 0.0)
    winner, s, e = min(active_shake, key=_event_sort_min_key)  # type: ignore[misc]
    bucket = t // Fraction(SHAKE_BUCKET_US, 1)
    u = float((t - s) / (e - s))
    envelope = 1.0 - u
    if envelope < 0.0:
        envelope = 0.0
    ev_seed = winner.params.seed if winner.params.seed is not None else 0  # type: ignore[attr-defined]
    payload = f"{seed}:{ev_seed}:{bucket}:{winner.id}".encode("utf-8")  # type: ignore[attr-defined]
    digest = hashlib.sha256(payload).digest()
    dx_unit = (int.from_bytes(digest[0:4], "big") / 2147483648.0) - 1.0
    dy_unit = (int.from_bytes(digest[4:8], "big") / 2147483648.0) - 1.0
    return (dx_unit * SHAKE_AMPLITUDE_PX * envelope, dy_unit * SHAKE_AMPLITUDE_PX * envelope)


def evaluate_timeline_at(
    timeline_events: Sequence[TimelineEventEntity],
    scene_nodes: Sequence[SceneNode],
    camera_base: CameraState,
    *,
    time_us: int = 0,
    fps_num: int,
    fps_den: int,
    frame_index: int | None = None,
    seed: int = 0,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> TimelineEvaluationResult:
    """纯函数：计算给定时刻（或帧号）全部场景节点变换、角色实例表情与相机状态，不修改输入。"""
    t = exact_time_us(time_us, fps_num, fps_den, frame_index)
    t_int = fraction_half_up_int(t)

    motion_by_target: dict[str, list[tuple[object, Fraction, Fraction]]] = {}
    expr_by_target: dict[str, list[tuple[object, Fraction, Fraction]]] = {}
    viseme_by_target: dict[str, list[tuple[object, Fraction, Fraction]]] = {}
    pan_prepared: list[tuple[object, Fraction, Fraction]] = []
    zoom_prepared: list[tuple[object, Fraction, Fraction]] = []
    shake_active: list[tuple[object, Fraction, Fraction]] = []

    for ev in timeline_events:
        s, e = resolve_event_bounds_us(ev, fps_num, fps_den, audio_anchor_starts_us)
        if ev.event_kind == "motion":
            motion_by_target.setdefault(ev.target_instance_id, []).append((ev, s, e))
        elif ev.event_kind == "expression":
            expr_by_target.setdefault(ev.target_instance_id, []).append((ev, s, e))
        elif ev.event_kind == "camera":
            if ev.target_instance_id != CAMERA_TARGET_ID:
                continue
            kind = ev.params.kind  # type: ignore[union-attr]
            if kind == "camera_pan":
                pan_prepared.append((ev, s, e))
            elif kind == "camera_zoom":
                zoom_prepared.append((ev, s, e))
            elif kind == "camera_shake" and s <= t < e:
                shake_active.append((ev, s, e))
        elif ev.event_kind == "lip_sync":
            viseme_by_target.setdefault(ev.target_instance_id, []).append((ev, s, e))

    motions: list[EvaluatedMotionState] = []
    expressions: list[EvaluatedExpressionState] = []
    for node in scene_nodes:
        mt = motion_by_target.get(node.node_id, [])
        motions.append(
            EvaluatedMotionState(
                node_id=node.node_id,
                x=evaluate_param_field(mt, "target_x", node.transform.x, t),
                y=evaluate_param_field(mt, "target_y", node.transform.y, t),
                scale_x=evaluate_param_field(mt, "target_scale_x", node.transform.scale_x, t),
                scale_y=evaluate_param_field(mt, "target_scale_y", node.transform.scale_y, t),
                rotation=evaluate_param_field(mt, "target_rotation", node.transform.rotation, t),
                opacity=evaluate_param_field(mt, "target_opacity", node.opacity, t),
            )
        )
        active_expr = [item for item in expr_by_target.get(node.node_id, []) if item[1] <= t < item[2]]
        if active_expr and node.node_kind == "character_instance":
            win_ev = min(active_expr, key=_event_sort_min_key)[0]  # type: ignore[misc]
            expr_val = win_ev.params.expression  # type: ignore[union-attr,attr-defined]
        else:
            expr_val = node.base_expression
        expressions.append(EvaluatedExpressionState(node_id=node.node_id, expression=str(expr_val)))

    cam_x = evaluate_param_field(pan_prepared, "target_x", camera_base.x, t)
    cam_y = evaluate_param_field(pan_prepared, "target_y", camera_base.y, t)
    cam_zoom = evaluate_param_field(zoom_prepared, "target_zoom", camera_base.zoom, t)
    shake_dx, shake_dy = _shake_offset(shake_active, t, seed)

    visemes: list[EvaluatedVisemeState] = []
    for node in scene_nodes:
        if node.node_kind != "character_instance":
            continue
        v_items = viseme_by_target.get(node.node_id)
        if not v_items:
            continue
        v_active = [item for item in v_items if item[1] <= t < item[2]]
        v_val = str(min(v_active, key=_event_sort_min_key)[0].params.viseme) if v_active else "REST"  # type: ignore[union-attr]
        visemes.append(EvaluatedVisemeState(node_id=node.node_id, viseme=v_val))

    return TimelineEvaluationResult(
        time_us=t_int,
        t_numerator=t.numerator,
        t_denominator=t.denominator,
        motions=motions,
        expressions=expressions,
        camera=EvaluatedCameraState(
            x=cam_x + shake_dx,
            y=cam_y + shake_dy,
            zoom=cam_zoom,
            rotation_deg=camera_base.rotation_deg,
        ),
        visemes=visemes,
    )


def apply_expression_overrides(
    components: Sequence[CharacterComponent],
    overrides: Sequence[ExpressionPartOverride],
) -> list[CharacterComponent]:
    """纯函数：把某表情的部件覆盖合并到角色部件列表的深拷贝，绝不修改输入。"""
    by_comp: dict[str, ExpressionPartOverride] = {ov.component_id: ov for ov in overrides}
    result: list[CharacterComponent] = []
    for c in components:
        clone = c.model_copy(deep=True)
        ov = by_comp.get(c.component_id)
        if ov is not None:
            if ov.asset_id is not None and ov.asset_revision is not None:
                clone.asset_id = ov.asset_id
                clone.asset_revision = ov.asset_revision
            t = clone.transform
            if ov.override_x is not None:
                t.x = ov.override_x
            if ov.override_y is not None:
                t.y = ov.override_y
            if ov.override_scale_x is not None:
                t.scale_x = ov.override_scale_x
            if ov.override_scale_y is not None:
                t.scale_y = ov.override_scale_y
            if ov.override_rotation is not None:
                t.rotation = ov.override_rotation
            if ov.override_opacity is not None:
                clone.opacity = ov.override_opacity
            if ov.override_visible is not None:
                clone.layer.visible = ov.override_visible
        result.append(clone)
    return result


def find_overrides_for_expression(
    mappings: Sequence[ExpressionMapping],
    expression: str,
) -> list[ExpressionPartOverride]:
    for m in mappings:
        if m.expression == expression:
            return m.overrides
    return []


def apply_viseme_overrides(
    components: Sequence[CharacterComponent],
    viseme: str | None,
) -> list[CharacterComponent]:
    """纯函数：按 8 视素标签切换嘴型部件显隐（在表情覆盖之后叠加），绝不修改输入。

    - viseme=None 或角色未标记任何 viseme 部件：原样深拷贝返回；
    - 有标记部件且存在与目标视素相等者：匹配项 layer.visible=True，其余标记项 layer.visible=False；
    - 无直接匹配但存在 REST 标记部件：回落显示 REST（其余标记项隐藏）；
    - 连 REST 也未标记：保持各标记部件原有 layer.visible 不变。
    """
    if viseme is None:
        return [c.model_copy(deep=True) for c in components]
    tagged = [c for c in components if c.viseme is not None]
    if not tagged:
        return [c.model_copy(deep=True) for c in components]
    target_tag: str | None = str(viseme)
    has_match = any(str(c.viseme) == target_tag for c in tagged)
    has_rest = any(str(c.viseme) == "REST" for c in tagged)
    result: list[CharacterComponent] = []
    for c in components:
        clone = c.model_copy(deep=True)
        if clone.viseme is not None:
            tag = str(clone.viseme)
            if has_match:
                clone.layer.visible = tag == target_tag
            elif has_rest:
                clone.layer.visible = tag == "REST"
            # 无匹配且无 REST：保持原 layer.visible 不变
        result.append(clone)
    return result


def scene_hierarchy_nodes(nodes: Sequence[SceneNode]) -> list:
    from app.schemas.geometry import HierarchyNode

    return [
        HierarchyNode(
            id=n.node_id,
            parent_id=n.parent_node_id,
            transform=n.transform,
            geometry=n.geometry,
            layer_order=n.layer.layer_order,
        )
        for n in nodes
    ]


def validate_scene_tree(nodes: Sequence[SceneNode]) -> None:
    """校验场景节点树：唯一 ID、父级存在（同场景）、无环、无自环（复用 1A 变换内核）。"""
    from app.core import transform as tf

    tf.evaluate_hierarchy(scene_hierarchy_nodes(nodes))


SCENE_TIMELINE_EVENT_KINDS = ("motion", "expression", "camera", "text", "lip_sync")


def _detect_events_overlap(
    events: Sequence[TimelineEventEntity],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None,
) -> list[OverlapConflict]:
    """与 timebase.detect_channel_overlaps 完全一致的整数刻度（1/fps_num 微秒）重叠检测。

    由于 absolute 的 MicrosecondSpan 与 FrameSpan 以及 audio_relative 的锚点起点+偏移均为整数微秒，
    s_us * fps_num 与 e_us * fps_num 恒为精确整数（FrameSpan 的 e_us*fps_num 同样为整数）。
    """
    groups: dict[tuple[str, str], list[tuple[str, int, int, bool]]] = {}
    for ev in events:
        s, e = resolve_event_bounds_us(ev, fps_num, fps_den, audio_anchor_starts_us)
        s_tick = int(s * fps_num)
        e_tick = int(e * fps_num)
        groups.setdefault((ev.target_instance_id, ev.channel), []).append((ev.id, s_tick, e_tick, ev.allow_overlap))

    conflicts: list[OverlapConflict] = []
    for (target_id, channel), group in sorted(groups.items()):
        prepared = sorted(group, key=lambda x: x[0])
        count = len(prepared)
        for i in range(count):
            id1, s1, e1, al1 = prepared[i]
            for j in range(i + 1, count):
                id2, s2, e2, al2 = prepared[j]
                start_tick = s1 if s1 >= s2 else s2
                end_tick = e1 if e1 <= e2 else e2
                if start_tick >= end_tick:
                    continue
                conflicts.append(
                    OverlapConflict(
                        target_instance_id=target_id,
                        channel=channel,
                        event_a_id=id1,
                        event_b_id=id2,
                        overlap_start_us=RationalValue.from_fraction(Fraction(start_tick, fps_num)),
                        overlap_end_us=RationalValue.from_fraction(Fraction(end_tick, fps_num)),
                        warning_only=bool(al1 and al2),
                    )
                )
    conflicts.sort(key=lambda c: (c.target_instance_id, c.channel, c.event_a_id, c.event_b_id))
    return conflicts


def validate_scene_timeline_events(
    scene: SceneNode | object,
    nodes: Sequence[SceneNode],
    events: Sequence[TimelineEventEntity],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> None:
    """校验场景时间轴事件：类型白名单、absolute/audio_relative 锚点、目标存在与类型匹配、硬重叠冲突。

    audio_relative 事件通过 audio_anchor_starts_us（通常来自当前场景真实音频片段实例起点）解析；
    未提供该 clip 映射时抛 409 AUDIO_ANCHOR_UNRESOLVED，绝不静默当 t=0 处理。
    """
    node_kind_by_id = {n.node_id: n.node_kind for n in nodes}
    for ev in events:
        if ev.event_kind not in SCENE_TIMELINE_EVENT_KINDS:
            raise DomainError(
                "TIMELINE_EVENT_KIND_UNSUPPORTED",
                f"场景时间轴不支持 {ev.event_kind} 事件",
                source="timeline_eval",
                details={"event_id": ev.id},
            )
        if ev.anchor.anchor_mode not in ("absolute", "audio_relative"):
            raise DomainError(
                "TIMELINE_EVENT_KIND_UNSUPPORTED",
                f"场景时间轴事件不支持锚点模式 {ev.anchor.anchor_mode}",
                source="timeline_eval",
                details={"event_id": ev.id},
            )
        if ev.event_kind == "lip_sync" and ev.channel != "lip_sync":
            raise DomainError(
                "TIMELINE_EVENT_KIND_UNSUPPORTED",
                f"lip_sync 事件 channel 必须为 'lip_sync'，当前为 {ev.channel}",
                source="timeline_eval",
                details={"event_id": ev.id},
            )
        tid = ev.target_instance_id
        if ev.event_kind == "motion":
            if tid not in node_kind_by_id:
                raise DomainError(
                    "TIMELINE_TARGET_NOT_FOUND",
                    f"motion 事件目标节点不存在：{tid}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid},
                )
        elif ev.event_kind == "expression":
            if tid not in node_kind_by_id:
                raise DomainError(
                    "TIMELINE_TARGET_NOT_FOUND",
                    f"expression 事件目标角色实例不存在：{tid}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid},
                )
            if node_kind_by_id[tid] != "character_instance":
                raise DomainError(
                    "TIMELINE_TARGET_TYPE_MISMATCH",
                    f"expression 事件目标必须是角色实例（character_instance），当前为 {node_kind_by_id[tid]}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid, "node_kind": node_kind_by_id[tid]},
                )
        elif ev.event_kind == "lip_sync":
            if tid not in node_kind_by_id:
                raise DomainError(
                    "TIMELINE_TARGET_NOT_FOUND",
                    f"lip_sync 事件目标角色实例不存在：{tid}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid},
                )
            if node_kind_by_id[tid] != "character_instance":
                raise DomainError(
                    "TIMELINE_TARGET_TYPE_MISMATCH",
                    f"lip_sync 事件目标必须是角色实例（character_instance），当前为 {node_kind_by_id[tid]}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid, "node_kind": node_kind_by_id[tid]},
                )
        elif ev.event_kind == "text":
            if tid not in node_kind_by_id:
                raise DomainError(
                    "TIMELINE_TARGET_NOT_FOUND",
                    f"text 事件目标文字节点不存在：{tid}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid},
                )
            if node_kind_by_id[tid] != "text":
                raise DomainError(
                    "TIMELINE_TARGET_TYPE_MISMATCH",
                    f"text 事件目标必须是文字节点（text），当前为 {node_kind_by_id[tid]}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid, "node_kind": node_kind_by_id[tid]},
                )
        elif ev.event_kind == "camera":
            if tid != CAMERA_TARGET_ID:
                raise DomainError(
                    "TIMELINE_TARGET_TYPE_MISMATCH",
                    f"camera 事件 target_instance_id 必须为 {CAMERA_TARGET_ID}，当前为 {tid}",
                    source="timeline_eval",
                    details={"event_id": ev.id, "target_instance_id": tid},
                )

    conflicts = _detect_events_overlap(events, fps_num, fps_den, audio_anchor_starts_us)
    hard = [c for c in conflicts if not c.warning_only]
    if hard:
        pair_ids = sorted({pid for c in hard for pid in (c.event_a_id, c.event_b_id)})
        raise DomainError(
            "TIMELINE_OVERLAP_CONFLICT",
            f"时间轴存在 {len(hard)} 组同目标同通道硬重叠冲突（{', '.join(pair_ids)}）",
            category="conflict",
            source="timeline_eval",
            suggestion="调整事件时间区间或显式开启双方 allow_overlap 后再保存",
            details={
                "event_ids": pair_ids,
                "conflict_count": len(hard),
                "first_pair": [hard[0].event_a_id, hard[0].event_b_id],
                "target_instance_id": hard[0].target_instance_id,
                "channel": hard[0].channel,
            },
        )


def soft_overlap_conflicts(
    events: Sequence[TimelineEventEntity],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> list[OverlapConflict]:
    """返回 warning_only=True 的软重叠冲突列表（供服务层转 ApiWarning）。"""
    return [c for c in _detect_events_overlap(events, fps_num, fps_den, audio_anchor_starts_us) if c.warning_only]

class EvaluatedHighlight(BaseSchema):
    from_char: int = Field(ge=0)
    to_char: int = Field(ge=0)
    color: ColorValue


class EvaluatedTextAnimation(BaseSchema):
    node_id: str
    visible_grapheme_count: int | None = Field(default=None, ge=0)
    highlight: EvaluatedHighlight | None = None
    highlight_event_id: str | None = None


def _easing_fraction_exact(easing: EasingName | str, u_frac: Fraction) -> Fraction:
    """精确分数多项式缓动（与 easing_factor 数学公式同源，纯有理数运算零浮点漂移）。"""
    if easing == "linear":
        return u_frac
    if easing == "ease_in_out":
        return 3 * u_frac * u_frac - 2 * u_frac * u_frac * u_frac
    if easing == "ease_out":
        inv = 1 - u_frac
        return 1 - inv * inv
    raise DomainError("UNSUPPORTED_EASING", f"不支持的缓动类型：{easing}", source="timeline_eval")


def _tw_target_end(ev: object, total_graphemes: int) -> int:
    end_chars = ev.params.end_chars  # type: ignore[attr-defined]
    return total_graphemes if end_chars is None else int(end_chars)


def evaluate_text_events_at(
    timeline_events: Sequence[TimelineEventEntity],
    target_node_id: str,
    total_graphemes: int,
    *,
    time_us: int,
    fps_num: int,
    fps_den: int,
    frame_index: int | None = None,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> EvaluatedTextAnimation:
    """纯函数求值某文字节点在时刻 t 的逐字显示数量与字幕高亮范围。

    - typewriter：开始前取最近未开始事件的 start_chars；区间内精确插值并半向上取整；
      区间结束后终值延续（end_chars=None 取当前有效文本 grapheme 总数）；无 typewriter 事件返回 None（全部显示）。
    - highlight：仅活跃区间 [start, end) 生效；重叠按 (priority 降序, start 降序, id 升序) 单胜者；索引按 grapheme 夹取。
    """
    t = exact_time_us(time_us, fps_num, fps_den, frame_index)
    tw_items: list[tuple[object, Fraction, Fraction]] = []
    hl_active: list[tuple[object, Fraction, Fraction]] = []
    for ev in timeline_events:
        if ev.event_kind != "text" or ev.target_instance_id != target_node_id:
            continue
        s, e = resolve_event_bounds_us(ev, fps_num, fps_den, audio_anchor_starts_us)
        if ev.channel == "typewriter":
            tw_items.append((ev, s, e))
        elif ev.channel == "highlight" and s <= t < e:
            hl_active.append((ev, s, e))

    visible_count: int | None = None
    if tw_items:
        active_tw = [item for item in tw_items if item[1] <= t < item[2]]
        if active_tw:
            win_ev, win_s, win_e = min(active_tw, key=_event_sort_min_key)  # type: ignore[arg-type]
            prior_ended = [item for item in tw_items if item[2] <= win_s]
            if prior_ended:
                prev_ev = min(prior_ended, key=_ended_sort_min_key)[0]  # type: ignore[arg-type]
                start_v = _tw_target_end(prev_ev, total_graphemes)
            else:
                start_v = int(win_ev.params.start_chars)  # type: ignore[attr-defined]
            end_v = _tw_target_end(win_ev, total_graphemes)
            u_frac = (t - win_s) / (win_e - win_s)
            k_frac = _easing_fraction_exact(win_ev.easing, u_frac)  # type: ignore[attr-defined]
            val_frac = Fraction(start_v, 1) + Fraction(end_v - start_v, 1) * k_frac
            visible_count = fraction_half_up_int(val_frac)
        else:
            ended_tw = [item for item in tw_items if item[2] <= t]
            if ended_tw:
                last_ev = min(ended_tw, key=_ended_sort_min_key)[0]  # type: ignore[arg-type]
                visible_count = _tw_target_end(last_ev, total_graphemes)
            else:
                first_ev = min(tw_items, key=lambda item: (item[1], item[0].id))[0]  # type: ignore[attr-defined]
                visible_count = int(first_ev.params.start_chars)  # type: ignore[attr-defined]
        visible_count = max(0, min(total_graphemes, int(visible_count)))

    highlight_out: EvaluatedHighlight | None = None
    highlight_eid: str | None = None
    if hl_active:
        win_h = min(hl_active, key=_event_sort_min_key)[0]
        fc = max(0, min(total_graphemes, int(win_h.params.from_char)))  # type: ignore[attr-defined]
        tc = max(0, min(total_graphemes, int(win_h.params.to_char)))  # type: ignore[attr-defined]
        if tc > fc:
            highlight_out = EvaluatedHighlight(from_char=fc, to_char=tc, color=win_h.params.color)  # type: ignore[attr-defined]
            highlight_eid = win_h.id  # type: ignore[attr-defined]

    return EvaluatedTextAnimation(
        node_id=target_node_id,
        visible_grapheme_count=visible_count,
        highlight=highlight_out,
        highlight_event_id=highlight_eid,
    )


__all__ = [
    "CAMERA_TARGET_ID",
    "SHAKE_AMPLITUDE_PX",
    "SHAKE_BUCKET_US",
    "EvaluatedMotionState",
    "EvaluatedExpressionState",
    "EvaluatedCameraState",
    "EvaluatedVisemeState",
    "TimelineEvaluationResult",
    "resolve_event_bounds_us",
    "exact_time_us",
    "fraction_half_up_int",
    "easing_factor",
    "span_exact_bounds_us",
    "evaluate_param_field",
    "evaluate_timeline_at",
    "apply_expression_overrides",
    "apply_viseme_overrides",
    "find_overrides_for_expression",
    "validate_scene_tree",
    "validate_scene_timeline_events",
    "soft_overlap_conflicts",
    "evaluate_text_events_at",
    "EvaluatedTextAnimation",
    "EvaluatedHighlight",
    "SaveSceneTimelineRequest",
    "CameraMotionParams",
]
