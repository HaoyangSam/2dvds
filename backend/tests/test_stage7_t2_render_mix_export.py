"""阶段 7-T2 测试：帧光栅合成、字幕/文字入画、纯 Python 混音、MP4 box 解析与真实导出执行器闭环。"""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import time
import wave
from array import array
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.main import create_app
from app.renderers.frame_renderer import FrameRasterizer, affine_to_pil_inverse
from app.renderers.scene_ir import compile_scene_ir
from app.renderers.text_render import render_text_png, text_canvas_origin_offset
from app.schemas.geometry import Affine2D
from app.schemas.video_export import ExportOptions, SaveStoryboardRequest, StoryboardShot
from app.services import export_runner as er
from app.services import ffmpeg_runtime
from app.services.audio_mixdown_service import (
    DecodedPcm,
    MixClipSpec,
    decode_audio_file,
    decode_wav_pure_python,
    mix_clips_to_s16le,
)
from app.services.export_runner import build_ffmpeg_export_command
from app.services.mp4_inspect import full_decode_self_check, parse_mp4
from app.services.storyboard_service import save_storyboard
from test_stage4_api import _cue, _synth_ttf, _text_node
from test_stage7_t1_storyboard_ffmpeg import (
    REAL_FFMPEG,
    _cid,
    _cmd,
    _import_ttf,
    _import_wav_and_save_audio,
    _save_audio_track,
    _save_timeline,
)


@pytest.fixture()
def env(tmp_path: Path):
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    cfg = AppConfig(dvds_home=str(tmp_path / "dvds_home"), enable_file_logging=False)
    app = create_app(config=cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj"), "name": "阶段7T2测试项目"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        svc = app.state.project_service
        yield client, app, svc, pid, tmp_path
    # 确保无后台导出线程残留占用连接
    with er._REGISTRY_LOCK:
        active_list = list(er._ACTIVE.values())
    for a in active_list:
        a.cancel_event.set()
    for a in active_list:
        if a.thread is not None:
            a.thread.join(timeout=20)
    ffmpeg_runtime.clear_ffmpeg_probe_cache()


def _configure_ffmpeg(svc) -> None:
    from app.schemas.video_export import FfmpegMachineConfig

    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))


def _write_solid_png(path: Path, size: tuple[int, int], color: tuple[int, int, int, int]) -> Path:
    Image.new("RGBA", size, color).save(path, format="PNG")
    return path


def _import_image(client: TestClient, pid: str, tmp_path: Path, color=(220, 30, 40, 255), size=(64, 64)) -> dict:
    p = _write_solid_png(tmp_path / f"img_{color[0]}_{color[1]}_{color[2]}.png", size, color)
    r = client.post(
        f"/api/v1/projects/{pid}/assets/import",
        files={"file": (p.name, p.read_bytes(), "image/png")},
    )
    assert r.status_code == 200, r.text
    return r.json()["asset"]


def _make_prop_node(asset: dict, *, x: float, y: float, bw: float = 64.0, bh: float = 64.0, anchor: tuple[float, float] = (0.5, 0.5)) -> dict:
    return {
        "node_id": _cid("sno"),
        "node_kind": "prop_image",
        "name": "测试图",
        "asset_id": asset["asset_id"],
        "asset_revision": int(asset["current_revision"]),
        "base_expression": "normal",
        "geometry": {"base_width": bw, "base_height": bh},
        "transform": {"x": x, "y": y, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": anchor[0], "anchor_y": anchor[1], "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True},
        "opacity": 1.0,
    }


# ---------------- 1. 仿射矩阵与图片合成 ----------------

def test_affine_to_pil_inverse_non_symmetric_matrix_exact_point_roundtrip():
    m = Affine2D(a=1.3, b=0.45, c=-0.62, d=0.95, e=137.5, f=-64.25)
    ox, oy = 13.0, -7.0
    coeffs = affine_to_pil_inverse(m, ox, oy)
    for u, v in [(0.0, 0.0), (20.0, 15.0), (199.5, -33.2), (-12.0, 88.0)]:
        x_out = m.a * (u + ox) + m.c * (v + oy) + m.e
        y_out = m.b * (u + ox) + m.d * (v + oy) + m.f
        u_back = coeffs[0] * x_out + coeffs[1] * y_out + coeffs[2]
        v_back = coeffs[3] * x_out + coeffs[4] * y_out + coeffs[5]
        assert abs(u_back - u) < 1e-6 and abs(v_back - v) < 1e-6


def test_affine_to_pil_inverse_singular_rejected():
    m = Affine2D(a=0.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0)
    with pytest.raises(ValueError):
        affine_to_pil_inverse(m)


def test_frame_rasterizer_places_image_with_anchor_and_scale(tmp_path: Path):
    # 64x64 纯红方块，放在 320x180 黑色背景上：anchor=(0,0), x=100, y=40, scale=2 → 占据 [100,228) x [40,168)
    asset = {"asset_id": "ast_" + "1" * 32, "asset_revision": 1}
    node = {
        "node_id": _cid("sno"),
        "node_kind": "prop_image",
        "name": "红块",
        "asset_id": asset["asset_id"],
        "asset_revision": 1,
        "base_expression": "normal",
        "geometry": {"base_width": 64.0, "base_height": 64.0},
        "transform": {"x": -60.0, "y": -50.0, "scale_x": 2.0, "scale_y": 2.0, "rotation": 0.0, "anchor_x": 0.0, "anchor_y": 0.0, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True},
        "opacity": 1.0,
    }
    from app.schemas.scene import SceneDefinition
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    defn = SceneDefinition(
        id="scn_" + "2" * 32, name="矩阵测试", width=320, height=180, nodes=[node],
        camera={}, schema_version=1, revision=1, created_at=now, updated_at=now,
    )
    media = type("M", (), {"width": 320, "height": 180, "fps_num": 30, "fps_den": 1})()
    # compile_scene_ir 需要 media 类型字段，用真实 ProjectMediaSettings
    from app.schemas.project import ProjectMediaSettings

    media = ProjectMediaSettings(width=320, height=180, fps_num=30, fps_den=1)
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    img_p = _write_solid_png(tmp_path / "red64.png", (64, 64), (255, 0, 0, 255))
    rast = FrameRasterizer(
        base_sizes_by_node_id={node["node_id"]: (64.0, 64.0)},
        image_path_loader=lambda _a, _r: img_p,
        font_resolver=lambda _f, _w: None,
    )
    out = rast.render_snapshot(snap)
    assert out.size == (320, 180)
    px = out.load()
    assert px[105, 45][:3] == (255, 0, 0)
    assert px[225, 165][:3] == (255, 0, 0)
    assert px[95, 40][:3] != (255, 0, 0)
    assert px[232, 40][:3] != (255, 0, 0)


# ---------------- 2. 文字边距提取与字幕/文字光栅入画 ----------------

def test_text_canvas_origin_offset_matches_formula_and_render_bytes_unchanged(tmp_path: Path):
    font_file = _synth_ttf(tmp_path / "synth_margin.ttf")
    style = _text_node("txt_" + "3" * 32, "fnt_" + "4" * 32, "测试字体边距").text.style
    style.stroke = {"color": {"r": 0, "g": 0, "b": 0, "a": 1}, "width_px": 3.0}  # type: ignore[assignment]
    from app.schemas.text import ShadowStyle, StrokeStyle

    style.stroke = StrokeStyle(color=style.stroke.color, width_px=3.0)
    style.shadow = ShadowStyle(color=style.stroke.color, blur_px=4.0, offset_x_px=3.0, offset_y_px=-5.0)
    expected_margin = int(math.ceil(3.0 + 4.0 * 2.0 + abs(3.0) + abs(-5.0) + 16.0))
    assert text_canvas_origin_offset(style, 1.0) == expected_margin
    expected2 = int(math.ceil(6.0 + 8.0 * 2.0 + 6.0 + 10.0 + 32.0))
    assert text_canvas_origin_offset(style, 2.0) == expected2

    png1, layout = render_text_png(content="你好", style=style, base_width=240.0, base_height=64.0, box_mode="fixed", font_path=font_file)
    png2, _ = render_text_png(content="你好", style=style, base_width=240.0, base_height=64.0, box_mode="fixed", font_path=font_file)
    assert png1 == png2
    im = Image.open(io.BytesIO(png1))
    m = text_canvas_origin_offset(style, 1.0)
    assert im.size == (max(1, int(math.ceil(layout.layout_width)) + 2 * m), max(1, int(math.ceil(layout.layout_height)) + 2 * m))


def test_subtitle_active_window_and_normal_text_rendering_pixels(env):
    client, _app, svc, pid, tmp_path = env
    fid = _import_ttf(client, pid, tmp_path)
    media = svc.get_current().project.settings
    W, H = int(media.width), int(media.height)

    n_sub = _text_node(_cid("txt"), fid, "你好世界 ABC", bw=500.0, bh=90.0)
    n_sub.text.text_kind = "subtitle"
    n_sub.transform.x, n_sub.transform.y = 0.0, H * 0.30
    n_sub.transform.anchor_x, n_sub.transform.anchor_y = 0.5, 0.5

    n_title = _text_node(_cid("txt"), fid, "ABC 标题", bw=400.0, bh=80.0)
    n_title.text.text_kind = "title"
    n_title.transform.x, n_title.transform.y = 0.0, -H * 0.35

    r = client.post(
        f"/api/v1/projects/{pid}/scenes",
        json={"name": "字幕光栅场景", "nodes": [n_sub.model_dump(mode="json"), n_title.model_dump(mode="json")], "command_id": _cmd()},
    )
    assert r.status_code == 200, r.text
    sid = r.json()["scene"]["id"]
    # 字幕仅覆盖 [0.2s, 0.8s)
    cue = _cue(sid, n_sub.node_id, "你好世界 ABC", 200_000, 600_000)
    rs = client.put(
        f"/api/v1/projects/{pid}/scenes/{sid}/subtitles",
        json={"base_revision": 0, "command_id": _cmd(), "cues": [cue]},
    )
    assert rs.status_code == 200, rs.text
    _save_timeline(client, pid, sid, 2_000_000)

    from app.services import scene_service as scene_svc
    from app.services import scene_snapshot_service as ssnap

    with scene_svc._open_conn(service=svc) as conn:
        defn = ssnap.read_scene_definition_conn(conn, sid)
        cues = ssnap.read_subtitle_cues_conn(conn, sid)
        chars, maps = scene_svc.load_characters_and_expression_maps(conn, defn.nodes)
    cues_enabled = [c for c in cues if c.enabled]

    from app.services import text_render_service as trs

    font_conn = _open_ro(svc)
    rast = FrameRasterizer(
        base_sizes_by_node_id={},
        image_path_loader=lambda _a, _r: Path("none"),
        font_resolver=lambda fref, w: trs._resolve_font(font_conn, svc.require_open_paths()[0], svc, fref.font_id, fref.source_type, w),
        subtitle_managed_node_ids={c.text_node_id for c in cues_enabled},
        burn_subtitles=True,
    )
    try:
        # 1) 0.05s：字幕未激活，普通标题可见
        snap1 = compile_scene_ir(defn, chars, [], {}, media, time_us=50_000, subtitle_cues=cues, audio_anchor_starts_us={})
        im1 = rast.render_snapshot(snap1)
        title_region_1 = im1.getbbox()
        assert title_region_1 is not None
        # 与非文字背景比较差异（同一像素在无字幕 vs 有字幕时变化）
        # 2) 0.5s：字幕激活 → 画面像素与 0.05s 显著不同
        snap2 = compile_scene_ir(defn, chars, [], {}, media, time_us=500_000, subtitle_cues=cues, audio_anchor_starts_us={})
        im2 = rast.render_snapshot(snap2)
        diff_bbox = _diff_bbox(im1, im2)
        assert diff_bbox is not None, "字幕激活后画面必须产生可见光栅差异"
        # 差异区域位于字幕节点附近（而非标题区域）
        assert diff_bbox[1] > H * 0.5

        # 3) 1.2s：字幕结束 → 与 0.05s 像素级一致（字幕只绘制一次，无重影残留）
        snap3 = compile_scene_ir(defn, chars, [], {}, media, time_us=1_200_000, subtitle_cues=cues, audio_anchor_starts_us={})
        im3 = rast.render_snapshot(snap3)
        assert _diff_bbox(im1, im3) is None, "字幕结束后画面应完全恢复，无重复叠加残影"

        # 4) burn_subtitles=False：激活时刻也不绘字幕，与 0.05s 一致
        rast.burn_subtitles = False
        im4 = rast.render_snapshot(snap2)
        assert _diff_bbox(im1, im4) is None, "burn_subtitles=False 时字幕节点不绘制而普通标题保留"
    finally:
        rast.clear_caches()
        font_conn.close()


def _open_ro(svc) -> object:
    import sqlite3

    root, db_path = svc.require_open_paths()
    del root
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _diff_bbox(a: Image.Image, b: Image.Image):
    from PIL import ImageChops

    # 注意 Pillow>=10 默认 alpha_only=True，两图 alpha 均为 255 时差值 alpha=0 会被误判为空，故比较 RGB
    return ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox()


# ---------------- 3. 纯 Python WAV 解码与混音 + MP3 解码 ----------------

def _make_pcm_wav(path: Path, sr: int, ch: int, dur_s: float, freq: float, amp: float = 0.5) -> Path:
    n = int(sr * dur_s)
    shorts = array("h")
    for i in range(n):
        v = int(32767.0 * amp * math.sin(2 * math.pi * freq * i / sr))
        for _c in range(ch):
            shorts.append(v)
    raw = shorts.tobytes()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(raw)
    return path


def test_pure_python_wav_decode_and_mixdown_offset_volume_fades_and_clipping(tmp_path: Path):
    p1 = _make_pcm_wav(tmp_path / "tone1.wav", 48000, 2, 1.0, 440.0, amp=0.4)
    dec1 = decode_wav_pure_python(p1)
    assert dec1.sample_rate == 48000 and dec1.channels == 2 and dec1.frame_count == 48000
    peak = max(abs(x) for x in dec1.samples[200:2000])
    assert abs(peak - 0.4) < 0.01

    # 源偏移 0.25 秒（12000 样本）后片段只含后半段，音量 0.5 + 淡入 50ms + 淡出 50ms
    spec = MixClipSpec(
        pcm=dec1,
        start_us=0,
        duration_us=500_000,
        source_offset_sample=12000,
        sample_count=24000,
        volume=0.5,
        fade_in_us=50_000,
        fade_out_us=50_000,
    )
    out_bytes, audio_dur_us = mix_clips_to_s16le([spec], target_sample_rate=48000, target_channels=2, total_duration_us=600_000)
    assert len(out_bytes) == 600_000 * 48 // 10 * 2 * 2 or len(out_bytes) == int(round(0.6 * 48000)) * 2 * 2
    assert audio_dur_us == 500_000
    out_s = array("h")
    out_s.frombytes(out_bytes)
    # 最开头样本因 50ms 线性淡入接近 0
    first_peak = max(abs(out_s[i]) for i in range(0, 48, 2))
    mid_peak = max(abs(out_s[i]) for i in range(9600, 12000, 2))
    tail_peak = max(abs(out_s[i]) for i in range(len(out_s) - 96, len(out_s), 2))
    end_silence = max(abs(out_s[i]) for i in range(24000 * 2 + 2, len(out_s), 2))
    assert first_peak < mid_peak * 0.5
    assert mid_peak > 6000  # 0.4 幅度 * 0.5 音量 ≈ 0.2*32767 ≈ 6553
    assert tail_peak < mid_peak * 0.5
    assert end_silence == 0

    # 44.1kHz 单声道重采样到 48kHz 双声道
    p2 = _make_pcm_wav(tmp_path / "mono44.wav", 44100, 1, 0.5, 220.0, amp=0.5)
    dec2 = decode_wav_pure_python(p2)
    out2_b, _ = mix_clips_to_s16le(
        [MixClipSpec(pcm=dec2, start_us=0, duration_us=500_000, volume=2.0)],
        target_sample_rate=48000, target_channels=2, total_duration_us=500_000,
    )
    o2 = array("h")
    o2.frombytes(out2_b)
    assert o2[100] == o2[101]  # mono→stereo 两声道一致
    assert max(abs(x) for x in o2) <= 32767  # volume=2.0 触发限幅不溢出 int16


def test_mp3_decode_via_ffmpeg_and_mixdown(tmp_path: Path):
    wav_p = _make_pcm_wav(tmp_path / "src.wav", 48000, 1, 0.8, 440.0, amp=0.5)
    mp3_p = tmp_path / "tone.mp3"
    r = subprocess.run(
        [str(REAL_FFMPEG), "-hide_banner", "-v", "error", "-y", "-i", str(wav_p), "-c:a", "libmp3lame", "-b:a", "128k", str(mp3_p)],
        capture_output=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    dec_mp3 = decode_audio_file(mp3_p, ffmpeg_path=REAL_FFMPEG)
    assert dec_mp3.sample_rate == 48000 and dec_mp3.frame_count > 20000
    assert max(abs(x) for x in dec_mp3.samples[2000:20000]) > 0.3  # 解码出真实波形能量


# ---------------- 4. MP4 box 解析与全片解码自检 ----------------

def test_mp4_box_parser_and_full_decode_check(tmp_path: Path):
    mp4_p = tmp_path / "probe_test.mp4"
    r = subprocess.run(
        [
            str(REAL_FFMPEG), "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=320x180:r=25",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000",
            "-t", "1.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", str(mp4_p),
        ],
        capture_output=True, timeout=60,
    )
    assert r.returncode == 0, r.stderr
    info = parse_mp4(mp4_p)
    assert info.video_codec == "avc1", info
    assert info.audio_codec == "mp4a", info
    assert (info.video_width, info.video_height) == (320, 180)
    assert abs(info.container_duration_us - 1_000_000) < 100_000
    ok, msg = full_decode_self_check(REAL_FFMPEG, mp4_p)
    assert ok, msg

    # 伪造损坏 mp4：无 moov 或 FFmpeg 解码失败
    bad_p = tmp_path / "bad.mp4"
    bad_p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + os.urandom(512))
    bad_info = parse_mp4(bad_p)
    assert bad_info.video_codec is None
    bad_ok, _ = full_decode_self_check(REAL_FFMPEG, bad_p)
    assert not bad_ok


# ---------------- 5. 真实整片导出闭环：串联、字幕、WAV+MP3 混音、AAC、核验、历史 ----------------

def _build_rich_project(client: TestClient, svc, pid: str, tmp_path: Path) -> tuple[str, str, str]:
    _configure_ffmpeg(svc)
    fid = _import_ttf(client, pid, tmp_path)
    media = svc.get_current().project.settings
    W, H = int(media.width), int(media.height)

    # 场景 A：背景色 + 图片 + 字幕文字 + 普通文字 + WAV 音频
    asset_a = _import_image(client, pid, tmp_path, color=(210, 40, 50, 255), size=(120, 120))
    prop_a = _make_prop_node(asset_a, x=-W * 0.25, y=-H * 0.1, bw=120, bh=120)
    n_sub_a = _text_node(_cid("txt"), fid, "你好世界 ABC", bw=500.0, bh=80.0)
    n_sub_a.text.text_kind = "subtitle"
    n_sub_a.transform.x, n_sub_a.transform.y = 0.0, H * 0.32
    r_a = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "镜头场景A", "nodes": [prop_a, n_sub_a.model_dump(mode="json")], "command_id": _cmd()})
    assert r_a.status_code == 200, r_a.text
    sid_a = r_a.json()["scene"]["id"]
    cue_a = _cue(sid_a, n_sub_a.node_id, "你好世界 ABC", 100_000, 800_000)
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid_a}/subtitles", json={"base_revision": 0, "command_id": _cmd(), "cues": [cue_a]}).status_code == 200
    _save_timeline(client, pid, sid_a, 2_000_000)
    clip_a = _import_wav_and_save_audio(client, pid, sid_a, tmp_path, start_us=0, dur_us=1_000_000)
    _save_audio_track(client, pid, sid_a, [clip_a])

    # 场景 B：蓝色背景图/道具 + 标题文字 + MP3 音频（用 FFmpeg 生成真实 MP3 再导入）
    asset_b = _import_image(client, pid, tmp_path, color=(30, 120, 220, 255), size=(160, 120))
    prop_b = _make_prop_node(asset_b, x=W * 0.2, y=-H * 0.05, bw=160, bh=120)
    n_t_b = _text_node(_cid("txt"), fid, "第二镜头 ABC", bw=500.0, bh=80.0)
    n_t_b.text.text_kind = "title"
    n_t_b.transform.x, n_t_b.transform.y = 0.0, -H * 0.28
    r_b = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "镜头场景B", "nodes": [prop_b, n_t_b.model_dump(mode="json")], "command_id": _cmd()})
    assert r_b.status_code == 200, r_b.text
    sid_b = r_b.json()["scene"]["id"]
    _save_timeline(client, pid, sid_b, 2_000_000)

    wav_b = _make_pcm_wav(tmp_path / "b_src.wav", 48000, 1, 1.0, 660.0, amp=0.5)
    mp3_b = tmp_path / "b_tone.mp3"
    subprocess.run([str(REAL_FFMPEG), "-v", "error", "-y", "-i", str(wav_b), "-c:a", "libmp3lame", str(mp3_b)], check=True, timeout=30)
    r_mp3 = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": (mp3_b.name, mp3_b.read_bytes(), "audio/mpeg")})
    assert r_mp3.status_code == 200, r_mp3.text
    a_b = r_mp3.json()["asset"]
    clip_b = {
        "clip_instance_id": _cid("acl"), "asset_id": a_b["asset_id"], "asset_revision": int(a_b["current_revision"]),
        "track_lane": 0, "start_us": 0, "duration_us": 800_000, "source_offset_sample": 0,
        "sample_rate": 48000, "sample_count": int(48000 * 0.8), "volume": 0.8, "muted": False, "label": "MP3配乐",
    }
    _save_audio_track(client, pid, sid_b, [clip_b])

    # 保存串联分镜：A 裁 [0.2s, 0.9s) 长 0.7s 带淡入淡出；B 长 0.8s
    sb = save_storyboard(
        svc,
        SaveStoryboardRequest(
            base_revision=0,
            command_id=_cmd(),
            shots=[
                StoryboardShot(scene_id=sid_a, trim_start_us=200_000, duration_us=700_000, fade_in_us=100_000, fade_out_us=100_000),
                StoryboardShot(scene_id=sid_b, trim_start_us=0, duration_us=800_000),
            ],
        ),
    )
    assert sb.revision == 1 and len(sb.storyboard.shots) == 2
    return sid_a, sid_b, fid


def _wait_job(svc, export_id: str, timeout_s: float = 120.0):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        last = er.get_export_job(svc, export_id)
        if last.status in ("succeeded", "failed", "cancelled"):
            return last
        time.sleep(0.2)
    raise AssertionError(f"导出任务超时未完成：{last}")


def test_full_export_end_to_end_cpu_libx264_with_subtitle_wav_mp3_aac_and_verify(env):
    client, _app, svc, pid, tmp_path = env
    _build_rich_project(client, svc, pid, tmp_path)
    out_dir = tmp_path / "exports_out"  # 位于项目源目录之外
    opts = ExportOptions(
        output_dir=str(out_dir),
        filename="stage7_full_check.mp4",
        width=320,
        height=180,
        crf=28,
        include_audio=True,
        burn_subtitles=True,
        video_encoder_mode="cpu",
    )
    started = er.start_export(svc, opts)
    assert started.status in ("pending", "running")
    done = _wait_job(svc, started.export_id)
    assert done.status == "succeeded", f"{done.error_code}: {done.error_message} attempts={done.attempts}"
    assert done.selected_encoder == "libx264" and done.used_fallback is False
    assert done.encoded_frames == done.total_frames == done.source_fingerprint.total_frames > 0
    assert done.file_sha256 and done.file_size_bytes and done.file_size_bytes > 1000
    assert done.video_duration_us > 0 and done.container_duration_us > 0
    assert abs(done.container_duration_us - done.video_duration_us) < 200_000, (done.video_duration_us, done.container_duration_us)

    fpath = Path(done.output_path)
    assert fpath.is_file()
    mp4_info = parse_mp4(fpath)
    assert mp4_info.video_codec == "avc1" and mp4_info.audio_codec == "mp4a"
    assert (mp4_info.video_width, mp4_info.video_height) == (320, 180)

    # 核验接口复验：SHA256 + 全片解码自检
    ver = er.run_verify_export_job(svc, done.export_id)
    assert ver.exists and ver.sha256_matches and ver.decode_self_check_passed, ver.message

    # 抽取首尾与交界后真实帧像素，确认两镜头画面均真实入画（非纯黑/纯背景）
    def grab_frame_at(t_sec: float) -> bytes:
        r = subprocess.run(
            [str(REAL_FFMPEG), "-v", "error", "-ss", f"{t_sec:.3f}", "-i", str(fpath), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
            capture_output=True, timeout=30,
        )
        assert r.returncode == 0 and len(r.stdout) == 320 * 180 * 3
        return r.stdout

    f_first = grab_frame_at(0.05)
    f_second = grab_frame_at(0.9)
    assert len(set(f_first[i : i + 3] for i in range(0, len(f_first), 997))) > 2, "首镜头画面应有非纯色内容"
    assert f_first != f_second, "镜头 A 与镜头 B 画面应明显不同（真实串联）"

    # 历史与列表接口、残留清理检查
    hist = er.list_export_jobs(svc)
    assert hist.total >= 1 and any(i.export_id == done.export_id for i in hist.items)
    assert list(out_dir.glob("*.part.mp4")) == [] and list(out_dir.glob(".*.part.mp4")) == []
    leftovers = [p for p in Path(tempfile.gettempdir()).glob("dvds_export_*") if p.is_dir()]
    assert leftovers == [], f"临时导出目录未清理：{leftovers}"


def test_export_include_audio_false_produces_video_only(env):
    client, _app, svc, pid, tmp_path = env
    _build_rich_project(client, svc, pid, tmp_path)
    opts = ExportOptions(
        output_dir=str(tmp_path / "no_audio_out"),
        filename="silent",
        width=320,
        height=180,
        include_audio=False,
        video_encoder_mode="cpu",
    )
    started = er.start_export(svc, opts)
    done = _wait_job(svc, started.export_id)
    assert done.status == "succeeded", done.error_message
    info = parse_mp4(Path(done.output_path))
    assert info.video_codec == "avc1" and info.audio_codec is None
    assert done.audio_duration_us == 0


def test_encoder_failure_mid_export_auto_falls_back_to_libx264_and_records_attempts(env, monkeypatch):
    client, _app, svc, pid, tmp_path = env
    _build_rich_project(client, svc, pid, tmp_path)

    # 注入一个「自检报告宣称可用，但正式编码参数执行失败」的硬件编码器场景，验证中途回退
    orig_probe = er.probe_ffmpeg

    def fake_probe(*args, **kwargs):
        rep = orig_probe(*args, **kwargs)
        from app.schemas.system import HardwareAccelerationSettings

        settings = HardwareAccelerationSettings(video_encoder_mode="auto", preferred_encoder="h264_nvenc")
        rep.selection = rep.selection.model_copy(
            update={"selected_encoder": "h264_nvenc", "used_fallback": False, "reason": "模拟注入：NVENC 自检通过但实际编码失败", "hardware_settings_used": settings}
        )
        rep.encoder_summary if hasattr(rep, "encoder_summary") else None
        return rep

    orig_preflight = er.run_export_preflight

    def fake_preflight(s, opts, **kw):
        rep = orig_preflight(s, opts, **kw)
        rep.encoder_summary.selected_encoder = "h264_nvenc"
        rep.encoder_summary.used_fallback = False
        return rep

    orig_enc_args = er.build_video_encoder_args

    def fake_enc_args(encoder: str, crf: int):
        if encoder == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-bogus_invalid_option_xyz", "1", "-pix_fmt", "yuv420p"]
        return orig_enc_args(encoder, crf)

    monkeypatch.setattr(er, "probe_ffmpeg", fake_probe)
    monkeypatch.setattr(er, "run_export_preflight", fake_preflight)
    monkeypatch.setattr(er, "build_video_encoder_args", fake_enc_args)

    opts = ExportOptions(
        output_dir=str(tmp_path / "fallback_out"), filename="fallback.mp4",
        width=320, height=180, include_audio=False, crf=30,
    )
    started = er.start_export(svc, opts)
    done = _wait_job(svc, started.export_id, timeout_s=150.0)
    assert done.status == "succeeded", f"{done.error_code}: {done.error_message} attempts={done.attempts}"
    assert done.selected_encoder == "libx264" and done.used_fallback is True
    assert len(done.attempts) == 2
    assert done.attempts[0].encoder == "h264_nvenc" and done.attempts[0].returncode != 0
    assert done.attempts[1].encoder == "libx264" and done.attempts[1].returncode == 0
    assert done.decision_reason


def test_cancel_running_export_cleans_part_files_and_not_overwrite_old_target(env):
    client, _app, svc, pid, tmp_path = env
    sid_a = _make_scene_with_long_timeline(client, svc, pid, tmp_path)
    _configure_ffmpeg(svc)
    out_dir = tmp_path / "cancel_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "keep_me.mp4"
    target.write_bytes(b"OLD_TARGET_BYTES")

    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sid_a, duration_us=8_000_000)]))
    opts = ExportOptions(output_dir=str(out_dir), filename="keep_me.mp4", width=640, height=360, include_audio=False, crf=23, overwrite_existing=True)
    started = er.start_export(svc, opts)
    # 等状态进入 running 后立刻取消
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        cur = er.get_export_job(svc, started.export_id)
        if cur.status == "running":
            break
        time.sleep(0.05)
    assert er.get_export_job(svc, started.export_id).status == "running"
    er.cancel_export(svc, started.export_id)
    done = _wait_job(svc, started.export_id, timeout_s=30.0)
    assert done.status == "cancelled"
    assert target.read_bytes() == b"OLD_TARGET_BYTES", "取消导出绝不能破坏已有目标文件"
    assert list(out_dir.glob(".*.part.mp4")) == []
    leftovers = [p for p in Path(tempfile.gettempdir()).glob(f"dvds_export_{started.export_id[-8:]}_*") if p.is_dir()]
    assert leftovers == []

    # 非运行中任务再取消 → EXPORT_NOT_RUNNING；不存在任务 → EXPORT_JOB_NOT_FOUND
    with pytest.raises(DomainError) as ei:
        er.cancel_export(svc, started.export_id)
    assert ei.value.code == "EXPORT_NOT_RUNNING"
    with pytest.raises(DomainError) as ei2:
        er.get_export_job(svc, "exp_" + "0" * 32)
    assert ei2.value.code == "EXPORT_JOB_NOT_FOUND"


def _make_scene_with_long_timeline(client: TestClient, svc, pid: str, tmp_path: Path) -> str:
    asset = _import_image(client, pid, tmp_path, color=(60, 200, 90, 255), size=(80, 80))
    prop = _make_prop_node(asset, x=-100, y=-50, bw=80, bh=80)
    r = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "长镜头场景", "nodes": [prop], "command_id": _cmd()})
    assert r.status_code == 200, r.text
    sid = r.json()["scene"]["id"]
    _save_timeline(client, pid, sid, 12_000_000)
    return sid


def test_concurrent_second_export_rejected_and_stale_jobs_recovered(env):
    client, _app, svc, pid, tmp_path = env
    sid_a = _make_scene_with_long_timeline(client, svc, pid, tmp_path)
    _configure_ffmpeg(svc)
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sid_a, duration_us=6_000_000)]))
    out_dir = tmp_path / "conc_out"
    opts = ExportOptions(output_dir=str(out_dir), filename="conc1.mp4", width=640, height=360, include_audio=False, crf=23)
    started = er.start_export(svc, opts)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and er.get_export_job(svc, started.export_id).status == "pending":
            time.sleep(0.05)
        with pytest.raises(DomainError) as ei:
            er.start_export(svc, ExportOptions(output_dir=str(out_dir), filename="conc2.mp4", width=320, height=180, include_audio=False))
        assert ei.value.code == "EXPORT_JOB_RUNNING"
        # has_running_export_for_project 供关闭项目路由拦截复用
        assert er.has_running_export_for_project(svc) is True
    finally:
        try:
            er.cancel_export(svc, started.export_id)
        except DomainError:
            pass
        _wait_job(svc, started.export_id, timeout_s=30.0)
    assert er.has_running_export_for_project(svc) is False

    # 模拟进程重启遗留 running 任务：手工改库为 running（且不在内存 _ACTIVE 中）
    _root, dbp = svc.require_open_paths()
    import sqlite3

    conn = sqlite3.connect(str(dbp))
    conn.execute("UPDATE export_jobs SET status='running' WHERE export_id=?", (started.export_id,))
    conn.commit()
    conn.close()
    assert er.recover_interrupted_jobs(svc) == 1
    assert er.get_export_job(svc, started.export_id).status == "failed"
    assert er.get_export_job(svc, started.export_id).error_code == "EXPORT_JOB_INTERRUPTED"


def test_ffmpeg_command_builder_contract_rgba_yuv420_bt709_aac():
    cmd = build_ffmpeg_export_command(
        ffmpeg_path="C:/ff/ffmpeg.exe", width=1920, height=1080, fps_num=30000, fps_den=1001,
        total_frames=150, encoder="libx264", crf=23, audio_wav_path="C:/tmp/mix.wav", sample_rate=48000,
        part_output_path="C:/out/a.part.mp4",
    )
    joined = " ".join(cmd)
    assert "-f rawvideo -pix_fmt rgba -s 1920x1080 -framerate 30000/1001 -i pipe:0" in joined
    assert "-c:v" in cmd and "libx264" in cmd and "yuv420p" in cmd and "bt709" in cmd
    assert "-c:a" in cmd and "aac" in cmd and "-frames:v" in cmd and "150" in cmd
    assert cmd[-1] == "C:/out/a.part.mp4"


# ---------------- 5. 方案 5.5 / E 项补齐专项测试（7-T4 补齐至 ≥24 个测试函数） ----------------


def _mk_scene(nodes: list[dict], width: int, height: int, camera: dict | None = None):
    from datetime import datetime, timezone
    from app.schemas.scene import SceneDefinition

    now = datetime.now(timezone.utc)
    return SceneDefinition(
        id="scn_" + "a" * 32,
        name="专项矩阵场景",
        width=width,
        height=height,
        nodes=nodes,
        camera=camera or {},
        schema_version=1,
        revision=1,
        created_at=now,
        updated_at=now,
    )


def test_parent_child_transform_and_rotation_anchor_pixel_mapping(tmp_path: Path):
    from app.schemas.project import ProjectMediaSettings

    p_img = _write_solid_png(tmp_path / "parent4.png", (4, 4), (0, 120, 255, 255))
    c_img = _write_solid_png(tmp_path / "child20.png", (20, 60), (255, 0, 255, 255))
    pid = _cid("sno")
    cid = _cid("sno")
    # 父在局部 (-50, -30)，旋转 +90° 顺时针；子相对父平移 (dx=30, dy=0)、旋转 0
    # 子中心相对父锚点偏移：父 R(90°) 把局部 (30,0) 映到世界 (0,30)（Y 向下顺时针为正）
    p_node = {
        "node_id": pid, "node_kind": "prop_image", "name": "父节点", "asset_id": "ast_" + "a1" * 16,
        "asset_revision": 1, "base_expression": "normal",
        "geometry": {"base_width": 4.0, "base_height": 4.0},
        "transform": {"x": -50.0, "y": -30.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 90.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
    }
    c_node = {
        "node_id": cid, "node_kind": "prop_image", "name": "子节点", "parent_node_id": pid,
        "asset_id": "ast_" + "c2" * 16, "asset_revision": 1, "base_expression": "normal",
        "geometry": {"base_width": 20.0, "base_height": 60.0},
        "transform": {"x": 30.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 1, "visible": True}, "opacity": 1.0,
    }
    defn = _mk_scene([p_node, c_node], 240, 180)
    media = ProjectMediaSettings(width=240, height=180, fps_num=30, fps_den=1)
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    rast = FrameRasterizer(
        base_sizes_by_node_id={pid: (4.0, 4.0), cid: (20.0, 60.0)},
        image_path_loader=lambda aid, _r: p_img if aid.endswith("a1" * 16) else c_img,
        font_resolver=lambda _f, _w: None,
    )
    im = rast.render_snapshot(snap)
    px = im.load()
    # 子局部中心映射到屏幕：m_world 含父 R(90°) + 父平移 (-50,-30) + 子局部 (30,0) + 相机平移 (W/2,H/2)
    # 从 IR 里取子节点 world_matrix 直接算局部中心 (bw/2, bh/2) 的期望屏幕点
    c_rn = next(n for n in snap.nodes if n.id == cid)
    m = c_rn.world_matrix
    cx = m.a * 10.0 + m.c * 30.0 + m.e
    cy = m.b * 10.0 + m.d * 30.0 + m.f
    ix, iy = int(round(cx)), int(round(cy))
    assert px[ix, iy][:3] == (255, 0, 255), f"子中心 ({ix},{iy}) 未渲染为洋红，实际 {px[ix, iy]}"
    # 独立手算：父局部原点(含锚点 T(-2,-2))经父 R(90°) 后为 (2,-2)+(-50,-30)=(-48,-32)；子偏移(30,0)经父 R(90°) 为 (0,30) → 父内容系 (-48,-2) → 屏幕 (72,88)
    assert (ix, iy) == (72, 88), (ix, iy)
    assert px[72, 88][:3] == (255, 0, 255)
    # 未旋转时子局部原点应在 (-50+30, -30)=(-20,-30) → 屏幕 (100,60)；旋转后该点不应被子覆盖
    assert px[100, 60][:3] != (255, 0, 255)
    rast.clear_caches()


def test_camera_zoom_and_pan_move_projected_pixel_position(tmp_path: Path):
    from app.schemas.project import ProjectMediaSettings

    p = _write_solid_png(tmp_path / "cam_sq.png", (40, 40), (0, 255, 128, 255))
    nid = _cid("sno")
    node = {
        "node_id": nid, "node_kind": "prop_image", "name": "相机测试块", "asset_id": "ast_" + "d3" * 16,
        "asset_revision": 1, "base_expression": "normal",
        "geometry": {"base_width": 40.0, "base_height": 40.0},
        "transform": {"x": 10.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
    }
    media = ProjectMediaSettings(width=400, height=200, fps_num=30, fps_den=1)
    # 相机在 (50, 0)、zoom=2：屏幕坐标 = T(200,100)*S(2)*T(-50,0) 作用于点 (10,0) → (200 + 2*(10-50), 100) = (120, 100)
    defn = _mk_scene([node], 400, 200, camera={"x": 50.0, "y": 0.0, "zoom": 2.0, "rotation_deg": 0.0})
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    rast = FrameRasterizer(base_sizes_by_node_id={nid: (40.0, 40.0)}, image_path_loader=lambda _a, _r: p, font_resolver=lambda _f, _w: None)
    im = rast.render_snapshot(snap)
    px = im.load()
    assert px[120, 100][:3] == (0, 255, 128)
    # zoom=2 使 40x40 显示为 80x80：左边界 x ≈ 120-40=80
    assert px[85, 100][:3] == (0, 255, 128)
    assert px[65, 100][:3] != (0, 255, 128)
    # 默认相机（x=0,y=0,zoom=1）下同一节点中心在 (200+10, 100) = (210, 100)
    defn0 = _mk_scene([node], 400, 200, camera={})
    im0 = rast.render_snapshot(compile_scene_ir(defn0, {}, [], {}, media, time_us=0))
    assert im0.load()[210, 100][:3] == (0, 255, 128)
    rast.clear_caches()


def test_character_part_expression_override_changes_rendered_pixels(tmp_path: Path):
    from app.schemas.character import CharacterComponent, CharacterDefinition
    from app.schemas.motion import ExpressionMapping, ExpressionPartOverride
    from app.schemas.project import ProjectMediaSettings

    img_n = _write_solid_png(tmp_path / "part_normal.png", (80, 80), (200, 30, 30, 255))
    img_h = _write_solid_png(tmp_path / "part_happy.png", (80, 80), (30, 200, 60, 255))
    comp_id = "cmp_" + "5" * 32
    char_id = "chr_" + "6" * 32
    comp = CharacterComponent(
        component_id=comp_id, part_type="body", name="身体",
        asset_id="ast_" + "7" * 32, asset_revision=1,
        geometry={"base_width": 80.0, "base_height": 80.0},
    )
    char = CharacterDefinition(
        id=char_id, name="测试角色", family_id="fam_" + "8" * 32,
        components=[comp], schema_version=1, revision=1,
        created_at=__import__("datetime").datetime(2026, 1, 1, tzinfo=__import__("datetime").timezone.utc),
        updated_at=__import__("datetime").datetime(2026, 1, 1, tzinfo=__import__("datetime").timezone.utc),
    )
    nid = _cid("sno")
    snode = {
        "node_id": nid, "node_kind": "character_instance", "name": "主角", "character_id": char_id,
        "base_expression": "happy", "geometry": {"base_width": 80.0, "base_height": 80.0},
        "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
    }
    mappings = {
        char_id: [
            ExpressionMapping(
                expression="happy",
                overrides=[ExpressionPartOverride(component_id=comp_id, asset_id="ast_" + "9" * 32, asset_revision=2)],
            )
        ]
    }
    media = ProjectMediaSettings(width=320, height=200, fps_num=30, fps_den=1)
    snap_happy = compile_scene_ir(_mk_scene([snode], 320, 200), {char_id: char}, [], mappings, media, time_us=0)
    part_node = next(n for n in snap_happy.nodes if n.kind == "character_part")
    # happy 映射覆盖了 asset_id 到 ast_99... rev=2
    assert part_node.asset_ref is not None and part_node.asset_ref.asset_id == "ast_" + "9" * 32

    paths = {("ast_" + "7" * 32, 1): img_n, ("ast_" + "9" * 32, 2): img_h}
    rast = FrameRasterizer(base_sizes_by_node_id={}, image_path_loader=lambda a, r: paths[(a, r)], font_resolver=lambda _f, _w: None)
    im_happy = rast.render_snapshot(snap_happy)
    # 直接统计绿色部件像素（表情覆盖后的图片）与位置中心
    green_px = [x for x in range(im_happy.width) for y in range(im_happy.height) if im_happy.getpixel((x, y))[:3] == (30, 200, 60)]
    assert len(green_px) >= 70 * 70, f"覆盖后绿色部件像素数异常: {len(green_px)}"

    snode_normal = {**snode, "base_expression": "normal"}
    snap_norm = compile_scene_ir(_mk_scene([snode_normal], 320, 200), {char_id: char}, [], mappings, media, time_us=0)
    im_norm = rast.render_snapshot(snap_norm)
    red_px = [(x, y) for x in range(im_norm.width) for y in range(im_norm.height) if im_norm.getpixel((x, y))[:3] == (200, 30, 30)]
    assert len(red_px) >= 70 * 70, f"normal 部件红色像素数异常: {len(red_px)}"
    assert min(red_px, key=lambda p: p[0])[0] == min(green_px), "表情覆盖不应改变部件几何位置"
    rast.clear_caches()


def test_font_missing_raises_export_font_missing_without_fallback_pixels(tmp_path: Path):
    import types
    from app.schemas.project import ProjectMediaSettings

    font_file = _synth_ttf(tmp_path / "never_used.ttf")
    style = _text_node(_cid("txt"), "fnt_" + "4" * 32, "缺字体阻断测试").text
    snode = {
        "node_id": style and _cid("sno"), "node_kind": "text", "name": "缺字体文字",
        "geometry": {"base_width": 320.0, "base_height": 64.0},
        "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
        "text": {**style.model_dump(mode="json"), "text_kind": "title"},
    }
    defn = _mk_scene([snode], 480, 240)
    media = ProjectMediaSettings(width=480, height=240, fps_num=30, fps_den=1)
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    tnode = next(n for n in snap.nodes if n.kind == "text")
    assert tnode.text is not None and tnode.text.subtitle_active

    rast = FrameRasterizer(
        base_sizes_by_node_id={},
        image_path_loader=lambda a, r: font_file,
        font_resolver=lambda _f, _w: types.SimpleNamespace(status="missing", font_path=None, message="模拟未注册字体", fvar_tags=(), fvar_defaults=(), face_index=0),
    )
    with pytest.raises(DomainError) as ei:
        rast.render_snapshot(snap)
    code = getattr(ei.value, "code", None) or str(ei.value.args[0])
    assert code == "EXPORT_FONT_MISSING"
    # font_resolver 不被调用到渲染成功的像素：断言画布没有产生文字像素（异常在合成返回前抛出）
    rast.clear_caches()


def test_image_and_text_lru_caches_respect_item_and_byte_budgets(tmp_path: Path):
    import types
    from app.schemas.project import ProjectMediaSettings

    font_file = _synth_ttf(tmp_path / "lru_font.ttf")
    paths = {}
    for i in range(40):
        aid = "ast_" + f"{i:032x}"
        p = tmp_path / f"lru_{i}.png"
        Image.new("RGBA", (64, 64), (i * 6 % 255, 100, 200, 255)).save(p)
        paths[aid] = p

    nodes = []
    for i in range(40):
        aid = "ast_" + f"{i:032x}"
        nodes.append({
            "node_id": _cid("sno"), "node_kind": "prop_image", "name": f"图{i}", "asset_id": aid,
            "asset_revision": 1, "base_expression": "normal",
            "geometry": {"base_width": 64.0, "base_height": 64.0},
            "transform": {"x": -200 + (i % 8) * 50, "y": -150 + (i // 8) * 60, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
            "layer": {"layer_order": i, "visible": True}, "opacity": 1.0,
        })
    # 5 个不同文字内容轮流渲染以填充文字缓存
    for j in range(5):
        tn = _text_node(_cid("txt"), "fnt_" + "4" * 32, f"缓存测试文字 {j} 号").text
        nodes.append({
            "node_id": _cid("sno"), "node_kind": "text", "name": f"字{j}",
            "geometry": {"base_width": 300.0, "base_height": 50.0},
            "transform": {"x": 0.0, "y": -80 + j * 40, "scale_x": 1.0, "scale_y": 1.0, "rotation": 0.0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
            "layer": {"layer_order": 50 + j, "visible": True}, "opacity": 1.0,
            "text": {**tn.model_dump(mode="json"), "text_kind": "title"},
        })

    rast = FrameRasterizer(
        base_sizes_by_node_id={n["node_id"]: (64.0, 64.0) for n in nodes if n["node_kind"] == "prop_image"},
        image_path_loader=lambda a, _r: paths[a],
        font_resolver=lambda _f, _w: types.SimpleNamespace(status="resolved", font_path=font_file, face_index=0, fvar_tags=(), fvar_defaults=(), wght_min=None, wght_max=None),
        max_image_cache_items=32,
        max_text_cache_items=128,
    )
    defn = _mk_scene(nodes, 640, 480)
    media = ProjectMediaSettings(width=640, height=480, fps_num=30, fps_den=1)
    # 第一帧含 40 张不同图片（>32），缓存上限应淘汰最旧项而非超界
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    rast.render_snapshot(snap)
    st = rast.stats()
    assert st["image_items"] <= 32, st
    assert st["image_bytes"] <= st["max_image_bytes"], st
    assert st["text_items"] <= 128, st
    assert st["text_bytes"] <= st["max_text_bytes"], st
    # 多次改变文字 content 迫使超过文字缓存上限时仍 ≤128 条
    rast2 = FrameRasterizer(
        base_sizes_by_node_id={}, image_path_loader=lambda a, _r: paths[a],
        font_resolver=lambda _f, _w: types.SimpleNamespace(status="resolved", font_path=font_file, face_index=0, fvar_tags=(), fvar_defaults=(), wght_min=None, wght_max=None),
    )
    for k in range(140):
        tn = _text_node(_cid("txt"), "fnt_" + "4" * 32, f"逐字缓存压力测试 {k}").text
        s1 = {
            "node_id": _cid("sno"), "node_kind": "text", "name": "压测",
            "geometry": {"base_width": 300.0, "base_height": 50.0},
            "transform": {}, "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
            "text": {**tn.model_dump(mode="json"), "text_kind": "title"},
        }
        rast2.render_snapshot(compile_scene_ir(_mk_scene([s1], 400, 200), {}, [], {}, media, time_us=0))
    st2 = rast2.stats()
    assert st2["text_items"] <= 128 and st2["max_text_items"] == 128, st2
    rast.clear_caches()
    rast2.clear_caches()


def test_repeated_render_rgba_bytes_sha256_deterministic(tmp_path: Path):
    import hashlib
    from app.schemas.project import ProjectMediaSettings

    p = _write_solid_png(tmp_path / "det.png", (64, 64), (120, 200, 90, 200))
    node = _make_prop_node({"asset_id": "ast_" + "1" * 32, "current_revision": 1}, x=-12, y=20, bw=64, bh=64, anchor=(0.25, 0.75))
    node["transform"]["rotation"] = 33.0
    defn = _mk_scene([node], 320, 180)
    media = ProjectMediaSettings(width=320, height=180, fps_num=30, fps_den=1)
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    rast = FrameRasterizer(base_sizes_by_node_id={}, image_path_loader=lambda _a, _r: p, font_resolver=lambda _f, _w: None)
    hashes = {hashlib.sha256(rast.render_rgba_bytes(snap)).hexdigest() for _ in range(20)}
    assert len(hashes) == 1
    rast.clear_caches()


def test_core_audio_mix_and_mp4_probe_ast_pure_boundaries():
    import ast
    import inspect

    from app.core import audio_mix, mp4_probe
    from app.services.audio_mixdown_service import mix_clips_to_s16le

    banned_imports = {"subprocess", "socket", "urllib", "http", "requests", "sqlite3", "httpx"}
    files = [
        Path(audio_mix.__file__),
        Path(mp4_probe.__file__),
        Path("app/renderers/frame_renderer.py"),
    ]
    for fp in files:
        tree = ast.parse(fp.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in banned_imports, f"{fp} 禁入模块 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned_imports, f"{fp} 禁入模块 {node.module}"
    src = inspect.getsource(mix_clips_to_s16le)
    assert "subprocess" not in src and "sqlite3" not in src and "Popen" not in src


def test_mix_four_tracks_48k_stereo_sample_shift_and_total_length_exact():
    from app.core.audio_mix import mix_clips_to_s16le

    sr, ch = 48000, 2
    total_us = 2_000_000
    total_samples = sr * 2
    pcm = DecodedPcm(sample_rate=sr, channels=ch, samples=array("f", [0.1, -0.1] * (sr * 3 // 2)))
    # 第 4 路延迟 1000 帧（1000*1e6/48000 = 20833.333... us，half-up 回整数样本误差 <1 样本）
    delay_us = int(round(1000 * 1_000_000 / sr))
    starts_us = [0, 500_000, 500_000, 500_000 + delay_us]
    specs = [
        MixClipSpec(pcm=pcm, start_us=s_us, duration_us=1_000_000, volume=1.0)
        for s_us in starts_us
    ]
    out_bytes, audio_end_us = mix_clips_to_s16le(specs, target_sample_rate=sr, target_channels=ch, total_duration_us=total_us)
    assert len(out_bytes) == total_samples * ch * 2  # 精确 2.0 秒总样本数
    assert audio_end_us == 1_500_000 + delay_us
    assert abs(round(delay_us * sr / 1_000_000) - 1000) <= 0  # 20833us 回算恰为 1000 样本（误差 <1 样本）
    out = array("h")
    out.frombytes(out_bytes)
    unit = int(round(0.1 * 32767))
    # 帧 10000（仅第 1 路激活）：左 +unit、右 -unit
    assert abs(out[10000 * 2] - unit) <= 2
    assert abs(out[10000 * 2 + 1] - (-unit)) <= 2
    # 第 4 路起点前 1 帧（帧 500+1000=1500 区域不对，第 4 路起点帧是 round(500000*sr/1e6)+1000 = 25000）：
    # 帧 24999 处只有前 3 路中的前 1 路（第 2、3 路也在 24000 开始！）：帧 23000 处只有第 1 路，帧 24500 处有第 1/2/3 共 3 路，帧 25001 处有 4 路
    assert abs(out[23000 * 2] - unit) <= 2
    assert abs(out[24500 * 2] - 3 * unit) <= 5
    assert abs(out[25001 * 2] - 4 * unit) <= 6
    # 防削波验证：追加 2 路超大音量片段也不溢出 int16
    loud = [
        MixClipSpec(pcm=pcm, start_us=0, duration_us=1_000_000, volume=12.0),
        MixClipSpec(pcm=pcm, start_us=0, duration_us=1_000_000, volume=12.0),
    ]
    loud_bytes, _ = mix_clips_to_s16le(loud, target_sample_rate=sr, target_channels=ch, total_duration_us=total_us)
    lout = array("h")
    lout.frombytes(loud_bytes)
    assert lout[10000 * 2] == 32767 and lout[10000 * 2 + 1] == -32767


def test_ntsc_total_frames_and_master_frame_time_fraction_exact():
    from app.services.storyboard_service import (
        compute_master_frame_time_us,
        compute_shot_plans,
        compute_total_frames,
        count_frames_before_us,
        round_half_up_fraction,
    )
    from fractions import Fraction

    assert compute_total_frames(2_000_000, 30000, 1001) == round_half_up_fraction(Fraction(2_000_000 * 30000, 1_000_000 * 1001)) or compute_total_frames(2_000_000, 30000, 1001) in (59, 60)
    # 第 1 帧精确微秒 100100/3 = 33366.666... → half-up 33367；第 2 帧精确值 200200/3 = 66733.333... → half-up 66733（非逐帧累加 33367*2）
    assert compute_master_frame_time_us(1, 30000, 1001) == 33367
    assert compute_master_frame_time_us(2, 30000, 1001) == 66733
    for f in (0, 1, 2, 10, 100, 999):
        exp = round_half_up_fraction(Fraction(f * 1_000_000 * 1001, 30000))
        assert compute_master_frame_time_us(f, 30000, 1001) == exp
    # 二分帧计数一致性：0 < k <= total_frames 时 count_frames_before_us(time(k)) == k
    total = compute_total_frames(10_000_000, 30000, 1001)
    for k in range(0, total + 1, 7):
        t_us = compute_master_frame_time_us(k, 30000, 1001)
        assert count_frames_before_us(t_us, total, 30000, 1001) == k

    shots = [
        StoryboardShot(scene_id="scn_" + "a" * 32, trim_start_us=0, duration_us=2_000_000),
        StoryboardShot(scene_id="scn_" + "b" * 32, trim_start_us=0, duration_us=1_500_000),
    ]
    total_us, plans = compute_shot_plans(shots, 30, 1)
    assert total_us == 3_500_000
    assert sum(int(getattr(p, "frame_count", 0) or getattr(p, "frames", 0)) for p in plans) == compute_total_frames(total_us, 30, 1)


def test_render_rgba_bytes_out_size_scaling_exact_1080p_buffer(tmp_path: Path):
    from app.schemas.project import ProjectMediaSettings

    p = _write_solid_png(tmp_path / "s1080.png", (160, 120), (50, 80, 160, 255))
    node = _make_prop_node({"asset_id": "ast_" + "1" * 32, "current_revision": 1}, x=0, y=0, bw=160, bh=120)
    defn = _mk_scene([node], 960, 540)
    media = ProjectMediaSettings(width=960, height=540, fps_num=24, fps_den=1)
    snap = compile_scene_ir(defn, {}, [], {}, media, time_us=0)
    rast = FrameRasterizer(base_sizes_by_node_id={}, image_path_loader=lambda _a, _r: p, font_resolver=lambda _f, _w: None)
    raw = rast.render_rgba_bytes(snap, out_width=1920, out_height=1080)
    assert len(raw) == 1920 * 1080 * 4 == 8294400
    rast.clear_caches()


def test_text_highlight_and_ellipsis_truncation_change_raster_pixels(env):
    """E 项补强：时间轴 highlight 事件高亮像素与 overflow_policy=ellipsis 截断在帧光栅器输出中生效。"""
    from app.schemas.text import ColorValue
    from app.schemas.timeline import TextTimelineEvent, TextHighlightParams, TextTypewriterParams
    from app.schemas.time import MicrosecondSpan
    from app.services import scene_service as scene_svc, scene_snapshot_service as ssnap, text_render_service as trs

    client, _app, svc, pid, tmp_path = env
    fid = _import_ttf(client, pid, tmp_path)
    media = svc.get_current().project.settings
    W, H = int(media.width), int(media.height)

    n_hl = _text_node(_cid("txt"), fid, "ABCD 高亮测试", bw=520.0, bh=90.0)
    n_hl.text.text_kind = "title"
    n_hl.transform.x, n_hl.transform.y = 0.0, -H * 0.25
    n_hl.transform.anchor_x, n_hl.transform.anchor_y = 0.5, 0.5

    n_warn = _text_node(_cid("txt"), fid, "一二三四五六七八九十ABCDEFGHIJKLMNOP", bw=110.0, bh=50.0, policy="warn", wrap=False)
    n_warn.text.text_kind = "title"
    n_warn.transform.x, n_warn.transform.y = -W * 0.2, H * 0.2
    n_ell = _text_node(_cid("txt"), fid, "一二三四五六七八九十ABCDEFGHIJKLMNOP", bw=110.0, bh=50.0, policy="ellipsis", wrap=False)
    n_ell.text.text_kind = "title"
    n_ell.transform.x, n_ell.transform.y = W * 0.2, H * 0.2

    r = client.post(
        f"/api/v1/projects/{pid}/scenes",
        json={"name": "文字高亮与截断", "nodes": [n_hl.model_dump(mode="json"), n_warn.model_dump(mode="json"), n_ell.model_dump(mode="json")], "command_id": _cmd()},
    )
    assert r.status_code == 200, r.text
    sid = r.json()["scene"]["id"]

    hl_ev = TextTimelineEvent(
        id=_cid("ev"), target_instance_id=n_hl.node_id, track_id="trk_hl1", channel="highlight",
        span=MicrosecondSpan(start_us=0, duration_us=2_000_000), event_kind="text",
        params=TextHighlightParams(kind="subtitle_highlight", from_char=0, to_char=4, color=ColorValue(r=1.0, g=0.0, b=0.0, a=1.0)),
    )
    tw_ev = TextTimelineEvent(
        id=_cid("ev"), target_instance_id=n_hl.node_id, track_id="trk_tw1", channel="typewriter",
        span=MicrosecondSpan(start_us=0, duration_us=40_000), event_kind="text",
        params=TextTypewriterParams(kind="typewriter", start_chars=0, end_chars=20),
    )
    events = [tw_ev, hl_ev]
    with scene_svc._open_conn(service=svc) as conn:
        defn = ssnap.read_scene_definition_conn(conn, sid)
    font_conn = _open_ro(svc)
    rast = FrameRasterizer(
        base_sizes_by_node_id={}, image_path_loader=lambda _a, _r: Path("none"),
        font_resolver=lambda fref, w: trs._resolve_font(font_conn, svc.require_open_paths()[0], svc, fref.font_id, fref.source_type, w),
        burn_subtitles=True,
    )
    try:
        im_no_hl = rast.render_snapshot(compile_scene_ir(defn, {}, [], {}, media, time_us=50_000))
        im_hl = rast.render_snapshot(compile_scene_ir(defn, {}, events, {}, media, time_us=50_000))
        b_no, b_hl = im_no_hl.tobytes(), im_hl.tobytes()
        assert b_no != b_hl, "highlight 事件未改变帧光栅像素"

        # 去掉高亮事件单独比较 warn vs ellipsis 截断（把 n_ell 隐藏以隔离比较 warn，再反之）
        for n in defn.nodes:
            if n.node_id == n_ell.node_id:
                n.opacity = 0.0
        im_warn_only = rast.render_snapshot(compile_scene_ir(defn, {}, [], {}, media, time_us=50_000))
        for n in defn.nodes:
            if n.node_id == n_warn.node_id:
                n.opacity = 0.0
            if n.node_id == n_ell.node_id:
                n.opacity = 1.0
        im_ell_only = rast.render_snapshot(compile_scene_ir(defn, {}, [], {}, media, time_us=50_000))
        assert im_warn_only.convert("RGB").tobytes() != im_ell_only.convert("RGB").tobytes(), "ellipsis 截断与 warn 像素无差异"
        im_no_hl.close(); im_hl.close(); im_warn_only.close(); im_ell_only.close()
    finally:
        rast.clear_caches()
        font_conn.close()


def test_export_frame_queue_maxsize_linked_to_frame_buffer_count(env, monkeypatch):
    """G 项补强：有界 RGBA 帧队列 maxsize 与机器设置 frame_buffer_count 联动且封顶 8。"""
    import queue as _q
    from app.services import export_runner as er

    client, _app, svc, pid, tmp_path = env
    sid_a = _make_scene_with_long_timeline(client, svc, pid, tmp_path)
    _configure_ffmpeg(svc)
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sid_a, duration_us=1_000_000)]))
    hw = svc.app_db.get_hardware_settings().model_copy(update={"frame_buffer_count": 2})
    svc.app_db.save_hardware_settings(hw)

    real_q = _q.Queue
    sizes_seen: list[int] = []

    class _SpyQueue(real_q):
        def __init__(self, maxsize=0, *a, **k):
            sizes_seen.append(int(maxsize))
            super().__init__(maxsize, *a, **k)

    monkeypatch.setattr(_q, "Queue", _SpyQueue)
    out_dir = tmp_path / "q_backpressure"
    started = er.start_export(svc, ExportOptions(output_dir=str(out_dir), filename="qb.mp4", width=320, height=180, include_audio=False, crf=28, video_encoder_mode="cpu"))
    done = _wait_job(svc, started.export_id, timeout_s=150.0)
    assert done.status == "succeeded", f"{done.error_code}: {done.error_message}"
    assert 2 in sizes_seen, f"未观察到 maxsize=2 的有界帧队列，实际 Queue maxsize 列表={sizes_seen}"
