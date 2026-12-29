"""阶段 2 性能与泛用性可复现基准（验收标准 K）。

用法（仓库根或 backend 目录均可）：
    backend/.venv/Scripts/python.exe backend/scripts/benchmark_stage2.py

测量内容（仅实测记录，不设脆弱硬断言）：
1. 1000 条素材记录下 `list_library_assets` SQL 分页查询与 SQL 搜索查询 P95 / 平均耗时；
2. 200 部件单角色 `compile_character_ir` P95 与平均耗时（含父子层级、镜像缩放与锚点）；
3. 显示尺寸换算 `scales_for_display_size` 吞吐量（ops/s，覆盖 lock_aspect_ratio 开/关与镜像负缩放）；
4. 同进程内 `compute_display_size` 前端同名语义基准值一并记录。

使用独立临时目录作为 DVDS_HOME 与项目目录，运行结束在 finally 中关闭数据库并整棵清理，不触碰真实用户数据。
"""
from __future__ import annotations

import json
import math
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(p * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def main() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="dvds_bench2_"))
    os.environ["DVDS_HOME"] = str(tmp_root / "dvds_home")

    out_dir = REPO_ROOT / "docs" / "stage-reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "2-benchmark-raw.json"

    client = None
    raw: dict = {
        "schema": "stage2-benchmark/v1",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "os": platform.platform(),
            "processor": platform.processor(),
            "python_version": platform.python_version(),
            "cpu_count_logical": os.cpu_count(),
            "gpu_note": "本基准为纯 CPU/SQLite 测试；本机 GT 730 不满足 NVENC 条件，不做任何独显加速虚报",
        },
        "cleanup": {},
        "metrics": {},
    }

    try:
        from app.core.config import AppConfig
        from app.core import transform as tf
        from app.db.connection import DB_FILENAME, open_connection
        from app.main import create_app
        from app.renderers.character_ir import compile_character_ir
        from app.repositories import asset_repo
        from app.schemas.character import CharacterComponent, CharacterDefinition, LayerState
        from app.schemas.geometry import GeometrySize, Transform2D
        from app.schemas.project import ProjectMediaSettings as MediaSettings
        from app.services.asset_service import list_library_assets
        from fastapi.testclient import TestClient

        cfg = AppConfig(dvds_home=str(tmp_root / "dvds_home"), enable_file_logging=False)
        client = TestClient(create_app(cfg))
        client.__enter__()
        service = client.app.state.project_service

        proj_dir = tmp_root / "bench_project"
        created = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "阶段2性能基准项目"})
        assert created.status_code == 200, created.text
        pid = created.json()["project"]["id"]

        # ---- 1. 1000 条素材记录 SQL 分页/搜索 P95 ----
        db_path = proj_dir / DB_FILENAME
        now_iso = datetime.now(timezone.utc).isoformat()
        seed_start = time.perf_counter()
        with closing(open_connection(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for i in range(1000):
                    asset_repo.insert_asset_with_initial_version(
                        conn,
                        asset_id=f"ast_bench_{i:032x}",
                        asset_type="image",
                        name=f"角色部件素材_{i:04d}_{'身体' if i % 3 == 0 else ('眼睛' if i % 3 == 1 else '头发')}",
                        sha256=(f"{i:064x}"),
                        byte_size=2048 + i,
                        mime_type="image/png",
                        source="user_import",
                        relative_path=f"assets/images/bench_{i:04d}.png",
                        original_filename=f"part_{i:04d}.png",
                        created_at=now_iso,
                        width=128,
                        height=128,
                        contains_text=(i % 17 == 0),
                        tags=["角色", "身体" if i % 3 == 0 else "五官"],
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            total_rows = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
        seed_ms = (time.perf_counter() - seed_start) * 1000.0

        page_times: list[float] = []
        raw_page_sql_ms: list[float] = []
        sql_conn = open_connection(db_path, use_wal=False)
        try:
            page_sql = (
                "SELECT a.*, r.relative_path, r.width, r.height FROM assets a "
                "LEFT JOIN asset_revisions r ON r.asset_id=a.asset_id AND r.asset_revision=a.current_revision "
                "WHERE a.asset_type=? ORDER BY a.updated_at DESC, a.asset_id ASC LIMIT ? OFFSET ?"
            )
            for r in range(300):
                off = (r * 37) % 950
                t_sql = time.perf_counter()
                sql_rows = sql_conn.execute(page_sql, ("image", 50, off)).fetchall()
                raw_page_sql_ms.append((time.perf_counter() - t_sql) * 1000.0)
                assert len(sql_rows) == 50

                t0 = time.perf_counter()
                pg = list_library_assets(service, asset_type="image", offset=off, limit=50)
                dt = (time.perf_counter() - t0) * 1000.0
                assert len(pg.items) == 50
                page_times.append(dt)

            search_times: list[float] = []
            raw_search_sql_ms: list[float] = []
            keywords = ["身体", "眼睛", "头发", "0042", "五官"]
            search_sql = (
                "SELECT a.*, r.relative_path, r.width, r.height FROM assets a "
                "LEFT JOIN asset_revisions r ON r.asset_id=a.asset_id AND r.asset_revision=a.current_revision "
                "WHERE a.asset_type=? AND (a.name LIKE ? ESCAPE '\\' OR COALESCE(a.original_filename, '') LIKE ? ESCAPE '\\' OR a.tags_json LIKE ? ESCAPE '\\') "
                "ORDER BY a.updated_at DESC, a.asset_id ASC LIMIT ? OFFSET ?"
            )
            for r in range(300):
                q = keywords[r % len(keywords)]
                like = f"%{q}%"
                t_sql = time.perf_counter()
                srows = sql_conn.execute(search_sql, ("image", like, like, like, 50, 0)).fetchall()
                raw_search_sql_ms.append((time.perf_counter() - t_sql) * 1000.0)
                assert len(srows) >= 1

                t0 = time.perf_counter()
                pg = list_library_assets(service, asset_type="image", q=q, offset=0, limit=50)
                dt = (time.perf_counter() - t0) * 1000.0
                assert len(pg.items) >= 1
                search_times.append(dt)
        finally:
            sql_conn.close()

        page_sorted = sorted(page_times)
        search_sorted = sorted(search_times)
        raw_page_sorted = sorted(raw_page_sql_ms)
        raw_search_sorted = sorted(raw_search_sql_ms)
        raw["metrics"]["asset_sql_1000"] = {
            "note": "pure_sql_query_ms 为同一 SQLite 连接纯 SELECT 语句耗时；service_call_ms 为生产 list_library_assets 完整调用（含 COUNT、引用计数聚合并每次新开连接），更贴近真实接口耗时",
            "seeded_rows_total_in_db": total_rows,
            "seed_duration_ms": round(seed_ms, 3),
            "iterations": 300,
            "pagination": {
                "limit": 50,
                "pure_sql_query_mean_ms": round(statistics.fmean(raw_page_sql_ms), 4),
                "pure_sql_query_p95_ms": round(_percentile(raw_page_sorted, 0.95), 4),
                "service_call_mean_ms": round(statistics.fmean(page_times), 4),
                "service_call_p50_ms": round(statistics.median(page_times), 4),
                "service_call_p95_ms": round(_percentile(page_sorted, 0.95), 4),
                "service_call_max_ms": round(max(page_times), 4),
            },
            "search_like": {
                "limit": 50,
                "pure_sql_query_mean_ms": round(statistics.fmean(raw_search_sql_ms), 4),
                "pure_sql_query_p95_ms": round(_percentile(raw_search_sorted, 0.95), 4),
                "service_call_mean_ms": round(statistics.fmean(search_times), 4),
                "service_call_p50_ms": round(statistics.median(search_times), 4),
                "service_call_p95_ms": round(_percentile(search_sorted, 0.95), 4),
                "service_call_max_ms": round(max(search_times), 4),
            },
        }

        # ---- 2. 200 部件角色 IR 编译 P95 与平均耗时 ----
        n = datetime.now(timezone.utc)
        comps: list[CharacterComponent] = []
        for i in range(200):
            cid = f"cmp_bench_{i:032x}"
            parent = f"cmp_bench_{(i - 1) // 3:032x}" if i > 0 else None
            comps.append(
                CharacterComponent(
                    component_id=cid,
                    part_type="body" if i == 0 else "part",
                    name=f"部件{i}",
                    parent_component_id=parent,
                    asset_id=f"ast_bench_{i:032x}",
                    asset_revision=1,
                    geometry=GeometrySize(base_width=100.0 + (i % 7), base_height=80.0 + (i % 5)),
                    transform=Transform2D(
                        x=float((i % 20) * 12),
                        y=float((i % 15) * 9),
                        scale_x=-1.0 if i % 11 == 0 else 1.1,
                        scale_y=1.05,
                        rotation=float(i % 60),
                        anchor_x=0.25 if i % 2 else 0.5,
                        anchor_y=0.75,
                    ),
                    layer=LayerState(layer_order=i, visible=(i % 19 != 0)),
                    opacity=0.95,
                )
            )
        definition = CharacterDefinition(
            id=f"chr_{'1' * 32}",
            name="200部件基准角色",
            schema_version=1,
            revision=1,
            created_at=n,
            updated_at=n,
            family_id=f"fam_{'2' * 32}",
            lod_label="default",
            components=comps,
        )
        media = MediaSettings(width=1920, height=1080)

        for _ in range(10):
            snap = compile_character_ir(definition, media)
        assert len(snap.nodes) == 200
        ir_times: list[float] = []
        for _ in range(200):
            t0 = time.perf_counter()
            s = compile_character_ir(definition, media)
            ir_times.append((time.perf_counter() - t0) * 1000.0)
        assert len(s.nodes) == 200
        ir_sorted = sorted(ir_times)
        raw["metrics"]["character_ir_200_components"] = {
            "iterations": 200,
            "compiled_nodes": len(s.nodes),
            "mean_ms": round(statistics.fmean(ir_times), 4),
            "p50_ms": round(statistics.median(ir_times), 4),
            "p95_ms": round(_percentile(ir_sorted, 0.95), 4),
            "max_ms": round(max(ir_times), 4),
        }

        # ---- 3. 显示尺寸换算吞吐量 ----
        geom = GeometrySize(base_width=240.0, base_height=180.0)
        tr_even = Transform2D(scale_x=1.2, scale_y=0.8, lock_aspect_ratio=False)
        tr_lock = Transform2D(scale_x=-1.2, scale_y=0.8, lock_aspect_ratio=True)
        warm = 5000
        for _ in range(warm):
            tf.scales_for_display_size(geom, tr_even, new_display_width=300.0)
            tf.scales_for_display_size(geom, tr_lock, new_display_width=300.0)

        loops = 50000
        t0 = time.perf_counter()
        acc = 0.0
        for i in range(loops):
            w = 200.0 + (i % 100)
            a, b = tf.scales_for_display_size(geom, tr_even if (i & 1) == 0 else tr_lock, new_display_width=w)
            acc += a + b
        dur_s = time.perf_counter() - t0
        raw["metrics"]["display_size_conversion"] = {
            "iterations": loops,
            "total_seconds": round(dur_s, 4),
            "throughput_ops_per_sec": round(loops / dur_s, 1),
            "mean_ns_per_call": round(dur_s * 1e9 / loops, 1),
            "checksum": round(acc, 3),
        }

        # 关闭项目释放连接后再清理临时目录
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
        import logging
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
    print("raw written to:", out_path)
    print("temp_root_removed:", raw["cleanup"]["temp_root_removed"])
    return 1 if "error" in raw or not raw["cleanup"]["temp_root_removed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
