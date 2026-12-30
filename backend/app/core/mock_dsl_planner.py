"""确定性本地规则剧本规划器（非 LLM）：把中文/英文自然语言指令解析为强类型 AnimationDslDocument。"""
from __future__ import annotations

import json
import re
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from app.core.errors import DomainError
from app.core.timebase import seconds_to_us
from app.core.timeline_eval import CAMERA_TARGET_ID
from app.schemas.dsl import AnimationDslDocument, DslTimelineItem

_EXPR_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("开心", "happy"), ("happy", "happy"),
    ("难过", "sad"), ("伤心", "sad"), ("sad", "sad"),
    ("生气", "angry"), ("angry", "angry"),
    ("惊讶", "surprised"), ("吃惊", "surprised"), ("surprised", "surprised"),
    ("犹豫", "hesitant"), ("hesitant", "hesitant"),
    ("害怕", "afraid"), ("恐惧", "afraid"), ("afraid", "afraid"),
    ("害羞", "embarrassed"), ("尴尬", "embarrassed"), ("embarrassed", "embarrassed"),
    ("正常", "normal"), ("normal", "normal"),
)
_CAMERA_HINT_RE = re.compile(r"镜头|相机|camera|推近|拉近|拉远|抖动|shake|zoom", re.I)
_TEXT_HINT_RE = re.compile(r"打字机|逐字|高亮|typewriter|highlight", re.I)
_DEC_RE = re.compile(r"\d+(?:\.\d+)?")


def _dec_str(val: str | Decimal) -> str:
    d = Decimal(str(val)).normalize()
    return format(d, "f")


def _node_xy(node: Any) -> tuple[float, float]:
    t = getattr(node, "transform", None)
    if t is not None:
        return float(getattr(t, "x", 0.0)), float(getattr(t, "y", 0.0))
    return float(getattr(node, "x", 0.0) or 0.0), float(getattr(node, "y", 0.0) or 0.0)


def _pick_first_default(nodes: Sequence[Any], prefer_text: bool = False) -> Any | None:
    if prefer_text:
        texts = [n for n in nodes if getattr(n, "node_kind", "") == "text"]
        if texts:
            return texts[0]
    chars = [n for n in nodes if getattr(n, "node_kind", "") == "character_instance"]
    if chars:
        return chars[0]
    non_cam = [n for n in nodes if getattr(n, "node_kind", "") not in ("camera", "scene_camera")]
    return non_cam[0] if non_cam else (nodes[0] if nodes else None)


def _search_num(pattern: str, text: str) -> str | None:
    m = re.search(pattern, text, re.I)
    if not m:
        return None
    for g in m.groups():
        if g is not None:
            return g
    return None


def plan_dsl_from_prompt(
    prompt: str,
    *,
    nodes: Sequence[Any],
    audio_clip_starts_us: Mapping[str, int],
    fps_num: int,
    fps_den: int,
    seed: int = 42,
    default_duration_sec: str = "1.0",
    anchor_audio_clip_instance_id: str | None = None,
) -> AnimationDslDocument:
    """纯规则解析：0 个有效 item 抛 422 AI_DSL_UNPARSEABLE，绝不编造兜底事件。"""
    _ = (fps_num, fps_den)
    if not isinstance(prompt, str) or not prompt.strip():
        raise DomainError("AI_DSL_UNPARSEABLE", "自然语言指令为空，无法生成动画 DSL", source="mock_dsl_planner")
    nodes_list = list(nodes)
    if not nodes_list:
        raise DomainError("AI_DSL_UNPARSEABLE", "当前场景没有任何可用于绑定的节点，无法生成动画 DSL", source="mock_dsl_planner")
    if anchor_audio_clip_instance_id is not None and anchor_audio_clip_instance_id not in audio_clip_starts_us:
        raise DomainError(
            "AUDIO_ANCHOR_UNRESOLVED",
            f"所选音频片段锚点在当前场景音频轨中不存在：{anchor_audio_clip_instance_id}",
            category="conflict",
            source="mock_dsl_planner",
            suggestion="请先在「音频」标签页为该场景保存音频片段，再选择音频锚点",
        )

    raw_segs = re.split(r"[;；\n。]+|然后", prompt)
    segments = [s.strip(" \t\r\n，,、") for s in raw_segs if s and s.strip(" \t\r\n，,、")]
    if not segments:
        segments = [prompt.strip()]

    default_dur_str = _dec_str(default_duration_sec)
    cursor_us = 0
    items: list[dict[str, Any]] = []

    for seg in segments:
        is_camera = bool(_CAMERA_HINT_RE.search(seg))
        # 1. 目标解析：优先匹配显式 node_id 或节点名称（最长名称优先避免子串误配）
        matched_nodes = [n for n in nodes_list if seg and str(getattr(n, "name", "") or "") and str(getattr(n, "name", "")) in seg]
        matched_nodes.sort(key=lambda n: len(str(getattr(n, "name", ""))), reverse=True)
        target_node: Any | None = None
        if is_camera:
            resolved_target = CAMERA_TARGET_ID
        else:
            if not matched_nodes:
                for n in nodes_list:
                    nid = str(getattr(n, "node_id", ""))
                    if nid and nid in seg:
                        matched_nodes = [n]
                        break
            if matched_nodes:
                # 若文本命中了多个不同名字，取第一个名字对应节点作为当前目标（用户可分号分隔多目标）
                target_node = matched_nodes[0]
            if target_node is None:
                target_node = _pick_first_default(nodes_list, prefer_text=bool(_TEXT_HINT_RE.search(seg)))
            if target_node is None:
                raise DomainError("AI_DSL_UNPARSEABLE", f"片段「{seg[:60]}」无法解析出可用场景目标节点", source="mock_dsl_planner")
            resolved_target = str(getattr(target_node, "node_id"))

        # 2. 时间解析：显式「第X秒/at X s」或顺序游标；「持续X秒/for X s」或默认时长
        explicit_start = _search_num(r"第\s*(\d+(?:\.\d+)?)\s*秒|at\s+(\d+(?:\.\d+)?)\s*s|start\s*[=:]\s*(\d+(?:\.\d+)?)", seg)
        dur_raw = _search_num(r"(?:持续|时长)\s*(\d+(?:\.\d+)?)\s*(?:秒|s)?|for\s+(\d+(?:\.\d+)?)\s*s", seg)
        dur_sec = _dec_str(dur_raw) if dur_raw is not None else default_dur_str
        dur_us_int = int((Decimal(dur_sec) * Decimal(1_000_000)).to_integral_value(rounding=ROUND_HALF_UP))

        if anchor_audio_clip_instance_id is not None:
            if explicit_start is not None:
                off_us = seconds_to_us(_dec_str(explicit_start))
            else:
                off_us = cursor_us
            pos_sec_str = _dec_str(Decimal(off_us) / Decimal(1_000_000))
            item_start_str = "0"
            anchor_dict: dict[str, Any] = {"mode": "audio_relative", "audio_clip_instance_id": anchor_audio_clip_instance_id, "offset": pos_sec_str}
        else:
            start_us_val = seconds_to_us(_dec_str(explicit_start)) if explicit_start is not None else cursor_us
            pos_sec_str = _dec_str(Decimal(start_us_val) / Decimal(1_000_000))
            item_start_str = pos_sec_str
            anchor_dict = {"mode": "absolute"}

        seg_items: list[dict[str, Any]] = []

        def base_item(kind: str) -> dict[str, Any]:
            return {
                "kind": kind, "target": resolved_target, "time_mode": "seconds",
                "start": item_start_str, "duration": dur_sec, "align_to": "microsecond",
                "anchor": dict(anchor_dict), "params": {},
            }

        if is_camera:
            pan_x = _search_num(r"镜头(?:向右|右移|右)\s*(\d+(?:\.\d+)?)|camera\s+pan\s+right\s*(\d+(?:\.\d+)?)", seg)
            pan_x_neg = _search_num(r"镜头(?:向左|左移|左)\s*(\d+(?:\.\d+)?)", seg)
            pan_y_up = _search_num(r"镜头(?:向上|上移)\s*(\d+(?:\.\d+)?)", seg)
            pan_y_dn = _search_num(r"镜头(?:向下|下移)\s*(\d+(?:\.\d+)?)", seg)
            if pan_x is not None or pan_x_neg is not None or pan_y_up is not None or pan_y_dn is not None:
                d = base_item("camera")
                tx = float(pan_x) if pan_x is not None else (-float(pan_x_neg) if pan_x_neg is not None else None)
                ty = (-float(pan_y_up)) if pan_y_up is not None else (float(pan_y_dn) if pan_y_dn is not None else None)
                d["params"] = {"kind": "camera_pan", "target_x": tx, "target_y": ty}
                seg_items.append(d)
            zm_str = _search_num(r"(?:推近到|推近|拉近到|拉近|拉远到|拉远)\s*(\d+(?:\.\d+)?)|zoom\s*(\d+(?:\.\d+)?)", seg)
            has_zoom_kw = bool(re.search(r"推近|拉近|拉远|zoom", seg, re.I))
            if zm_str is not None or has_zoom_kw:
                val = float(zm_str) if zm_str is not None else (0.8 if re.search(r"拉远", seg) else 1.3)
                if val <= 0:
                    val = 0.05
                d = base_item("camera")
                d["params"] = {"kind": "camera_zoom", "target_zoom": val}
                seg_items.append(d)
            if re.search(r"抖动|shake", seg, re.I):
                d = base_item("camera")
                d["params"] = {"kind": "camera_shake"}  # seed 由编译器注入 doc.seed
                seg_items.append(d)
        else:
            nx, ny = _node_xy(target_node)
            moved_pos = False
            for pat, dx_s, dy_s in [
                (r"右移\s*(\d+(?:\.\d+)?)|向右移动\s*(\d+(?:\.\d+)?)|move\s+right\s+(\d+(?:\.\d+)?)", 1, 0),
                (r"左移\s*(\d+(?:\.\d+)?)|向左移动\s*(\d+(?:\.\d+)?)|move\s+left\s+(\d+(?:\.\d+)?)", -1, 0),
                (r"上移\s*(\d+(?:\.\d+)?)|向上移动\s*(\d+(?:\.\d+)?)", 0, -1),
                (r"下移\s*(\d+(?:\.\d+)?)|向下移动\s*(\d+(?:\.\d+)?)", 0, 1),
            ]:
                val_s = _search_num(pat, seg)
                if val_s is not None and not moved_pos:
                    dx = dx_s * float(val_s)
                    dy = dy_s * float(val_s)
                    d = base_item("motion")
                    d["channel"] = "position"
                    d["params"] = {"kind": "transform", "target_x": round(nx + dx, 6), "target_y": round(ny + dy, 6)}
                    seg_items.append(d)
                    moved_pos = True
                    break

            rot_s = _search_num(r"旋转\s*(-?\d+(?:\.\d+)?)\s*(?:度)?|rotate\s*(-?\d+(?:\.\d+)?)", seg)
            if rot_s is not None:
                d = base_item("motion")
                d["channel"] = "rotation"
                d["params"] = {"kind": "transform", "target_rotation": float(rot_s)}
                seg_items.append(d)

            sc_s = _search_num(r"放大\s*(\d+(?:\.\d+)?)\s*倍?|缩小(?:到)?\s*(\d+(?:\.\d+)?)|scale\s+(\d+(?:\.\d+)?)", seg)
            if sc_s is not None:
                sv = float(sc_s)
                d = base_item("motion")
                d["channel"] = "scale"
                d["params"] = {"kind": "transform", "target_scale_x": sv, "target_scale_y": sv}
                seg_items.append(d)

            op_s = _search_num(r"透明度\s*(\d+(?:\.\d+)?)|opacity\s+(\d+(?:\.\d+)?)", seg)
            if op_s is not None:
                ov = float(op_s)
                if ov > 1.0 and ov <= 100.0:
                    ov = ov / 100.0
                d = base_item("motion")
                d["channel"] = "opacity"
                d["params"] = {"kind": "transform", "target_opacity": min(1.0, max(0.0, ov))}
                seg_items.append(d)

            low_seg = seg.lower()
            for kw, expr in _EXPR_KEYWORDS:
                if kw in seg or (kw.isascii() and kw in low_seg):
                    d = base_item("expression")
                    d["params"] = {"kind": "expression", "expression": expr}
                    seg_items.append(d)
                    break

            if re.search(r"打字机|逐字|typewriter", seg, re.I):
                d = base_item("text")
                d["params"] = {"kind": "typewriter", "start_chars": 0, "end_chars": None}
                seg_items.append(d)
            if re.search(r"高亮|highlight", seg, re.I):
                d = base_item("text")
                d["params"] = {"kind": "subtitle_highlight", "from_char": 0, "to_char": 4, "color": {"r": 1.0, "g": 0.8, "b": 0.0, "a": 1.0}}
                seg_items.append(d)

            v_str = _search_num(r"嘴型\s*([A-Za-z]{1,4})|viseme\s+([A-Za-z]{1,4})", seg)
            if v_str is not None:
                vu = v_str.upper()
                vu_map = {"M": "MBP", "B": "MBP", "P": "MBP", "MBP": "MBP", "F": "FV", "V": "FV", "FV": "FV",
                          "A": "A", "E": "E", "I": "I", "O": "O", "U": "U", "REST": "REST"}
                vv = vu_map.get(vu)
                if vv is not None:
                    d = base_item("lip_sync")
                    d["params"] = {"kind": "lip_sync", "viseme": vv}
                    seg_items.append(d)

        items.extend(seg_items)
        cursor_us += dur_us_int

    if not items:
        raise DomainError(
            "AI_DSL_UNPARSEABLE",
            "无法从该指令中解析出可识别的动画动作（支持示例：「小明开心 持续0.5秒；旋转45度；镜头推近1.2；字幕打字机」）",
            source="mock_dsl_planner",
            suggestion="请写明动作类型（表情/移动/旋转/缩放/镜头/嘴型/打字机/高亮）与时间或持续时间，且确认目标在场景中已存在",
            details={"parsed_segments": len(segments)},
        )
    try:
        item_models = [DslTimelineItem.model_validate(d) for d in items]
        return AnimationDslDocument(version=1, name="Mock 指令解析提案", seed=seed, items=item_models)
    except Exception as exc:
        raise DomainError("AI_DSL_UNPARSEABLE", f"解析生成的动作参数不符合 DSL Schema：{str(exc)[:240]}", source="mock_dsl_planner") from exc


def plan_dsl_from_prompt_payload(prompt: str) -> AnimationDslDocument:
    """供 MockTextModelAdapter(purpose='dsl') 调用的入口：输入为服务层组装的 JSON 负载字符串。"""
    payload: dict[str, Any] = {}
    if isinstance(prompt, str) and prompt.strip().startswith("{"):
        try:
            data = json.loads(prompt)
            if isinstance(data, dict):
                payload = data
        except json.JSONDecodeError:
            payload = {}
    text_prompt = str(payload.get("prompt", prompt))
    raw_nodes = payload.get("nodes") or []
    node_objs = []
    for n in raw_nodes:
        if isinstance(n, dict):
            node_objs.append(SimpleNamespace(
                node_id=str(n.get("node_id", "")), name=n.get("name"), node_kind=str(n.get("node_kind", "")),
                transform=SimpleNamespace(x=float(n.get("x", 0.0) or 0.0), y=float(n.get("y", 0.0) or 0.0)),
            ))
    audio_map = {str(k): int(v) for k, v in (payload.get("audio_clip_starts_us") or {}).items()}
    seed = int(payload.get("seed", 42))
    default_dur = str(payload.get("default_duration_sec", "1.0"))
    anchor_clip = payload.get("anchor_audio_clip_instance_id") or None
    fps_num = int(payload.get("fps_num", 24))
    fps_den = int(payload.get("fps_den", 1))
    return plan_dsl_from_prompt(
        text_prompt, nodes=node_objs, audio_clip_starts_us=audio_map, fps_num=fps_num, fps_den=fps_den,
        seed=seed, default_duration_sec=default_dur, anchor_audio_clip_instance_id=anchor_clip,
    )
