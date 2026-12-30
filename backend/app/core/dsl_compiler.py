"""外部剧本 Animation DSL 纯编译内核（Python/TS 同构；零磁盘/数据库/网络副作用）。"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP
from fractions import Fraction
from typing import Any, Mapping, Sequence

from pydantic import TypeAdapter, ValidationError

from app.core.errors import DomainError
from app.core.timebase import (
    align_seconds_to_frame_explicit,
    seconds_to_us,
    span_end_us_exact,
    span_start_us_exact,
)
from app.core.timeline_eval import (
    CAMERA_TARGET_ID,
    resolve_event_bounds_us,
    soft_overlap_conflicts,
    validate_scene_timeline_events,
)
from app.schemas.api import ApiWarning
from app.schemas.dsl import (
    AnimationDslDocument,
    DslCompileResult,
    DslResolvedItemInfo,
    DslTimelineItem,
    HardConflictInfo,
)
from app.schemas.time import AudioAnchor, FrameSpan, MicrosecondSpan, RationalValue
from app.schemas.timeline import (
    CameraMotionParams,
    ExpressionTimelineEvent,
    CameraTimelineEvent,
    LipSyncTimelineEvent,
    TextTimelineEvent,
    TimelineEventEntity,
    TransformMotionEvent,
)

_PLAIN_DEC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_ROUND_MAP = {
    "half_even": ROUND_HALF_EVEN,
    "half_up": ROUND_HALF_UP,
    "floor": ROUND_FLOOR,
    "ceil": ROUND_CEILING,
}
_DEFAULT_TRACK = {
    "motion": "track_motion",
    "expression": "track_expression",
    "camera": "track_camera",
    "lip_sync": "track_lip_sync",
    "text": "track_text",
}

_EV_ADAPTER = TypeAdapter(TimelineEventEntity)


def _coerce_events(seq: Sequence[Any]) -> list[TimelineEventEntity]:
    out: list[TimelineEventEntity] = []
    for e in seq:
        out.append(_EV_ADAPTER.validate_python(e))
    return out

_MOTION_CHANNELS = frozenset({"position", "rotation", "scale", "opacity"})


def canonical_json_sha256(obj: Any) -> str:
    text = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_dsl_document_json(text: str) -> AnimationDslDocument:
    """解析 DSL JSON 文本；非法 JSON/非对象/Schema 不符统一抛 422 DSL_DOCUMENT_INVALID，不回显超大原文。"""
    if not isinstance(text, str) or not text.strip():
        raise DomainError("DSL_DOCUMENT_INVALID", "DSL JSON 文本不能为空", source="dsl_compiler", details={"reason": "empty_text"})
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        snippet = str(exc)[:200]
        raise DomainError("DSL_DOCUMENT_INVALID", f"DSL JSON 解析失败：{snippet}", source="dsl_compiler", details={"reason": "json_decode_error"}) from exc
    if not isinstance(data, dict):
        raise DomainError("DSL_DOCUMENT_INVALID", "DSL 文档根节点必须是 JSON 对象", source="dsl_compiler", details={"reason": "root_not_object"})
    try:
        return AnimationDslDocument.model_validate(data)
    except ValidationError as e:
        errs = e.errors(include_url=False)
        first = errs[0] if errs else {}
        loc = ".".join(str(x) for x in first.get("loc", ()))
        msg = str(first.get("msg", ""))[:240]
        info = f"loc={loc}; msg={msg}".encode("utf-8")[:480].decode("utf-8", errors="ignore")
        raise DomainError(
            "DSL_DOCUMENT_INVALID",
            f"DSL Schema 校验失败（{e.error_count()} 处）：{info}"[:500],
            source="dsl_compiler",
            details={"error_count": e.error_count(), "first_loc": loc[:120]},
        ) from e


def _seconds_to_us_allow_negative(seconds: str, rounding: str | None) -> int:
    s = seconds.strip()
    if not _PLAIN_DEC_RE.fullmatch(s):
        raise DomainError("TIME_INVALID_DECIMAL", f"时间值必须是普通十进制字符串（不支持科学计数法或特殊值）：{s!r}", source="dsl_compiler")
    if not s.startswith("-"):
        return seconds_to_us(s, allow_round=(rounding is not None), rounding_mode=rounding or "half_even")
    # 负偏移秒（仅允许 anchor.offset）：精确按 Decimal 计算并按指定 rounding 模式舍入
    mag = s[1:]
    try:
        us_dec = Decimal(mag) * Decimal(1_000_000)
    except InvalidOperation as exc:
        raise DomainError("TIME_INVALID_DECIMAL", f"无法解析偏移秒数：{s!r}", source="dsl_compiler") from exc
    signed_us = -us_dec
    integral = signed_us.to_integral_value()
    if signed_us == integral:
        return int(integral)
    if rounding is None:
        raise DomainError(
            "TIME_PRECISION_OVERFLOW",
            f"偏移时间 {s} 秒换算为 {signed_us} 微秒，超出整数微秒精度（最多 6 位小数秒）",
            source="dsl_compiler",
            suggestion="减少小数位数，或显式指定 anchor/事件 rounding 模式",
        )
    return int(signed_us.quantize(Decimal("1"), rounding=_ROUND_MAP[rounding]))


def _resolve_target(item: DslTimelineItem, nodes: Sequence[Any], *, semantic_check: bool) -> str:
    if item.kind == "camera":
        if item.target in (CAMERA_TARGET_ID, "camera"):
            return CAMERA_TARGET_ID
        # 若用户给了其它 target，交给语义校验器报类型不匹配；semantic_check=False 时直接沿用供预检报告收集
        exact = [n for n in nodes if getattr(n, "node_id", None) == item.target]
        if len(exact) == 1:
            return str(exact[0].node_id)
        if semantic_check:
            # 与校验器一致的类型不匹配错误
            raise DomainError(
                "TIMELINE_TARGET_TYPE_MISMATCH",
                f"camera 事件 target_instance_id 必须为 {CAMERA_TARGET_ID}，当前为 {item.target}",
                source="dsl_compiler",
                details={"target_instance_id": item.target},
            )
        return item.target

    by_id = [n for n in nodes if getattr(n, "node_id", None) == item.target]
    if len(by_id) == 1:
        return str(by_id[0].node_id)
    if len(by_id) > 1 and semantic_check:
        raise DomainError("DSL_TARGET_AMBIGUOUS", f"目标 node_id 匹配多个节点：{item.target}", source="dsl_compiler")
    by_name = [n for n in nodes if getattr(n, "name", None) == item.target]
    if len(by_name) == 1:
        return str(by_name[0].node_id)
    if len(by_name) > 1:
        if semantic_check:
            raise DomainError(
                "DSL_TARGET_AMBIGUOUS",
                f"目标名称「{item.target}」匹配到 {len(by_name)} 个同名节点，请改用 node_id",
                source="dsl_compiler",
                suggestion="在场景中重命名重复节点，或在 DSL target 中填写精确 node_id",
                details={"target": item.target, "matched_count": len(by_name)},
            )
        return str(by_name[0].node_id)
    if semantic_check:
        raise DomainError(
            "TIMELINE_TARGET_NOT_FOUND",
            f"DSL 目标「{item.target}」在场景中未找到（支持 node_id 或唯一节点名称）",
            source="dsl_compiler",
            details={"target": item.target},
        )
    return item.target


def _compile_item(item: DslTimelineItem, doc_seed: int, fps_num: int, fps_den: int, doc_rounding: str | None = None) -> tuple:
    eff_rounding = item.rounding if item.rounding is not None else doc_rounding
    # 字段冲突检查（基于用户显式传入字段集合）
    fields_set = item.model_fields_set
    if item.time_mode == "frames":
        if "start" in fields_set or "duration" in fields_set or item.start_frame is None or item.duration_frames is None:
            raise DomainError("DSL_FIELD_CONFLICT", "time_mode='frames' 必须使用 start_frame/duration_frames，不能与 start/duration 混用", source="dsl_compiler")
        span: Any = FrameSpan(start_frame=int(item.start_frame), duration_frames=int(item.duration_frames))
        time_mode_resolved = "frame"
    else:
        if item.start_frame is not None or item.duration_frames is not None:
            raise DomainError("DSL_FIELD_CONFLICT", "time_mode='seconds' 不能与非空 start_frame/duration_frames 混用", source="dsl_compiler")
        if item.align_to == "microsecond":
            dur_us = seconds_to_us(item.duration, allow_round=(eff_rounding is not None), rounding_mode=eff_rounding or "half_even")
            span = MicrosecondSpan(start_us=0, duration_us=dur_us)
            # 先按 absolute 语义填 start_us；audio_relative 下 resolve_event_bounds_us 忽略 span.start_us，固定为 0 语义最清晰
            if item.anchor.mode == "absolute":
                start_us = seconds_to_us(item.start, allow_round=(eff_rounding is not None), rounding_mode=eff_rounding or "half_even")
                span = MicrosecondSpan(start_us=start_us, duration_us=dur_us)
            time_mode_resolved = "microsecond"
        else:
            dur_frames = align_seconds_to_frame_explicit(item.duration, fps_num, fps_den, mode=item.frame_rounding)
            start_frame = 0 if item.anchor.mode == "audio_relative" else align_seconds_to_frame_explicit(item.start, fps_num, fps_den, mode=item.frame_rounding)
            span = FrameSpan(start_frame=start_frame, duration_frames=dur_frames)
            time_mode_resolved = "frame"

    if item.anchor.offset is not None and item.anchor.offset_us is not None:
        raise DomainError("DSL_FIELD_CONFLICT", "anchor.offset 与 anchor.offset_us 不能同时指定", source="dsl_compiler")
    offset_us = 0
    if item.anchor.offset_us is not None:
        offset_us = int(item.anchor.offset_us)
    elif item.anchor.offset is not None:
        offset_us = _seconds_to_us_allow_negative(item.anchor.offset, eff_rounding)
    anchor = AudioAnchor(
        anchor_mode=item.anchor.mode,
        audio_clip_instance_id=item.anchor.audio_clip_instance_id if item.anchor.mode == "audio_relative" else None,
        offset_us=offset_us,
    )

    # 通道与参数模型推导
    if item.kind == "motion":
        p = item.params
        groups = []
        if p.target_x is not None or p.target_y is not None:
            groups.append("position")
        if p.target_rotation is not None:
            groups.append("rotation")
        if p.target_scale_x is not None or p.target_scale_y is not None:
            groups.append("scale")
        if p.target_opacity is not None:
            groups.append("opacity")
        if item.channel is not None:
            if item.channel not in _MOTION_CHANNELS:
                raise DomainError("DSL_FIELD_CONFLICT", f"motion channel 不允许为 {item.channel}", source="dsl_compiler")
            channel = item.channel
        elif len(groups) == 1:
            channel = groups[0]
        else:
            raise DomainError("DSL_FIELD_CONFLICT", f"motion 同时指定多组变换字段（{', '.join(groups)}）时必须显式指定 channel", source="dsl_compiler")
        event_kind = "motion"
        cls = TransformMotionEvent
        params_model = p
    elif item.kind == "expression":
        channel = "expression"
        event_kind = "expression"
        cls = ExpressionTimelineEvent
        params_model = item.params
    elif item.kind == "camera":
        p = item.params
        params_model = CameraMotionParams(
            kind=p.kind, target_x=p.target_x, target_y=p.target_y, target_zoom=p.target_zoom,
            seed=p.seed if p.seed is not None else doc_seed,
        )
        channel = "camera"
        event_kind = "camera"
        cls = CameraTimelineEvent
    elif item.kind == "lip_sync":
        channel = "lip_sync"
        event_kind = "lip_sync"
        cls = LipSyncTimelineEvent
        params_model = item.params
    else:
        p = item.params
        expected_ch = "typewriter" if p.kind == "typewriter" else "highlight"
        if item.channel is not None and item.channel != expected_ch:
            raise DomainError("DSL_FIELD_CONFLICT", f"text params.kind={p.kind} 对应 channel={expected_ch}，不能指定 channel={item.channel}", source="dsl_compiler")
        channel = expected_ch
        event_kind = "text"
        cls = TextTimelineEvent
        params_model = p

    if item.channel is not None and item.kind != "motion" and item.channel != channel:
        raise DomainError("DSL_FIELD_CONFLICT", f"kind={item.kind} 的 channel 必须为 {channel}，当前为 {item.channel}", source="dsl_compiler")
    track_id = item.track_id or _DEFAULT_TRACK[item.kind]
    return event_kind, channel, track_id, anchor, span, params_model, time_mode_resolved, cls


def _make_event_id(doc_seed: int, index: int, resolved_target: str, track_id: str, channel: str, span: Any, anchor: AudioAnchor, item: DslTimelineItem) -> str:
    s0 = span.start_us if span.mode == "microsecond" else span.start_frame
    d0 = span.duration_us if span.mode == "microsecond" else span.duration_frames
    seed_arr = [
        str(doc_seed), str(index), resolved_target, track_id, channel, span.mode, str(s0), str(d0),
        anchor.anchor_mode, anchor.audio_clip_instance_id or "", str(anchor.offset_us), str(item.priority),
        "1" if item.allow_overlap else "0", item.easing, item.kind,
    ]
    raw = json.dumps(seed_arr, ensure_ascii=False, separators=(",", ":"))
    return "evt_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _soft_warnings(events: Sequence[TimelineEventEntity], fps_num: int, fps_den: int, audio_map: Mapping[str, int] | None) -> list[ApiWarning]:
    out: list[ApiWarning] = []
    try:
        softs = soft_overlap_conflicts(events, fps_num, fps_den, audio_map)
    except DomainError:
        return []
    for c in softs:
        out.append(
            ApiWarning(
                code="TIMELINE_OVERLAP_WARNING",
                message=f"软重叠提示：目标 {c.target_instance_id} 的通道 {c.channel} 中事件 {c.event_a_id} 与 {c.event_b_id} 区间重叠（allow_overlap=True，求值按优先级确定性裁决）",
                suggestion="如非有意叠加表现，可错开事件时间或调整 priority",
            )
        )
    return out


def compile_animation_dsl(
    doc: AnimationDslDocument | Mapping[str, Any],
    *,
    nodes: Sequence[Any],
    fps_num: int,
    fps_den: int,
    audio_clip_starts_us: Mapping[str, int] | None = None,
    existing_events: Sequence[TimelineEventEntity] = (),
    semantic_check: bool = True,
) -> DslCompileResult:
    """纯编译：AnimationDslDocument -> DslCompileResult。相同输入字节级相同输出；semantic_check=True 时合并 existing_events 强校验。"""
    if not isinstance(doc, AnimationDslDocument):
        try:
            doc = AnimationDslDocument.model_validate(dict(doc))
        except ValidationError as e:
            raise DomainError("DSL_DOCUMENT_INVALID", f"DSL 文档校验失败（{e.error_count()} 处）", source="dsl_compiler") from e

    audio_map = dict(audio_clip_starts_us or {})
    events: list[TimelineEventEntity] = []
    infos: list[DslResolvedItemInfo] = []
    seen_ids: set[str] = set()
    max_end_us = Fraction(0, 1)

    for index, item in enumerate(doc.items):
        event_kind, channel, track_id, anchor, span, params_model, time_mode_resolved, cls = _compile_item(item, doc.seed, fps_num, fps_den, doc.rounding)
        resolved_target = _resolve_target(item, nodes, semantic_check=semantic_check)
        eid = item.id or _make_event_id(doc.seed, index, resolved_target, track_id, channel, span, anchor, item)
        ev = cls(
            event_kind=event_kind, id=eid, target_instance_id=resolved_target, track_id=track_id, channel=channel,
            span=span, anchor=anchor, priority=item.priority, allow_overlap=item.allow_overlap, easing=item.easing,
            params=params_model,
        )
        if eid in seen_ids:
            raise DomainError("DSL_DUPLICATE_EVENT_ID", f"DSL 事件 id 重复：{eid}", source="dsl_compiler", details={"event_id": eid})
        seen_ids.add(eid)
        events.append(ev)

        # 计算展示摘要与最大精确结束微秒
        try:
            s_us, e_us = resolve_event_bounds_us(ev, fps_num, fps_den, audio_map)
        except DomainError:
            if semantic_check:
                raise
            s_us = span_start_us_exact(ev.span, fps_num, fps_den)
            e_us = span_end_us_exact(ev.span, fps_num, fps_den)
        if e_us > max_end_us:
            max_end_us = e_us
        anchor_start_rat: RationalValue | None = None
        if anchor.anchor_mode == "audio_relative" and anchor.audio_clip_instance_id in audio_map:
            anchor_start_rat = RationalValue.from_fraction(Fraction(int(audio_map[anchor.audio_clip_instance_id or ""]), 1))
        infos.append(
            DslResolvedItemInfo(
                index=index, event_id=eid, target_input=item.target, resolved_target_instance_id=resolved_target,
                time_mode_resolved=time_mode_resolved, start_us_rational=RationalValue.from_fraction(s_us),
                end_us_rational=RationalValue.from_fraction(e_us), anchor_resolved_start_us_rational=anchor_start_rat,
            )
        )

    if doc.duration is not None:
        doc_dur_us = seconds_to_us(doc.duration, allow_round=(doc.rounding is not None), rounding_mode=doc.rounding or "half_even")
        doc_dur = Fraction(doc_dur_us, 1)
        if doc_dur > max_end_us:
            max_end_us = doc_dur

    if semantic_check:
        # 合并已保存事件做统一语义校验（目标/类型/音频锚点/硬重叠）
        combined = _coerce_events(existing_events) + list(events)
        validate_scene_timeline_events(None, nodes, combined, fps_num, fps_den, audio_anchor_starts_us=audio_map)

    # 向上取整得到非负整数微秒总时长（事件自身 Span 仍保持精确帧或整数微秒）
    ceil_us = (max_end_us.numerator + max_end_us.denominator - 1) // max_end_us.denominator
    source_sha = canonical_json_sha256(doc.model_dump(mode="json"))
    return DslCompileResult(
        events=events, duration_us=int(ceil_us), items=infos,
        warnings=_soft_warnings(events, fps_num, fps_den, audio_map),
        source_sha256=source_sha, fps_num=fps_num, fps_den=fps_den,
    )


def collect_hard_conflicts(
    *,
    nodes: Sequence[Any],
    events: Sequence[TimelineEventEntity],
    existing_events: Sequence[TimelineEventEntity] = (),
    merge_with_existing: bool = True,
    fps_num: int,
    fps_den: int,
    audio_clip_starts_us: Mapping[str, int] | None = None,
) -> tuple[list[HardConflictInfo], list[ApiWarning]]:
    """预检收集冲突而不抛错：返回 (hard_conflicts, soft_overlap_warnings)。"""
    combined = (_coerce_events(existing_events) if merge_with_existing else []) + list(events)
    hards: list[HardConflictInfo] = []
    seen_keys: set[tuple[str, str]] = set()

    def _add_from_err(e: DomainError) -> None:
        key = (e.code, e.message)
        if key not in seen_keys:
            seen_keys.add(key)
            det = e.details if isinstance(e.details, dict) else {}
            tid = str(det.get("target_instance_id", det.get("target", "")) or "")
            hards.append(HardConflictInfo(code=e.code, message=e.message, target_instance_id=tid))

    try:
        validate_scene_timeline_events(None, nodes, combined, fps_num, fps_den, audio_anchor_starts_us=audio_clip_starts_us)
    except DomainError as e:
        _add_from_err(e)
        # 补充逐事件目标/类型/锚点检查，避免只报第一处而漏掉其它独立问题
        for ev in combined:
            try:
                validate_scene_timeline_events(None, nodes, [ev], fps_num, fps_den, audio_anchor_starts_us=audio_clip_starts_us)
            except DomainError as single_e:
                if single_e.code != "TIMELINE_OVERLAP_CONFLICT":
                    _add_from_err(single_e)

    warns = _soft_warnings(combined, fps_num, fps_den, audio_clip_starts_us)
    return hards, warns
