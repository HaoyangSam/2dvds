"""阶段 5 性能基准（纯 CPU 实测，结果写 docs/stage-reports/5-benchmark-raw.json）。

用法（仓库根目录）：
    backend/.venv/Scripts/python.exe backend/scripts/benchmark_stage5.py

测量项（对应方案 J.1–J.4）：
1. 60s 48kHz 立体声 16-bit WAV `inspect_wav_bytes` 元数据+128 桶峰值（目标 mean < 500ms）；
2. 60min CBR MP3（137,813 帧 MPEG-1 Layer III 128kbps 44.1kHz）逐帧 `inspect_mp3_bytes` mean 与吞吐 MB/s；
3. 1000 个音频片段裁剪/lane 重叠纯校验 `validate_audio_clips_pure` mean（目标 < 100ms）；
4. 1000 个混合 motion/lip_sync/audio_relative 事件 `evaluate_timeline_at` mean；
5. 场景 `preview-ir`（saved GET 与 draft POST，含音频锚点、lip_sync 视素、字幕激活）mean/p95/max，标注 pure_cpu=true, gpu_used=false；
6. 前端 Node `computePeakBuckets` 60s 立体声单次耗时（目标 < 50ms）与 AudioBufferLruCache ≤8 淘汰实测。

所有临时文件与临时 DVDS_HOME 均在系统临时目录 `%TEMP%` 下生成并在 finally 清理，输出 cleanup.temp_root_removed=true。
"""
from __future__ import annotations

import gc
import io
import json
import logging
import math
import os
import platform
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
for p in (str(BACKEND_DIR), str(BACKEND_DIR / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from fastapi.testclient import TestClient  # noqa: E402

from app.core.audio_inspect import inspect_mp3_bytes, inspect_wav_bytes  # noqa: E402
from app.core.audio_timeline import validate_audio_clips_pure  # noqa: E402
from app.core.config import AppConfig  # noqa: E402
from app.core.timeline_eval import evaluate_timeline_at  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.audio import AudioClip  # noqa: E402
from app.schemas.base import new_id  # noqa: E402
from app.schemas.scene import CameraState, SceneNode  # noqa: E402
from app.schemas.timeline import TimelineEventEntity  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402
from test_stage3_motion import _char_node, _img_node, _tl_ev, _upload_img  # noqa: E402
from test_stage4_api import _cue, _import_ttf_http, _synth_ttf, _text_node  # noqa: E402


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(p * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _stats(vals_ms: list[float], warmup: int, extra: dict | None = None) -> dict:
    s = sorted(vals_ms)
    mean = statistics.fmean(vals_ms) if vals_ms else 0.0
    out = {
        "iterations": len(vals_ms),
        "warmup_iterations": warmup,
        "mean_ms": round(mean, 4),
        "p50_ms": round(statistics.median(vals_ms), 4) if vals_ms else 0.0,
        "p95_ms": round(_pct(s, 0.95), 4),
        "max_ms": round(max(vals_ms), 4) if vals_ms else 0.0,
        "min_ms": round(min(vals_ms), 4) if vals_ms else 0.0,
        "ops_per_sec": round(1000.0 / mean, 2) if mean > 0 else 0.0,
    }
    if extra:
        out.update(extra)
    return out


def _measure(fn, *, iterations: int, warmup: int) -> list[float]:
    for _ in range(warmup):
        fn()
    times: list[float] = []
    for _ in range(iterations):
        gc.collect(0)
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    return times


def _make_wav(sr: int = 48000, ch: int = 2, dur_s: float = 60.0) -> bytes:
    n = int(sr * dur_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        chunk_frames = sr // 10
        buf_frames = bytearray()
        for base in range(0, n, chunk_frames):
            cnt = min(chunk_frames, n - base)
            for i in range(base, base + cnt):
                v = int(math.sin(2 * math.pi * 440 * i / sr) * 26000)
                for _ in range(ch):
                    buf_frames.extend(struct.pack("<h", v))
            wf.writeframes(bytes(buf_frames))
            buf_frames.clear()
    return buf.getvalue()


def _make_cbr_mp3_60min() -> tuple[bytes, int, int]:
    """生成 MPEG-1 Layer III 128kbps 44.1kHz 无 Xing CBR 连续帧（60 分钟精确帧数 137,813）。"""
    sr = 44100
    spf = 1152
    target_frames = round(3600 * sr / spf)  # 137,813
    # 帧头：0xFF FB (MPEG1 L3 no CRC), 码率索引 9 = 128kbps (0x90), 采样率 44100 (sr_idx=0 -> 0x00), mode=0 stereo
    # 0xFF 0xFB 0x90 0x00 -> frame_len = (144*128000)//44100 + pad = 417 (+1 when padding alternates)
    hdr = bytes([0xFF, 0xFB, 0x90, 0x00])
    frame_len = (144 * 128000) // sr  # 417
    unit = hdr + bytes(frame_len - 4)
    # 无 padding 恒定时总时长 137813*1152/44100 = 3599.796s ≈ 60min；使用 CBR 合成数据字节全 0 有效载荷
    blob = unit * target_frames
    assert len(blob) == frame_len * target_frames
    return blob, target_frames, sr


def _cpu_name() -> str:
    return os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or platform.machine()


def main() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="dvds_s5_bench_"))
    os.environ["DVDS_HOME"] = str(tmp_root / "dvds_home")
    out_dir = REPO_ROOT / "docs" / "stage-reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "5-benchmark-raw.json"
    results: dict = {}
    temp_removed = False
    app = None
    try:
        # ---------- J.1.1 60s WAV ----------
        wav60 = _make_wav(48000, 2, 60.0)
        w_ins = inspect_wav_bytes(wav60, waveform_buckets=128)
        wav_times = _measure(lambda: inspect_wav_bytes(wav60, waveform_buckets=128), iterations=20, warmup=3)
        results["wav_60s_48k_stereo_16bit_inspect"] = _stats(
            wav_times, 3,
            {
                "file_size_bytes": len(wav60),
                "file_size_mb": round(len(wav60) / (1024 * 1024), 3),
                "total_samples_per_channel": w_ins.total_samples,
                "duration_us": w_ins.duration_us,
                "peaks_buckets": len(w_ins.waveform_peaks or []),
                "target_mean_lt_500ms": statistics.fmean(wav_times) < 500.0,
                "pure_cpu": True,
            },
        )
        del wav60
        gc.collect()

        # ---------- J.1.2 60min CBR MP3 ----------
        mp3_blob, mp3_frames, mp3_sr = _make_cbr_mp3_60min()
        m_ins = inspect_mp3_bytes(mp3_blob)
        mp3_times = _measure(lambda: inspect_mp3_bytes(mp3_blob), iterations=5, warmup=1)
        mp3_mean_ms = statistics.fmean(mp3_times)
        mp3_mb = len(mp3_blob) / (1024 * 1024)
        results["mp3_60min_cbr_frame_scan"] = _stats(
            mp3_times, 1,
            {
                "file_size_bytes": len(mp3_blob),
                "file_size_mb": round(mp3_mb, 3),
                "generated_frames": mp3_frames,
                "parsed_total_samples": m_ins.total_samples,
                "sample_rate": mp3_sr,
                "duration_us": m_ins.duration_us,
                "duration_seconds": round(m_ins.duration_us / 1_000_000, 4),
                "throughput_mb_per_s": round(mp3_mb / (mp3_mean_ms / 1000.0), 2) if mp3_mean_ms > 0 else 0,
                "frame_headers_per_sec": round(m_ins.total_samples / m_ins.duration_num * m_ins.duration_den / (mp3_mean_ms / 1000.0), 0) if mp3_mean_ms > 0 else 0,
                "pure_cpu": True,
            },
        )
        del mp3_blob
        gc.collect()

        # ---------- J.1.3 1000 音频片段裁剪与 lane 重叠纯校验 ----------
        a_id = new_id("asset")
        totals = {(a_id, 1): 48_000_000}  # 1000s 总长避免源范围越界
        rates = {(a_id, 1): 48000}
        clips_1000 = [
            AudioClip(
                clip_instance_id=new_id("acl"), scene_id=new_id("scn"), asset_id=a_id, asset_revision=1,
                track_lane=i % 16, start_us=(i // 16) * 300_000, duration_us=250_000,
                source_offset_sample=(i % 1000) * 1200, sample_rate=48000, sample_count=12000,
                volume=1.0, muted=False, label=f"c{i}",
            )
            for i in range(1000)
        ]
        v_res = validate_audio_clips_pure(clips_1000, totals, rates)
        v_times = _measure(lambda: validate_audio_clips_pure(clips_1000, totals, rates), iterations=30, warmup=3)
        results["audio_clips_1000_crop_lane_validation"] = _stats(
            v_times, 3,
            {
                "clip_count": len(v_res),
                "lane_count": 16,
                "target_mean_lt_100ms": statistics.fmean(v_times) < 100.0,
                "pure_cpu": True,
            },
        )

        # ---------- J.1.4 1000 混合 motion/lip_sync/audio_relative 事件 evaluate_timeline_at ----------
        ch_node_id = new_id("node")
        n_prop_id = new_id("node")
        scene_nodes = [
            SceneNode.model_validate(_char_node(ch_node_id, new_id("chr"))),
            SceneNode.model_validate(_img_node(n_prop_id, "prop_image", new_id("asset"))),
        ]
        clip_ids = [new_id("acl") for _ in range(32)]
        anchor_map = {cid: (idx + 1) * 50_000 for idx, cid in enumerate(clip_ids)}
        evs_raw: list[dict] = []
        for i in range(1000):
            mod = i % 3
            if mod == 0:
                e = _tl_ev("motion", n_prop_id, start_us=(i % 250) * 20_000, dur_us=15_000, track_id=None) if False else _tl_ev("motion", n_prop_id, start_us=(i % 250) * 20_000, dur_us=15_000, allow_overlap=True)
            elif mod == 1:
                e = _tl_ev("lip_sync", ch_node_id, start_us=(i % 250) * 20_000, dur_us=15_000, allow_overlap=True)
                e["params"]["viseme"] = ["A", "E", "I", "O", "U", "MBP", "FV", "REST"][i % 8]
            else:
                e = _tl_ev("motion", n_prop_id, start_us=0, dur_us=15_000, allow_overlap=True, anchor_mode="audio_relative")
                e["anchor"]["audio_clip_instance_id"] = clip_ids[i % len(clip_ids)]
                e["anchor"]["offset_us"] = (i % 50) * 10_000
            evs_raw.append(e)
        ta_ev = TypeAdapter(list[TimelineEventEntity])
        evs_1000 = ta_ev.validate_python(evs_raw)
        ev_times = _measure(
            lambda: evaluate_timeline_at(evs_1000, scene_nodes, CameraState(), fps_num=30, fps_den=1, time_us=1_234_567, audio_anchor_starts_us=anchor_map),
            iterations=40, warmup=5,
        )
        ev_res = evaluate_timeline_at(evs_1000, scene_nodes, CameraState(), fps_num=30, fps_den=1, time_us=1_234_567, audio_anchor_starts_us=anchor_map)
        results["timeline_1000_mixed_events_evaluate"] = _stats(
            ev_times, 5,
            {
                "event_count": len(evs_1000),
                "viseme_results": len(ev_res.visemes),
                "pure_cpu": True,
            },
        )

        # ---------- J.2 preview-ir（saved GET 与 draft POST） ----------
        cfg = AppConfig(dvds_home=str(tmp_root / "dvds_home"), enable_file_logging=False)
        app = create_app(config=cfg)
        with TestClient(app) as client:
            r = client.post("/api/v1/projects", json={"directory": str(tmp_root / "proj"), "name": "阶段5基准项目"})
            assert r.status_code == 200, r.text
            pid = r.json()["project"]["id"]

            wav_small = _make_wav(48000, 2, 3.0)
            ra = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": ("voice3s.wav", wav_small, "audio/wav")})
            assert ra.status_code == 200, ra.text
            audio_aid = ra.json()["asset"]["asset_id"]

            # 嘴型角色（body + mouth A/O/REST）+ 道具 + 字幕文字节点
            body_aid = _upload_img(client, pid, "bench_body.png", (180, 120, 90), (100, 100))
            m_a = _upload_img(client, pid, "bench_ma.png", (200, 30, 30), (40, 20))
            m_o = _upload_img(client, pid, "bench_mo.png", (30, 200, 30), (40, 20))
            m_r = _upload_img(client, pid, "bench_mr.png", (90, 90, 200), (40, 20))
            prop_aid = _upload_img(client, pid, "bench_prop.png", (50, 60, 70), (50, 50))
            base_cid = new_id("cmp")
            comps = []
            for idx, (cid, vis) in enumerate([(base_cid, None)]):
                comps.append({
                    "component_id": cid, "part_type": "body", "name": "body", "parent_component_id": None,
                    "asset_id": body_aid, "asset_revision": 1,
                    "geometry": {"base_width": 100, "base_height": 100},
                    "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
                    "layer": {"layer_order": idx, "visible": True, "locked": False}, "opacity": 1.0,
                })
            for idx, (vis, aid) in enumerate([("A", m_a), ("O", m_o), ("REST", m_r)], start=1):
                comps.append({
                    "component_id": new_id("cmp"), "part_type": "mouth", "name": f"m_{vis}", "parent_component_id": base_cid,
                    "asset_id": aid, "asset_revision": 1,
                    "geometry": {"base_width": 40, "base_height": 20},
                    "transform": {"x": 0, "y": 30, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
                    "layer": {"layer_order": idx, "visible": True, "locked": False}, "opacity": 1.0, "viseme": vis,
                })
            rc = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "基准角色", "components": comps})
            assert rc.status_code == 200, rc.text
            char_id = rc.json()["character"]["id"]

            font_info = _import_ttf_http(client, pid, _synth_ttf(tmp_root / "bench_font.ttf"))
            sub_node_id = new_id("node")
            tnode = _text_node(sub_node_id, font_info["font_id"], "基准字幕")
            n_c = new_id("node")
            n_p = new_id("node")
            nodes = [
                _char_node(n_c, char_id, "normal"),
                _img_node(n_p, "prop_image", prop_aid),
                tnode.model_dump(mode="json"),
            ]
            rs = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "基准场景", "command_id": f"cmd_{uuid.uuid4().hex[:24]}", "nodes": nodes})
            assert rs.status_code == 200, rs.text
            scene_def = rs.json()["scene"]
            sid = scene_def["id"]

            clip0_id = new_id("acl")
            clip1_id = new_id("acl")
            rt = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track", json={
                "base_revision": 0, "command_id": f"cmd_{uuid.uuid4().hex[:24]}",
                "clips": [
                    {"clip_instance_id": clip0_id, "asset_id": audio_aid, "asset_revision": 1, "track_lane": 0, "start_us": 1_000_000, "source_offset_sample": 0, "sample_rate": 48000, "sample_count": 96_000, "volume": 1.0, "muted": False, "label": "片段0"},
                    {"clip_instance_id": clip1_id, "asset_id": audio_aid, "asset_revision": 1, "track_lane": 1, "start_us": 2_500_000, "source_offset_sample": 24000, "sample_rate": 48000, "sample_count": 96_000, "volume": 0.8, "muted": False, "label": "片段1"},
                ],
            })
            assert rt.status_code == 200, rt.text

            ev_lip_a = _tl_ev("lip_sync", n_c, start_us=1_000_000, dur_us=800_000)
            ev_lip_a["params"]["viseme"] = "A"
            ev_lip_o = _tl_ev("lip_sync", n_c, start_us=1_800_000, dur_us=700_000)
            ev_lip_o["params"]["viseme"] = "O"
            ev_ar = _tl_ev("motion", n_p, start_us=0, dur_us=500_000, anchor_mode="audio_relative")
            ev_ar["anchor"]["audio_clip_instance_id"] = clip0_id
            ev_ar["anchor"]["offset_us"] = 200_000
            ev_ar["params"] = {"kind": "transform", "target_x": 500}
            r_tl = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={
                "base_revision": 0, "command_id": f"cmd_{uuid.uuid4().hex[:24]}", "duration_us": 5_000_000,
                "events": [ev_lip_a, ev_lip_o, ev_ar],
            })
            assert r_tl.status_code == 200, r_tl.text

            cues = [
                _cue(sid, sub_node_id, "第一条音频锚点字幕", 0, 1_200_000, anchor_mode="audio_relative", clip_id=clip0_id, offset_us=100_000),
                _cue(sid, sub_node_id, "第二条绝对字幕", 3_000_000, 1_000_000, anchor_mode="absolute"),
            ]
            r_sub = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles", json={
                "base_revision": 0, "command_id": f"cmd_{uuid.uuid4().hex[:24]}", "cues": cues,
            })
            assert r_sub.status_code == 200, r_sub.text

            saved_times: list[float] = []
            for i in range(5):
                client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir", params={"time_us": 1_500_000 + i * 1000})
            for i in range(40):
                t_us = 1_000_000 + (i % 30) * 100_000
                t0 = time.perf_counter()
                resp = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir", params={"time_us": t_us})
                dt = (time.perf_counter() - t0) * 1000.0
                assert resp.status_code == 200, resp.text
                saved_times.append(dt)

            draft_times: list[float] = []
            body_draft = {
                "scene": scene_def, "timeline_events": [ev_lip_a, ev_lip_o, ev_ar],
                "subtitle_cues": cues, "time_us": 1_500_000,
            }
            for i in range(5):
                body_draft["time_us"] = 1_500_000 + i * 1000
                client.post(f"/api/v1/projects/{pid}/scenes/preview-ir", json=body_draft)
            for i in range(40):
                body_draft["time_us"] = 1_000_000 + (i % 30) * 100_000
                t0 = time.perf_counter()
                resp = client.post(f"/api/v1/projects/{pid}/scenes/preview-ir", json=body_draft)
                dt = (time.perf_counter() - t0) * 1000.0
                assert resp.status_code == 200, resp.text
                draft_times.append(dt)

            ir_sample = resp.json()
            mouth_visible_count = sum(1 for n in ir_sample.get("nodes", []) if n.get("kind") == "character_part" and n.get("visible"))
            results["preview_ir_saved_get"] = _stats(
                saved_times, 5,
                {"pure_cpu": True, "gpu_used": False, "mouth_parts_visible_sample": mouth_visible_count, "mode": "GET /scenes/{sid}/preview-ir (DB 持久化片段/时间轴/字幕锚点自动合并)"},
            )
            results["preview_ir_draft_post"] = _stats(
                draft_times, 5,
                {"pure_cpu": True, "gpu_used": False, "mode": "POST /scenes/preview-ir (显式 subtitle_cues + timeline_events + audio_anchor_starts_us)"},
            )
            try:
                app.state.project_service.close_project()
            except Exception:
                pass

        # ---------- J.3 Node computePeakBuckets 与 LRU 实测 ----------
        node_proc = subprocess.run(
            ["node", str(REPO_ROOT / "scripts" / "benchmark_stage5_peaks.mjs")],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=120,
        )
        if node_proc.returncode != 0:
            raise RuntimeError(f"Node peaks benchmark failed: {node_proc.stderr}")
        node_json = json.loads(node_proc.stdout.strip().splitlines()[-1])
        results["node_frontend_peaks_and_lru"] = node_json

        results["environment"] = {
            "cpu": _cpu_name(),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "note": "全部纯 CPU 实测；无 FFmpeg、librosa、pydub 或外部音频进程参与。",
        }
    finally:
        if app is not None:
            try:
                app.state.project_service.close_project()
            except Exception:
                pass
        app = None
        try:
            logging.shutdown()
        except Exception:
            pass
        for lg in [logging.getLogger("dvds"), logging.getLogger()]:
            for h in list(lg.handlers):
                if isinstance(h, logging.FileHandler) or hasattr(h, "stream"):
                    try:
                        h.close()
                        lg.removeHandler(h)
                    except Exception:
                        pass
        gc.collect()
        if tmp_root.exists():
            shutil.rmtree(tmp_root, ignore_errors=True)
        temp_removed = not tmp_root.exists()

    report = {
        "stage": "5",
        "benchmark": "stage5_audio_timeline",
        "results": results,
        "cleanup": {
            "temp_root": str(tmp_root),
            "temp_root_removed": temp_removed,
            "dvds_home_env": os.environ.get("DVDS_HOME"),
            "temp_under_system_temp": str(tmp_root.parent).lower() == str(Path(tempfile.gettempdir()).resolve()).lower(),
        },
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Benchmark written to {out_path}; temp_root_removed={temp_removed}")
    return 0 if temp_removed else 1


if __name__ == "__main__":
    raise SystemExit(main())
