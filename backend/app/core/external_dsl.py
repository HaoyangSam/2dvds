"""外部剧本 Animation DSL 纯编译内核：秒/帧/音频锚点 → 内部整数微秒 MicrosecondSpan 或 FrameSpan。

铁律：
- 纯函数，不访问数据库、文件系统、网络或时钟，不修改输入。
- 所有秒值先转十进制字符串再走 timebase.seconds_to_us（默认拒绝非整微秒），绝不先转 float 再累计。
- 帧显式输入 {"frames": n} 或事件 align_to="frame" 生成 FrameSpan；audio_relative 起点映射为
  anchor.offset_us（非负整数微秒）且 span 起点为 0，与 timeline_eval.resolve_event_bounds_us 完全一致。
- 编译产物通过既有 validate_scene_timeline_events（目标类型、锚点映射、硬重叠），事件 id 由规范种子 SHA-256 确定性生成。
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from fractions import Fraction
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.core.errors import DomainError
from app.core.timebase import (
    align_seconds_to_frame_explicit,
    frame_time_us_exact,
    seconds_to_us,
    span_end_us_exact,
    span_start_us_exact,
)
from app.core.timeline_eval import (
    CAMERA_TARGET_ID,
    soft_overlap_conflicts,
    validate_scene_timeline_events,
)
from app.schemas.external_dsl import (
    AnimationDslDocument,
    DslAnchorSpec,
    DslEvent,
    DslFramesPoint,
    DslSecondsPoint,
    ExternalScriptDocument,
)
from app.schemas.time import AudioAnchor, FrameSpan, MicrosecondSpan
from app.schemas.timeline import TimelineEventEntity

_EVENT_ADAPTER: TypeAdapter[TimelineEventEntity] = TypeAdapter(TimelineEventEntity)
MAX_EXPANDED_EVENTS = 5000
_TRACK_BY_CHANNEL = {
    "position": "track_motion",
    "rotation": "track_motion",
    "scale": "track_motion",
    "opacity": "track_motion",
    "expression": "track_expression",
    "camera": "track_camera",
    "lip_sync": "track_lip_sync",
    "typewriter": "track_text_typewriter",
    "highlight": "track_text_highlight",
}


def canonical_json_sha256(obj: Any) -> str:
    text = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_frame_point(v: Any) -> bool:
    return isinstance(v, DslFramesPoint)


def _decimal_string_of(v: Any) -> str:
    if isinstance(v, DslSecondsPoint):
        return v.seconds.strip()
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, float) and math.isfinite(v):
        return format(Decimal(str(v)), "f")
    raise DomainError(
        "DSL_TIME_INVALID",
        f"非法 DSL 时间值（应为秒数/十进制字符串/{{seconds}}/{{frames}}）：{v!r}",
        category="validation",
        source="external_dsl",
    )


def _to_seconds_us(v: Any, field_label: str) -> int:
    s = _decimal_string_of(v)
    try:
        us = seconds_to_us(s, allow_round=False)
    except DomainError as e:
        if e.code in ("TIME_INVALID_DECIMAL", "TIME_PRECISION_OVERFLOW"):
            raise DomainError(
                e.code if e.code == "TIME_PRECISION_OVERFLOW" else "DSL_TIME_INVALID",
                f"DSL 字段 {field_label} 秒值无法精确转换为整数微秒：{s}（{e.message}）",
                category="validation" if e.code != "TIME_PRECISION_OVERFLOW" else "time",
                source="external_dsl",
                details={"field": field_label, "value": s, "reason": e.code},
            ) from e
        raise
    return us


def _to_frame_index(v: Any, fps_num: int, fps_den: int, field_label: str) -> int:
    if _is_frame_point(v):
        return int(v.frames)
    s = _decimal_string_of(v)
    try:
        # 帧对齐：先校验秒本身非负十进制，再用精确分数按 floor 显式对齐
        us = seconds_to_us(s, allow_round=False)
    except DomainError as e:
        if e.code == "TIME_PRECISION_OVERFLOW":
            raise DomainError(
                "DSL_TIME_INVALID",
                f"DSL 字段 {field_label} 秒值 {s} 精度超过 6 位小数，请改用 {{seconds}} 或减少小数位",
                source="external_dsl",
            ) from e
        raise DomainError("DSL_TIME_INVALID", f"DSL 字段 {field_label} 时间值非法：{s}", source="external_dsl") from e
    if us < 0:
        raise DomainError("TIME_NEGATIVE", f"DSL 字段 {field_label} 时间不能为负：{us}us", category="time", source="external_dsl")
    return align_seconds_to_frame_explicit(s, fps_num, fps_den, mode="floor")


def _build_span_and_anchor(
    *,
    start: Any,
    duration: Any,
    align_to: str,
    anchor_spec: DslAnchorSpec,
    fps_num: int,
    fps_den: int,
    label: str,
) -> tuple[MicrosecondSpan | FrameSpan, AudioAnchor]:
    use_frame = align_to == "frame" or _is_frame_point(start) or _is_frame_point(duration)
    if anchor_spec.mode == "audio_relative":
        clip_id = str(anchor_spec.clip_id)
        if _is_frame_point(start):
            st = Fraction(int(start.frames) * fps_den, fps_num) * 1_000_000
            if st.denominator != 1:
                raise DomainError(
                    "TIME_PRECISION_OVERFLOW",
                    f"{label} 音频相对锚点的帧偏移 {start.frames} 帧在 {fps_num}/{fps_den} fps 下非整微秒，请改用秒或整数微秒",
                    category="time",
                    source="external_dsl",
                    details={"frames": int(start.frames), "fps_num": fps_num, "fps_den": fps_den},
                )
            offset_us = int(st)
        else:
            offset_us = _to_seconds_us(start, f"{label}.start(audio_relative offset)")
        if offset_us < 0:
            raise DomainError("TIME_NEGATIVE", f"{label} 音频相对偏移不能为负", category="time", source="external_dsl")
        if use_frame:
            if _is_frame_point(duration):
                dur_frames = int(duration.frames)
            else:
                dur_frames = align_seconds_to_frame_explicit(_decimal_string_of(duration), fps_num, fps_den, mode="floor")
            if dur_frames <= 0:
                raise DomainError("INVALID_TIME_SPAN", f"{label} 时长必须大于 0", category="validation", source="external_dsl")
            span: MicrosecondSpan | FrameSpan = FrameSpan(mode="frame", start_frame=0, duration_frames=dur_frames)
        else:
            dur_us = _to_seconds_us(duration, f"{label}.duration")
            if dur_us <= 0:
                raise DomainError("INVALID_TIME_SPAN", f"{label} 时长必须大于 0", category="validation", source="external_dsl")
            span = MicrosecondSpan(mode="microsecond", start_us=0, duration_us=dur_us)
        return span, AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id=clip_id, offset_us=offset_us)

    # absolute
    if use_frame:
        st_f = _to_frame_index(start, fps_num, fps_den, f"{label}.start")
        if _is_frame_point(duration):
            du_f = int(duration.frames)
        else:
            du_f = align_seconds_to_frame_explicit(_decimal_string_of(duration), fps_num, fps_den, mode="floor")
        if du_f <= 0:
            raise DomainError("INVALID_TIME_SPAN", f"{label} 时长必须大于 0（帧）", category="validation", source="external_dsl")
        return FrameSpan(mode="frame", start_frame=st_f, duration_frames=du_f), AudioAnchor(anchor_mode="absolute")

    st_us = _to_seconds_us(start, f"{label}.start")
    if st_us < 0:
        raise DomainError("TIME_NEGATIVE", f"{label} start 不能为负：{st_us}us", category="time", source="external_dsl")
    du_us = _to_seconds_us(duration, f"{label}.duration")
    if du_us <= 0:
        raise DomainError("INVALID_TIME_SPAN", f"{label} 时长必须大于 0：{du_us}us", category="validation", source="external_dsl")
    return MicrosecondSpan(mode="microsecond", start_us=st_us, duration_us=du_us), AudioAnchor(anchor_mode="absolute")


def _fmt_num(v: float | int | None) -> str:
    if v is None:
        return "null"
    d = Decimal(str(v))
    if d == d.to_integral_value():
        return str(int(d))
    return format(d, "f")


def _fmt_color(c: Any) -> str:
    return f"{c.r:.4f},{c.g:.4f},{c.b:.4f},{c.a:.4f}"


def _param_seed_str(params: dict[str, Any], kind: str) -> str:
    if kind == "transform":
        keys = ("target_x", "target_y", "target_scale_x", "target_scale_y", "target_rotation", "target_opacity")
        return ";".join(f"{k}={_fmt_num(params.get(k))}" for k in keys)
    if kind == "expression":
        return f"expression={params['expression']}"
    if kind in ("camera_pan", "camera_zoom", "camera_shake"):
        keys = ("target_x", "target_y", "target_zoom", "seed")
        parts = [f"kind={kind}"]
        for k in keys:
            v = params.get(k)
            parts.append(f"{k}={'null' if v is None else (str(int(v)) if k == 'seed' else _fmt_num(v))}")
        return ";".join(parts)
    if kind == "lip_sync":
        return f"viseme={params['viseme']}"
    if kind == "typewriter":
        return f"start_chars={int(params['start_chars'])};end_chars={'null' if params.get('end_chars') is None else int(params['end_chars'])}"
    if kind == "subtitle_highlight":
        return f"from_char={int(params['from_char'])};to_char={int(params['to_char'])};color={_fmt_color(params['color'])}"
    raise DomainError("DSL_SCHEMA_INVALID", f"未知参数类型：{kind}", source="external_dsl")


def _make_event_id(index: int, kind_event: str, target: str, track_id: str, channel: str, span, anchor: AudioAnchor, priority: int, allow_overlap: bool, easing: str, params: dict[str, Any], param_kind: str) -> str:
    s0 = span.start_us if span.mode == "microsecond" else span.start_frame
    d0 = span.duration_us if span.mode == "microsecond" else span.duration_frames
    seed_parts = [
        str(index),
        kind_event,
        target,
        track_id,
        channel,
        span.mode,
        str(s0),
        str(d0),
        anchor.anchor_mode,
        anchor.audio_clip_instance_id or "",
        str(anchor.offset_us),
        str(priority),
        "1" if allow_overlap else "0",
        easing,
        _param_seed_str(params, param_kind),
    ]
    seed_str = "|".join(seed_parts)
    digest = hashlib.sha256(seed_str.encode("utf-8")).hexdigest()
    return "evt_" + digest[:32]


def _emit_raw(event_kind: str, target: str, channel: str, span, anchor: AudioAnchor, priority: int, allow_overlap: bool, easing: str, params: dict[str, Any], param_kind: str, index_ref: list[int]):
    idx = index_ref[0]
    index_ref[0] += 1
    if index_ref[0] > MAX_EXPANDED_EVENTS:
        raise DomainError("DSL_LIMIT_EXCEEDED", f"DSL 展开后事件数超过上限 {MAX_EXPANDED_EVENTS}", source="external_dsl", details={"max_events": MAX_EXPANDED_EVENTS})
    track_id = _TRACK_BY_CHANNEL[channel]
    ev_id = _make_event_id(idx, event_kind, target, track_id, channel, span, anchor, priority, allow_overlap, easing, params, param_kind)
    data = {
        "id": ev_id,
        "event_kind": event_kind,
        "target_instance_id": target,
        "track_id": track_id,
        "channel": channel,
        "span": span.model_dump(mode="json"),
        "anchor": anchor.model_dump(mode="json"),
        "priority": priority,
        "allow_overlap": allow_overlap,
        "easing": easing,
        "params": params,
    }
    try:
        return _EVENT_ADAPTER.validate_python(data)
    except ValidationError as e:
        raise DomainError(
            "DSL_SCHEMA_INVALID",
            f"DSL 编译出非法时间轴事件：{e.error_count()} 处字段错误",
            source="external_dsl",
            details={"first_error": str(e.errors(include_url=False, include_input=False)[:1])[:400]},
        ) from e


def compile_external_dsl(
    raw_dsl: Mapping[str, Any] | AnimationDslDocument,
    *,
    nodes: Sequence[Any],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
    duration_us: int | None = None,
    scene: Any = None,
) -> tuple[list[TimelineEventEntity], int, list[Any]]:
    """纯编译：返回（按 id 排序的事件列表，建议 duration_us，软重叠列表）。不写库、不改输入。"""
    if isinstance(raw_dsl, AnimationDslDocument):
        doc = raw_dsl
    else:
        try:
            doc = AnimationDslDocument.model_validate(dict(raw_dsl))
        except ValidationError as e:
            raise DomainError(
                "DSL_SCHEMA_INVALID",
                f"外部 Animation DSL Schema 校验失败（{e.error_count()} 处错误，含未知字段/非法类型/越界值）",
                category="validation",
                source="external_dsl",
                details={"error_count": e.error_count(), "first_loc": ".".join(str(x) for x in e.errors()[0]["loc"])},
            ) from e

    index_ref = [0]
    events: list[TimelineEventEntity] = []
    for ev in doc.events:
        label = f"{ev.type}@{index_ref[0]}"
        if isinstance(ev.type, str) and ev.type == "lip_sync":
            if ev.cues is not None:
                for cue_idx, cue in enumerate(ev.cues):
                    align_c = cue.align_to or ev.align_to
                    dur_c = cue.duration if cue.duration is not None else "0.12"
                    span, anchor = _build_span_and_anchor(
                        start=cue.at, duration=dur_c, align_to=align_c, anchor_spec=ev.anchor,
                        fps_num=fps_num, fps_den=fps_den, label=f"{label}.cues[{cue_idx}]",
                    )
                    events.append(_emit_raw("lip_sync", ev.target, "lip_sync", span, anchor, ev.priority, ev.allow_overlap, "linear", {"kind": "lip_sync", "viseme": str(cue.viseme)}, "lip_sync", index_ref))
            else:
                span, anchor = _build_span_and_anchor(
                    start=ev.start, duration=ev.duration, align_to=ev.align_to, anchor_spec=ev.anchor,
                    fps_num=fps_num, fps_den=fps_den, label=label,
                )
                events.append(_emit_raw("lip_sync", ev.target, "lip_sync", span, anchor, ev.priority, ev.allow_overlap, "linear", {"kind": "lip_sync", "viseme": str(ev.viseme)}, "lip_sync", index_ref))
            continue

        span, anchor = _build_span_and_anchor(
            start=ev.start, duration=ev.duration, align_to=ev.align_to, anchor_spec=ev.anchor,
            fps_num=fps_num, fps_den=fps_den, label=label,
        )
        if ev.type == "motion":
            params = {
                "kind": "transform",
                "target_x": ev.target_x, "target_y": ev.target_y,
                "target_scale_x": ev.target_scale_x, "target_scale_y": ev.target_scale_y,
                "target_rotation": ev.target_rotation, "target_opacity": ev.target_opacity,
            }
            events.append(_emit_raw("motion", ev.target, ev.channel, span, anchor, ev.priority, ev.allow_overlap, ev.easing, params, "transform", index_ref))
        elif ev.type == "expression":
            events.append(_emit_raw("expression", ev.target, "expression", span, anchor, ev.priority, ev.allow_overlap, ev.easing, {"kind": "expression", "expression": str(ev.expression)}, "expression", index_ref))
        elif ev.type == "camera":
            params = {"kind": ev.kind, "target_x": ev.target_x, "target_y": ev.target_y, "target_zoom": ev.target_zoom, "seed": ev.seed}
            events.append(_emit_raw("camera", CAMERA_TARGET_ID, "camera", span, anchor, ev.priority, ev.allow_overlap, ev.easing, params, ev.kind, index_ref))
        elif ev.type == "subtitle":
            tw_params = {"kind": "typewriter", "start_chars": int(ev.start_chars), "end_chars": ev.end_chars}
            events.append(_emit_raw("text", ev.target, "typewriter", span, anchor, ev.priority, ev.allow_overlap, ev.easing, tw_params, "typewriter", index_ref))
            if ev.highlight is not None:
                hl_params = {"kind": "subtitle_highlight", "from_char": ev.highlight.from_char, "to_char": ev.highlight.to_char, "color": ev.highlight.color}
                events.append(_emit_raw("text", ev.target, "highlight", span, anchor, ev.priority, ev.allow_overlap, ev.easing, hl_params, "subtitle_highlight", index_ref))

    # 复用核心校验器（目标存在/类型匹配/锚点解析与硬重叠）——scene 参数在既有校验器中未读取，允许传 None
    validate_scene_timeline_events(scene, nodes, events, fps_num, fps_den, audio_anchor_starts_us)

    # 计算精确最大结束微秒（用于默认 duration_us，向上取整仅作用于展示总时长，事件自身仍保真）
    max_end = Fraction(0, 1)
    anchor_map = audio_anchor_starts_us or {}
    for e in events:
        if e.anchor.anchor_mode == "audio_relative":
            clip = e.anchor.audio_clip_instance_id or ""
            # validate_scene_timeline_events 已保证 clip 在映射内且起点非负
            start_f = Fraction(int(anchor_map[clip]) + int(e.anchor.offset_us), 1)
        else:
            start_f = span_start_us_exact(e.span, fps_num, fps_den)
        end_f = start_f + (span_end_us_exact(e.span, fps_num, fps_den) - span_start_us_exact(e.span, fps_num, fps_den))
        if end_f > max_end:
            max_end = end_f
    auto_dur_us = (max_end.numerator + max_end.denominator - 1) // max_end.denominator
    final_duration = auto_dur_us if duration_us is None else max(int(duration_us), auto_dur_us)

    canon = sorted(events, key=lambda e: e.id)
    softs = soft_overlap_conflicts(canon, fps_num, fps_den, audio_anchor_starts_us)
    return canon, final_duration, softs


def compile_external_script_to_dsl(raw_script: Mapping[str, Any] | ExternalScriptDocument) -> AnimationDslDocument:
    """外部剧本 → Animation DSL（纯规则映射，非 LLM，确定性输出）。"""
    if isinstance(raw_script, ExternalScriptDocument):
        script = raw_script
    else:
        try:
            script = ExternalScriptDocument.model_validate(dict(raw_script))
        except ValidationError as e:
            raise DomainError(
                "DSL_SCRIPT_INVALID",
                f"外部剧本文档 Schema 校验失败（{e.error_count()} 处错误）",
                source="external_dsl",
                details={"error_count": e.error_count(), "first_loc": ".".join(str(x) for x in e.errors()[0]["loc"])},
            ) from e

    dsl_events: list[dict[str, Any]] = []
    fps_num, fps_den = 24, 1
    cursor_us = 0
    for shot_idx, shot in enumerate(script.shots):
        if shot.start is not None:
            if _is_frame_point(shot.start):
                st_f = frame_time_us_exact(int(shot.start.frames), fps_num, fps_den)
                if st_f.denominator != 1:
                    raise DomainError("TIME_PRECISION_OVERFLOW", "外部剧本 start 帧值在 24fps 下非整微秒，请用秒字符串", category="time", source="external_dsl")
                cursor_us = int(st_f)
            else:
                cursor_us = _to_seconds_us(shot.start, f"shots[{shot_idx}].start")
        raw_dur = shot.duration if shot.duration is not None else script.default_shot_duration
        if _is_frame_point(raw_dur):
            dur_frames = int(raw_dur.frames)
            len_frac = Fraction(dur_frames * fps_den * 1_000_000, fps_num)
            if len_frac.denominator != 1:
                raise DomainError("TIME_PRECISION_OVERFLOW", f"shots[{shot_idx}] 帧时长在顺序游标累加中非整微秒，请为下一镜头显式指定秒 start 或改用秒 duration", category="time", source="external_dsl")
            shot_len_us = int(len_frac)
            duration_dsl = {"frames": dur_frames}
        else:
            shot_len_us = _to_seconds_us(raw_dur, f"shots[{shot_idx}].duration")
            duration_dsl = raw_dur.model_dump(mode="json") if isinstance(raw_dur, (DslSecondsPoint, DslFramesPoint)) else raw_dur
        # 游标按十进制秒字符串输出，确保编译时走精确微秒（整帧如 1/24s 非整微秒时用微秒整数秒字符串）
        dec_str = format(Decimal(cursor_us) / Decimal(1_000_000), "f")
        start_dsl = {"seconds": (dec_str.rstrip("0").rstrip(".") if "." in dec_str else dec_str)}
        anchor = {"mode": "audio_relative", "clip_id": shot.audio_clip_id} if shot.audio_clip_id else {"mode": "absolute"}
        ev_start = {"seconds": "0"} if shot.audio_clip_id else start_dsl
        char_target = shot.character_target or script.default_character_target
        sub_target = shot.subtitle_target or script.default_subtitle_target

        if shot.dialogue and sub_target:
            dsl_events.append({"type": "subtitle", "target": sub_target, "text": shot.dialogue, "start": ev_start, "duration": duration_dsl, "anchor": anchor})
        if shot.expression and char_target:
            dsl_events.append({"type": "expression", "target": char_target, "expression": shot.expression, "start": ev_start, "duration": duration_dsl, "anchor": anchor})
        if shot.motion and char_target:
            dsl_events.append({
                "type": "motion", "target": char_target, "channel": shot.motion.channel,
                "target_x": shot.motion.target_x, "target_y": shot.motion.target_y,
                "target_scale_x": shot.motion.target_scale_x, "target_scale_y": shot.motion.target_scale_y,
                "target_rotation": shot.motion.target_rotation, "target_opacity": shot.motion.target_opacity,
                "start": ev_start, "duration": duration_dsl, "anchor": anchor,
            })
        if shot.camera:
            dsl_events.append({
                "type": "camera", "kind": shot.camera.kind,
                "target_x": shot.camera.target_x, "target_y": shot.camera.target_y,
                "target_zoom": shot.camera.target_zoom, "seed": shot.camera.seed,
                "start": ev_start, "duration": duration_dsl, "anchor": anchor, "allow_overlap": True,
            })
        if shot.start is None:
            cursor_us += shot_len_us

    try:
        return AnimationDslDocument.model_validate({
            "schema_version": "1.0",
            "meta": {"title": script.title, "source": "external_script_importer"},
            "events": dsl_events,
        })
    except ValidationError as e:
        raise DomainError("DSL_SCRIPT_INVALID", f"外部剧本映射结果不满足 DSL 规则：{e.error_count()} 处", source="external_dsl", details={"first_loc": ".".join(str(x) for x in e.errors()[0]["loc"])}) from e
