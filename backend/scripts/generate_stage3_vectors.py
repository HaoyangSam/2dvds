"""生成阶段 3 双端共享时间轴求值与场景 IR 测试向量（生成时内嵌手算值断言防自证）。"""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter

from app.core.timeline_eval import evaluate_timeline_at
from app.renderers.scene_ir import compile_scene_ir
from app.schemas.base import utc_now
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.motion import ExpressionMapping, ExpressionPartOverride
from app.schemas.project import ProjectMediaSettings
from app.schemas.scene import CameraState, SceneDefinition, SceneNode
from app.schemas.timeline import TimelineEventEntity

ROOT = Path(__file__).resolve().parents[2]
ev_ad = TypeAdapter(TimelineEventEntity)


def us_ev(eid: str, target: str, ch: str, s: int, d: int, params: dict, kind: str = "motion", **kw) -> dict:
    return dict(
        id=eid, target_instance_id=target, track_id=kw.get("track_id", "track_1"), channel=ch,
        span={"mode": "microsecond", "start_us": s, "duration_us": d},
        priority=kw.get("priority", 0), allow_overlap=kw.get("allow_overlap", False), easing=kw.get("easing", "linear"),
        event_kind=kind, params=params,
    )


def fr_ev(eid: str, target: str, ch: str, sf: int, df: int, params: dict) -> dict:
    return dict(
        id=eid, target_instance_id=target, track_id="track_1", channel=ch,
        span={"mode": "frame", "start_frame": sf, "duration_frames": df},
        priority=0, allow_overlap=False, easing="linear", event_kind="motion", params=params,
    )


def node(nid: str, kind: str = "prop_image", x: float = 0.0, y: float = 0.0, op: float = 1.0, base_expr: str = "normal") -> SceneNode:
    d: dict = dict(
        node_id=nid, node_kind=kind, name=nid, parent_node_id=None, base_expression=base_expr,
        geometry={"base_width": 100.0, "base_height": 50.0},
        transform={"x": x, "y": y, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        layer={"layer_order": 0, "visible": True, "locked": False}, opacity=op,
    )
    if kind == "character_instance":
        d["character_id"] = "chr_11111111111111111111111111111111"
    else:
        d["asset_id"] = "ast_11111111111111111111111111111111"
        d["asset_revision"] = 1
    return SceneNode.model_validate(d)


def main() -> None:
    n1 = "sno_11111111111111111111111111111111"
    n2 = "sno_22222222222222222222222222222222"
    vecs: list[dict] = []

    for ez, mid in (("linear", 50.0), ("ease_in_out", 50.0), ("ease_out", 75.0)):
        vecs.append(dict(
            name=f"motion_{ez}_midpoint_and_hold", fps_num=30, fps_den=1, time_us=500_000,
            nodes=[node(n1, x=0)], camera=CameraState().model_dump(mode="json"),
            events=[us_ev("evt_" + "1" * 32, n1, "position", 0, 1_000_000, {"kind": "transform", "target_x": 100.0}, easing=ez)],
            midpoint_expected=mid,
        ))

    vecs.append(dict(
        name="motion_partial_field_and_prev_end_inheritance", fps_num=30, fps_den=1, time_us=1_500_000,
        nodes=[node(n1, x=10.0, y=20.0)], camera=CameraState().model_dump(mode="json"),
        events=[
            us_ev("evt_" + "2" * 32, n1, "position", 0, 1_000_000, {"kind": "transform", "target_x": 110.0}),
            us_ev("evt_" + "3" * 32, n1, "position", 1_000_000, 1_000_000, {"kind": "transform", "target_x": 210.0, "target_y": 80.0}),
        ],
    ))

    vecs.append(dict(
        name="ntsc_30000_1001_exact_boundary_microsecond_gap", fps_num=30000, fps_den=1001, time_us=0, frame_index=1,
        nodes=[node(n1, x=0)], camera=CameraState().model_dump(mode="json"),
        events=[
            fr_ev("evt_" + "4" * 32, n1, "position", 0, 1, {"kind": "transform", "target_x": 50.0}),
            us_ev("evt_" + "5" * 32, n1, "position", 33367, 100000, {"kind": "transform", "target_x": 200.0}),
        ],
    ))

    vecs.append(dict(
        name="motion_overlap_priority_and_later_start_wins", fps_num=30, fps_den=1, time_us=600_000,
        nodes=[node(n1, x=0)], camera=CameraState().model_dump(mode="json"),
        events=[
            us_ev("evt_" + "6" * 32, n1, "position", 0, 1_000_000, {"kind": "transform", "target_x": 100.0}, allow_overlap=True, priority=1),
            us_ev("evt_" + "7" * 32, n1, "position", 100_000, 1_000_000, {"kind": "transform", "target_x": 500.0}, allow_overlap=True, priority=2),
            us_ev("evt_" + "8" * 32, n1, "position", 200_000, 1_000_000, {"kind": "transform", "target_x": 900.0}, allow_overlap=True, priority=2),
        ],
    ))

    vecs.append(dict(
        name="expression_window_fallback_and_priority", fps_num=30, fps_den=1, time_us=700_000,
        nodes=[node(n2, kind="character_instance", base_expr="sad")], camera=CameraState().model_dump(mode="json"),
        events=[
            us_ev("evt_" + "9" * 32, n2, "expression", 0, 1_000_000, {"kind": "expression", "expression": "happy"}, kind="expression", priority=1, allow_overlap=True),
            us_ev("evt_" + "a" * 32, n2, "expression", 500_000, 500_000, {"kind": "expression", "expression": "angry"}, kind="expression", priority=5, allow_overlap=True),
        ],
    ))

    vecs.append(dict(
        name="camera_pan_and_zoom_interpolation", fps_num=30, fps_den=1, time_us=1_000_000,
        nodes=[node(n1)], camera=CameraState(x=100.0, y=50.0, zoom=1.0, rotation_deg=10.0).model_dump(mode="json"),
        events=[
            us_ev("evt_" + "b" * 32, "scene_camera", "camera", 0, 2_000_000, {"kind": "camera_pan", "target_x": 300.0, "target_y": 0.0}, kind="camera", easing="ease_in_out"),
            us_ev("evt_" + "c" * 32, "scene_camera", "camera", 0, 2_000_000, {"kind": "camera_zoom", "target_zoom": 2.0}, kind="camera", easing="linear"),
        ],
    ))

    vecs.append(dict(
        name="camera_shake_deterministic_seed_offset", fps_num=30, fps_den=1, time_us=250_000, seed=7,
        nodes=[node(n1)], camera=CameraState().model_dump(mode="json"),
        events=[
            us_ev("evt_" + "d" * 32, "scene_camera", "camera", 0, 1_000_000, {"kind": "camera_shake", "seed": 12345}, kind="camera"),
        ],
    ))

    vecs.append(dict(
        name="motion_opacity_target_field_interpolation", fps_num=30, fps_den=1, time_us=250_000,
        nodes=[node(n1, op=1.0)], camera=CameraState().model_dump(mode="json"),
        events=[
            us_ev("evt_" + "e" * 32, n1, "opacity", 0, 1_000_000, {"kind": "transform", "target_opacity": 0.2}, kind="motion", easing="ease_out"),
        ],
    ))
    vecs[-1]["events"][0]["channel"] = "opacity"

    tl_out = []
    for v in vecs:
        typed_events = [ev_ad.validate_python(e) for e in v["events"]]
        kw: dict = dict(time_us=v["time_us"], fps_num=v["fps_num"], fps_den=v["fps_den"], seed=v.get("seed", 0))
        if v.get("frame_index") is not None:
            kw["frame_index"] = v["frame_index"]
        res = evaluate_timeline_at(typed_events, v["nodes"], CameraState.model_validate(v["camera"]), **kw)
        if "midpoint_expected" in v:
            assert abs(res.motions[0].x - v["midpoint_expected"]) < 1e-6, (v["name"], res.motions[0].x)
        if v["name"] == "motion_partial_field_and_prev_end_inheritance":
            assert abs(res.motions[0].x - 160.0) < 1e-6 and abs(res.motions[0].y - 50.0) < 1e-6, res.motions[0]
        if v["name"] == "ntsc_30000_1001_exact_boundary_microsecond_gap":
            assert abs(res.motions[0].x - 50.0) < 1e-6, res.motions[0]
        entry = {k: val for k, val in v.items() if k != "midpoint_expected"}
        entry["nodes"] = [n.model_dump(mode="json") for n in v["nodes"]]
        entry["expected"] = res.model_dump(mode="json")
        tl_out.append(entry)

    (ROOT / "contracts/vectors/timeline_eval_vectors.json").write_text(
        json.dumps({"version": 1, "vectors": tl_out}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {len(tl_out)} timeline vectors")

    now = utc_now()
    ast2 = "ast_22222222222222222222222222222222"
    ch_id = "chr_11111111111111111111111111111111"
    c1, c2 = "cmp_11111111111111111111111111111111", "cmp_22222222222222222222222222222222"
    char_def = CharacterDefinition(
        id=ch_id, type="character", name="测试角色", family_id="fam_" + "1" * 32,
        lod_label="default", description="", view_key="front", schema_version=1, revision=1, created_at=now, updated_at=now,
        components=[
            CharacterComponent(component_id=c1, part_type="body", name="身体", asset_id=ast2, asset_revision=1,
                               geometry={"base_width": 80, "base_height": 100}, transform={"x": -40, "y": 0}, layer={"layer_order": 0}, opacity=1.0),
            CharacterComponent(component_id=c2, part_type="face", name="表情部件", parent_component_id=c1, asset_id=ast2, asset_revision=1,
                               geometry={"base_width": 40, "base_height": 40}, transform={"x": 20, "y": -10}, layer={"layer_order": 1}, opacity=0.8),
        ],
    )
    emap_happy = ExpressionMapping(expression="happy", overrides=[
        ExpressionPartOverride(component_id=c2, asset_id=ast2, asset_revision=2, override_rotation=30.0, override_opacity=0.5)
    ])

    sc_root, sc_child, sc_char, sc_bg = "sno_" + "a" * 32, "sno_" + "b" * 32, "sno_" + "c" * 32, "sno_" + "d" * 32
    sc = SceneDefinition(
        id="scn_" + "1" * 32, name="向量场景", width=1280, height=720, schema_version=1, revision=3,
        created_at=now, updated_at=now,
        background_color={"r": 0.2, "g": 0.3, "b": 0.4, "a": 1.0},
        camera={"x": 50.0, "y": -20.0, "zoom": 1.5, "rotation_deg": 0.0},
        nodes=[
            SceneNode(node_id=sc_bg, node_kind="background_image", name="背景", asset_id=ast2, asset_revision=1,
                      geometry={"base_width": 1280, "base_height": 720}, transform={"x": 640, "y": 360}, layer={"layer_order": 0}),
            SceneNode(node_id=sc_root, node_kind="prop_image", name="父道具", asset_id=ast2, asset_revision=1, opacity=0.9,
                      geometry={"base_width": 100, "base_height": 50}, transform={"x": 200, "y": 100, "rotation": 30}, layer={"layer_order": 1}),
            SceneNode(node_id=sc_child, node_kind="prop_image", name="子道具", parent_node_id=sc_root, asset_id=ast2, asset_revision=2, opacity=0.5,
                      geometry={"base_width": 40, "base_height": 40}, transform={"x": 60, "y": 0, "scale_x": -1.0}, layer={"layer_order": 0}),
            SceneNode(node_id=sc_char, node_kind="character_instance", name="角色实例", character_id=ch_id, base_expression="normal",
                      geometry={"base_width": 80, "base_height": 100}, transform={"x": 500, "y": 300, "scale_x": 2.0, "scale_y": 1.5}, layer={"layer_order": 2}),
        ],
    )

    ev_m = us_ev("evt_" + "f" * 32, sc_root, "position", 0, 2_000_000, {"kind": "transform", "target_x": 400.0, "target_y": 300.0})
    ev_e = us_ev("evt_" + "0" * 32, sc_char, "expression", 500_000, 1_000_000, {"kind": "expression", "expression": "happy"}, kind="expression")

    sc_hidden = sc.model_copy(deep=True)
    for n in sc_hidden.nodes:
        if n.node_id == sc_root:
            n.layer.visible = False

    sv_list = [
        dict(name="static_scene_camera_hierarchy_pinned_asset", scene=sc, timeline_events=[], media=ProjectMediaSettings(width=1280, height=720), time_us=0, frame_index=None, seed=0, emaps=[emap_happy]),
        dict(name="timeline_motion_and_expression_override_ir", scene=sc, timeline_events=[ev_ad.validate_python(ev_m), ev_ad.validate_python(ev_e)], media=ProjectMediaSettings(width=1280, height=720), time_us=1_000_000, frame_index=None, seed=0, emaps=[emap_happy]),
        dict(name="hidden_parent_scene_layer_and_frame_cursor", scene=sc_hidden, timeline_events=[ev_ad.validate_python(ev_m), ev_ad.validate_python(ev_e)], media=ProjectMediaSettings(width=1280, height=720, fps_num=24, fps_den=1), time_us=0, frame_index=30, seed=0, emaps=[]),
    ]

    sv_out = []
    for v in sv_list:
        emap = {ch_id: v["emaps"]} if v["emaps"] else {}
        chars = {char_def.id: char_def}
        ir = compile_scene_ir(v["scene"], chars, v["timeline_events"], emap, v["media"], time_us=v["time_us"], frame_index=v["frame_index"], seed=v["seed"])
        expected_nodes = []
        for rn in ir.nodes:
            expected_nodes.append(dict(
                id=rn.id, kind=rn.kind,
                world_matrix=[rn.world_matrix.a, rn.world_matrix.b, rn.world_matrix.c, rn.world_matrix.d, rn.world_matrix.e, rn.world_matrix.f],
                opacity=rn.opacity, layer_path=rn.layer_path, visible=rn.visible,
                asset_id=rn.asset_ref.asset_id if rn.asset_ref else None,
                asset_revision=rn.asset_ref.asset_revision if rn.asset_ref else None,
            ))
        sv_out.append(dict(
            name=v["name"], scene=v["scene"].model_dump(mode="json"),
            characters=[char_def.model_dump(mode="json")],
            expression_maps=[{"character_id": ch_id, "mappings": [m.model_dump(mode="json") for m in v["emaps"]]}] if v["emaps"] else [],
            timeline_events=[ev_ad.dump_python(ev, mode="json") for ev in v["timeline_events"]],
            media=v["media"].model_dump(mode="json"), time_us=v["time_us"], frame_index=v["frame_index"], seed=v["seed"],
            expected={"time_us": ir.time_us, "nodes": expected_nodes},
        ))

    (ROOT / "contracts/vectors/scene_eval_vectors.json").write_text(
        json.dumps({"version": 1, "vectors": sv_out}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {len(sv_out)} scene vectors")


if __name__ == "__main__":
    main()
