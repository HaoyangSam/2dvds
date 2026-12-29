"""阶段 4 性能基准（纯 CPU 实测，结果写 docs/stage-reports/4-benchmark-raw.json）。

用法：
    backend/.venv/Scripts/python.exe backend/scripts/benchmark_stage4.py

测量项（仅实测记录，不设脆弱硬断言）：
1. 单文字节点 1000 字 layout_batch 排版；
2. 混合 200 文字节点 batch layout_batch 排版；
3. 1000 条字幕 cue 重叠校验 find_subtitle_overlaps / validate_subtitle_cues 与 evaluate_subtitles_at 求值；
4. 1000 条 SRT 解析 parse_srt 与序列化 serialize_srt；
5. FreeType 测量/字体元数据缓存命中性能与命中率统计；
6. 带描边阴影 PNG 光栅渲染 render_preview_png（Pillow FreeType）。

测试字体由 fontTools 在临时目录现场合成（不复制系统字体）；使用独立临时 DVDS_HOME 与临时项目目录，
finally 关闭项目并整棵清理临时目录，输出 cleanup.temp_root_removed。
"""
from __future__ import annotations

import ctypes
import gc
import json
import logging
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fontTools.fontBuilder import FontBuilder  # noqa: E402
from fontTools.pens.ttGlyphPen import TTGlyphPen  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import AppConfig  # noqa: E402
from app.core.subtitle_eval import evaluate_subtitles_at, find_subtitle_overlaps, validate_subtitle_cues  # noqa: E402
from app.core.subtitle_srt import parse_srt, serialize_srt  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.base import new_id, utc_now  # noqa: E402
from app.schemas.font import FontRef  # noqa: E402
from app.schemas.geometry import GeometrySize, LayerState, Transform2D  # noqa: E402
from app.schemas.scene import SceneNode  # noqa: E402
from app.schemas.subtitle import SubtitleCue  # noqa: E402
from app.schemas.text import (  # noqa: E402
    ColorValue, ShadowStyle, StrokeStyle, TextEntity, TextNodeContent, TextStyle,
)
from app.services.text_render_service import (  # noqa: E402
    clear_text_render_caches, get_text_render_cache_stats, layout_batch, render_preview_png,
)
from app.schemas.text import TextLayoutBatchRequest, TextRenderPreviewRequest  # noqa: E402


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(p * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _stats(vals_ms: list[float], iterations: int, warmup: int, sample_size: int) -> dict:
    s = sorted(vals_ms)
    return {
        "iterations": iterations,
        "warmup_iterations": warmup,
        "sample_size": sample_size,
        "mean_ms": round(statistics.fmean(vals_ms), 4),
        "p50_ms": round(statistics.median(vals_ms), 4),
        "p95_ms": round(_pct(s, 0.95), 4),
        "max_ms": round(max(vals_ms), 4),
        "min_ms": round(min(vals_ms), 4),
        "ops_per_sec": round(iterations / (sum(vals_ms) / 1000.0), 2) if sum(vals_ms) > 0 else 0.0,
    }


def _cpu_name() -> str:
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"],
            timeout=15, text=True, stderr=subprocess.DEVNULL,
        ).strip()
        if out:
            return out
    except Exception:
        pass
    return os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or platform.machine()


def _total_ram_gb() -> float | None:
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return round(st.ullTotalPhys / (1024 ** 3), 2)
    except Exception:
        return None


def _synth_ttf(path: Path) -> Path:
    pool = "你好世界中文标题字幕测试字体排版一二三四五六七八九十百千万零春夏秋冬风雨雷电山水花木人物剧情对白"
    chars: dict[str, int] = {}
    for i, c in enumerate(pool):
        chars[c] = 1000
    for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz":
        chars[c] = 560
    for c in "0123456789 ,.;:!?-()\n":
        chars[c] = 320
    chars["，"] = 1000
    chars["。"] = 1000
    chars["？"] = 1000
    glyph_order = [".notdef"] + [f"g{i}" for i in range(len(chars))]
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    metrics = {".notdef": (600, 0)}
    cmap = {}
    for i, (ch, adv) in enumerate(chars.items()):
        gname = glyph_order[i + 1]
        cmap[ord(ch)] = gname
        pen = TTGlyphPen(None)
        x1 = min(adv - 40, 880)
        if ord(ch) < 128:
            pen.moveTo((30, 0)); pen.lineTo((30, 720)); pen.lineTo((x1, 720)); pen.lineTo((x1, 0)); pen.closePath()
            pen.moveTo((x1 - 60, 0)); pen.lineTo((x1 - 60, 500)); pen.lineTo((x1 - 20, 500)); pen.lineTo((x1 - 20, 0)); pen.closePath()
        else:
            pen.moveTo((40, 0)); pen.lineTo((40, 760)); pen.lineTo((920, 760)); pen.lineTo((920, 0)); pen.closePath()
            pen.moveTo((460, 0)); pen.lineTo((460, 420)); pen.lineTo((500, 420)); pen.lineTo((500, 0)); pen.closePath()
        glyphs[gname] = pen.glyph()
        metrics[gname] = (adv, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    fb = FontBuilder(1000)
    fb.setupGlyphOrder(glyph_order)
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap(cmap)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=820, descent=-200)
    fb.setupOS2(sTypoAscender=820, sTypoDescender=-200, usWinAscent=820, usWinDescent=200)
    fb.setupNameTable({"familyName": "DVDS Bench Font", "styleName": "Regular", "psName": "DVDSBench-Regular"})
    fb.save(str(path))
    return path


def _text_entity(fid: str, content: str, idx: int, *, stroke: bool = False, shadow: bool = False, bw: float = 800.0, bh: float = 400.0) -> TextEntity:
    now = utc_now()
    return TextEntity(
        id=new_id("txt"),
        name=f"bench_{idx}",
        schema_version=1, revision=1, created_at=now, updated_at=now,
        content=content, text_kind="title", box_mode="fixed",
        geometry=GeometrySize(base_width=bw, base_height=bh), transform=Transform2D(), layer=LayerState(),
        style=TextStyle(
            font=FontRef(font_id=fid, source_type="project_imported"),
            font_size_px=32.0, font_weight=400,
            fill_color=ColorValue(r=0.95, g=0.95, b=1.0, a=1.0),
            letter_spacing_px=1.5, line_height_ratio=1.3,
            align_horizontal=["left", "center", "right"][idx % 3], align_vertical=["top", "middle", "bottom"][idx % 3],
            wrap=True, overflow_policy="warn",
            stroke=StrokeStyle(color=ColorValue(r=0, g=0, b=0, a=1), width_px=3.0) if stroke else None,
            shadow=ShadowStyle(color=ColorValue(r=0, g=0, b=0.2, a=0.7), offset_x_px=4.0, offset_y_px=4.0, blur_px=5.0) if shadow else None,
        ),
    )


def _run_case(label: str, fn, iterations: int, warmup: int, sample_size: int) -> dict:
    for _ in range(warmup):
        fn()
    vals: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter_ns()
        fn()
        vals.append((time.perf_counter_ns() - t0) / 1_000_000.0)
    st = _stats(vals, iterations, warmup, sample_size)
    print(f"  {label}: mean={st['mean_ms']}ms p50={st['p50_ms']}ms p95={st['p95_ms']}ms max={st['max_ms']}ms", flush=True)
    return st


def main() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="dvds_bench4_"))
    os.environ["DVDS_HOME"] = str(tmp_root / "dvds_home")
    out_dir = REPO_ROOT / "docs" / "stage-reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "4-benchmark-raw.json"
    results: dict = {}
    temp_removed = False
    app = None
    try:
        cfg = AppConfig(dvds_home=str(tmp_root / "dvds_home"), enable_file_logging=False)
        app = create_app(config=cfg)
        with TestClient(app) as client:
            r = client.post("/api/v1/projects", json={"directory": str(tmp_root / "proj"), "name": "阶段4基准项目"})
            assert r.status_code == 200, r.text
            pid = r.json()["project"]["id"]
            ttf_path = _synth_ttf(tmp_root / "fonts_src" / "bench_font.ttf")
            r_imp = client.post(
                f"/api/v1/projects/{pid}/fonts/import",
                files={"file": ("bench_font.ttf", ttf_path.read_bytes(), "font/ttf")},
                data={"user_license_note": "临时基准合成字体，测试后随临时目录删除", "confirm_license_reviewed": "true"},
            )
            assert r_imp.status_code == 200, r_imp.text
            font_id = r_imp.json()["font"]["font_id"]
            service = app.state.project_service

            # 1. 单文字 1000 字排版
            cjk = "你好世界中文标题字幕测试字体排版春夏秋冬山水花木"
            mixed = (cjk + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" + "，。！？" + cjk[::-1])
            s1000 = (mixed * 40)[:1000]
            assert len(s1000) == 1000
            e1000 = _text_entity(font_id, s1000, 1, bw=900.0, bh=1400.0)
            r1 = layout_batch(service, TextLayoutBatchRequest(items=[e1000]))
            assert r1.items[0].ok and r1.items[0].layout is not None
            results["single_text_1000_chars_layout"] = {
                **_run_case("单文字 1000 字排版", lambda: layout_batch(service, TextLayoutBatchRequest(items=[e1000])), 50, 5, 1),
                "content_chars": 1000,
                "layout_lines": r1.items[0].layout.line_count if hasattr(r1.items[0].layout, "line_count") else len(r1.items[0].layout.lines),
            }

            # 2. 混合 200 文字节点 batch 排版
            batch_items = [_text_entity(font_id, (mixed[(i % 17):] * 3)[:40 + (i % 45)], i, bw=640.0, bh=220.0) for i in range(200)]
            rb = layout_batch(service, TextLayoutBatchRequest(items=batch_items))
            ok_cnt = sum(1 for it in rb.items if it.ok and it.layout is not None)
            assert ok_cnt == 200
            results["batch_200_text_nodes_layout"] = {
                **_run_case("200 文字节点混合 batch 排版", lambda: layout_batch(service, TextLayoutBatchRequest(items=batch_items)), 30, 3, 200),
                "item_count": 200, "all_ok_count": ok_cnt,
            }

            # 3. 1000 条字幕 cue 重叠校验与求值
            sid = new_id("scn")
            sub_nodes = [
                SceneNode(
                    node_id=new_id("sno"), node_kind="text", name="字幕节点",
                    base_expression="normal", geometry=GeometrySize(base_width=800, base_height=120),
                    transform=Transform2D(), layer=LayerState(), opacity=1.0,
                    text=TextNodeContent(text_kind="subtitle", content="字幕", box_mode="fixed",
                                         style=_text_entity(font_id, "字幕", 0).style),
                )
            ]
            target_tnode = sub_nodes[0].node_id
            cues = [
                SubtitleCue(
                    cue_id=new_id("scu"), scene_id=sid, text_node_id=target_tnode,
                    content=f"第 {i} 句字幕内容 Bench line {i}",
                    span={"mode": "microsecond", "start_us": i * 3_000_000, "duration_us": 2_200_000},
                    anchor={"anchor_mode": "absolute", "offset_us": 0},
                    priority=0, allow_overlap=False, enabled=True, note="",
                )
                for i in range(1000)
            ]
            # 构造合法 scene（只有 1 个字幕节点但全部 1000 条 cue 归属它：不重叠且同节点顺序间隔 3s）
            from app.schemas.scene import CameraState, SceneDefinition
            scene_def = SceneDefinition(
                id=sid, name="bench_scene", schema_version=1, revision=1, created_at=utc_now(), updated_at=utc_now(),
                description="", width=1280, height=720, background_color=ColorValue(r=0.1, g=0.1, b=0.1, a=1.0),
                camera=CameraState(), nodes=[sub_nodes[0]],
            )
            ov = find_subtitle_overlaps(cues, 30, 1)
            assert len(ov.hard) == 0
            vr = validate_subtitle_cues(scene_def, cues, 30, 1)
            assert len(vr.hard) == 0
            ev_mid = evaluate_subtitles_at(cues, time_us=1_500_000_000, fps_num=30, fps_den=1)
            results["subtitle_1000_cues_overlap_and_eval"] = {
                "overlap_check": _run_case("1000 字幕 find_subtitle_overlaps", lambda: find_subtitle_overlaps(cues, 30, 1), 100, 5, 1000),
                "validate_cues": _run_case("1000 字幕 validate_subtitle_cues", lambda: validate_subtitle_cues(scene_def, cues, 30, 1), 100, 5, 1000),
                "evaluate_at": _run_case("1000 字幕 evaluate_subtitles_at(1500s)", lambda: evaluate_subtitles_at(cues, time_us=1_500_000_000, fps_num=30, fps_den=1), 200, 10, 1000),
                "active_count_at_1500s": len(ev_mid.active_items),
            }

            # 4. SRT 解析 + 序列化 1000 条
            srt_lines = []
            for i in range(1000):
                h = (i * 2) // 3600
                m = ((i * 2) % 3600) // 60
                s = (i * 2) % 60
                m2 = (s + 1) % 60
                srt_lines.append(f"{i+1}\r\n00:{m:02d}:{s:02d},000 --> 00:{m:02d}:{s:02d},800\r\n第 {i+1} 行字幕 Chinese {i+1}\r\n第二行 English text {i*7}\r\n")
            srt_text = "\r\n".join(srt_lines)
            parsed = parse_srt(srt_text)
            assert len(parsed) == 1000
            ser = serialize_srt(cues, 30, 1)
            assert len(ser.split("\r\n\r\n")) == 1000
            results["srt_1000_parse_serialize"] = {
                "parse_srt": _run_case("解析 1000 条 SRT", lambda: parse_srt(srt_text), 100, 5, 1000),
                "serialize_srt": _run_case("序列化 1000 条字幕 SRT", lambda: serialize_srt(cues, 30, 1), 100, 5, 1000),
                "srt_text_bytes": len(srt_text.encode("utf-8")),
                "parsed_count": len(parsed),
            }

            # 5. FreeType 缓存命中性能
            clear_text_render_caches()
            before_clear = get_text_render_cache_stats()
            layout_batch(service, TextLayoutBatchRequest(items=[e1000]))
            stats_after_cold = get_text_render_cache_stats()
            hit_samples: list[float] = []
            for _ in range(200):
                t0 = time.perf_counter_ns()
                layout_batch(service, TextLayoutBatchRequest(items=[e1000]))
                hit_samples.append((time.perf_counter_ns() - t0) / 1_000_000.0)
            stats_after_hits = get_text_render_cache_stats()
            results["freetype_cache_hit"] = {
                **_stats(hit_samples, len(hit_samples), 1, 1),
                "cache_stats_initial_cleared": before_clear,
                "cache_stats_after_1_cold": stats_after_cold,
                "cache_stats_after_201_total": stats_after_hits,
            }

            # 6. 带描边阴影 PNG 光栅渲染
            er = _text_entity(font_id, (mixed * 3)[:120], 7, stroke=True, shadow=True, bw=760.0, bh=260.0)
            png_bytes, font_status, lines = render_preview_png(service, TextRenderPreviewRequest(entity=er, scale=1.0))
            assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n" and font_status == "resolved"
            results["raster_png_with_stroke_shadow"] = {
                **_run_case("带描边阴影 120 字 PNG 光栅渲染", lambda: render_preview_png(service, TextRenderPreviewRequest(entity=er, scale=1.0)), 30, 3, 1),
                "png_byte_size": len(png_bytes),
                "line_count": lines,
                "scale": 1.0,
            }

        try:
            app.state.project_service.close_project()
        except Exception:
            pass
    finally:
        clear_text_render_caches()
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
        for _ in range(6):
            try:
                shutil.rmtree(tmp_root, ignore_errors=False)
                break
            except FileNotFoundError:
                break
            except PermissionError:
                gc.collect()
                time.sleep(0.3)
        temp_removed = not tmp_root.exists()

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "pure_cpu": True,
        "gpu_used": False,
        "note": "全部测试字体由 fontTools 在临时目录现场合成；未复制或分发任何系统字体。未使用 GPU 加速。",
        "environment": {
            "cpu_model": _cpu_name(),
            "logical_cores": os.cpu_count(),
            "python_version": sys.version,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "total_ram_gb": _total_ram_gb(),
        },
        "benchmarks": results,
        "cleanup": {
            "temp_root": str(tmp_root),
            "temp_root_removed": temp_removed,
            "dvds_home_env": os.environ.get("DVDS_HOME"),
        },
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Benchmark written to {out_path}; temp_root_removed={temp_removed}")
    return 0 if temp_removed else 1


if __name__ == "__main__":
    raise SystemExit(main())
