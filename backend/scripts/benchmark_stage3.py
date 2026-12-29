"""阶段 3 性能与泛用性可复现基准（验收标准 K.1 / K.2）。

用法：
    backend/.venv/Scripts/python.exe backend/scripts/benchmark_stage3.py

测量内容（仅实测记录，不设脆弱硬断言）：
1. 100 条混合 mode（microsecond + frame）时间轴事件重叠检测（200 次迭代 mean/P50/P95）；
2. 50 个角色实例（每实例 10 部件共 500 部件）+ 200 条时间轴事件下 compile_scene_ir 编译（50 次迭代 mean/P50/P95 与输出节点数）；
3. 单次表情覆盖合并 apply_expression_overrides 耗时与吞吐量（10,000 次）；
4. 20 条动作事件 instantiate_action_preset 铺入耗时与吞吐量（10,000 次）。

使用独立临时 DVDS_HOME 与临时项目目录，finally 中关闭连接并整棵清理，输出 cleanup.temp_root_removed。
"""
from __future__ import annotations

import json
import logging
import math
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(p * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _stats(vals_ms: list[float], iterations: int) -> dict:
    s = sorted(vals_ms)
    return {
        "iterations": iterations,
        "mean_ms": round(statistics.fmean(vals_ms), 4),
        "p50_ms": round(statistics.median(vals_ms), 4),
        "p95_ms": round(_pct(s, 0.95), 4),
        "max_ms": round(max(vals_ms), 4),
    }


def main() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="dvds_bench3_"))
    os.environ["DVDS_HOME"] = str(tmp_root / "dvds_home")

    out_dir = REPO_ROOT / "docs" / "stage-reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "3-benchmark-raw.json"

    client = None
    raw: dict = {
        "schema": "stage3-benchmark/v1",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "os": platform.platform(),
            "processor": platform.processor(),
            "python_version": platform.python_version(),
            "cpu_count_logical": os.cpu_count(),
            "gpu_note": "本基准为纯 CPU 内存计算测试；本机 GT 730 不满足 NVENC 条件，不做任何独显加速虚报",
        },
        "cleanup": {},
        "metrics": {},
    }

    try:
        from app.core.action_presets import instantiate_action_preset
        from app.core.config import AppConfig
        from app.core.timeline_eval import apply_expression_overrides, validate_scene_timeline_events
        from app.main import create_app
        from app.renderers.scene_ir import compile_scene_ir
        from app.schemas.geometry import GeometrySize, Transform2D, LayerState
        from app.schemas.time import MicrosecondSpan, FrameSpan
        from app.schemas.text import ColorValue
        from app.schemas.motion import (
            ActionPreset, ActionPresetMotionEvent, ActionPresetExpressionEvent, ExpressionPartOverride,
        )
        from app.schemas.timeline import ExpressionEventParams, TransformMotionEvent, ExpressionTimelineEvent, TransformMotionParams
        from app.schemas.project import ProjectMediaSettings
        from app.schemas.scene import SceneDefinition, SceneNode
        from app.schemas.character import CharacterComponent, CharacterDefinition, LayerState
        from fastapi.testclient import TestClient

        cfg = AppConfig(dvds_home=str(tmp_root / "dvds_home"), enable_file_logging=False)
        client = TestClient(create_app(cfg))
        client.__enter__()

        proj_dir = tmp_root / "bench3_project"
        created = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "阶段3性能基准项目"})
        assert created.status_code == 200, created.text

        media = ProjectMediaSettings(width=1920, height=1080)
        fps_num, fps_den = 30000, 1001  # 29.97fps NTSC 分数帧率同时检验精确分数重叠换算

        # 10 部件基准角色定义
        base_comps: list[CharacterComponent] = []
        for i in range(10):
            base_comps.append(
                CharacterComponent(
                    component_id=f"cmp_{i+1:032x}",
                    part_type="body" if i == 0 else "part",
                    name=f"部件{i}",
                    parent_component_id=None if i == 0 else f"cmp_{1:032x}",
                    asset_id=f"ast_{(i % 3)+1:032x}",
                    asset_revision=1,
                    geometry=GeometrySize(base_width=80.0, base_height=100.0),
                    transform=Transform2D(x=float(i * 6), y=float(i * 3), scale_x=1.0, scale_y=1.0, rotation=0.0),
                    layer=LayerState(layer_order=i, visible=True),
                    opacity=1.0,
                )
            )
        char_defn = CharacterDefinition(
            id=f"chr_{'a' * 32}", name="十部件基准角色", schema_version=1, revision=1,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
            family_id=f"fam_{'b' * 32}", lod_label="default", components=base_comps,
        )

        # 50 个角色实例 + 1 个背景图片节点（节点局部含父子链）
        scene_nodes: list[SceneNode] = [
            SceneNode(
                node_id=f"sno_{1:032x}", node_kind="background_image", name="背景",
                asset_id=f"ast_{1:032x}", asset_revision=1,
                geometry=GeometrySize(base_width=1920.0, base_height=1080.0),
            )
        ]
        for i in range(50):
            scene_nodes.append(
                SceneNode(
                    node_id=f"sno_{i + 2:032x}", node_kind="character_instance", name=f"角色实例{i}",
                    character_id=char_defn.id,
                    geometry=GeometrySize(base_width=200.0, base_height=200.0),
                    transform=Transform2D(x=200.0 + (i % 10) * 160, y=220.0 + (i // 10) * 170, scale_x=1.0, scale_y=1.0, rotation=float(i % 30)),
                    layer=LayerState(layer_order=i + 1, visible=True),
                )
            )
        scene_defn = SceneDefinition(
            id=f"scn_{'c' * 32}", name="50角色实例基准场景", type="scene", schema_version=1, revision=1,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
            width=1920, height=1080, background_color=ColorValue(r=0.1, g=0.2, b=0.3, a=1.0), nodes=scene_nodes,
        )

        # ---- 1. 100 条混合 mode 时间轴事件重叠检测 ----
        mixed_events = []
        for i in range(100):
            target = scene_nodes[1 + (i % 50)].node_id
            is_frame = i % 2 == 1
            span = (FrameSpan(start_frame=(i // 10) * 8, duration_frames=6)
                    if is_frame else MicrosecondSpan(start_us=(i // 10) * 266666, duration_us=200000))
            if i % 3 != 2:
                ev = TransformMotionEvent(
                    id=f"evt_{i+100000:032x}", target_instance_id=target, track_id=f"trk_{i % 3}",
                    channel="position" if i % 3 == 0 else "rotation",
                    span=span, anchor={"anchor_mode": "absolute"},
                    priority=0, allow_overlap=True, easing="linear", event_kind="motion",
                    params=TransformMotionParams(kind="transform", target_x=500.0 + i) if i % 3 == 0 else TransformMotionParams(kind="transform", target_rotation=float(i)),
                )
            else:
                ev = ExpressionTimelineEvent(
                    id=f"evt_{i+100000:032x}", target_instance_id=target, track_id="trk_expr",
                    channel="expression", span=span, anchor={"anchor_mode": "absolute"},
                    priority=0, allow_overlap=True, easing="linear", event_kind="expression",
                    params=ExpressionEventParams(kind="expression", expression="happy"),
                )
            mixed_events.append(ev)
        validate_scene_timeline_events(scene_defn, scene_nodes, mixed_events, fps_num, fps_den)
        ov_times: list[float] = []
        for _ in range(200):
            t0 = time.perf_counter()
            validate_scene_timeline_events(scene_defn, scene_nodes, mixed_events, fps_num, fps_den)
            ov_times.append((time.perf_counter() - t0) * 1000.0)
        raw["metrics"]["timeline_overlap_100_mixed"] = {
            **_stats(ov_times, 200),
            "event_count": len(mixed_events),
            "frame_mode_count": sum(1 for e in mixed_events if e.span.mode == "frame"),
            "microsecond_mode_count": sum(1 for e in mixed_events if e.span.mode == "microsecond"),
            "fps": f"{fps_num}/{fps_den}",
            "note": "调用生产 validate_scene_timeline_events（含目标校验、混合 mode 精确分数重叠扫描与软重叠告警计算）；allow_overlap=True 使其完整扫描全部 100 条而不在中途抛硬冲突短路",
        }

        # ---- 2. 50 角色实例 + 200 条时间轴事件 compile_scene_ir ----
        ir_events = []
        for i in range(200):
            target = scene_nodes[1 + (i % 50)].node_id
            st = (i % 50) * 100000
            if i % 5 == 4:
                ir_events.append(ExpressionTimelineEvent(
                    id=f"evt_{i+200000:032x}", target_instance_id=target, track_id="trk_expr", channel="expression",
                    span=MicrosecondSpan(start_us=st, duration_us=400000), anchor={"anchor_mode": "absolute"},
                    priority=0, allow_overlap=True, easing="linear", event_kind="expression",
                    params=ExpressionEventParams(kind="expression", expression="happy"),
                ))
            else:
                is_pos = i % 5 < 2
                ir_events.append(TransformMotionEvent(
                    id=f"evt_{i+200000:032x}", target_instance_id=target, track_id=f"trk_pos_{i % 2}",
                    channel="position" if is_pos else "rotation",
                    span=MicrosecondSpan(start_us=st, duration_us=800000), anchor={"anchor_mode": "absolute"},
                    priority=0, allow_overlap=True, easing="linear", event_kind="motion",
                    params=TransformMotionParams(kind="transform", target_x=300.0 + i * 3) if is_pos else TransformMotionParams(kind="transform", target_rotation=float(i)),
                ))
        for _ in range(5):
            snap = compile_scene_ir(scene_defn, {char_defn.id: char_defn}, ir_events, {char_defn.id: []}, media, time_us=3_500_000, seed=42)
        assert len(snap.nodes) == 502, len(snap.nodes)
        ir_times: list[float] = []
        for _ in range(50):
            t0 = time.perf_counter()
            s = compile_scene_ir(scene_defn, {char_defn.id: char_defn}, ir_events, {char_defn.id: []}, media, time_us=3_500_000, seed=42)
            ir_times.append((time.perf_counter() - t0) * 1000.0)
        raw["metrics"]["scene_ir_50_instances_500_parts_200_events"] = {
            **_stats(ir_times, 50),
            "character_instance_count": 50,
            "parts_per_instance": 10,
            "timeline_event_count": len(ir_events),
            "compiled_output_node_count": len(s.nodes),
            "note": "纯内存 compile_scene_ir 编译（含 200 事件精确分数求值、表情映射应用与 502 个 RenderNode（1 底色 + 1 背景图 + 500 部件） 矩阵合成）",
        }

        # ---- 3. apply_expression_overrides 10,000 次吞吐量 ----
        overrides: list[ExpressionPartOverride] = []
        for i in range(6):
            overrides.append(
                ExpressionPartOverride(
                    component_id=f"cmp_{i+1:032x}",
                    asset_id=f"ast_{(i % 3)+4:032x}" if i % 2 == 0 else None,
                    asset_revision=2 if i % 2 == 0 else None,
                    override_rotation=10.0 + i if i % 2 == 1 else None,
                    override_x=12.0 + i if i % 3 == 0 else None,
                )
            )
        for _ in range(1000):
            apply_expression_overrides(base_comps, overrides)
        loops3 = 10_000
        t0 = time.perf_counter()
        sink = 0
        for i in range(loops3):
            r = apply_expression_overrides(base_comps, overrides)
            sink += r[0].transform.x
        dur3 = time.perf_counter() - t0
        raw["metrics"]["apply_expression_overrides_10k"] = {
            "iterations": loops3,
            "component_count": len(base_comps),
            "override_count": len(overrides),
            "total_seconds": round(dur3, 4),
            "throughput_ops_per_sec": round(loops3 / dur3, 1),
            "mean_ms_per_call": round(dur3 * 1000.0 / loops3, 6),
            "mean_us_per_call": round(dur3 * 1e6 / loops3, 3),
            "checksum": round(sink, 3),
        }

        # ---- 4. 20 条动作事件 instantiate_action_preset 10,000 次吞吐量 ----
        preset_events = []
        for i in range(20):
            if i % 3 != 2:
                ch = "position" if i % 3 == 0 else "rotation"
                preset_events.append(ActionPresetMotionEvent(
                    kind="motion", channel=ch,
                    span=MicrosecondSpan(start_us=i * 100000, duration_us=300000),
                    priority=0, allow_overlap=False, easing="ease_in_out",
                    params=TransformMotionParams(kind="transform", target_x=400.0 + i * 10) if ch == "position" else TransformMotionParams(kind="transform", target_rotation=float(i * 5)),
                ))
            else:
                preset_events.append(ActionPresetExpressionEvent(
                    kind="expression", channel="expression",
                    span=MicrosecondSpan(start_us=i * 100000, duration_us=300000),
                    priority=0, allow_overlap=False, easing="linear",
                    params=ExpressionEventParams(kind="expression", expression="happy"),
                ))
        preset = ActionPreset(
            action_id=f"act_{'d' * 32}", name="20事件基准模板", builtin=False, duration_us=2_500_000,
            events=preset_events, schema_version=1, revision=1,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
        )
        first_inst = instantiate_action_preset(preset, scene_nodes[1].node_id, offset_us=100000, fps_num=fps_num, fps_den=fps_den)
        assert len(first_inst) == 20
        assert len({e.id for e in first_inst}) == 20
        for _ in range(1000):
            instantiate_action_preset(preset, scene_nodes[1].node_id, offset_us=100000, fps_num=fps_num, fps_den=fps_den)
        loops4 = 10_000
        t0 = time.perf_counter()
        id_checksum = 0
        for i in range(loops4):
            out = instantiate_action_preset(preset, scene_nodes[1].node_id, offset_us=i * 1000, fps_num=fps_num, fps_den=fps_den)
            id_checksum += len(out[0].id)
        dur4 = time.perf_counter() - t0
        raw["metrics"]["instantiate_action_preset_20_events_10k"] = {
            "iterations": loops4,
            "preset_event_count": len(preset_events),
            "total_seconds": round(dur4, 4),
            "throughput_ops_per_sec": round(loops4 / dur4, 1),
            "mean_ms_per_call": round(dur4 * 1000.0 / loops4, 6),
            "mean_us_per_call": round(dur4 * 1e6 / loops4, 3),
            "checksum": id_checksum,
        }

        try:
            client.post("/api/v1/projects/close")
        except Exception:
            pass
        client.__exit__(None, None, None)
        client = None
        time.sleep(0.2)
    except Exception as exc:  # noqa: BLE001
        raw["error"] = f"{type(exc).__name__}: {exc}"
        if client is not None:
            try:
                client.__exit__(type(exc), exc, exc.__traceback__)
            except Exception:
                pass
            client = None
    finally:
        raw["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        logging.shutdown()
        for lg in [logging.getLogger(), logging.getLogger("dvds")]:
            for h in list(lg.handlers):
                try:
                    lg.removeHandler(h)
                    h.close()
                except Exception:
                    pass
        shutil.rmtree(tmp_root, ignore_errors=True)
        raw["cleanup"]["temp_root"] = str(tmp_root)
        raw["cleanup"]["temp_root_removed"] = not tmp_root.exists()

    out_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(raw["metrics"], ensure_ascii=False, indent=2))
    if "error" in raw:
        print("BENCHMARK ERROR:", raw["error"])
    print("raw written to:", out_path)
    print("temp_root_removed:", raw["cleanup"]["temp_root_removed"])
    return 1 if "error" in raw or not raw["cleanup"]["temp_root_removed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

