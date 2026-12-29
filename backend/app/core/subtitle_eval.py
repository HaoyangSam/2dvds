"""字幕轨时间解析、重叠检测、音频锚点关联与游标激活纯函数（无 DB/IO）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction

from app.core.errors import DomainError
from app.core.timebase import sample_time_us_exact
from app.core.timeline_eval import exact_time_us, span_exact_bounds_us
from app.schemas.scene import SceneDefinition
from app.schemas.subtitle import SubtitleCue
from app.schemas.text import TextHighlightSpan


def sample_index_to_us_exact(sample_index: int, sample_rate: int) -> Fraction:
    """音频采样点序号换算为精确微秒 Fraction（复用 1A timebase 公式，不取整到视频帧）。"""
    return sample_time_us_exact(sample_index, sample_rate)


def resolve_cue_bounds_us(
    cue: SubtitleCue,
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> tuple[Fraction, Fraction]:
    """解析字幕句的绝对场景时间区间（微秒精确分数）。

    audio_relative 模式：start = audio_anchor_starts_us[clip_id] + cue.anchor.offset_us；
    未提供该音频锚点起点映射时抛 409 AUDIO_ANCHOR_UNRESOLVED（绝不当作 t=0 处理）；
    解析后 start < 0 或 duration <= 0 抛 422 INVALID_TIME_SPAN。
    """
    mapping = audio_anchor_starts_us or {}
    if cue.anchor.anchor_mode == "audio_relative":
        clip_id = cue.anchor.audio_clip_instance_id or ""
        if not clip_id or clip_id not in mapping:
            raise DomainError(
                "AUDIO_ANCHOR_UNRESOLVED",
                f"字幕 {cue.cue_id} 的音频锚点 {clip_id or '(空)'} 未提供当前绝对起点，不能静默按 0 处理",
                category="conflict",
                source="subtitle_eval",
                details={"cue_id": cue.cue_id, "audio_clip_instance_id": clip_id, "reason": "missing_anchor_mapping"},
            )
        anchor_start = Fraction(int(mapping[clip_id]), 1) + Fraction(int(cue.anchor.offset_us), 1)
        if cue.span.mode == "microsecond":
            dur = Fraction(cue.span.duration_us, 1)
        else:
            s_f, e_f = span_exact_bounds_us(cue.span, fps_num, fps_den)
            dur = e_f - s_f
        start = anchor_start
        end = anchor_start + dur
    else:
        start, end = span_exact_bounds_us(cue.span, fps_num, fps_den)

    if cue.anchor.anchor_mode == "audio_relative" and start < 0:
        raise DomainError(
            "AUDIO_ANCHOR_UNRESOLVED",
            f"字幕 {cue.cue_id} 音频锚点解析后绝对起点为负（{start}µs），不允许静默平移或当 0 处理",
            category="conflict",
            source="subtitle_eval",
            details={"cue_id": cue.cue_id, "reason": "negative_resolved_start", "start_us": str(start)},
        )
    if start < 0 or end <= start:
        raise DomainError(
            "INVALID_TIME_SPAN",
            f"字幕 {cue.cue_id} 解析后的时间区间无效（start={start}us，end={end}us）",
            source="subtitle_eval",
            details={"cue_id": cue.cue_id, "start_num": start.numerator, "start_den": start.denominator},
        )
    return start, end


def _relative_domain_bounds(cue: SubtitleCue, fps_num: int, fps_den: int) -> tuple[Fraction, Fraction]:
    """同一音频 clip 内的相对区间 [offset_us, offset_us + dur)。"""
    if cue.span.mode == "microsecond":
        dur = Fraction(cue.span.duration_us, 1)
    else:
        s_f, e_f = span_exact_bounds_us(cue.span, fps_num, fps_den)
        dur = e_f - s_f
    off = Fraction(int(cue.anchor.offset_us), 1)
    return off, off + dur


@dataclass
class SubtitleOverlapPair:
    cue_a_id: str
    cue_b_id: str
    text_node_id: str
    warning_only: bool
    cross_domain_unchecked: bool = False


@dataclass
class SubtitleOverlapResult:
    hard: list[SubtitleOverlapPair] = field(default_factory=list)
    soft: list[SubtitleOverlapPair] = field(default_factory=list)
    unchecked_cross_domain: list[SubtitleOverlapPair] = field(default_factory=list)


def find_subtitle_overlaps(
    cues: Sequence[SubtitleCue],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> SubtitleOverlapResult:
    """纯函数检测字幕重叠：同一 text_node_id 下按解析绝对区间或同 clip 相对区间精确比较。"""
    res = SubtitleOverlapResult()
    by_node: dict[str, list[SubtitleCue]] = {}
    for c in cues:
        by_node.setdefault(c.text_node_id, []).append(c)
    mapping = audio_anchor_starts_us or {}

    for nid in sorted(by_node):
        group = by_node[nid]
        n = len(group)
        # 预计算每个启用 cue 的解析区间，避免内层 O(N^2) 循环反复执行 Fraction/锚点解析。
        # 输出仍严格按原始 group 的 (i, j) 字典序追加，保证与逐对朴素实现结果完全一致。
        enabled_flags = [bool(c.enabled) for c in group]
        resolved_cache: list[tuple[int, int, int, int] | None] = [None] * n
        rel_cache: list[tuple[Fraction, Fraction] | None] = [None] * n
        for k in range(n):
            if not enabled_flags[k]:
                continue
            try:
                rb = resolve_cue_bounds_us(group[k], fps_num, fps_den, mapping)
            except DomainError as exc:
                if exc.code not in ("AUDIO_ANCHOR_UNRESOLVED",):
                    raise
                rb = None
            resolved_cache[k] = (rb[0].numerator, rb[0].denominator, rb[1].numerator, rb[1].denominator) if rb is not None else None
        for i in range(n):
            if not enabled_flags[i]:
                continue
            a = group[i]
            resolved_a = resolved_cache[i]
            for j in range(i + 1, n):
                if not enabled_flags[j]:
                    continue
                b = group[j]
                resolved_b = resolved_cache[j]
                if resolved_a is not None and resolved_b is not None:
                    asn, asd, aen, aed = resolved_a
                    bsn, bsd, ben, bed = resolved_b
                    # 精确有理数比较：b_start >= a_end 或 a_start >= b_end 时必不重叠（半开区间）
                    if bsn * aed >= aen * bsd or asn * bed >= ben * asd:
                        continue
                    overlap = True
                else:
                    if rel_cache[i] is None:
                        rel_cache[i] = _relative_domain_bounds(a, fps_num, fps_den)
                    if rel_cache[j] is None:
                        rel_cache[j] = _relative_domain_bounds(b, fps_num, fps_den)
                    rel_a, rel_b = rel_cache[i], rel_cache[j]
                    if (
                        a.anchor.anchor_mode == "audio_relative"
                        and b.anchor.anchor_mode == "audio_relative"
                        and a.anchor.audio_clip_instance_id == b.anchor.audio_clip_instance_id
                    ):
                        overlap = max(rel_a[0], rel_b[0]) < min(rel_a[1], rel_b[1])
                    else:
                        pair = SubtitleOverlapPair(a.cue_id, b.cue_id, nid, warning_only=True, cross_domain_unchecked=True)
                        res.unchecked_cross_domain.append(pair)
                        continue

                if overlap:
                    both_soft = bool(a.allow_overlap and b.allow_overlap)
                    pair = SubtitleOverlapPair(a.cue_id, b.cue_id, nid, warning_only=both_soft)
                    if both_soft:
                        res.soft.append(pair)
                    else:
                        res.hard.append(pair)
    return res


def validate_subtitle_cues(
    scene: SceneDefinition,
    cues: Sequence[SubtitleCue],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> SubtitleOverlapResult:
    """校验字幕目标必须是同场景 text_kind='subtitle' 的文字节点、时间合法、无硬重叠。

    抛出 DomainError：
    - SUBTITLE_TARGET_NOT_SUBTITLE（HTTP 422）
    - INVALID_TIME_SPAN（HTTP 422，如相对偏移使绝对起点为负）
    - SUBTITLE_OVERLAP_CONFLICT（HTTP 409，硬重叠；details 携带冲突 cue_ids）
    返回 soft 与 unchecked_cross_domain 列表供服务层生成警告。
    """
    sub_nodes = {
        n.node_id
        for n in scene.nodes
        if n.node_kind == "text" and n.text is not None and n.text.text_kind == "subtitle"
    }
    all_node_ids = {n.node_id for n in scene.nodes}
    for c in cues:
        if c.scene_id != scene.id:
            raise DomainError(
                "SUBTITLE_TARGET_NOT_SUBTITLE",
                f"字幕 {c.cue_id} 的 scene_id={c.scene_id} 与场景 {scene.id} 不一致",
                source="subtitle_eval",
                details={"cue_id": c.cue_id},
            )
        if c.text_node_id not in sub_nodes:
            reason = "节点不存在" if c.text_node_id not in all_node_ids else "目标节点不是 text_kind='subtitle' 的文字节点"
            raise DomainError(
                "SUBTITLE_TARGET_NOT_SUBTITLE",
                f"字幕 {c.cue_id} 的目标 {c.text_node_id} {reason}",
                source="subtitle_eval",
                details={"cue_id": c.cue_id, "text_node_id": c.text_node_id},
            )
        if c.enabled and c.anchor.anchor_mode == "audio_relative":
            clip_id = c.anchor.audio_clip_instance_id or ""
            has_mapping = audio_anchor_starts_us is not None and clip_id in audio_anchor_starts_us
            try:
                resolve_cue_bounds_us(c, fps_num, fps_den, audio_anchor_starts_us or {})
            except DomainError as exc:
                # 保存未提供锚点映射时允许先存相对锚点（后续预览/预检给警告或阻断）；
                # 一旦提供映射但解析绝对起点为负则严格拒绝。
                if exc.code == "AUDIO_ANCHOR_UNRESOLVED" and not has_mapping and (exc.details or {}).get("reason") == "missing_anchor_mapping":
                    continue
                raise
        elif c.enabled:
            resolve_cue_bounds_us(c, fps_num, fps_den, audio_anchor_starts_us or {})

    res = find_subtitle_overlaps(cues, fps_num, fps_den, audio_anchor_starts_us)
    if res.hard:
        pair_ids = sorted({cid for p in res.hard for cid in (p.cue_a_id, p.cue_b_id)})
        raise DomainError(
            "SUBTITLE_OVERLAP_CONFLICT",
            f"字幕轨存在 {len(res.hard)} 组硬重叠冲突（涉及字幕 {', '.join(pair_ids)}）",
            category="conflict",
            source="subtitle_eval",
            suggestion="调整字幕起止时间错开重叠，或对确实需要叠化的双方显式开启允许重叠",
            details={
                "cue_ids": pair_ids,
                "event_ids": pair_ids,
                "conflict_count": len(res.hard),
                "first_pair": [res.hard[0].cue_a_id, res.hard[0].cue_b_id],
            },
        )
    return res


class SubtitleActiveItem:
    """轻量内部结构：某字幕节点当前激活的字幕句。"""

    __slots__ = ("text_node_id", "cue_id", "content")

    def __init__(self, text_node_id: str, cue_id: str, content: str) -> None:
        self.text_node_id = text_node_id
        self.cue_id = cue_id
        self.content = content


class SubtitleEvalResult:
    __slots__ = ("t_fraction", "active_items", "unresolved_cue_ids")

    def __init__(self, t_fraction: Fraction, active_items: list[SubtitleActiveItem], unresolved_cue_ids: list[str]) -> None:
        self.t_fraction = t_fraction
        self.active_items = active_items
        self.unresolved_cue_ids = unresolved_cue_ids


def evaluate_subtitles_at(
    cues: Sequence[SubtitleCue],
    *,
    time_us: int = 0,
    fps_num: int,
    fps_den: int,
    frame_index: int | None = None,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> SubtitleEvalResult:
    """计算时刻 t（微秒或精确帧起点）各字幕节点激活的 cue；多 cue 软重叠时按优先级/start/id 单胜者裁决。

    未解析音频锚点或非法相对时间的 cue 列入 unresolved_cue_ids 且不会当作 t=0 激活。
    """
    t = exact_time_us(time_us, fps_num, fps_den, frame_index)
    mapping = audio_anchor_starts_us or {}
    active_candidates: dict[str, list[tuple[SubtitleCue, Fraction]]] = {}
    unresolved: list[str] = []
    for c in cues:
        if not c.enabled:
            continue
        try:
            s, e = resolve_cue_bounds_us(c, fps_num, fps_den, mapping)
        except DomainError as exc:
            if exc.code in ("AUDIO_ANCHOR_UNRESOLVED", "INVALID_TIME_SPAN"):
                unresolved.append(c.cue_id)
                continue
            raise
        if s <= t < e:
            active_candidates.setdefault(c.text_node_id, []).append((c, s))

    active_items: list[SubtitleActiveItem] = []
    for nid in sorted(active_candidates):
        winner = min(active_candidates[nid], key=lambda item: (-item[0].priority, -item[1], item[0].cue_id))[0]
        active_items.append(SubtitleActiveItem(nid, winner.cue_id, winner.content))

    return SubtitleEvalResult(t, active_items, sorted(set(unresolved)))


__all__ = [
    "sample_index_to_us_exact",
    "resolve_cue_bounds_us",
    "find_subtitle_overlaps",
    "validate_subtitle_cues",
    "evaluate_subtitles_at",
    "SubtitleOverlapPair",
    "SubtitleOverlapResult",
    "SubtitleActiveItem",
    "SubtitleEvalResult",
]
