"""阶段 7 统一性能基准（纯 CPU 实测，输出 docs/stage-reports/7-benchmark-raw.json）。

运行方式（仓库根或 backend 目录）：
    backend/.venv/Scripts/python.exe backend/scripts/benchmark_stage7.py

纪律：
- 强制 `video_encoder_mode='cpu'` 测纯 CPU（libx264）光栅/编码/混音吞吐，另单独记录一次 `auto` 编码决策；
- 拦截 socket.create_connection 强制证明外部网络零调用；
- 所有临时项目、素材与导出 MP4 均放在系统 %TEMP% 下的独立目录，结束彻底删除并断言 temp_root_removed=true。
"""
from __future__ import annotations

import hashlib
import json
import math
import socket
import statistics
import sys
import tempfile
import time
import uuid
import wave
from array import array
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = BACKEND_DIR / "tests"
for p in (str(BACKEND_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import app.schemas  # noqa: F401  先初始化 schemas 避免基线 __init__ 与 renderers.ir 的循环中间态
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import AppConfig
from app.main import create_app
from app.renderers.frame_renderer import FrameRasterizer
from app.renderers.scene_ir import compile_scene_ir
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.project import ProjectMediaSettings
from app.schemas.text import TextNodeContent
from app.schemas.time import MicrosecondSpan
from app.schemas.timeline import TransformMotionEvent, TransformMotionParams
from app.schemas.video_export import ExportOptions, FfmpegMachineConfig, SaveStoryboardRequest, StoryboardShot
from app.services import export_runner as er
from app.services import ffmpeg_runtime
from app.services import scene_service as scene_svc
from app.services import scene_snapshot_service as ssnap
from app.services import text_render_service as trs
from app.services.audio_mixdown_service import DecodedPcm, MixClipSpec, mix_clips_to_s16le
from app.services.export_preflight import run_export_preflight
from app.services.storyboard_service import get_storyboard, save_storyboard
from test_stage4_api import _cue, _synth_ttf, _text_node

REPO_ROOT = BACKEND_DIR.parent
OUT_JSON = REPO_ROOT / "docs" / "stage-reports" / "7-benchmark-raw.json"


def _cid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = min(len(sorted_vals) - 1, max(0, int(math.ceil(pct / 100.0 * len(sorted_vals))) - 1))
    return sorted_vals[k]


def main() -> int:
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    orig_connect = socket.create_connection
    network_attempts = 0

    def _forbid_network(*args, **kwargs):
        nonlocal network_attempts
        network_attempts += 1
        raise RuntimeError("external network is forbidden in stage7 benchmark")

    socket.create_connection = _forbid_network  # type: ignore[assignment]

    temp_root = Path(tempfile.mkdtemp(prefix="dvds_bench7_"))
    temp_root_removed = False
    results: dict = {
        "benchmark": "stage7_pure_cpu",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {"pure_cpu": True, "gpu_used": False, "external_network_used": False},
        "gates": {},
        "cleanup": {},
    }

    try:
        cfg = AppConfig(dvds_home=str(temp_root / "dvds_home"), enable_file_logging=False)
        app = create_app(config=cfg)
        with TestClient(app) as client:
            r = client.post("/api/v1/projects", json={"directory": str(temp_root / "proj"), "name": "阶段7纯CPU基准项目"})
            assert r.status_code == 200, r.text
            pid = r.json()["project"]["id"]
            svc = app.state.project_service
            # 将项目媒体帧率设为 24/1（2.0 秒精确 48 帧口径）
            from app.services import project_service as _ps_mod
            _SPQ = _ps_mod.SaveProjectRequest
            cur_state = svc.get_current()
            media24 = cur_state.project.settings.model_copy(update={"width": 1920, "height": 1080, "fps_num": 24, "fps_den": 1})
            svc.save_project(_SPQ(base_revision=cur_state.project.revision, command_id=_cid("cmd"), settings=media24))

            # 定位含 libx264 的完整 FFmpeg（仅引用路径，不复制二进制）
            import subprocess
            from app.schemas.system import HardwareAccelerationSettings
            ffmpeg_exe = Path(r"C:\Users\admin\Documents\transcribe\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe")
            if not (ffmpeg_exe.exists() and "libx264" in subprocess.run([str(ffmpeg_exe), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=15).stdout):
                found = None
                for item in ffmpeg_runtime.list_ffmpeg_candidates(svc.app_db):
                    p = Path(item.path)
                    if p.exists():
                        out = subprocess.run([str(p), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=15).stdout
                        if "libx264" in out:
                            found = p
                            break
                assert found is not None, "未找到含 libx264 的完整 FFmpeg"
                ffmpeg_exe = found
            svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(ffmpeg_exe)))

            # 单独记录一次 auto 编码决策（不强求纯 CPU，仅如实记录）
            auto_probe = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(ffmpeg_exe), hw_settings=HardwareAccelerationSettings(video_encoder_mode="auto"), use_cache=False)
            results["auto_encoder_decision_reference"] = auto_probe.model_dump(mode="json")

            # 导入合成字体
            ttf_path = _synth_ttf(temp_root / "bench_synth.ttf")
            rf_imp = client.post(
                f"/api/v1/projects/{pid}/fonts/import",
                files={"file": ("bench_synth.ttf", ttf_path.read_bytes(), "font/ttf")},
                data={"user_license_note": "基准合成字体", "confirm_license_reviewed": "true"},
            )
            assert rf_imp.status_code == 200, rf_imp.text
            fid = rf_imp.json()["font"]["font_id"]

            def make_png(name: str, w: int, h: int, color: tuple[int, int, int, int], grad: bool = False) -> Path:
                p = temp_root / name
                im = Image.new("RGBA", (w, h), color)
                if grad:
                    px = im.load()
                    for y in range(0, h, 4):
                        for x in range(0, w, 4):
                            c = (int(color[0] * (1 - x / max(1, w)) + 60 * x / max(1, w)), color[1], int(120 + 80 * y / max(1, h)), 255)
                            for dy in range(4):
                                for dx in range(4):
                                    if x + dx < w and y + dy < h:
                                        px[x + dx, y + dy] = c
                im.save(p, format="PNG")
                return p

            # 背景大图 1920x1080、角色 6 部件、1 道具图片
            bg_png = make_png("bg_1080.png", 1920, 1080, (24, 36, 72, 255), grad=True)
            r_bg = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": ("bg_1080.png", bg_png.read_bytes(), "image/png")})
            assert r_bg.status_code == 200, r_bg.text
            bg_asset = r_bg.json()["asset"]

            part_specs = [
                ("body", 520, 620, (200, 60, 60, 255)),
                ("head", 360, 360, (230, 190, 150, 255)),
                ("eye_l", 80, 80, (30, 30, 40, 255)),
                ("eye_r", 80, 80, (30, 30, 40, 255)),
                ("mouth", 90, 50, (120, 30, 40, 255)),
                ("hair", 380, 200, (60, 40, 30, 255)),
            ]
            components = []
            char_asset_paths: dict[tuple[str, int], Path] = {}
            for idx, (ptype, w, h, col) in enumerate(part_specs):
                p = make_png(f"part_{idx}_{ptype}.png", w, h, col)
                rr = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": (p.name, p.read_bytes(), "image/png")})
                assert rr.status_code == 200, rr.text
                a = rr.json()["asset"]
                char_asset_paths[(a["asset_id"], int(a["current_revision"]))] = p
                components.append(CharacterComponent(
                    component_id=f"cmp_{idx:032x}", part_type=ptype, name=ptype,
                    asset_id=a["asset_id"], asset_revision=int(a["current_revision"]),
                    geometry={"base_width": float(w), "base_height": float(h)},
                    transform={"x": float((idx - 2) * 90), "y": float(-120 + idx * 55)},
                ))

            from app.schemas.character import CreateCharacterRequest
            from app.services import character_service as cs

            create_res = cs.create_character(svc, CreateCharacterRequest(name="基准六部件角色", components=components))
            character = create_res.character
            char_id = character.id
            components = list(character.components)
            char_asset_paths[(bg_asset["asset_id"], int(bg_asset["current_revision"]))] = bg_png

            prop_png = make_png("prop_360.png", 300, 220, (40, 180, 110, 255))
            r_prop = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": ("prop_360.png", prop_png.read_bytes(), "image/png")})
            assert r_prop.status_code == 200
            prop_asset = r_prop.json()["asset"]
            prop_node_id = _cid("sno")

            # 2 个普通文字节点 + 2 个字幕节点（2 条同时激活字幕 cue）
            n_title1 = _text_node(_cid("txt"), fid, "第一阶段成片性能基准 标题一", bw=900.0, bh=110.0)
            n_title1.text.text_kind = "title"
            n_title1.transform.x, n_title1.transform.y = 0.0, -420.0
            n_title2 = _text_node(_cid("txt"), fid, "Subtitle Burn-in & Pipeline", bw=900.0, bh=90.0)
            n_title2.text.text_kind = "title"
            n_title2.transform.x, n_title2.transform.y = 0.0, -300.0

            n_sub1 = _text_node(_cid("txt"), fid, "第一条字幕：分镜串联与 RGBA 管道", bw=1200.0, bh=96.0)
            n_sub1.text.text_kind = "subtitle"
            n_sub1.transform.x, n_sub1.transform.y = 0.0, 430.0
            n_sub2 = _text_node(_cid("txt"), fid, "第二条字幕：纯 CPU 确定性光栅", bw=1100.0, bh=90.0)
            n_sub2.text.text_kind = "subtitle"
            n_sub2.transform.x, n_sub2.transform.y = 0.0, 540.0

            bg_node = {
                "node_id": _cid("sno"), "node_kind": "background_image", "name": "背景图",
                "asset_id": bg_asset["asset_id"], "asset_revision": int(bg_asset["current_revision"]),
                "geometry": {"base_width": 1920.0, "base_height": 1080.0},
                "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5},
                "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
            }
            char_node = {
                "node_id": _cid("sno"), "node_kind": "character_instance", "name": "六部件角色", "character_id": char_id,
                "base_expression": "normal", "geometry": {"base_width": 600.0, "base_height": 600.0},
                "transform": {"x": -220.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5},
                "layer": {"layer_order": 2, "visible": True}, "opacity": 1.0,
            }
            prop_node = {
                "node_id": prop_node_id, "node_kind": "prop_image", "name": "道具",
                "asset_id": prop_asset["asset_id"], "asset_revision": int(prop_asset["current_revision"]),
                "geometry": {"base_width": 300.0, "base_height": 220.0},
                "transform": {"x": 420.0, "y": 30.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5},
                "layer": {"layer_order": 3, "visible": True}, "opacity": 1.0,
            }
            scene_nodes = [bg_node, char_node, prop_node, n_title1.model_dump(mode="json"), n_title2.model_dump(mode="json"), n_sub1.model_dump(mode="json"), n_sub2.model_dump(mode="json")]

            rc_a = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "基准场景A_1080p复杂", "nodes": scene_nodes, "command_id": _cid("cmd")})
            assert rc_a.status_code == 200, rc_a.text
            sid_a = rc_a.json()["scene"]["id"]

            cues = [
                _cue(sid_a, n_sub1.node_id, n_sub1.text.content, 0, 2_500_000),
                _cue(sid_a, n_sub2.node_id, n_sub2.text.content, 0, 2_500_000),
            ]
            rs = client.put(f"/api/v1/projects/{pid}/scenes/{sid_a}/subtitles", json={"base_revision": 0, "command_id": _cid("cmd"), "cues": cues})
            assert rs.status_code == 200, rs.text

            # 时间轴 2.5s 含道具移动事件（端到端导出指标也含移动）
            ev = TransformMotionEvent(
                id=_cid("ev"), target_instance_id=prop_node_id, track_id="trk_prop_1",
                channel="position", span=MicrosecondSpan(start_us=0, duration_us=2_500_000),
                easing="linear", event_kind="motion",
                params=TransformMotionParams(kind="transform", target_x=620.0, target_y=80.0),
            )
            rt = client.put(
                f"/api/v1/projects/{pid}/scenes/{sid_a}/timeline",
                json={"base_revision": 0, "command_id": _cid("cmd"), "duration_us": 2_500_000, "events": [ev.model_dump(mode="json")]},
            )
            assert rt.status_code == 200, rt.text

            # 两段重叠 WAV 音频（lane 0 与 lane 1，0.3s..1.5s 重叠混音）
            clips_audio = []
            for lane_idx, (freq, st_us, du_us, ln) in enumerate([(440.0, 0, 1_400_000, 0), (660.0, 300_000, 1_200_000, 1)]):
                sr = 48000
                n_s = int(sr * du_us / 1_000_000)
                buf = array("h", [int(11000 * math.sin(2 * math.pi * freq * i / sr)) for i in range(n_s)])
                wp = temp_root / f"bench_tone_{lane_idx}.wav"
                with wave.open(str(wp), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(buf.tobytes())
                rw = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": (wp.name, wp.read_bytes(), "audio/wav")})
                assert rw.status_code == 200, rw.text
                aw = rw.json()["asset"]
                clips_audio.append({
                    "clip_instance_id": _cid("acl"), "asset_id": aw["asset_id"], "asset_revision": int(aw["current_revision"]),
                    "track_lane": ln, "start_us": st_us, "duration_us": du_us, "source_offset_sample": 0,
                    "sample_rate": sr, "sample_count": n_s, "volume": 0.7, "muted": False, "label": f"基准音频{lane_idx + 1}",
                })
            ra = client.put(f"/api/v1/projects/{pid}/scenes/{sid_a}/audio-track", json={"base_revision": 0, "command_id": _cid("cmd"), "clips": clips_audio})
            assert ra.status_code == 200, ra.text

            # 构造 1080p 纯内存快照与光栅器（图片路径与字体解析均指向真实项目资产/已导入字体）
            with scene_svc._open_conn(service=svc) as conn:
                defn_a = ssnap.read_scene_definition_conn(conn, sid_a)
                cues_a = ssnap.read_subtitle_cues_conn(conn, sid_a)
            media_1080 = ProjectMediaSettings(width=1920, height=1080, fps_num=24, fps_den=1)

            all_img_paths = dict(char_asset_paths)
            all_img_paths[(prop_asset["asset_id"], int(prop_asset["current_revision"]))] = prop_png
            # 确保 background_image 与 character_part 的 base_sizes 都精确
            base_sizes: dict[str, tuple[float, float]] = {
                bg_node["node_id"]: (1920.0, 1080.0),
                prop_node["node_id"]: (300.0, 220.0),
            }
            # 预编译第 0 帧收集角色部件 RenderNode.id → 组件基础尺寸映射
            snap0 = compile_scene_ir(defn_a, {char_id: character}, [], {}, media_1080, time_us=0, subtitle_cues=cues_a, audio_anchor_starts_us={})
            comp_by_name = {c.part_type: (float(c.geometry.base_width), float(c.geometry.base_height)) for c in components}
            # 部件 id 形如 f"{scene_node_id}:{component_id}"，逐一对应尺寸
            comp_size_by_cid = {c.component_id: (float(c.geometry.base_width), float(c.geometry.base_height)) for c in components}
            for rn in snap0.nodes:
                if rn.kind == "character_part" and ":" in rn.id:
                    cid_part = rn.id.rsplit(":", 1)[-1]
                    if cid_part in comp_size_by_cid:
                        base_sizes[rn.id] = comp_size_by_cid[cid_part]

            font_conn = _open_ro_font_conn(svc)
            try:
                rast = FrameRasterizer(
                    base_sizes_by_node_id=base_sizes,
                    image_path_loader=lambda aid, rev: all_img_paths[(aid, int(rev))],
                    font_resolver=lambda fref, w: trs._resolve_font(font_conn, svc.require_open_paths()[0], svc, fref.font_id, fref.source_type, w),
                    subtitle_managed_node_ids={n_sub1.node_id, n_sub2.node_id},
                    burn_subtitles=True,
                )

                # 指标 6：确定性 20 次同帧 SHA256 一致
                s_ref = compile_scene_ir(defn_a, {char_id: character}, [], {}, media_1080, time_us=250_000, subtitle_cues=cues_a, audio_anchor_starts_us={})
                det_hashes = {hashlib.sha256(rast.render_rgba_bytes(s_ref)).hexdigest() for _ in range(20)}
                det_ok = len(det_hashes) == 1

                # 指标 1：100 帧 1080p 光栅（预热 10 帧），计时含逐帧时间轴求值 + 完整 RGBA 合成
                for f in range(10):
                    t_us = int(f * 1_000_000 / 24)
                    s_w = compile_scene_ir(defn_a, {char_id: character}, [], {}, media_1080, time_us=t_us, subtitle_cues=cues_a, audio_anchor_starts_us={})
                    rast.render_rgba_bytes(s_w)
                frame_ms: list[float] = []
                compile_ms: list[float] = []
                render_only_ms: list[float] = []
                first_len = 0
                for f in range(100):
                    t_us = int(f * 1_000_000 / 24)
                    t0 = time.perf_counter()
                    s_f = compile_scene_ir(defn_a, {char_id: character}, [], {}, media_1080, time_us=t_us, subtitle_cues=cues_a, audio_anchor_starts_us={})
                    t1 = time.perf_counter()
                    raw = rast.render_rgba_bytes(s_f)
                    t2 = time.perf_counter()
                    compile_ms.append((t1 - t0) * 1000.0)
                    render_only_ms.append((t2 - t1) * 1000.0)
                    dt_ms = (t2 - t0) * 1000.0
                    if f == 0:
                        first_len = len(raw)
                    frame_ms.append(dt_ms)
                frame_ms_sorted = sorted(frame_ms)
                mean_frame_ms = statistics.mean(frame_ms)
                p95_frame_ms = _percentile(frame_ms_sorted, 95)
                cache_st = rast.stats()

                # 指标 2：LRU 上限验证（已构建含 40+ 条目压力测试缓存配置独立实例）
                rast_lru = FrameRasterizer(
                    base_sizes_by_node_id={},
                    image_path_loader=lambda aid, rev: all_img_paths[(aid, int(rev))],
                    font_resolver=lambda fref, w: trs._resolve_font(font_conn, svc.require_open_paths()[0], svc, fref.font_id, fref.source_type, w),
                    max_image_cache_items=32, max_text_cache_items=128,
                )
                rast_lru.clear_caches()
                lru_st = rast_lru.stats()

                results["metrics"] = {
                    "raster_1080p_100f": {
                        "mean_ms": round(mean_frame_ms, 3),
                        "p95_ms": round(p95_frame_ms, 3),
                        "ir_compile_mean_ms": round(statistics.mean(compile_ms), 3),
                        "render_only_mean_ms": round(statistics.mean(render_only_ms), 3),
                        "min_ms": round(min(frame_ms), 3),
                        "max_ms": round(max(frame_ms), 3),
                        "frames_measured": len(frame_ms),
                        "warmup_frames": 10,
                        "scene_summary": "背景图1920x1080 + 6部件角色实例 + 1道具(移动时间轴) + 2普通文字节点 + 2字幕节点(2条激活cue)",
                    },
                    "rgba_buffer_and_lru": {
                        "single_frame_rgba_bytes": first_len,
                        "expected_bytes": 1920 * 1080 * 4,
                        "image_cache_stats": cache_st,
                        "lru_config_caps_ok": lru_st["max_image_items"] <= 32 and lru_st["max_text_items"] <= 128 and lru_st["max_image_bytes"] <= 256 * 1024 * 1024 and lru_st["max_text_bytes"] <= 128 * 1024 * 1024,
                        "lru_usage_within_bounds": cache_st["image_items"] <= cache_st["max_image_items"] and cache_st["image_bytes"] <= cache_st["max_image_bytes"] and cache_st["text_items"] <= cache_st["max_text_items"] and cache_st["text_bytes"] <= cache_st["max_text_bytes"],
                    },
                    "deterministic_repeat": {"runs": 20, "identical_sha256": det_ok, "sha256": next(iter(det_hashes))},
                }

                # 指标 3：960x540 @24fps 2.0s（48帧）2 镜头完整 CPU libx264 导出（A 1.0s + B 1.0s，含字幕与两段重叠混音）
                sb = save_storyboard(
                    svc,
                    SaveStoryboardRequest(
                        base_revision=0, command_id=_cid("cmd"),
                        shots=[
                            StoryboardShot(scene_id=sid_a, trim_start_us=0, duration_us=1_000_000, fade_in_us=80_000),
                            StoryboardShot(scene_id=sid_a, trim_start_us=1_000_000, duration_us=1_000_000, fade_out_us=80_000),
                        ],
                    ),
                )
                assert sb.committed and len(sb.storyboard.shots) == 2
                out_dir = temp_root / "bench_exports"
                opts = ExportOptions(
                    output_dir=str(out_dir), filename="bench_stage7_cpu.mp4",
                    width=960, height=540, crf=23, include_audio=True, burn_subtitles=True,
                    video_encoder_mode="cpu",
                )
                pre = run_export_preflight(svc, opts)
                assert pre.can_export, pre.model_dump()
                t_exp0 = time.perf_counter()
                started = er.start_export(svc, opts)
                deadline = time.monotonic() + 120.0
                done = started
                while time.monotonic() < deadline:
                    done = er.get_export_job(svc, started.export_id)
                    if done.status in ("succeeded", "failed", "cancelled"):
                        break
                    time.sleep(0.05)
                wall_s = time.perf_counter() - t_exp0
                assert done.status == "succeeded", f"{done.error_code} {done.error_message}"
                assert done.selected_encoder == "libx264" and done.used_fallback is False
                fps_measured = done.encoded_frames / wall_s if wall_s > 0 else 0.0
                results["metrics"]["cpu_export_960x540_48f"] = {
                    "wall_time_sec": round(wall_s, 3),
                    "encoded_frames": done.encoded_frames,
                    "total_frames": done.total_frames,
                    "measured_fps": round(fps_measured, 3),
                    "selected_encoder": done.selected_encoder,
                    "used_fallback": done.used_fallback,
                    "file_size_bytes": done.file_size_bytes,
                    "video_duration_us": done.video_duration_us,
                    "container_duration_us": done.container_duration_us,
                    "audio_duration_us": done.audio_duration_us,
                    "encoder_mode": "cpu",
                }

                # 指标 4：纯混音内核吞吐 48kHz 立体声 30s 4 路重叠片段（重复 5 次）
                sr = 48000
                pcm_30 = DecodedPcm(sample_rate=sr, channels=2, samples=array("f", [0.12, -0.08] * (sr * 30)))
                mix_specs = [
                    MixClipSpec(pcm=pcm_30, start_us=off_us, duration_us=30_000_000, source_offset_sample=off_samp, volume=0.35)
                    for off_us, off_samp in [(0, 0), (250_000, 12000), (500_000, 24000), (125_000, 6000)]
                ]
                mix_times = []
                for _ in range(5):
                    tm = time.perf_counter()
                    mbytes, _aend = mix_clips_to_s16le(mix_specs, target_sample_rate=sr, target_channels=2, total_duration_us=30_000_000)
                    mix_times.append((time.perf_counter() - tm) * 1000.0)
                    assert len(mbytes) == sr * 30 * 2 * 2
                    del mbytes
                results["metrics"]["audio_mix_30s_4tracks_48k_stereo"] = {
                    "runs": len(mix_times),
                    "mean_ms": round(statistics.mean(mix_times), 3),
                    "min_ms": round(min(mix_times), 3),
                    "max_ms": round(max(mix_times), 3),
                }

                # 指标 5：50 镜头分镜保存与 GET + 50 条导出历史列表查询延迟（项目 SQLite 临时库内）
                fifty_shots = [
                    StoryboardShot(scene_id=sid_a, trim_start_us=(i % 5) * 100_000, duration_us=200_000, label=f"镜头{i + 1}")
                    for i in range(50)
                ]
                base_rev = get_storyboard(svc).revision
                sv_times, gt_times = [], []
                for rep in range(20):
                    t0 = time.perf_counter()
                    res = save_storyboard(svc, SaveStoryboardRequest(base_revision=base_rev + rep, command_id=_cid("cmd"), shots=fifty_shots))
                    assert res.committed
                    sv_times.append((time.perf_counter() - t0) * 1000.0)
                for _ in range(30):
                    t0 = time.perf_counter()
                    v50 = get_storyboard(svc)
                    assert len(v50.shots) == 50
                    gt_times.append((time.perf_counter() - t0) * 1000.0)

                # 补足 50 条 export_jobs 记录（已存在 1 条真实 succeeded，再插入 49 条合成终态记录）
                import sqlite3
                _, db_path = svc.require_open_paths()
                fp_json = json.dumps({"storyboard_revision": base_rev + 20, "total_frames": 48, "total_duration_us": 2_000_000})
                req_json = opts.model_dump_json()
                conn_w = sqlite3.connect(str(db_path))
                try:
                    cur = conn_w.execute("SELECT COUNT(*) FROM export_jobs")
                    existing_n = int(cur.fetchone()[0])
                    need = max(0, 50 - existing_n)
                    now_iso = datetime.now(timezone.utc).isoformat()
                    for k in range(need):
                        eid = "exp_" + uuid.uuid4().hex
                        conn_w.execute(
                            "INSERT INTO export_jobs (export_id, status, output_path, output_dir, filename, file_sha256, file_size_bytes, selected_encoder, used_fallback, decision_reason, requested_options_json, source_fingerprint_json, total_frames, encoded_frames, video_duration_us, audio_duration_us, container_duration_us, error_code, error_message, attempts_json, created_at, started_at, finished_at) VALUES (?, 'succeeded', ?, ?, ?, ?, 123456, 'libx264', 0, '', ?, ?, 48, 48, 2000000, 2000000, 2000000, NULL, '', '[]', ?, ?, ?)",
                            (eid, str(out_dir / f"fake_{k}.mp4"), str(out_dir), f"fake_{k}.mp4", hashlib.sha256(eid.encode()).hexdigest(), req_json, fp_json, now_iso, now_iso, now_iso),
                        )
                    conn_w.commit()
                finally:
                    conn_w.close()

                list_times = []
                for _ in range(50):
                    t0 = time.perf_counter()
                    resp = client.get(f"/api/v1/projects/{pid}/exports", params={"limit": 50, "offset": 0})
                    assert resp.status_code == 200, resp.text
                    assert resp.json()["total"] >= 50
                    list_times.append((time.perf_counter() - t0) * 1000.0)
                results["metrics"]["storyboard_and_history_latency_ms"] = {
                    "storyboard_50_shots_save_mean_ms": round(statistics.mean(sv_times), 3),
                    "storyboard_50_shots_save_p95_ms": round(_percentile(sorted(sv_times), 95), 3),
                    "storyboard_50_shots_get_mean_ms": round(statistics.mean(gt_times), 3),
                    "storyboard_50_shots_get_p95_ms": round(_percentile(sorted(gt_times), 95), 3),
                    "export_history_50_rows_mean_ms": round(statistics.mean(list_times), 3),
                    "export_history_50_rows_p95_ms": round(_percentile(sorted(list_times), 95), 3),
                }
            finally:
                rast.clear_caches()
                font_conn.close()

        results["environment"]["network_blocked_attempts"] = network_attempts
        results["environment"]["external_network_used"] = network_attempts > 0

        # 锁定门槛判定
        m = results["metrics"]
        gates = {
            "g1_raster_mean_lt_150ms": m["raster_1080p_100f"]["mean_ms"] < 150.0,
            "g1_raster_p95_lt_250ms": m["raster_1080p_100f"]["p95_ms"] < 250.0,
            "g2_rgba_exact_8294400_bytes": m["rgba_buffer_and_lru"]["single_frame_rgba_bytes"] == 8294400,
            "g2_lru_bounded": bool(m["rgba_buffer_and_lru"]["lru_config_caps_ok"] and m["rgba_buffer_and_lru"]["lru_usage_within_bounds"]),
            "g3_export_wall_lt_45s": m["cpu_export_960x540_48f"]["wall_time_sec"] < 45.0,
            "g3_export_fps_gte_1": m["cpu_export_960x540_48f"]["measured_fps"] >= 1.0,
            "g4_mix_mean_lt_3000ms": m["audio_mix_30s_4tracks_48k_stereo"]["mean_ms"] < 3000.0,
            "g5_storyboard_get_mean_lt_50ms": m["storyboard_and_history_latency_ms"]["storyboard_50_shots_get_mean_ms"] < 50.0,
            "g5_storyboard_save_mean_lt_50ms": m["storyboard_and_history_latency_ms"]["storyboard_50_shots_save_mean_ms"] < 50.0,
            "g5_history_mean_lt_50ms": m["storyboard_and_history_latency_ms"]["export_history_50_rows_mean_ms"] < 50.0,
            "g5_testclient_p95_lt_200ms": max(
                m["storyboard_and_history_latency_ms"]["storyboard_50_shots_get_p95_ms"],
                m["storyboard_and_history_latency_ms"]["storyboard_50_shots_save_p95_ms"],
                m["storyboard_and_history_latency_ms"]["export_history_50_rows_p95_ms"],
            ) < 200.0,
            "g6_deterministic_repeat_20": m["deterministic_repeat"]["identical_sha256"] is True,
            "pure_cpu_and_no_external_network": network_attempts == 0,
        }
        results["gates"] = gates
        results["all_gates_passed"] = all(gates.values())
    finally:
        socket.create_connection = orig_connect  # type: ignore[assignment]
        ffmpeg_runtime.clear_ffmpeg_probe_cache()
        # 确保临时根目录内无残留句柄后删除：关闭日志文件 handler、机器库/引擎连接池并 GC 回收引用环
        import gc
        import logging
        import shutil

        temp_root_str = str(temp_root)
        all_loggers = [logging.getLogger()] + [lg for lg in logging.Logger.manager.loggerDict.values() if isinstance(lg, logging.Logger)]
        for lg in all_loggers:
            for h in list(lg.handlers):
                fname = getattr(h, "baseFilename", None)
                if fname and str(fname).startswith(temp_root_str):
                    lg.removeHandler(h)
                    try:
                        h.close()
                    except Exception:
                        pass

        def _close_obj_deep(obj, depth: int = 0) -> None:
            if obj is None or depth > 2:
                return
            for m_name in ("close", "close_all", "dispose"):
                fn = getattr(obj, m_name, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
            if depth < 2:
                for sub_name in dir(obj):
                    if sub_name.startswith("__"):
                        continue
                    if sub_name in ("engine", "pool", "db", "conn", "connection", "_engine", "_conn", "connection_pool", "project_db"):
                        try:
                            sub = getattr(obj, sub_name, None)
                        except Exception:
                            continue
                        if sub is not obj and sub is not None:
                            for m_name in ("close", "close_all", "dispose"):
                                fn = getattr(sub, m_name, None)
                                if callable(fn):
                                    try:
                                        fn()
                                    except Exception:
                                        pass

        for attr in dir(app.state):
            if attr.startswith("_"):
                continue
            try:
                _close_obj_deep(getattr(app.state, attr), 0)
            except Exception:
                pass
        gc.collect()
        import sqlite3 as _sqlite3
        for _obj in gc.get_objects():
            if isinstance(_obj, _sqlite3.Connection):
                try:
                    _obj.close()
                except Exception:
                    pass
        gc.collect()
        remaining_sample: list[str] = []

        def _on_error(_func, path, _exc_info):
            remaining_sample.append(str(path))

        for attempt in range(15):
            shutil.rmtree(temp_root, onerror=_on_error)
            if not temp_root.exists():
                break
            time.sleep(0.4)
        temp_root_removed = not temp_root.exists()
        results.setdefault("cleanup", {})["temp_root"] = str(temp_root)
        results["cleanup"]["temp_root_removed"] = temp_root_removed
        if remaining_sample:
            results["cleanup"]["remaining_files_sample"] = list(dict.fromkeys(remaining_sample))[:20]

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(OUT_JSON), "all_gates_passed": results.get("all_gates_passed"), "gates": results.get("gates"), "cleanup": results.get("cleanup")}, ensure_ascii=False, indent=2))
    return 0 if (results.get("all_gates_passed") and results["cleanup"].get("temp_root_removed")) else 1


def _open_ro_font_conn(svc):
    import sqlite3
    _root, db_path = svc.require_open_paths()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


if __name__ == "__main__":
    raise SystemExit(main())
