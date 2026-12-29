"""阶段 5 音频轨片段纯校验：整数采样帧裁剪事实源与精确派生时长、同 lane 区间硬重叠检测。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.core.errors import DomainError
from fractions import Fraction

from app.schemas.audio import AudioClip


def sample_count_duration_us_exact(sample_count: int, sample_rate: int) -> tuple[int, Fraction]:
    """按整数采样帧数派生精确时长：返回 (half_up 整数微秒, 精确 Fraction 微秒)。"""
    if sample_count <= 0 or sample_rate <= 0:
        raise DomainError(
            "INVALID_TIME_SPAN",
            f"音频裁剪 sample_count 与 sample_rate 必须为正整数（当前 {sample_count}, {sample_rate}）",
            source="audio_timeline",
        )
    frac = Fraction(sample_count * 1_000_000, sample_rate)
    us = (frac.numerator * 2 + frac.denominator) // (2 * frac.denominator)
    return us, frac


def validate_audio_clips_pure(
    clips: Sequence[AudioClip],
    source_total_samples: Mapping[tuple[str, int], int],
    source_sample_rates: Mapping[tuple[str, int], int],
) -> list[AudioClip]:
    """纯函数校验音频片段列表（不修改输入；返回按 clip_instance_id 排序的副本列表）。

    规则：
    - 素材版本在源元数据映射中存在；片段 sample_rate 与钉住版本采样率一致；
    - source_offset_sample >= 0 且 sample_count > 0 且 source_offset_sample + sample_count <= 源总采样帧数；
    - 同 track_lane 上解析区间 [start_us, start_us + duration_us) 硬重叠抛 AUDIO_CLIP_OVERLAP_CONFLICT（409）。
    """
    totals: dict[str, int] = {}
    rates: dict[str, int] = {}
    for c in clips:
        key = (c.asset_id, c.asset_revision)
        if key not in source_total_samples or key not in source_sample_rates:
            raise DomainError(
                "ASSET_VERSION_NOT_FOUND",
                f"音频片段引用的素材版本不存在：{c.asset_id} v{c.asset_revision}",
                category="not_found",
                source="audio_timeline",
                details={"asset_id": c.asset_id, "asset_revision": c.asset_revision},
            )
        total = int(source_total_samples[key])
        rate = int(source_sample_rates[key])
        if c.sample_rate != rate:
            raise DomainError(
                "AUDIO_CLIP_SAMPLE_RATE_MISMATCH",
                f"片段采样率 {c.sample_rate} 与素材钉住版本采样率 {rate} 不一致",
                source="audio_timeline",
                details={"clip_instance_id": c.clip_instance_id, "expected_sample_rate": rate},
            )
        if c.start_us < 0 or c.source_offset_sample < 0 or c.sample_count <= 0:
            raise DomainError(
                "AUDIO_CLIP_RANGE_INVALID",
                "音频片段起点、源偏移或采样帧数非法",
                source="audio_timeline",
                details={"clip_instance_id": c.clip_instance_id},
            )
        if c.source_offset_sample + c.sample_count > total:
            raise DomainError(
                "AUDIO_CLIP_RANGE_INVALID",
                f"音频片段裁剪超出源音频总采样帧数（offset={c.source_offset_sample} + count={c.sample_count} > total={total}）",
                source="audio_timeline",
                details={
                    "clip_instance_id": c.clip_instance_id,
                    "source_offset_sample": c.source_offset_sample,
                    "sample_count": c.sample_count,
                    "total_samples": total,
                },
            )
        expected_dur, _ = sample_count_duration_us_exact(c.sample_count, rate)
        if c.duration_us != expected_dur:
            raise DomainError(
                "AUDIO_CLIP_DURATION_MISMATCH",
                f"片段 duration_us={c.duration_us} 与采样事实派生值 {expected_dur} 不一致（服务端应统一重算）",
                source="audio_timeline",
                details={"clip_instance_id": c.clip_instance_id, "expected_duration_us": expected_dur},
            )
        totals[c.clip_instance_id] = c.start_us + c.duration_us
        rates[c.clip_instance_id] = c.track_lane

    # 按 lane 分组做扫描线重叠检测（正常无重叠时为 O(N log N)）
    by_lane: dict[int, list[AudioClip]] = {}
    for c in clips:
        by_lane.setdefault(c.track_lane, []).append(c)

    pairs: set[tuple[str, str]] = set()
    for lane in sorted(by_lane):
        ordered = sorted(by_lane[lane], key=lambda c: (c.start_us, c.clip_instance_id))
        active: list[AudioClip] = []
        for cur in ordered:
            cs = cur.start_us
            active = [a for a in active if totals[a.clip_instance_id] > cs]
            for a in active:
                pairs.add((a.clip_instance_id, cur.clip_instance_id) if a.clip_instance_id < cur.clip_instance_id else (cur.clip_instance_id, a.clip_instance_id))
            active.append(cur)

    if pairs:
        sorted_pairs = sorted(pairs)
        all_ids = sorted({pid for pair in sorted_pairs for pid in pair})
        raise DomainError(
            "AUDIO_CLIP_OVERLAP_CONFLICT",
            f"音频轨同轨道存在 {len(sorted_pairs)} 组片段重叠冲突（请将重叠片段放到不同 track_lane）",
            category="conflict",
            source="audio_timeline",
            suggestion="调整片段 start_us 使其错开，或为重叠片段分配不同的 track_lane（0-15）",
            details={
                "clip_ids": all_ids,
                "pairs": [list(p) for p in sorted_pairs[:50]],
                "conflict_count": len(sorted_pairs),
            },
        )

    return sorted(clips, key=lambda c: (c.track_lane, c.start_us, c.clip_instance_id))


def frame_duration_us_exact(duration_frames: int, fps_num: int, fps_den: int) -> Fraction:
    """帧跨度精确微秒时长（与 timebase 同公式）。"""
    if fps_num <= 0 or fps_den <= 0 or duration_frames <= 0:
        raise DomainError("INVALID_TIME_SPAN", "帧跨度与帧率参数必须为正", source="audio_timeline")
    return Fraction(duration_frames * fps_den * 1_000_000, fps_num)
