"""阶段 6 纯 CPU 性能基准（结果写 docs/stage-reports/6-benchmark-raw.json）。

测量项（对应锁定方案 6-T4.2 / J）：
1. 200 项混合 DSL（seconds + frames + audio_relative 锚点）编译 + 语义预检（100 次 mean/p95，门槛 mean < 200ms）；
2. 1000 项 DSL 纯编译（semantic_check=False，50 次 mean/p95，门槛 mean < 150ms）；
3. Mock 指令解析 propose 服务调用（含编译与预检，50 次 mean/p95，门槛 mean < 300ms）；
4. Mock 256×256 PNG 纯内存生成与 base64（50 次 mean/p95，门槛 mean < 50ms）；
5. DPAPI 密钥加密+解密往返 与 配置 get/put（app.db 临时实例，各 50 次）；
6. AI propose HTTP API TestClient 延迟 p95（临时 DVDS_HOME，50 次，门槛 p95 < 500ms）。

全部数据仅在内存与系统临时目录（%TEMP%）生成，finally 清理临时根并核验 temp_root_removed=true。
不调用任何 GPU 推理、不访问外网、不写真实 %LOCALAPPDATA%\\2dvds。
"""
from __future__ import annotations

import gc
import logging
import json
import math
import platform
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
for p in (str(BACKEND_DIR), str(BACKEND_DIR / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from test_stage6_t2_dsl import _full_env  # noqa: E402
from app.core.dpapi import decrypt_secret, encrypt_secret, is_dpapi_supported  # noqa: E402
from app.schemas.model_adapter import (  # noqa: E402
    AiTimelineProposalRequest,
    ImageGenerationRequest,
    ModelAdapterProfilePutRequest,
)
from app.services import ai_timeline_service, model_config_service as mcs  # noqa: E402
from app.services.system_service import get_hardware_profile  # noqa: E402


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(p * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _stats(vals_ms: list[float], warmup: int, extra: dict | None = None) -> dict:
    s = sorted(vals_ms)
    out = {
        "iterations": len(vals_ms),
        "warmup_iterations": warmup,
        "mean_ms": round(statistics.fmean(vals_ms), 4) if vals_ms else 0.0,
        "median_ms": round(statistics.median(vals_ms), 4) if vals_ms else 0.0,
        "p95_ms": round(_pct(s, 0.95), 4),
        "min_ms": round(s[0], 4) if s else 0.0,
        "max_ms": round(s[-1], 4) if s else 0.0,
    }
    if extra:
        out.update(extra)
    return out


def _time_loop(fn, iterations: int, warmup: int = 3) -> list[float]:
    for _ in range(warmup):
        fn()
    vals = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        vals.append((time.perf_counter() - t0) * 1000.0)
    return vals


def _mixed_200_doc(char_name: str, clip_id: str) -> dict:
    items: list[dict] = []
    # 前 150 项使用互斥连续区间避免跨目标硬重叠，seconds 与 frames 混合
    for i in range(150):
        base = i * 0.6
        if i % 3 == 0:
            items.append({
                "kind": "motion", "target": char_name, "time_mode": "seconds",
                "start": f"{base:.3f}", "duration": "0.4",
                "params": {"kind": "transform", "target_x": float(i % 20)},
            })
        elif i % 3 == 1:
            # frames 模式必须使用 start_frame/duration_frames，帧起点互不重叠
            items.append({
                "kind": "motion", "target": char_name, "time_mode": "frames",
                "start_frame": int(round(base * 24)), "duration_frames": 9,
                "params": {"kind": "transform", "target_rotation": float(i % 45)},
            })
        else:
            items.append({
                "kind": "camera", "target": "camera", "time_mode": "seconds",
                "start": f"{base:.3f}", "duration": "0.4",
                "params": {"kind": "camera_zoom", "target_zoom": 1.1},
            })
    # 后 50 项音频锚点偏移（放在 200s 之后连续不重叠区间）
    for k in range(50):
        items.append({
            "kind": "motion", "target": char_name, "time_mode": "seconds",
            "duration": "0.4",
            "anchor": {"mode": "audio_relative", "audio_clip_instance_id": clip_id, "offset": f"{200 + k:.1f}"},
            "params": {"kind": "transform", "target_y": float(k)},
        })
    return {"version": 1, "name": "bench_mixed_200", "seed": 42, "items": items}


def _pure_1000_doc(char_name: str) -> dict:
    return {
        "version": 1, "name": "bench_pure_1000", "seed": 7,
        "items": [
            {
                "kind": "motion", "target": char_name, "start": f"{i}.0", "duration": "0.5",
                "params": {"kind": "transform", "target_x": float(i % 100)},
            }
            for i in range(1000)
        ],
    }


def main() -> int:
    out_path = REPO_ROOT / "docs" / "stage-reports" / "6-benchmark-raw.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp_root = Path(tempfile.mkdtemp(prefix="dvds_s6_bench_"))
    hw = get_hardware_profile()
    report: dict = {
        "benchmark": "stage6_pure_cpu",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor(),
        "hardware": {
            "cpu_logical_cores": hw.cpu_logical_cores,
            "total_memory_mb": hw.total_memory_mb,
            "gpus": [g.model_dump(mode="json") for g in hw.gpus],
        },
        "pure_cpu": True,
        "gpu_used": False,
        "external_network_used": False,
        "metrics": {},
        "thresholds": {
            "mixed_200_mean_ms_max": 200.0,
            "pure_1000_mean_ms_max": 150.0,
            "propose_service_mean_ms_max": 300.0,
            "mock_png_mean_ms_max": 50.0,
            "dpapi_roundtrip_mean_ms_max": 20.0,
            "config_get_put_mean_ms_max": 50.0,
            "http_propose_p95_ms_max": 500.0,
        },
    }
    exit_code = 1
    svc = None
    try:
        from app.core.dsl_compiler import compile_animation_dsl
        from app.schemas.dsl import AnimationDslDocument

        env = _full_env(temp_root, "bench_proj")
        client = env["client"]
        pid, sid, clip_id, char_name = env["pid"], env["sid"], env["clip_id"], env["char_name"]
        svc = client.app.state.project_service
        app_db = svc.app_db

        # 启用内置 Mock（临时 app.db 实例）
        for key, model in [("text.mock_dsl", "mock-dsl-v1"), ("image.mock", "mock-image-v1")]:
            cur = mcs.get_profile(app_db, key)
            mcs.put_profile(
                app_db, key,
                ModelAdapterProfilePutRequest(
                    enabled=True, model_name=model, base_url="", device="cpu",
                    vram_budget_mb=cur.vram_budget_mb, allow_cpu_fallback=True,
                    timeout_sec=60, seed=42, temperature=0.2, api_key_env_var="",
                ),
                hw,
            )

        # 1. 200 项混合 DSL 编译 + 语义预检（100 次）
        mixed_doc = AnimationDslDocument.model_validate(_mixed_200_doc(char_name, clip_id))
        if True:
            from contextlib import closing
            from app.services import motion_service as msvc, scene_service as sservice
            with closing(msvc._open_conn(svc)) as conn:
                nodes_obj = sservice._get_defn_or_404(conn, sid).nodes
            audio_map = {}
            from app.services import motion_service as _ms, scene_snapshot_service as ssnap
            from contextlib import closing
            with closing(_ms._open_conn(svc)) as conn:
                audio_map = ssnap.read_audio_anchor_map_conn(conn, sid)

            vals_mixed = _time_loop(
                lambda: compile_animation_dsl(
                    mixed_doc, nodes=nodes_obj,
                    fps_num=24, fps_den=1, audio_clip_starts_us=audio_map,
                    existing_events=[], semantic_check=True,
                ),
                iterations=100, warmup=5,
            )
            # 2. 1000 项纯编译（semantic_check=False，50 次）
            pure_doc = AnimationDslDocument.model_validate(_pure_1000_doc(char_name))
            vals_1000 = _time_loop(
                lambda: compile_animation_dsl(
                    pure_doc, nodes=nodes_obj, fps_num=24, fps_den=1,
                    audio_clip_starts_us={}, existing_events=[], semantic_check=False,
                ),
                iterations=50, warmup=3,
            )
            # 3. propose 服务调用（50 次）
            prompt = f"{char_name}开心 持续0.5秒；{char_name}旋转45度 持续0.5秒；镜头推近到1.3 持续0.5秒"
            cur_tl_rev = int(client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"])
            vals_svc = _time_loop(
                lambda: ai_timeline_service.propose_ai_timeline(
                    svc, sid, AiTimelineProposalRequest(prompt=prompt, profile_key="text.mock_dsl", seed=42, base_timeline_revision=cur_tl_rev),
                ),
                iterations=50, warmup=3,
            )
            # 4. Mock PNG 256x256 内存生成 + base64（50 次）
            vals_png = _time_loop(
                lambda: mcs.run_image_generation(
                    app_db, ImageGenerationRequest(profile_key="image.mock", prompt="蓝白方块头像", width=256, height=256, seed=42),
                    hw,
                ),
                iterations=50, warmup=5,
            )
            # 5. DPAPI 往返 & 配置 get/put（50 次）
            secret = "sk-bench-DPAPI-secret-0123456789abcdef"
            vals_dpapi = _time_loop(
                lambda: decrypt_secret(encrypt_secret(secret)),
                iterations=50, warmup=5,
            )
            assert decrypt_secret(encrypt_secret(secret)) == secret
            put_req = ModelAdapterProfilePutRequest(
                enabled=True, model_name="mock-dsl-v1", base_url="", device="cpu",
                vram_budget_mb=2048, allow_cpu_fallback=True, timeout_sec=60,
                seed=42, temperature=0.2, api_key_env_var="",
            )
            vals_kv = _time_loop(
                lambda: (mcs.put_profile(app_db, "text.mock_dsl", put_req, hw), mcs.get_profile(app_db, "text.mock_dsl")),
                iterations=50, warmup=5,
            )
            # 6. HTTP propose TestClient（50 次）
            vals_http = _time_loop(
                lambda: _http_propose(client, pid, sid, prompt),
                iterations=50, warmup=5,
            )

        report["metrics"]["mixed_200_compile_preflight"] = _stats(vals_mixed, 5, {"items": 200, "semantic_check": True})
        report["metrics"]["pure_1000_compile"] = _stats(vals_1000, 3, {"items": 1000, "semantic_check": False})
        report["metrics"]["propose_service"] = _stats(vals_svc, 3, {"prompt": prompt})
        report["metrics"]["mock_png_256_base64"] = _stats(vals_png, 5, {"width": 256, "height": 256, "persisted": False})
        report["metrics"]["dpapi_roundtrip"] = _stats(vals_dpapi, 5, {"dpapi_supported": is_dpapi_supported()})
        report["metrics"]["config_get_put"] = _stats(vals_kv, 5, {"store": "temporary app.db KV"})
        report["metrics"]["http_propose_testclient"] = _stats(vals_http, 5, {"endpoint": "POST /api/v1/projects/{pid}/scenes/{sid}/ai-timeline/propose"})

        m = report["metrics"]
        th = report["thresholds"]
        checks = {
            "mixed_200_mean_ok": m["mixed_200_compile_preflight"]["mean_ms"] < th["mixed_200_mean_ms_max"],
            "pure_1000_mean_ok": m["pure_1000_compile"]["mean_ms"] < th["pure_1000_mean_ms_max"],
            "propose_service_mean_ok": m["propose_service"]["mean_ms"] < th["propose_service_mean_ms_max"],
            "mock_png_mean_ok": m["mock_png_256_base64"]["mean_ms"] < th["mock_png_mean_ms_max"],
            "dpapi_roundtrip_mean_ok": m["dpapi_roundtrip"]["mean_ms"] < th["dpapi_roundtrip_mean_ms_max"],
            "config_get_put_mean_ok": m["config_get_put"]["mean_ms"] < th["config_get_put_mean_ms_max"],
            "http_propose_p95_ok": m["http_propose_testclient"]["p95_ms"] < th["http_propose_p95_ms_max"],
        }
        report["checks"] = checks
        report["all_thresholds_passed"] = all(checks.values())
        exit_code = 0 if report["all_thresholds_passed"] else 2
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        exit_code = 3
    finally:
        try:
            if svc is not None:
                svc.close_project()
        except Exception:
            pass
        gc.collect()
        for lg in (logging.getLogger("dvds"), logging.getLogger()):
            for h in list(lg.handlers):
                if isinstance(h, logging.FileHandler):
                    try:
                        h.close()
                        lg.removeHandler(h)
                    except Exception:
                        pass
        for _ in range(8):
            shutil.rmtree(temp_root, ignore_errors=True)
            if not temp_root.exists():
                break
            time.sleep(0.3)
        report["cleanup"] = {
            "temp_root": str(temp_root),
            "temp_root_removed": not temp_root.exists(),
            "pure_cpu": True,
            "gpu_used": False,
        }
        if not report["cleanup"]["temp_root_removed"]:
            report["all_thresholds_passed"] = False
            exit_code = 4
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

    print(json.dumps({k: v for k, v in report.get("metrics", {}).items()}, ensure_ascii=False, indent=2))
    print("ALL_PASSED=", report.get("all_thresholds_passed"), "CLEANUP=", report["cleanup"], "EXIT=", exit_code)
    return exit_code


def _scene_nodes(sid: str, client, pid: str):
    from app.schemas.scene import SceneNode
    from pydantic import TypeAdapter
    r = client.get(f"/api/v1/projects/{pid}/scenes/{sid}")
    raw_nodes = r.json()["scene"]["nodes"]
    return TypeAdapter(list[SceneNode]).validate_python(raw_nodes)


def _http_propose(client, pid: str, sid: str, prompt: str) -> None:
    r = client.post(
        f"/api/v1/projects/{pid}/scenes/{sid}/ai-timeline/propose",
        json={"prompt": prompt, "profile_key": "text.mock_dsl", "seed": 42, "base_timeline_revision": client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"]},
    )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP propose failed {r.status_code}: {r.text[:200]}")


if __name__ == "__main__":
    raise SystemExit(main())
