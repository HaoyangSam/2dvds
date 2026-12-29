"""动作模板（内置预设 + 自定义模板）纯函数：校验、铺入实例化与片段转模板。"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Sequence

from app.core.errors import DomainError
from app.core.timebase import span_end_us_exact, span_start_us_exact
from app.schemas.base import new_id, utc_now
from app.schemas.motion import (
    ActionPreset,
    ActionPresetCameraEvent,
    ActionPresetEvent,
    ActionPresetExpressionEvent,
    ActionPresetMotionEvent,
)
from app.schemas.time import AudioAnchor, FrameSpan, MicrosecondSpan, TimeSpan
from app.schemas.timeline import (
    CameraMotionParams,
    CameraTimelineEvent,
    ExpressionEventParams,
    ExpressionTimelineEvent,
    TimelineEventEntity,
    TransformMotionEvent,
    TransformMotionParams,
)

CAMERA_TARGET_ID = "scene_camera"


def validate_action_preset_span_bounds(events: Sequence[ActionPresetEvent], duration_us: int, fps_num: int, fps_den: int) -> None:
    if duration_us <= 0:
        raise DomainError("INVALID_ACTION_PRESET", "动作模板 duration_us 必须大于 0", source="action_presets")
    if fps_num <= 0 or fps_den <= 0:
        raise DomainError("INVALID_FRAME_RATE", f"非法帧率：{fps_num}/{fps_den}", source="action_presets")
    for ev in events:
        if ev.span.mode == "frame":
            end_us = span_end_us_exact(ev.span, fps_num, fps_den)
            if end_us > Fraction(duration_us, 1):
                raise DomainError(
                    "ACTION_PRESET_EVENT_OUT_OF_RANGE",
                    f"动作模板事件结束帧精确时间 {float(end_us)}us 超出模板时长 {duration_us}us",
                    source="action_presets",
                )
        elif ev.span.end_us > duration_us:  # type: ignore[union-attr]
            raise DomainError(
                "ACTION_PRESET_EVENT_OUT_OF_RANGE",
                f"动作模板事件结束时间超出模板时长 {duration_us}us",
                source="action_presets",
            )


def instantiate_action_preset(
    preset: ActionPreset,
    target_node_id: str,
    *,
    offset_us: int = 0,
    offset_frames: int = 0,
    track_id: str = "track_main",
    fps_num: int = 30,
    fps_den: int = 1,
) -> list[TimelineEventEntity]:
    """把动作模板铺入为新时间轴事件列表（纯函数，不修改模板或现有时间轴，不直接写库）。

    - 微秒 span 事件起点加 offset_us；帧 span 事件起点加 offset_frames（显式整数域偏移，无浮点转换）；
    - camera 类事件 target_instance_id 固定为 'scene_camera'；motion/expression 绑定 target_node_id；
    - expression 目标类型是否为角色实例由时间轴保存校验强制把关。
    """
    if offset_us < 0 or offset_frames < 0:
        raise DomainError("INVALID_TIME_SPAN", "铺入偏移不能为负", source="action_presets")
    validate_action_preset_span_bounds(preset.events, preset.duration_us, fps_num, fps_den)
    out: list[TimelineEventEntity] = []
    for ev in preset.events:
        span: TimeSpan
        if ev.span.mode == "microsecond":
            span = MicrosecondSpan(mode="microsecond", start_us=ev.span.start_us + offset_us, duration_us=ev.span.duration_us)  # type: ignore[union-attr]
        else:
            span = FrameSpan(mode="frame", start_frame=ev.span.start_frame + offset_frames, duration_frames=ev.span.duration_frames)  # type: ignore[union-attr]
        target = CAMERA_TARGET_ID if ev.kind == "camera" else target_node_id
        if ev.kind == "motion":
            out.append(
                TransformMotionEvent(
                    id=new_id("evt"),
                    target_instance_id=target,
                    track_id=track_id,
                    channel=ev.channel,  # type: ignore[arg-type]
                    span=span,
                    anchor=AudioAnchor(anchor_mode="absolute"),
                    priority=ev.priority,
                    allow_overlap=ev.allow_overlap,
                    easing=ev.easing,
                    event_kind="motion",
                    params=ev.params.model_copy(deep=True),  # type: ignore[arg-type]
                )
            )
        elif ev.kind == "expression":
            out.append(
                ExpressionTimelineEvent(
                    id=new_id("evt"),
                    target_instance_id=target,
                    track_id=track_id,
                    channel="expression",
                    span=span,
                    anchor=AudioAnchor(anchor_mode="absolute"),
                    priority=ev.priority,
                    allow_overlap=ev.allow_overlap,
                    easing=ev.easing,
                    event_kind="expression",
                    params=ev.params.model_copy(deep=True),  # type: ignore[arg-type]
                )
            )
        elif ev.kind == "camera":
            out.append(
                CameraTimelineEvent(
                    id=new_id("evt"),
                    target_instance_id=target,
                    track_id=track_id,
                    channel="camera",
                    span=span,
                    anchor=AudioAnchor(anchor_mode="absolute"),
                    priority=ev.priority,
                    allow_overlap=ev.allow_overlap,
                    easing=ev.easing,
                    event_kind="camera",
                    params=ev.params.model_copy(deep=True),  # type: ignore[arg-type]
                )
            )
    return out


def preset_from_timeline_events(
    events: Sequence[TimelineEventEntity],
    fps_num: int,
    fps_den: int,
    *,
    name: str,
    description: str = "",
) -> ActionPreset:
    """把选中的时间轴片段转为相对起点归零的自定义动作模板（纯函数，不写库）。"""
    allowed = [ev for ev in events if ev.event_kind in ("motion", "expression", "camera")]
    if not allowed:
        raise DomainError("EMPTY_ACTION_PRESET_SELECTION", "未选择任何可保存为模板的 motion/expression/camera 事件", source="action_presets")
    bounds = [(ev, span_start_us_exact(ev.span, fps_num, fps_den), span_end_us_exact(ev.span, fps_num, fps_den)) for ev in allowed]
    min_start = min(b[1] for b in bounds)
    max_end = max(b[2] for b in bounds)
    rel_duration = max_end - min_start
    duration_us = max(1, math.ceil(rel_duration))  # 精确分数向上取整为整数微秒
    preset_events: list[ActionPresetEvent] = []
    for ev, s, _e in bounds:
        rel = s - min_start
        if ev.span.mode == "microsecond":
            new_span: TimeSpan = MicrosecondSpan(mode="microsecond", start_us=int(rel), duration_us=ev.span.duration_us)  # type: ignore[union-attr]
        else:
            frame_len_us = Fraction(fps_den * 1_000_000, fps_num)
            rel_frame = rel / frame_len_us
            rel_frame_int = int(rel_frame)
            if rel_frame_int != rel_frame:
                raise DomainError("UNALIGNED_FRAME_SPAN", "选中帧事件起点差不是整数帧，无法生成帧模式模板", source="action_presets")
            new_span = FrameSpan(mode="frame", start_frame=rel_frame_int, duration_frames=ev.span.duration_frames)  # type: ignore[union-attr]
        if ev.event_kind == "motion":
            preset_events.append(
                ActionPresetMotionEvent(
                    kind="motion",
                    channel=ev.channel,  # type: ignore[arg-type]
                    span=new_span,
                    easing=ev.easing,
                    priority=ev.priority,
                    allow_overlap=ev.allow_overlap,
                    params=ev.params.model_copy(deep=True),  # type: ignore[arg-type]
                )
            )
        elif ev.event_kind == "expression":
            preset_events.append(
                ActionPresetExpressionEvent(
                    kind="expression",
                    channel="expression",
                    span=new_span,
                    easing=ev.easing,
                    priority=ev.priority,
                    allow_overlap=ev.allow_overlap,
                    params=ev.params.model_copy(deep=True),  # type: ignore[arg-type]
                )
            )
        elif ev.event_kind == "camera":
            preset_events.append(
                ActionPresetCameraEvent(
                    kind="camera",
                    channel="camera",
                    span=new_span,
                    easing=ev.easing,
                    priority=ev.priority,
                    allow_overlap=ev.allow_overlap,
                    params=ev.params.model_copy(deep=True),  # type: ignore[arg-type]
                )
            )
    preset = ActionPreset(
        action_id=new_id("act"),
        builtin=False,
        name=name,
        description=description,
        duration_us=duration_us,
        events=preset_events,
        revision=1,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    # 确保 frame 事件按精确分数也满足 duration_us 边界
    validate_action_preset_span_bounds(preset.events, preset.duration_us, fps_num, fps_den)
    return preset


def _us_span(start_us: int, dur_us: int) -> MicrosecondSpan:
    return MicrosecondSpan(mode="microsecond", start_us=start_us, duration_us=dur_us)


def builtin_action_presets() -> list[ActionPreset]:
    """内置只读动作模板（≥6 个，代码常量生成，ID 确定性固定）。"""
    specs = [
        (
            "act_0000000000000000000000000000a001",
            "呼吸起伏",
            "2.4 秒缓慢的缩放呼吸循环（scale_y 往复，ease_in_out）",
            2_400_000,
            [
                ActionPresetMotionEvent(channel="scale", span=_us_span(0, 1_200_000), easing="ease_in_out", params=TransformMotionParams(target_scale_y=1.06)),
                ActionPresetMotionEvent(channel="scale", span=_us_span(1_200_000, 1_200_000), easing="ease_in_out", params=TransformMotionParams(target_scale_y=1.0)),
            ],
        ),
        (
            "act_0000000000000000000000000000a002",
            "点头示意",
            "向下小幅点头后回弹的位置动画",
            1_000_000,
            [
                ActionPresetMotionEvent(channel="position", span=_us_span(0, 450_000), easing="ease_out", params=TransformMotionParams(target_y=24.0)),
                ActionPresetMotionEvent(channel="position", span=_us_span(450_000, 550_000), easing="ease_in_out", params=TransformMotionParams(target_y=0.0)),
            ],
        ),
        (
            "act_0000000000000000000000000000a003",
            "左右摇头",
            "旋转角度左右交替的摇头动作",
            1_400_000,
            [
                ActionPresetMotionEvent(channel="rotation", span=_us_span(0, 350_000), easing="ease_in_out", params=TransformMotionParams(target_rotation=-12.0)),
                ActionPresetMotionEvent(channel="rotation", span=_us_span(350_000, 350_000), easing="ease_in_out", params=TransformMotionParams(target_rotation=12.0)),
                ActionPresetMotionEvent(channel="rotation", span=_us_span(700_000, 350_000), easing="ease_in_out", params=TransformMotionParams(target_rotation=-8.0)),
                ActionPresetMotionEvent(channel="rotation", span=_us_span(1_050_000, 350_000), easing="ease_in_out", params=TransformMotionParams(target_rotation=0.0)),
            ],
        ),
        (
            "act_0000000000000000000000000000a004",
            "开心登场",
            "缩放弹跳 + 开心表情区间组合动作",
            1_500_000,
            [
                ActionPresetMotionEvent(channel="scale", span=_us_span(0, 750_000), easing="ease_out", params=TransformMotionParams(target_scale_x=1.15, target_scale_y=1.15)),
                ActionPresetMotionEvent(channel="scale", span=_us_span(750_000, 750_000), easing="ease_in_out", params=TransformMotionParams(target_scale_x=1.0, target_scale_y=1.0)),
                ActionPresetExpressionEvent(channel="expression", span=_us_span(0, 1_500_000), params=ExpressionEventParams(expression="happy")),
            ],
        ),
        (
            "act_0000000000000000000000000000a005",
            "惊讶后退",
            "后退位移与惊讶表情组合动作",
            1_200_000,
            [
                ActionPresetMotionEvent(channel="position", span=_us_span(0, 600_000), easing="ease_out", params=TransformMotionParams(target_x=-80.0)),
                ActionPresetMotionEvent(channel="position", span=_us_span(600_000, 600_000), easing="ease_in_out", params=TransformMotionParams(target_x=0.0)),
                ActionPresetExpressionEvent(channel="expression", span=_us_span(0, 1_200_000), params=ExpressionEventParams(expression="surprised")),
            ],
        ),
        (
            "act_0000000000000000000000000000a006",
            "镜头缓慢推近",
            "作用于场景相机的 camera_zoom 缓动推近",
            2_000_000,
            [
                ActionPresetCameraEvent(channel="camera", span=_us_span(0, 2_000_000), easing="ease_in_out", params=CameraMotionParams(kind="camera_zoom", target_zoom=1.25)),
            ],
        ),
        (
            "act_0000000000000000000000000000a007",
            "镜头紧张震动",
            "带固定 seed 的确定性 camera_shake 镜头震动",
            900_000,
            [
                ActionPresetCameraEvent(channel="camera", span=_us_span(0, 900_000), easing="linear", params=CameraMotionParams(kind="camera_shake", seed=42)),
            ],
        ),
    ]
    out: list[ActionPreset] = []
    for aid, name, desc, dur, evs in specs:
        p = ActionPreset(action_id=aid, builtin=True, name=name, description=desc, duration_us=dur, events=evs, revision=1)
        validate_action_preset_span_bounds(p.events, p.duration_us, 30, 1)
        out.append(p)
    return out


BUILTIN_PRESET_IDS: frozenset[str] = frozenset(p.action_id for p in builtin_action_presets())
