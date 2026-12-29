"""SRT 字幕解析与序列化纯函数（整数微秒精确换算，失败零副作用）。"""
from __future__ import annotations

import re
from fractions import Fraction
from collections.abc import Mapping, Sequence

from app.core.errors import DomainError
from app.core.timeline_eval import fraction_half_up_int, span_exact_bounds_us
from app.schemas.subtitle import SrtParsedCue, SubtitleCue

_TIME_LINE_RE = re.compile(
    r"^\s*(\d{1,5}):([0-5]\d):([0-5]\d)[,.](\d{1,3})\s*-->\s*(\d{1,5}):([0-5]\d):([0-5]\d)[,.](\d{1,3})(?:\s+.*)?$"
)


def _parse_ms_str(ms_str: str, line_no: int) -> int:
    # 1~3 位毫秒小数按十进制补齐到 3 位（',5' 为 500ms，与常见 SRT 解析一致；'.05' 为 50ms）
    if len(ms_str) == 1:
        val = int(ms_str) * 100
    elif len(ms_str) == 2:
        val = int(ms_str) * 10
    else:
        val = int(ms_str)
    return val


def parse_srt(srt_text: str) -> list[SrtParsedCue]:
    """解析 SRT 文本为时间区间列表；格式错误抛 422 SRT_INVALID（带行号），绝不部分写入。"""
    if not isinstance(srt_text, str) or not srt_text.strip():
        raise DomainError("SRT_INVALID", "SRT 文本为空", source="subtitle_srt", details={"line": 1})
    text = srt_text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = text.split("\n")

    # 按空行分块，同时记录每块起始行号（1 基）
    blocks: list[tuple[int, list[str]]] = []
    cur: list[str] = []
    cur_start = 1
    for idx, line in enumerate(raw_lines, start=1):
        if line.strip() == "":
            if cur:
                blocks.append((cur_start, cur))
                cur = []
        else:
            if not cur:
                cur_start = idx
            cur.append(line)
    if cur:
        blocks.append((cur_start, cur))

    if not blocks:
        raise DomainError("SRT_INVALID", "SRT 未包含任何字幕块", source="subtitle_srt", details={"line": 1})

    result: list[SrtParsedCue] = []
    for b_start, lines in blocks:
        label: str = ""
        time_idx = 0
        if _TIME_LINE_RE.match(lines[0]):
            time_idx = 0
        else:
            label = lines[0].strip()
            if len(lines) < 2:
                raise DomainError(
                    "SRT_INVALID",
                    f"字幕块缺少时间轴行（首行：{lines[0][:40]!r}）",
                    source="subtitle_srt",
                    details={"line": b_start},
                )
            time_idx = 1

        m = _TIME_LINE_RE.match(lines[time_idx])
        line_no = b_start + time_idx
        if not m:
            raise DomainError(
                "SRT_INVALID",
                f"时间轴格式无效：{lines[time_idx][:60]!r}（需 HH:MM:SS,mmm --> HH:MM:SS,mmm）",
                source="subtitle_srt",
                details={"line": line_no},
            )
        h1, m1, s1, ms1, h2, m2, s2, ms2 = m.groups()
        start_ms = ((int(h1) * 60 + int(m1)) * 60 + int(s1)) * 1000 + _parse_ms_str(ms1, line_no)
        end_ms = ((int(h2) * 60 + int(m2)) * 60 + int(s2)) * 1000 + _parse_ms_str(ms2, line_no)
        start_us = start_ms * 1000
        duration_us = (end_ms - start_ms) * 1000
        if duration_us <= 0:
            raise DomainError(
                "SRT_INVALID",
                f"字幕结束时间必须大于开始时间：{lines[time_idx].strip()}",
                source="subtitle_srt",
                details={"line": line_no},
            )
        content = "\n".join(lines[time_idx + 1:]).strip("\n")
        if not content.strip():
            raise DomainError(
                "SRT_INVALID",
                "字幕正文内容为空",
                source="subtitle_srt",
                details={"line": b_start},
            )
        if not label:
            label = str(len(result) + 1)
        result.append(
            SrtParsedCue(
                index_label=label,
                content=content,
                start_us=start_us,
                duration_us=duration_us,
            )
        )
    return result


def _frac_to_ms_half_up(us: Fraction) -> int:
    # us 为微秒数 Fraction，除以 1000 转毫秒 Fraction 后做半向上取整（纯整数精确运算）
    ms_frac = us / Fraction(1000, 1)
    return fraction_half_up_int(ms_frac)


def _fmt_hms_ms(total_ms: int) -> str:
    if total_ms < 0:
        raise DomainError("INVALID_TIME_SPAN", f"SRT 时间码不能为负：{total_ms}ms", source="subtitle_srt")
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def serialize_srt(
    cues: Sequence[SubtitleCue],
    fps_num: int,
    fps_den: int,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> str:
    """把字幕导出为 UTF-8 文本 SRT（CRLF 换行、序号 1..N、按解析后起点升序排序）。

    - absolute cue 直接用精确跨度换算；audio_relative cue 需提供 audio_anchor_starts_us 起点映射，
      否则抛 409 AUDIO_ANCHOR_UNRESOLVED（绝不输出错误时间码）。
    - 微秒转毫秒采用纯整数半向上取整；非负起点精确保留到毫秒。
    """
    anchor_map = dict(audio_anchor_starts_us or {})
    items: list[tuple[Fraction, Fraction, str]] = []
    for cue in cues:
        if cue.anchor.anchor_mode == "audio_relative":
            clip_id = cue.anchor.audio_clip_instance_id or ""
            if clip_id not in anchor_map:
                raise DomainError(
                    "AUDIO_ANCHOR_UNRESOLVED",
                    f"字幕 {cue.cue_id} 绑定的音频锚点 {clip_id} 缺少当前起点映射，无法导出准确 SRT",
                    category="conflict",
                    source="subtitle_srt",
                    details={"cue_id": cue.cue_id, "audio_clip_instance_id": clip_id},
                )
            anchor_start = Fraction(int(anchor_map[clip_id]), 1)
            if cue.span.mode == "microsecond":
                dur = Fraction(cue.span.duration_us, 1)
            else:
                _s, dur = span_exact_bounds_us(cue.span, fps_num, fps_den)
                dur = dur
            start_us = anchor_start + Fraction(cue.anchor.offset_us, 1)
            end_us = start_us + dur
        else:
            start_us, end_us = span_exact_bounds_us(cue.span, fps_num, fps_den)
        if start_us < 0 or end_us <= start_us:
            raise DomainError(
                "INVALID_TIME_SPAN",
                f"字幕 {cue.cue_id} 解析后的绝对时间区间无效（start={float(start_us)}us, end={float(end_us)}us）",
                source="subtitle_srt",
                details={"cue_id": cue.cue_id},
            )
        items.append((start_us, end_us, cue.content))

    items.sort(key=lambda x: (x[0], x[1], x[2]))
    lines: list[str] = []
    for idx, (s, e, content) in enumerate(items, start=1):
        s_ms = _frac_to_ms_half_up(s)
        e_ms = _frac_to_ms_half_up(e)
        if e_ms <= s_ms:
            e_ms = s_ms + 1
        clean_content = content.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
        lines.append(f"{idx}\r\n{_fmt_hms_ms(s_ms)} --> {_fmt_hms_ms(e_ms)}\r\n{clean_content}\r\n")
    return "\r\n".join(lines) if lines else ""


__all__ = ["parse_srt", "serialize_srt"]
