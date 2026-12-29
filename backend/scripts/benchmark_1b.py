"""阶段 1B 性能实测脚本（真实 Windows 环境测量，禁止编造结果）。

测量内容（对应路线设计 8.3 E.10）：
1. 系统字体全量扫描：首次冷扫描（fontTools 解析）与二次增量扫描（缓存命中跳过解析）的文件数与耗时。
2. 1000 条 assets + 1000 条 asset_references：按类型分页、按 asset_id 查引用、按来源查引用的延迟与 EXPLAIN QUERY PLAN 索引命中。
3. 单进程 Uvicorn 服务上，同时执行全量字体扫描与连续大文件 SHA-256 时，客户端真实测量 HTTP /api/v1/health 与 /api/v1/projects/health-check 请求延迟（ms）。
4. 子进程收尾：实测结束后终止 uvicorn，并校验无该 PID 或命令行含临时端口的残留进程。

运行：
    backend/.venv/Scripts/python.exe backend/scripts/benchmark_1b.py --output <result.json>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import AppConfig
from app.services.app_db_service import AppDbService
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, apply_migrations
from app.repositories import asset_repo
from app.services import font_service, system_service


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(method: str, url: str, timeout: float = 120.0) -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, data=b"{}" if method == "POST" else None)
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode("utf-8", errors="replace")[:300]}


def _percentiles(samples_ms: list[float]) -> dict:
    s = sorted(samples_ms)
    def pct(p: float) -> float:
        if not s:
            return 0.0
        k = max(0, min(len(s) - 1, int(math.ceil(p / 100.0 * len(s))) - 1))
        return round(s[k], 3)
    return {
        "count": len(s),
        "min_ms": round(s[0], 3) if s else 0.0,
        "mean_ms": round(statistics.mean(s), 3) if s else 0.0,
        "p50_ms": pct(50),
        "p95_ms": pct(95),
        "p99_ms": pct(99),
        "max_ms": round(s[-1], 3) if s else 0.0,
    }


def measure_font_scans(tmp_root: Path) -> dict:
    home = tmp_root / "dvds_home_fontbench"
    cfg = AppConfig(dvds_home=str(home), enable_file_logging=False)
    app_db = AppDbService(cfg)
    runs = []
    for idx in range(3):
        t0 = time.perf_counter()
        summary = font_service.scan_system_fonts(app_db)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        d = summary.model_dump(mode="json")
        d["wall_ms_measured"] = round(wall_ms, 2)
        runs.append(d)
    with app_db.connect() as conn:
        total_cached = int(conn.execute("SELECT COUNT(*) FROM system_fonts").fetchone()[0])
        distinct_families = int(conn.execute("SELECT COUNT(DISTINCT family_name) FROM system_fonts").fetchone()[0])
    return {
        "runs": runs,
        "app_db_cached_rows": total_cached,
        "distinct_families": distinct_families,
        "note": "第 1 次为冷缓存解析，第 2/3 次命中 (path,size,mtime) 缓存跳过 fontTools 解析",
    }


def measure_1000_asset_index(tmp_root: Path) -> dict:
    db_path = tmp_root / "asset_bench.sqlite3"
    now = "2026-12-29T00:00:00+00:00"
    with closing(open_connection(db_path)) as conn:
        apply_migrations(conn, PROJECT_MIGRATIONS_DIR)
        with immediate_transaction(conn) as tx:
            for i in range(1000):
                aid = f"ast_{i:06d}"
                sha = hashlib.sha256(f"content-{i}".encode()).hexdigest()
                atype = "font" if i % 5 == 0 else "image"
                asset_repo.insert_asset_with_initial_version(
                    tx,
                    asset_id=aid,
                    asset_type=atype,
                    name=f"基准素材-{i:04d}",
                    sha256=sha,
                    byte_size=1024 + i,
                    mime_type="font/ttf" if atype == "font" else "image/png",
                    source="user_import",
                    relative_path=f"assets/bench/{i:06d}.bin",
                    original_filename=f"asset_{i}.ttf",
                    created_at=f"2026-12-{(i % 28) + 1:02d}T12:{(i // 60) % 60:02d}:{i % 60:02d}+00:00",
                )
                ref_src = "project_font" if atype == "font" else "scene_background"
                ref_role = "font_file" if atype == "font" else "background_image"
                asset_repo.insert_reference(
                    tx,
                    source_type=ref_src,
                    source_id=f"src_{i % 250:04d}",
                    target_asset_id=aid,
                    target_asset_revision=1,
                    ref_role=ref_role,
                    created_at=now,
                )
        # 分页：按 asset_type 过滤分页（page 1, mid, tail）
        page_ms = []
        for offset in [0, 40, 120, 180] * 25:
            t0 = time.perf_counter()
            rows, total = asset_repo.list_assets_page(conn, asset_type="font", offset=offset, limit=50)
            page_ms.append((time.perf_counter() - t0) * 1000.0)
            assert total == 200 and len(rows) > 0
        # 按 target_asset_id 查引用
        ref_target_ms = []
        for k in range(100):
            aid = f"ast_{(k * 37) % 1000:06d}"
            t0 = time.perf_counter()
            r = asset_repo.list_references_for_asset(conn, aid)
            ref_target_ms.append((time.perf_counter() - t0) * 1000.0)
            assert len(r) == 1
        # 按 source_type + source_id 查引用
        ref_source_ms = []
        for k in range(100):
            sid = f"src_{(k * 5) % 250:04d}"
            t0 = time.perf_counter()
            rows = conn.execute(
                "SELECT * FROM asset_references WHERE source_type='project_font' AND source_id=? ORDER BY target_asset_id",
                (sid,),
            ).fetchall()
            ref_source_ms.append((time.perf_counter() - t0) * 1000.0)
            assert len(rows) > 0
        # 无过滤全表分页对照（对比 asset_type 索引效果）
        unfiltered_ms = []
        for offset in [0, 400, 800] * 20:
            t0 = time.perf_counter()
            asset_repo.list_assets_page(conn, asset_type=None, offset=offset, limit=50)
            unfiltered_ms.append((time.perf_counter() - t0) * 1000.0)

        def plan(sql: str, params: tuple = ()) -> list[str]:
            return [str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()]

        return {
            "dataset": "1000 assets (200 font / 800 image) + 1000 asset_revisions + 1000 asset_references",
            "filtered_type_pagination_ms": _percentiles(page_ms),
            "unfiltered_pagination_ms": _percentiles(unfiltered_ms),
            "reference_by_target_asset_id_ms": _percentiles(ref_target_ms),
            "reference_by_source_ms": _percentiles(ref_source_ms),
            "query_plans": {
                "filtered_pagination": plan("SELECT * FROM assets WHERE asset_type=? ORDER BY created_at DESC, asset_id LIMIT 50 OFFSET 40", ("font",)),
                "ref_by_target": plan("SELECT * FROM asset_references WHERE target_asset_id=?", ("ast_000001",)),
                "ref_by_source": plan("SELECT * FROM asset_references WHERE source_type='project_font' AND source_id=?", ("src_0001",)),
            },
        }


def measure_concurrent_health_latency(tmp_root: Path) -> dict:
    port = _free_port()
    home = tmp_root / "dvds_home_concurrent"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, DVDS_HOME=str(home), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    log_path = tmp_root / "uvicorn_bench.log"
    cmd = [
        sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory",
        "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
    ]
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(cmd, cwd=str(BACKEND_DIR), env=env, stdout=logf, stderr=subprocess.STDOUT)
        try:
            base = f"http://127.0.0.1:{port}"
            deadline = time.time() + 30
            while time.time() < deadline:
                try:
                    code, _ = _http_json("GET", f"{base}/api/v1/health", timeout=2)
                    if code == 200:
                        break
                except Exception:
                    time.sleep(0.2)
            else:
                raise RuntimeError("uvicorn 启动超时")

            errors: list[str] = []
            stop_flag = threading.Event()
            scan_result: dict = {}

            def run_scan() -> None:
                try:
                    code, body = _http_json("POST", f"{base}/api/v1/system/fonts/scan", timeout=120)
                    scan_result["status"] = code
                    scan_result["body"] = body
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"scan error: {exc}")
                finally:
                    stop_flag.set()

            def run_sha_loop() -> None:
                # 512 MB 临时文件连续 SHA-256，模拟并发磁盘 IO + CPU 哈希负载
                big_file = tmp_root / "sha_load_512m.bin"
                chunk = b"\xab" * (4 * 1024 * 1024)
                with open(big_file, "wb") as f:
                    for _ in range(128):
                        f.write(chunk)
                total_bytes = 0
                t0 = time.time()
                while not stop_flag.is_set() or total_bytes < 512 * 1024 * 1024:
                    with open(big_file, "rb") as rf:
                        while True:
                            data = rf.read(4 * 1024 * 1024)
                            if not data:
                                break
                            hashlib.sha256(data).hexdigest()
                            total_bytes += len(data)
                            if stop_flag.is_set() and total_bytes >= 512 * 1024 * 1024:
                                break
                    if stop_flag.is_set():
                        break
                try:
                    big_file.unlink()
                except OSError:
                    pass
                scan_result["sha_total_gib"] = round(total_bytes / (1024 ** 3), 3)
                scan_result["sha_elapsed_s"] = round(time.time() - t0, 3)

            t_scan = threading.Thread(target=run_scan)
            t_sha = threading.Thread(target=run_sha_loop)
            t_sha.start()
            t0_all = time.perf_counter()
            t_scan.start()

            health_ms: list[float] = []
            health_codes: list[int] = []
            while t_scan.is_alive():
                s0 = time.perf_counter()
                try:
                    code, _ = _http_json("GET", f"{base}/api/v1/health", timeout=10)
                    dt = (time.perf_counter() - s0) * 1000.0
                    health_ms.append(dt)
                    health_codes.append(code)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"health error: {exc}")
                time.sleep(0.01)

            t_scan.join(timeout=5)
            t_sha.join(timeout=60)
            total_concurrent_s = round(time.perf_counter() - t0_all, 3)

            # 项目未打开状态下 /api/v1/projects/health-check 的响应行为
            h_code, h_body = _http_json("GET", f"{base}/api/v1/projects/health-check")
            return {
                "uvicorn_pid": proc.pid,
                "port": port,
                "scan_response_status": scan_result.get("status"),
                "scan_duration_ms_reported_by_server": (scan_result.get("body") or {}).get("duration_ms"),
                "scan_scanned_files": (scan_result.get("body") or {}).get("scanned_files"),
                "sha_total_gib_processed": scan_result.get("sha_total_gib"),
                "concurrent_window_s": total_concurrent_s,
                "http_health_during_concurrency": {
                    **_percentiles(health_ms),
                    "all_200": all(c == 200 for c in health_codes) and len(health_codes) > 0,
                    "non_200_count": sum(1 for c in health_codes if c != 200),
                },
                "project_health_endpoint_status_when_no_project_open": h_code,
                "project_health_endpoint_body_when_no_project_open": h_body,
                "errors": errors,
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def verify_no_leftover_process(port: int) -> dict:
    # 查询命令行包含该临时端口的 python/uvicorn 进程（排除自身查询进程）
    ps = subprocess.run(
        [
            "powershell", "-NoProfile", "-Command",
            f"Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -like '*--port {port}*' -and $_.Name -like 'python*' }} | Select-Object -ExpandProperty ProcessId",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    leftover = [line.strip() for line in ps.stdout.splitlines() if line.strip().isdigit()]
    return {"port": port, "leftover_process_ids": leftover, "clean": len(leftover) == 0}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    tmp_root = Path(tempfile.mkdtemp(prefix="dvds_1b_bench_"))
    result: dict = {"temp_root": str(tmp_root), "started_at_local": time.strftime("%Y-%m-%d %H:%M:%S %Z")}
    try:
        result["hardware"] = system_service.get_hardware_profile().model_dump(mode="json")
        result["font_scans"] = measure_font_scans(tmp_root)
        result["asset_index_1000"] = measure_1000_asset_index(tmp_root)
        result["concurrency"] = measure_concurrent_health_latency(tmp_root)
        result["process_cleanup"] = verify_no_leftover_process(int(result["concurrency"]["port"]))
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        result["temp_root_removed"] = not tmp_root.exists()
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
