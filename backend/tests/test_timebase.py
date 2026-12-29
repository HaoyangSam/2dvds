"""时间内核测试：共享黄金向量 + 边界与不可变保证。"""
from __future__ import annotations

from fractions import Fraction

import pytest

from app.core.errors import DomainError
from app.core.timebase import (
    align_seconds_to_frame_explicit,
    detect_channel_overlaps,
    frame_index_at_time_us,
    frame_index_from_us_explicit,
    frame_time_us_exact,
    overlap_interval_us_exact,
    sample_index_from_exact_us_fraction,
    sample_index_from_us_explicit,
    sample_time_us_exact,
    seconds_to_us,
    span_end_us_exact,
    span_start_us_exact,
    spans_overlap,
    us_to_sample_fraction_exact,
)
from app.schemas.time import TimelineOverlapItem


def assert_rat(fr: Fraction, expected: dict[str, int]) -> None:
    assert isinstance(fr, Fraction)
    assert fr.numerator == expected["numerator"]
    assert fr.denominator == expected["denominator"]


def test_seconds_to_us_vectors(time_vectors: dict) -> None:
    for case in time_vectors["seconds_to_us_cases"]:
        if "expect_error" in case:
            with pytest.raises(DomainError) as exc:
                seconds_to_us(
                    case["seconds"],
                    allow_round=case["allow_round"],
                    rounding_mode=case.get("rounding_mode", "half_even"),
                )
            assert exc.value.code == case["expect_error"], case["name"]
        else:
            actual = seconds_to_us(
                case["seconds"],
                allow_round=case["allow_round"],
                rounding_mode=case.get("rounding_mode", "half_even"),
            )
            assert actual == case["expected"], case["name"]


def test_seconds_to_us_rejects_python_float_and_scientific() -> None:
    with pytest.raises(DomainError) as e1:
        seconds_to_us(0.1)  # type: ignore[arg-type]
    assert e1.value.code == "TIME_TYPE_INVALID"
    with pytest.raises(DomainError):
        seconds_to_us("1e-3")


def test_frame_and_sample_exact_vectors(time_vectors: dict) -> None:
    for c in time_vectors["frame_time_cases"]:
        assert_rat(frame_time_us_exact(c["frame_index"], c["fps_num"], c["fps_den"]), c["expected_us"])
    for c in time_vectors["sample_time_cases"]:
        assert_rat(sample_time_us_exact(c["sample_index"], c["sample_rate"]), c["expected_us"])
    for c in time_vectors["explicit_sample_round_cases"]:
        assert sample_index_from_us_explicit(c["t_us"], c["sample_rate"], mode=c["mode"]) == c["expected"]
    for c in time_vectors["explicit_frame_round_cases"]:
        assert frame_index_from_us_explicit(c["t_us"], c["fps_num"], c["fps_den"], mode=c["mode"]) == c["expected"]
    assert frame_index_at_time_us(33366, 30000, 1001) == 0

    # NTSC 30000/1001 第 1 帧 = 100100/3 µs ≈ 33366.666666…，不能被截成 33366 写回
    assert frame_time_us_exact(1, 30000, 1001) == Fraction(100100, 3)
    # 帧精确时间本身不可写回为整数微秒字段（33366 或 33367 都不是精确值）
    assert frame_time_us_exact(1, 30000, 1001).denominator != 1


def test_sample_roundtrip_lossless(time_vectors: dict) -> None:
    for c in time_vectors["sample_roundtrip_cases"]:
        exact_us = sample_time_us_exact(c["sample_index"], c["sample_rate"])
        back = sample_index_from_exact_us_fraction(exact_us, c["sample_rate"])
        assert back.denominator == 1 and back.numerator == c["sample_index"]
        # 非整数微秒样本若只取整到整数微秒，反算会有偏移——故禁止隐式截断写回
    with pytest.raises(DomainError):
        seconds_to_us("0.022675736961451247")


def test_span_overlap_vectors(time_vectors: dict) -> None:
    for c in time_vectors["span_overlap_cases"]:
        span_a = dict(c["span_a"])
        span_b = dict(c["span_b"])
        before_a = dict(span_a)
        before_b = dict(span_b)
        assert spans_overlap(span_a, span_b, c["fps_num"], c["fps_den"]) is c["expected_overlap"]
        interval = overlap_interval_us_exact(span_a, span_b, c["fps_num"], c["fps_den"])
        if c["expected_interval"] is None:
            assert interval is None
        else:
            assert interval is not None
            assert_rat(interval[0], c["expected_interval"]["start_us"])
            assert_rat(interval[1], c["expected_interval"]["end_us"])
        assert span_a == before_a and span_b == before_b
        assert span_start_us_exact(span_a, c["fps_num"], c["fps_den"]) <= span_end_us_exact(span_a, c["fps_num"], c["fps_den"])


def test_overlap_group_vectors(time_vectors: dict) -> None:
    for group in time_vectors["overlap_group_cases"]:
        items = [TimelineOverlapItem.model_validate(i) for i in group["items"]]
        conflicts = detect_channel_overlaps(items, group["fps_num"], group["fps_den"])
        assert [c.model_dump(mode="json") for c in conflicts] == group["expected_conflicts"]


def test_explicit_frame_alignment_returns_frame_index() -> None:
    # align_seconds_to_frame_explicit 返回整数帧号；0.05 秒在 30fps 下精确为第 1.5 帧起点之间
    assert align_seconds_to_frame_explicit("0.05", 30, 1, mode="floor") == 1
    assert align_seconds_to_frame_explicit("0.05", 30, 1, mode="ceil") == 2
    assert align_seconds_to_frame_explicit("0.05", 30, 1, mode="half_even") == 2  # 1.5 半数银行家舍入到偶数 2
    assert align_seconds_to_frame_explicit("0.1", 30, 1, mode="floor") == 3
