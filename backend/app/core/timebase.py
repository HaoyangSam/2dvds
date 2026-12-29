"""纯时间内核：整数微秒、精确分数帧时间与整数音频采样分离。

铁律：
- 普通事件持久化整数微秒；帧对齐事件持久化整数帧号；音频裁剪持久化整数 sample_index。
- 跨类型比较只在内存中用精确 Fraction 临时换算，绝不把有损整数结果写回原存储字段。
- 所有产生整数舍入的函数都必须由调用方显式选择舍入模式。
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP
from fractions import Fraction
from typing import Literal, Sequence

from app.core.errors import DomainError
from app.schemas.time import (
    FrameSpan,
    MicrosecondSpan,
    OverlapConflict,
    RationalValue,
    TimelineOverlapItem,
    TimeSpan,
)
from pydantic import TypeAdapter

US_PER_SECOND = 1_000_000
_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_DECIMAL_ROUND_MODES = {
    "half_even": ROUND_HALF_EVEN,
    "half_up": ROUND_HALF_UP,
    "floor": ROUND_FLOOR,
    "ceil": ROUND_CEILING,
}

SpanLike = MicrosecondSpan | FrameSpan
_TIME_SPAN_ADAPTER: TypeAdapter[SpanLike] = TypeAdapter(TimeSpan)


def _require_int(value: int, label: str, *, minimum: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError("TIME_TYPE_INVALID", f"{label} 必须是整数", category="time", source="timebase")
    if minimum is not None and value < minimum:
        raise DomainError(
            "TIME_NEGATIVE",
            f"{label} 不能小于 {minimum}（当前 {value}）",
            category="time",
            source="timebase",
        )


def _validate_rate(num: int, den: int) -> None:
    _require_int(num, "fps_num / sample_rate", minimum=1)
    _require_int(den, "fps_den", minimum=1)


def parse_seconds_decimal(seconds: str | Decimal) -> Decimal:
    """以十进制精确解析秒字符串，拒绝二进制 float 和非有限数。"""
    if isinstance(seconds, Decimal):
        dec = seconds
    elif isinstance(seconds, str):
        text = seconds.strip()
        if not _PLAIN_DECIMAL_RE.fullmatch(text):
            raise DomainError(
                "TIME_INVALID_DECIMAL",
                f"秒数值必须是普通十进制字符串（不支持科学计数法或特殊值）：{seconds!r}",
                category="time",
                source="timebase",
                suggestion="例如使用 '1.5' 或 '0.033333' 这样的十进制字符串",
            )
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise DomainError("TIME_INVALID_DECIMAL", f"无法解析秒数值：{seconds!r}", category="time", source="timebase") from exc
    else:
        raise DomainError(
            "TIME_TYPE_INVALID",
            "秒数值必须使用字符串或 Decimal 传入，禁止传入 float",
            category="time",
            source="timebase",
        )
    if not dec.is_finite():
        raise DomainError("TIME_INVALID_DECIMAL", "秒数值不能是 NaN 或无穷大", category="time", source="timebase")
    if dec < 0:
        raise DomainError("TIME_NEGATIVE", "时间位置不能为负数", category="time", source="timebase")
    return dec


def seconds_to_us(
    seconds: str | Decimal,
    *,
    allow_round: bool = False,
    rounding_mode: Literal["half_even", "half_up", "floor", "ceil"] = "half_even",
) -> int:
    """将十进制秒精确转换为整数微秒；非整微秒默认报错，绝不静默舍入。"""
    if rounding_mode not in _DECIMAL_ROUND_MODES:
        raise DomainError("TIME_ROUND_MODE_INVALID", f"未知舍入模式：{rounding_mode}", category="time", source="timebase")
    us_decimal = parse_seconds_decimal(seconds) * Decimal(US_PER_SECOND)
    integral = us_decimal.to_integral_value()
    if us_decimal == integral:
        return int(integral)
    if not allow_round:
        raise DomainError(
            "TIME_PRECISION_OVERFLOW",
            f"时间 {seconds} 秒换算为 {us_decimal} 微秒，超出整数微秒精度（最多 6 位小数秒）",
            category="time",
            source="timebase",
            suggestion="请减少小数位数，或显式传入 allow_round=True 并指定 rounding_mode；帧对齐场景请使用帧号存储",
            details={"fractional_us": str(us_decimal - integral)},
        )
    return int(us_decimal.quantize(Decimal("1"), rounding=_DECIMAL_ROUND_MODES[rounding_mode]))


def us_to_seconds_decimal(t_us: int) -> Decimal:
    _require_int(t_us, "t_us", minimum=0)
    return Decimal(t_us) / Decimal(US_PER_SECOND)


def frame_time_us_exact(frame_index: int, fps_num: int, fps_den: int) -> Fraction:
    """第 frame_index 帧起点的精确微秒数（Fraction），不取整。"""
    _require_int(frame_index, "frame_index", minimum=0)
    _validate_rate(fps_num, fps_den)
    return Fraction(frame_index * fps_den * US_PER_SECOND, fps_num)


def sample_time_us_exact(sample_index: int, sample_rate: int) -> Fraction:
    """第 sample_index 个音频采样点的精确微秒数（Fraction），不取整。"""
    _require_int(sample_index, "sample_index", minimum=0)
    _require_int(sample_rate, "sample_rate", minimum=1)
    return Fraction(sample_index * US_PER_SECOND, sample_rate)


def us_to_sample_fraction_exact(t_us: int, sample_rate: int) -> Fraction:
    """整数微秒对应的精确采样索引分数；能整除时即整数采样点。"""
    _require_int(t_us, "t_us", minimum=0)
    _require_int(sample_rate, "sample_rate", minimum=1)
    return Fraction(t_us * sample_rate, US_PER_SECOND)


def _round_fraction(fr: Fraction, mode: str) -> int:
    sign = -1 if fr < 0 else 1
    n = abs(fr.numerator)
    d = fr.denominator
    q, r = divmod(n, d)
    if mode == "floor":
        result = (fr.numerator // d)
        return result
    if mode == "ceil":
        return -((-fr.numerator) // d)
    if mode == "half_even":
        twice_r = 2 * r
        if twice_r < d:
            rounded = q
        elif twice_r > d:
            rounded = q + 1
        else:
            rounded = q if q % 2 == 0 else q + 1
        return sign * rounded
    raise DomainError("TIME_ROUND_MODE_INVALID", f"未知舍入模式：{mode}", category="time", source="timebase")


def sample_index_from_exact_us_fraction(t_us_exact: Fraction, sample_rate: int) -> Fraction:
    """精确微秒分数反算精确采样索引分数（不做取整，用于采样级无损往返）。"""
    _require_int(sample_rate, "sample_rate", minimum=1)
    if not isinstance(t_us_exact, Fraction):
        raise DomainError("TIME_TYPE_INVALID", "精确微秒必须使用 Fraction", category="time", source="timebase")
    return t_us_exact * sample_rate / US_PER_SECOND


def sample_index_from_us_explicit(
    t_us: int,
    sample_rate: int,
    *,
    mode: Literal["floor", "ceil", "half_even"] = "floor",
) -> int:
    """显式将整数微秒映射到整数采样索引；必须显式给出舍入模式。"""
    fr = us_to_sample_fraction_exact(t_us, sample_rate)
    return _round_fraction(fr, mode)


def frame_index_from_us_explicit(
    t_us: int,
    fps_num: int,
    fps_den: int,
    *,
    mode: Literal["floor", "ceil", "half_even"] = "floor",
) -> int:
    """显式将整数微秒映射到整数帧号；不会修改任何已存储事件。"""
    _require_int(t_us, "t_us", minimum=0)
    _validate_rate(fps_num, fps_den)
    return _round_fraction(Fraction(t_us * fps_num, US_PER_SECOND * fps_den), mode)


def frame_index_at_time_us(t_us: int, fps_num: int, fps_den: int) -> int:
    """求当前微秒时刻所在帧号（显式 floor 语义）。"""
    return frame_index_from_us_explicit(t_us, fps_num, fps_den, mode="floor")


def align_seconds_to_frame_explicit(
    seconds: str | Decimal,
    fps_num: int,
    fps_den: int,
    *,
    mode: Literal["floor", "ceil", "half_even"] = "floor",
) -> int:
    """DSL 显式 align_to='frame' 时使用：精确分数一次性换算为帧号，存整数帧号。"""
    _validate_rate(fps_num, fps_den)
    dec = parse_seconds_decimal(seconds)
    fr_seconds = Fraction(dec) * Fraction(fps_num, fps_den)
    return _round_fraction(fr_seconds, mode)


def coerce_span(span: TimeSpan | dict) -> SpanLike:
    if isinstance(span, (MicrosecondSpan, FrameSpan)):
        return span
    return _TIME_SPAN_ADAPTER.validate_python(span)


def span_start_us_exact(span: TimeSpan | dict, fps_num: int, fps_den: int) -> Fraction:
    s = coerce_span(span)
    _validate_rate(fps_num, fps_den)
    if isinstance(s, MicrosecondSpan):
        return Fraction(s.start_us)
    return frame_time_us_exact(s.start_frame, fps_num, fps_den)


def span_end_us_exact(span: TimeSpan | dict, fps_num: int, fps_den: int) -> Fraction:
    s = coerce_span(span)
    _validate_rate(fps_num, fps_den)
    if isinstance(s, MicrosecondSpan):
        return Fraction(s.end_us)
    return frame_time_us_exact(s.end_frame, fps_num, fps_den)


def overlap_interval_us_exact(
    a: TimeSpan | dict,
    b: TimeSpan | dict,
    fps_num: int,
    fps_den: int,
) -> tuple[Fraction, Fraction] | None:
    """半开区间 [start, end) 的精确重叠区间；无重叠或零时长返回 None。"""
    a_start, a_end = span_start_us_exact(a, fps_num, fps_den), span_end_us_exact(a, fps_num, fps_den)
    b_start, b_end = span_start_us_exact(b, fps_num, fps_den), span_end_us_exact(b, fps_num, fps_den)
    start = max(a_start, b_start)
    end = min(a_end, b_end)
    if start < end:
        return (start, end)
    return None


def spans_overlap(a: TimeSpan | dict, b: TimeSpan | dict, fps_num: int, fps_den: int) -> bool:
    return overlap_interval_us_exact(a, b, fps_num, fps_den) is not None


def detect_channel_overlaps(
    items: Sequence[TimelineOverlapItem],
    fps_num: int,
    fps_den: int,
) -> list[OverlapConflict]:
    """按目标实例与通道检测重叠。双方均显式 allow_overlap=True 时仅记警告。

    性能优化（不改变精确数学语义）：以 1/fps_num 微秒为公共精确整数刻度（tick），
    微秒与帧跨度分别乘 fps_num 和 fps_den*US_PER_SECOND 得整数刻度；内层纯整数比较，
    仅对真实重叠区间转换为最简分数。
    """
    _validate_rate(fps_num, fps_den)
    groups: dict[tuple[str, str], list[TimelineOverlapItem]] = {}
    for item in items:
        groups.setdefault((item.target_instance_id, item.channel), []).append(item)

    # 精确刻度单位 = 1 / fps_num 微秒：微秒事件乘 fps_num，帧事件乘 fps_den * US_PER_SECOND，恒为整数。
    conflicts: list[OverlapConflict] = []
    frame_tick_factor = fps_den * US_PER_SECOND
    fps_num_big = fps_num
    for (target_id, channel), group in sorted(groups.items()):
        prepared: list[tuple[TimelineOverlapItem, int, int]] = []
        for it in group:
            if isinstance(it.span, MicrosecondSpan):
                s_tick = it.span.start_us * fps_num_big
                e_tick = it.span.end_us * fps_num_big
            else:
                s_tick = it.span.start_frame * frame_tick_factor
                e_tick = (it.span.start_frame + it.span.duration_frames) * frame_tick_factor
            prepared.append((it, s_tick, e_tick))
        prepared.sort(key=lambda entry: entry[0].event_id)

        count = len(prepared)
        for i in range(count):
            first, s1, e1 = prepared[i]
            for j in range(i + 1, count):
                second, s2, e2 = prepared[j]
                start_tick = s1 if s1 >= s2 else s2
                end_tick = e1 if e1 <= e2 else e2
                if start_tick >= end_tick:
                    continue
                warn = first.allow_overlap and second.allow_overlap
                conflicts.append(
                    OverlapConflict(
                        target_instance_id=target_id,
                        channel=channel,
                        event_a_id=first.event_id,
                        event_b_id=second.event_id,
                        overlap_start_us=RationalValue.from_fraction(Fraction(start_tick, fps_num)),
                        overlap_end_us=RationalValue.from_fraction(Fraction(end_tick, fps_num)),
                        warning_only=warn,
                    )
                )
    conflicts.sort(key=lambda c: (c.target_instance_id, c.channel, c.event_a_id, c.event_b_id))
    return conflicts
