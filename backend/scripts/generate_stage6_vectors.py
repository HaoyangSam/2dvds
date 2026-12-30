"""生成阶段 6 外部剧本 DSL 跨语言黄金向量 contracts/vectors/dsl_compiler_vectors.json（只用标准库/项目内核，离线确定性）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace


from app.core.dsl_compiler import canonical_json_sha256, compile_animation_dsl
from app.core.errors import DomainError
from app.schemas.dsl import AnimationDslDocument

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "contracts/vectors/dsl_compiler_vectors.json"

CHAR = "node_" + "a" * 32
CHAR2 = "node_" + "b" * 32
TXT = "text_" + "c" * 32
PROP = "prop_" + "d" * 32
CLIP1 = "acl_" + "1" * 32
CLIP2 = "acl_" + "2" * 32

NODES = [
    {"node_id": CHAR, "name": "小明", "node_kind": "character_instance"},
    {"node_id": CHAR2, "name": "同名角色", "node_kind": "character_instance"},
    {"node_id": TXT, "name": "字幕文本", "node_kind": "text"},
    {"node_id": PROP, "name": "同名道具", "node_kind": "prop_image"},
]
AUDIO_MAP = {CLIP1: 2_000_000, CLIP2: 10_000_000}


def _mk(name, items, **kw):
    d = {"version": 1, "name": name, "seed": 42, "items": items}
    d.update(kw)
    return d


def build_vectors() -> list[dict]:
    vec = []

    def add(name, dsl=None, *, fps_num=24, fps_den=1, audio_map=None, existing=None, semantic_check=True, expect_error=None, raw_text=None):
        entry = {
            "name": name, "fps_num": fps_num, "fps_den": fps_den,
            "nodes": [dict(n) for n in NODES], "audio_anchor_starts_us": audio_map if audio_map is not None else dict(AUDIO_MAP),
            "existing_events": existing or [], "semantic_check": semantic_check,
            "dsl": dsl, "raw_text": raw_text, "expected_error": expect_error, "expected": None,
        }
        vec.append(entry)

    add("exact_seconds_to_us", _mk("精确微秒", [
        {"kind": "motion", "target": "小明", "start": "0.125", "duration": "0.25", "params": {"kind": "transform", "target_x": 500}},
        {"kind": "expression", "target": CHAR, "start": "0.5", "duration": "1.0", "params": {"kind": "expression", "expression": "happy"}},
    ], duration="2.5"))
    add("precision_overflow_default_rejected", _mk("非整微秒默认拒绝", [
        {"kind": "motion", "target": CHAR, "start": "0.1234567", "duration": "1", "params": {"kind": "transform", "target_x": 1}},
    ]), expect_error="TIME_PRECISION_OVERFLOW")
    for mode, exp in [("half_even", 1_234_568), ("half_up", 1_234_568), ("floor", 1_234_567), ("ceil", 1_234_568)]:
        # 1.2345675s: half_even -> 1234568, half_up -> 1234568, floor -> 1234567, ceil -> 1234568
        add(f"explicit_rounding_{mode}", _mk(f"舍入_{mode}", [
            {"kind": "motion", "target": CHAR, "start": "1.2345675", "duration": "0.5000004", "rounding": mode, "params": {"kind": "transform", "target_x": 100}},
        ]))
        vec[-1]["expected_span_start_us"] = exp
    add("explicit_rounding_half_even_even_branch", _mk("银行家偶数分支", [
        {"kind": "motion", "target": CHAR, "start": "1.2345685", "duration": "0.5", "rounding": "half_even", "params": {"kind": "transform", "target_x": 100}},
    ]))
    add("align_to_frame_ntsc_fractional_fps", _mk("23.976帧对齐", [
        {"kind": "motion", "target": CHAR, "start": "0.1", "duration": "0.3", "align_to": "frame", "params": {"kind": "transform", "target_x": 200}},
        {"kind": "expression", "target": CHAR, "start": "0.5", "duration": "0.25", "align_to": "frame", "frame_rounding": "ceil", "params": {"kind": "expression", "expression": "surprised"}},
    ]), fps_num=24000, fps_den=1001)
    add("time_mode_frames_stays_frame_span", _mk("显式整数帧区间", [
        {"kind": "motion", "target": PROP, "time_mode": "frames", "start_frame": 12, "duration_frames": 24, "params": {"kind": "transform", "target_y": 120}},
    ]))
    add("audio_relative_negative_offset_and_offset_us", _mk("音频相对负偏移与整数微秒偏移", [
        {"kind": "lip_sync", "target": CHAR, "start": "999", "duration": "0.4", "anchor": {"mode": "audio_relative", "audio_clip_instance_id": CLIP1, "offset": "-0.25"}, "params": {"kind": "lip_sync", "viseme": "A"}},
        {"kind": "lip_sync", "target": CHAR, "start": "999", "duration": "0.3", "anchor": {"mode": "audio_relative", "audio_clip_instance_id": CLIP1, "offset_us": 300_000}, "params": {"kind": "lip_sync", "viseme": "O"}},
    ]))
    add("camera_pan_zoom_shake_seed_injected", _mk("相机三种动作与seed注入", [
        {"kind": "camera", "target": "scene_camera", "start": "0", "duration": "0.5", "params": {"kind": "camera_pan", "target_x": 120, "target_y": -30}},
        {"kind": "camera", "target": "scene_camera", "start": "0.6", "duration": "0.5", "params": {"kind": "camera_zoom", "target_zoom": 1.25}},
        {"kind": "camera", "target": "scene_camera", "start": "1.2", "duration": "0.3", "params": {"kind": "camera_shake", "seed": None}},
    ], seed=777))
    add("text_typewriter_and_highlight", _mk("打字机与高亮", [
        {"kind": "text", "target": "字幕文本", "start": "0", "duration": "1.2", "params": {"kind": "typewriter", "start_chars": 0, "end_chars": 10}},
        {"kind": "text", "target": TXT, "start": "1.3", "duration": "0.5", "params": {"kind": "subtitle_highlight", "from_char": 1, "to_char": 3, "color": {"r": 1.0, "g": 0.8, "b": 0.0, "a": 1.0}}},
    ]))
    add("soft_overlap_allow_overlap_warning", _mk("允许软重叠", [
        {"kind": "motion", "target": CHAR, "start": "0", "duration": "1", "allow_overlap": True, "channel": "position", "params": {"kind": "transform", "target_x": 100}},
        {"kind": "motion", "target": CHAR, "start": "0.5", "duration": "1", "allow_overlap": True, "channel": "position", "priority": 5, "params": {"kind": "transform", "target_x": 200}},
    ]))
    dup_nodes = [dict(n) for n in NODES] + [{"node_id": "node_" + "e" * 32, "name": "小明", "node_kind": "character_instance"}]
    add("duplicate_name_target_ambiguous", _mk("同名歧义", [
        {"kind": "expression", "target": "小明", "start": "0", "duration": "1", "params": {"kind": "expression", "expression": "happy"}},
    ]), expect_error="DSL_TARGET_AMBIGUOUS")
    vec[-1]["nodes"] = dup_nodes
    add("target_not_found", _mk("目标不存在", [
        {"kind": "motion", "target": "不存在角色", "start": "0", "duration": "1", "params": {"kind": "transform", "target_x": 1}},
    ]), expect_error="TIMELINE_TARGET_NOT_FOUND")
    add("target_type_mismatch", _mk("目标类型不匹配", [
        {"kind": "expression", "target": TXT, "start": "0", "duration": "1", "params": {"kind": "expression", "expression": "sad"}},
    ]), expect_error="TIMELINE_TARGET_TYPE_MISMATCH")
    add("hard_overlap_rejected", _mk("同通道硬重叠", [
        {"kind": "motion", "target": CHAR, "start": "0", "duration": "1", "channel": "rotation", "params": {"kind": "transform", "target_rotation": 30}},
        {"kind": "motion", "target": CHAR, "start": "0.5", "duration": "1", "channel": "rotation", "params": {"kind": "transform", "target_rotation": 90}},
    ]), expect_error="TIMELINE_OVERLAP_CONFLICT")
    add("field_conflict_seconds_and_frames", _mk("字段冲突混用", [
        {"kind": "motion", "target": CHAR, "time_mode": "frames", "start": "0", "start_frame": 0, "duration_frames": 10, "params": {"kind": "transform", "target_x": 10}},
    ]), expect_error="DSL_FIELD_CONFLICT")
    add("field_conflict_anchor_offset_both", _mk("锚点偏移冲突", [
        {"kind": "lip_sync", "target": CHAR, "duration": "0.2", "anchor": {"mode": "audio_relative", "audio_clip_instance_id": CLIP1, "offset": "0.1", "offset_us": 100000}, "params": {"kind": "lip_sync", "viseme": "E"}},
    ]), expect_error="DSL_FIELD_CONFLICT")
    add("duplicate_custom_event_id", _mk("自定义事件ID重复", [
        {"id": "evt_" + "1" * 32, "kind": "expression", "target": CHAR, "start": "0", "duration": "1", "params": {"kind": "expression", "expression": "happy"}},
        {"id": "evt_" + "1" * 32, "kind": "expression", "target": CHAR, "start": "2", "duration": "1", "params": {"kind": "expression", "expression": "sad"}},
    ]), expect_error="DSL_DUPLICATE_EVENT_ID")
    add("audio_anchor_unresolved", _mk("音频锚点缺失", [
        {"kind": "lip_sync", "target": CHAR, "start": "0", "duration": "0.5", "anchor": {"mode": "audio_relative", "audio_clip_instance_id": "acl_missing", "offset": "0"}, "params": {"kind": "lip_sync", "viseme": "I"}},
    ]), expect_error="AUDIO_ANCHOR_UNRESOLVED")
    add("audio_relative_negative_resolved_start", _mk("音频负解析起点", [
        {"kind": "lip_sync", "target": CHAR, "start": "0", "duration": "0.5", "anchor": {"mode": "audio_relative", "audio_clip_instance_id": CLIP2, "offset": "-12.0"}, "params": {"kind": "lip_sync", "viseme": "U"}},
    ]), expect_error="AUDIO_ANCHOR_UNRESOLVED")

    # 合并已有保存事件的冲突向量（existing_events 稍后补全编译产物）
    existing_base_doc = _mk("已有事件", [
        {"kind": "motion", "target": CHAR, "start": "1", "duration": "1", "params": {"kind": "transform", "target_x": 300}},
    ])
    vec.append({
        "name": "merge_with_existing_conflict", "fps_num": 24, "fps_den": 1,
        "nodes": [dict(n) for n in NODES], "audio_anchor_starts_us": dict(AUDIO_MAP),
        "existing_from_doc": existing_base_doc, "existing_events": [],
        "semantic_check": True,
        "dsl": _mk("与已有冲突", [
            {"kind": "motion", "target": CHAR, "start": "1.5", "duration": "0.5", "channel": "position", "params": {"kind": "transform", "target_x": 999}},
        ]),
        "raw_text": None, "expected_error": "TIMELINE_OVERLAP_CONFLICT", "expected": None,
    })

    add("hard_overlap_semantic_off_compiles", _mk("语义关闭编译重叠事件", [
        {"kind": "motion", "target": CHAR, "start": "0", "duration": "1", "channel": "position", "params": {"kind": "transform", "target_x": 100}},
        {"kind": "motion", "target": CHAR, "start": "0.5", "duration": "1", "channel": "position", "params": {"kind": "transform", "target_x": 200}},
    ]), semantic_check=False)

    # 非法 JSON / Schema 解析向量（仅 Python parse_dsl_document_json 与 TS parseDslJsonClient 用）
    add("parse_invalid_json_text", None, expect_error="DSL_DOCUMENT_INVALID", raw_text="{not valid json")
    add("parse_wrong_version_or_empty_items", None, expect_error="DSL_DOCUMENT_INVALID", raw_text='{"version":2,"items":[]}')
    add("doc_level_rounding_inherited", {
        "version": 1, "name": "文档默认舍入", "seed": 42, "rounding": "half_up", "duration": None,
        "items": [{"kind": "motion", "target": "小明", "start": "0", "duration": "0.0000015", "params": {"kind": "transform", "target_x": 1.0}}],
    })
    return vec


def main() -> None:
    vec = build_vectors()
    for v in vec:
        if v.get("existing_from_doc"):
            v["existing_events"] = [
                e.model_dump(mode="json") for e in compile_animation_dsl(
                    v["existing_from_doc"], nodes=[SimpleNamespace(**n) for n in v["nodes"]],
                    fps_num=v["fps_num"], fps_den=v["fps_den"], audio_clip_starts_us=v["audio_anchor_starts_us"],
                ).events
            ]
            v.pop("existing_from_doc", None)
        if v["expected_error"] is not None:
            try:
                if v["raw_text"] is not None:
                    from app.core.dsl_compiler import parse_dsl_document_json
                    doc_err = parse_dsl_document_json(v["raw_text"])
                else:
                    doc_err = AnimationDslDocument.model_validate(v["dsl"])
                compile_animation_dsl(
                    doc_err, nodes=[SimpleNamespace(**n) for n in v["nodes"]],
                    fps_num=v["fps_num"], fps_den=v["fps_den"], audio_clip_starts_us=v["audio_anchor_starts_us"],
                    existing_events=v["existing_events"], semantic_check=v["semantic_check"],
                )
            except DomainError as e:
                assert e.code == v["expected_error"], f"{v['name']} 预期 {v['expected_error']} 实际 {e.code}"
                continue
            raise SystemExit(f"向量 {v['name']} 预期错误 {v['expected_error']} 但未抛错")
        dsl_obj = AnimationDslDocument.model_validate(v["dsl"])
        try:
            res = compile_animation_dsl(
                dsl_obj, nodes=[SimpleNamespace(**n) for n in v["nodes"]],
                fps_num=v["fps_num"], fps_den=v["fps_den"], audio_clip_starts_us=v["audio_anchor_starts_us"],
                existing_events=v["existing_events"], semantic_check=v["semantic_check"],
            )
        except DomainError as e:
            raise SystemExit(f"向量 {v['name']} 预期成功但报错 {e.code}: {e.message}") from e
        v["expected"] = {
            "events": [e.model_dump(mode="json") for e in res.events],
            "duration_us": res.duration_us,
            "source_sha256": res.source_sha256,
        }
        if "expected_span_start_us" in v:
            v["expected"]["span_start_us_check"] = v.pop("expected_span_start_us")
    payload = {
        "schema_version": 1,
        "description": "阶段 6 外部剧本 Animation DSL Python/TS 跨语言黄金向量",
        "vectors": vec,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    ok_n = sum(1 for v in vec if v["expected_error"] is None)
    err_n = len(vec) - ok_n
    print(f"generated {len(vec)} vectors ({ok_n} ok, {err_n} error) -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
