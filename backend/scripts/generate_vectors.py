"""生成前后端共享黄金测试向量（确定性输出）。"""
from __future__ import annotations

import json
import sys
from fractions import Fraction
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.timebase import (  # noqa: E402
    detect_channel_overlaps,
    overlap_interval_us_exact,
)
from app.core.transform import (  # noqa: E402
    evaluate_hierarchy,
    inverse,
    layered_depth_first_order,
    local_matrix,
    multiply,
    reparent_local_matrix,
)
from app.schemas.geometry import GeometrySize, HierarchyNode, Transform2D  # noqa: E402
from app.schemas.time import TimelineOverlapItem  # noqa: E402


def rat(fr: Fraction) -> dict[str, int]:
    return {"numerator": fr.numerator, "denominator": fr.denominator}


def mat_list(m) -> list[float]:
    return [round(float(v), 15) + 0.0 for v in m]


def build_time_vectors() -> dict:
    seconds_cases = [
        {"name": "zero", "seconds": "0", "allow_round": False, "expected": 0},
        {"name": "one_tenth", "seconds": "0.1", "allow_round": False, "expected": 100000},
        {"name": "one_third_6dp_rejected", "seconds": "0.333333", "allow_round": False, "expected": 333333},
        {"name": "six_dp_plus_zero_ok", "seconds": "1.000000", "allow_round": False, "expected": 1000000},
        {"name": "seven_dp_nonzero_rejected", "seconds": "0.0000001", "allow_round": False, "expect_error": "TIME_PRECISION_OVERFLOW"},
        {"name": "frame_exact_us_30fps", "seconds": "0.033333333333333333", "allow_round": False, "expect_error": "TIME_PRECISION_OVERFLOW"},
        {"name": "explicit_round_half_even_up_tie", "seconds": "0.0000005", "allow_round": True, "rounding_mode": "half_even", "expected": 0},
        {"name": "explicit_round_half_even_odd_tie", "seconds": "0.0000015", "allow_round": True, "rounding_mode": "half_even", "expected": 2},
        {"name": "explicit_round_ceil", "seconds": "0.3333334", "allow_round": True, "rounding_mode": "ceil", "expected": 333334},
        {"name": "explicit_round_floor", "seconds": "0.3333339", "allow_round": True, "rounding_mode": "floor", "expected": 333333},
        {"name": "negative_rejected", "seconds": "-0.01", "allow_round": False, "expect_error": "TIME_NEGATIVE"},
        {"name": "float_type_rejected_in_api", "seconds": "1e-3", "allow_round": False, "expect_error": "TIME_INVALID_DECIMAL"},
    ]

    frame_cases = []
    for fps_num, fps_den in [(30, 1), (30000, 1001), (24, 1), (60, 1)]:
        for idx in [0, 1, 2, 29, 30, 1000, 100000, 1000000]:
            fr = Fraction(idx * fps_den * 1_000_000, fps_num)
            frame_cases.append({"frame_index": idx, "fps_num": fps_num, "fps_den": fps_den, "expected_us": rat(fr)})

    sample_cases = []
    for rate in [44100, 48000]:
        for s in [0, 1, 2, 3, 7, 441, 11025, 44100, 47999, 48000, 100000]:
            fr = Fraction(s * 1_000_000, rate)
            sample_cases.append({"sample_index": s, "sample_rate": rate, "expected_us": rat(fr)})

    explicit_sample_round_cases = [
        {"t_us": 1, "sample_rate": 48000, "mode": "floor", "expected": 0},
        {"t_us": 1, "sample_rate": 48000, "mode": "ceil", "expected": 1},
        {"t_us": 11, "sample_rate": 48000, "mode": "half_even", "expected": 1},  # 11us=0.528 samples
        {"t_us": 5, "sample_rate": 48000, "mode": "half_even", "expected": 0},   # 5us=0.24
        {"t_us": 11, "sample_rate": 44100, "mode": "ceil", "expected": 1},
        {"t_us": 1000, "sample_rate": 48000, "mode": "half_even", "expected": 48},
    ]

    explicit_frame_round_cases = [
        {"t_us": 0, "fps_num": 30000, "fps_den": 1001, "mode": "floor", "expected": 0},
        {"t_us": 33366, "fps_num": 30000, "fps_den": 1001, "mode": "floor", "expected": 0},
        {"t_us": 33366, "fps_num": 30000, "fps_den": 1001, "mode": "ceil", "expected": 1},
        {"t_us": 33367, "fps_num": 30000, "fps_den": 1001, "mode": "floor", "expected": 1},
        {"t_us": 33367, "fps_num": 30000, "fps_den": 1001, "mode": "ceil", "expected": 2},
        {"t_us": 33367, "fps_num": 30000, "fps_den": 1001, "mode": "half_even", "expected": 1},
        {"t_us": 1000000, "fps_num": 30, "fps_den": 1, "mode": "floor", "expected": 30},
    ]

    span_overlap_cases = [
        {
            "name": "ntsc_frame1_vs_us_40000_overlap",
            "fps_num": 30000,
            "fps_den": 1001,
            "span_a": {"mode": "frame", "start_frame": 1, "duration_frames": 1},
            "span_b": {"mode": "microsecond", "start_us": 40000, "duration_us": 1000},
            "expected_overlap": True,
        },
        {
            "name": "frame_adjacent_half_open_no_overlap",
            "fps_num": 30,
            "fps_den": 1,
            "span_a": {"mode": "frame", "start_frame": 0, "duration_frames": 1},
            "span_b": {"mode": "frame", "start_frame": 1, "duration_frames": 1},
            "expected_overlap": False,
        },
        {
            "name": "zero_duration_span_no_interval_overlap",
            "fps_num": 30,
            "fps_den": 1,
            "span_a": {"mode": "microsecond", "start_us": 100000, "duration_us": 0},
            "span_b": {"mode": "microsecond", "start_us": 50000, "duration_us": 100000},
            "expected_overlap": False,
        },
        {
            "name": "non_frame_aligned_us_event_not_snapped",
            "fps_num": 30000,
            "fps_den": 1001,
            "span_a": {"mode": "microsecond", "start_us": 123457, "duration_us": 10},
            "span_b": {"mode": "frame", "start_frame": 3, "duration_frames": 1},
            "expected_overlap": True,
        },
    ]
    for c in span_overlap_cases:
        interval = overlap_interval_us_exact(c["span_a"], c["span_b"], c["fps_num"], c["fps_den"])
        assert (interval is not None) == c["expected_overlap"], f"向量设计错误: {c['name']}"
        c["expected_interval"] = (
            {"start_us": rat(interval[0]), "end_us": rat(interval[1])} if interval is not None else None
        )

    overlap_groups = [
        {
            "name": "same_channel_conflict_and_other_channel_parallel",
            "fps_num": 30,
            "fps_den": 1,
            "items": [
                {"event_id": "e_pos_1", "target_instance_id": "inst_a", "channel": "position", "span": {"mode": "microsecond", "start_us": 0, "duration_us": 1_000_000}, "allow_overlap": False, "priority": 0},
                {"event_id": "e_pos_2", "target_instance_id": "inst_a", "channel": "position", "span": {"mode": "frame", "start_frame": 15, "duration_frames": 30}, "allow_overlap": False, "priority": 0},
                {"event_id": "e_rot_1", "target_instance_id": "inst_a", "channel": "rotation", "span": {"mode": "microsecond", "start_us": 0, "duration_us": 2_000_000}, "allow_overlap": False, "priority": 0},
            ],
        },
        {
            "name": "mutual_allow_overlap_becomes_warning",
            "fps_num": 30,
            "fps_den": 1,
            "items": [
                {"event_id": "m1", "target_instance_id": "inst_a", "channel": "position", "span": {"mode": "microsecond", "start_us": 0, "duration_us": 1_000_000}, "allow_overlap": True, "priority": 1},
                {"event_id": "m2", "target_instance_id": "inst_a", "channel": "position", "span": {"mode": "microsecond", "start_us": 200_000, "duration_us": 1_000_000}, "allow_overlap": True, "priority": 2},
            ],
        },
        {
            "name": "different_targets_parallel_no_conflict",
            "fps_num": 30000,
            "fps_den": 1001,
            "items": [
                {"event_id": "a1", "target_instance_id": "inst_a", "channel": "position", "span": {"mode": "frame", "start_frame": 0, "duration_frames": 10}, "allow_overlap": False, "priority": 0},
                {"event_id": "b1", "target_instance_id": "inst_b", "channel": "position", "span": {"mode": "frame", "start_frame": 0, "duration_frames": 10}, "allow_overlap": False, "priority": 0},
            ],
        },
    ]
    overlap_group_results = []
    for group in overlap_groups:
        items = [TimelineOverlapItem.model_validate(i) for i in group["items"]]
        conflicts = detect_channel_overlaps(items, group["fps_num"], group["fps_den"])
        overlap_group_results.append({
            "name": group["name"],
            "fps_num": group["fps_num"],
            "fps_den": group["fps_den"],
            "items": [i.model_dump(mode="json") for i in items],
            "expected_conflicts": [c.model_dump(mode="json") for c in conflicts],
        })

    # 帧号往返验证用例：样本点换算成精确微秒分数再反算采样索引必须 100% 还原
    roundtrip_samples = []
    for rate in [44100, 48000]:
        for s in [0, 1, 2, 5, 13, 127, 1024, 44100, 47999, 1234567]:
            roundtrip_samples.append({"sample_index": s, "sample_rate": rate})

    return {
        "seconds_to_us_cases": seconds_cases,
        "frame_time_cases": frame_cases,
        "sample_time_cases": sample_cases,
        "explicit_sample_round_cases": explicit_sample_round_cases,
        "explicit_frame_round_cases": explicit_frame_round_cases,
        "span_overlap_cases": span_overlap_cases,
        "overlap_group_cases": overlap_group_results,
        "sample_roundtrip_cases": roundtrip_samples,
    }


def build_transform_vectors() -> dict:
    local_inputs = [
        ("origin_anchor_top_left", {"x": 100, "y": 50, "anchor_x": 0, "anchor_y": 0}, {"base_width": 200, "base_height": 100}),
        ("center_anchor_default", {"x": 0, "y": 0}, {"base_width": 100, "base_height": 50}),
        ("rotate_90_about_origin", {"x": 10, "y": 20, "rotation": 90, "anchor_x": 0, "anchor_y": 0}, {"base_width": 100, "base_height": 40}),
        ("scale_and_rotate_custom_anchor", {"x": -35.5, "y": 80.25, "scale_x": 2.0, "scale_y": 0.5, "rotation": 37, "anchor_x": 0.25, "anchor_y": 0.8}, {"base_width": 320, "base_height": 180}),
        ("mirror_negative_scale_x", {"x": 500, "y": 200, "scale_x": -1.5, "scale_y": 1.2, "rotation": -45, "anchor_x": 0.5, "anchor_y": 0.5}, {"base_width": 80, "base_height": 160}),
        ("zero_scale_x", {"x": 15, "y": 25, "scale_x": 0, "scale_y": 2}, {"base_width": 60, "base_height": 30}),
    ]
    local_cases = []
    for name, t_in, g_in in local_inputs:
        t = Transform2D(**t_in)
        g = GeometrySize(**g_in)
        local_cases.append({
            "name": name,
            "transform": t.model_dump(mode="json"),
            "geometry": g.model_dump(mode="json"),
            "expected_local": mat_list(local_matrix(t, g)),
        })

    hierarchy_inputs = [
        HierarchyNode(id="root", transform=Transform2D(x=960, y=540, rotation=15, scale_x=1.2, scale_y=1.2, anchor_x=0.5, anchor_y=0.5), geometry=GeometrySize(base_width=400, base_height=300), layer_order=1),
        HierarchyNode(id="head", parent_id="root", transform=Transform2D(x=0, y=-80, rotation=20, anchor_x=0.5, anchor_y=0.9), geometry=GeometrySize(base_width=200, base_height=220), layer_order=2),
        HierarchyNode(id="eye_left", parent_id="head", transform=Transform2D(x=-40, y=-20, scale_x=0.8, scale_y=0.8, anchor_x=0.5, anchor_y=0.5), geometry=GeometrySize(base_width=30, base_height=20), layer_order=1),
        HierarchyNode(id="eye_right", parent_id="head", transform=Transform2D(x=40, y=-20, rotation=5, anchor_x=0.5, anchor_y=0.5), geometry=GeometrySize(base_width=30, base_height=20), layer_order=1),
        HierarchyNode(id="arm_mirror", parent_id="root", transform=Transform2D(x=150, y=30, rotation=-30, scale_x=-1.0, scale_y=1.0, anchor_x=0.1, anchor_y=0.2), geometry=GeometrySize(base_width=60, base_height=200), layer_order=0),
        HierarchyNode(id="bg", transform=Transform2D(x=0, y=0, anchor_x=0, anchor_y=0), geometry=GeometrySize(base_width=1920, base_height=1080), layer_order=0),
    ]
    worlds = evaluate_hierarchy(hierarchy_inputs)
    hierarchy_cases = [
        {
            "name": "character_with_nested_head_eyes_and_mirrored_arm",
            "nodes": [n.model_dump(mode="json") for n in hierarchy_inputs],
            "expected_world": {k: mat_list(v) for k, v in worlds.items()},
            "expected_layer_order": layered_depth_first_order(hierarchy_inputs),
        }
    ]

    # 跨父级重挂载：父 A 非均匀缩放 + 旋转，父 B 也有旋转和缩放
    parent_a = Transform2D(x=300, y=200, rotation=25, scale_x=1.8, scale_y=0.6, anchor_x=0.3, anchor_y=0.7)
    geom_a = GeometrySize(base_width=300, base_height=400)
    wa = local_matrix(parent_a, geom_a)
    child_local = local_matrix(Transform2D(x=40, y=-25, rotation=60, scale_x=1.1, scale_y=0.9), GeometrySize(base_width=50, base_height=80))
    old_world = multiply(wa, child_local)
    new_parent_b = local_matrix(Transform2D(x=-500, y=700, rotation=-70, scale_x=0.5, scale_y=2.2, anchor_x=0.8, anchor_y=0.2), GeometrySize(base_width=120, base_height=90))
    reparent_cases = [
        {
            "name": "reparent_to_rotated_nonuniform_parent_keeps_exact_affine_world",
            "old_world": mat_list(old_world),
            "old_local": mat_list(child_local),
            "new_parent_world": mat_list(new_parent_b),
            "keep_world_transform": True,
            "expected_local": mat_list(reparent_local_matrix(old_world, child_local, new_parent_b, keep_world_transform=True)),
        },
        {
            "name": "reparent_to_root_keeps_world",
            "old_world": mat_list(old_world),
            "old_local": mat_list(child_local),
            "new_parent_world": None,
            "keep_world_transform": True,
            "expected_local": mat_list(reparent_local_matrix(old_world, child_local, None, keep_world_transform=True)),
        },
        {
            "name": "reparent_keep_local_false_returns_old_local",
            "old_world": mat_list(old_world),
            "old_local": mat_list(child_local),
            "new_parent_world": mat_list(new_parent_b),
            "keep_world_transform": False,
            "expected_local": mat_list(reparent_local_matrix(old_world, child_local, new_parent_b, keep_world_transform=False)),
        },
    ]

    invalid_cases = [
        {
            "name": "cycle_two_nodes",
            "nodes": [
                HierarchyNode(id="a", parent_id="b", geometry=GeometrySize(base_width=10, base_height=10)).model_dump(mode="json"),
                HierarchyNode(id="b", parent_id="a", geometry=GeometrySize(base_width=10, base_height=10)).model_dump(mode="json"),
            ],
            "expected_error": "HIERARCHY_CYCLE",
        },
        {
            "name": "self_parent",
            "nodes": [HierarchyNode(id="self", parent_id="self", geometry=GeometrySize(base_width=10, base_height=10)).model_dump(mode="json")],
            "expected_error": "HIERARCHY_CYCLE",
        },
        {
            "name": "missing_parent",
            "nodes": [HierarchyNode(id="orphan", parent_id="ghost", geometry=GeometrySize(base_width=10, base_height=10)).model_dump(mode="json")],
            "expected_error": "HIERARCHY_PARENT_NOT_FOUND",
        },
        {
            "name": "duplicate_id",
            "nodes": [
                HierarchyNode(id="dup", geometry=GeometrySize(base_width=10, base_height=10)).model_dump(mode="json"),
                HierarchyNode(id="dup", geometry=GeometrySize(base_width=10, base_height=10)).model_dump(mode="json"),
            ],
            "expected_error": "HIERARCHY_DUPLICATE_ID",
        },
    ]

    display_cases = [
        {"name": "normal_scale_x", "geometry": {"base_width": 200, "base_height": 100}, "transform": Transform2D(scale_x=2).model_dump(mode="json"), "new_display_width": 1000, "expected_scales": [5, 1]},
        {"name": "mirror_negative_preserved", "geometry": {"base_width": 200, "base_height": 100}, "transform": Transform2D(scale_x=-2).model_dump(mode="json"), "new_display_width": 300, "expected_scales": [-1.5, 1]},
        {"name": "aspect_locked_explicit", "geometry": {"base_width": 200, "base_height": 100}, "transform": Transform2D(scale_x=-2, scale_y=3, lock_aspect_ratio=True).model_dump(mode="json"), "new_display_width": 600, "expected_scales": [-3, 3]},
        {"name": "unlocked_not_implicitly_locked", "geometry": {"base_width": 200, "base_height": 100}, "transform": Transform2D(scale_x=2, scale_y=4, lock_aspect_ratio=False).model_dump(mode="json"), "new_display_width": 400, "new_display_height": 100, "expected_scales": [2, 1]},
    ]

    return {
        "local_cases": local_cases,
        "hierarchy_cases": hierarchy_cases,
        "reparent_cases": reparent_cases,
        "invalid_cases": invalid_cases,
        "display_cases": display_cases,
    }


def main() -> int:
    out_dir = REPO_ROOT / "contracts" / "vectors"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "time_vectors.json").write_text(
        json.dumps(build_time_vectors(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    (out_dir / "transform_vectors.json").write_text(
        json.dumps(build_transform_vectors(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print("Generated shared golden vectors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
