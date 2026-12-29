"""真实 Uvicorn 进程启动、TCP HTTP 请求与干净退出冒烟测试（全部目录隔离在 tmp_path）。"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_real_uvicorn_http_server_roundtrip(tmp_path: Path) -> None:
    port = _pick_free_port()
    dvds_home = tmp_path / "uvicorn_dvds_home"
    proj_dir = tmp_path / "uvicorn_project"
    backend_dir = Path(__file__).resolve().parents[1]

    env = dict(os.environ)
    env["DVDS_HOME"] = str(dvds_home)
    env["PYTHONPATH"] = str(backend_dir)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(backend_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                pytest.fail(f"Uvicorn 提前退出（code={proc.returncode}）：\n{out.decode('utf-8', 'replace')}\n{err.decode('utf-8', 'replace')}")
            try:
                resp = httpx.get(f"{base_url}/api/v1/health", timeout=1.0)
                if resp.status_code == 200:
                    ready = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)

        assert ready, "Uvicorn 15 秒内未就绪"

        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            create = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "真机Uvicorn项目"})
            assert create.status_code == 200, create.text
            save = client.put(
                "/api/v1/projects/current",
                json={"base_revision": 1, "command_id": "uvicorn_smoke_cmd_001", "name": "真机保存成功"},
            )
            assert save.status_code == 200, save.text
            assert save.json()["revision"] == 2
            close = client.post("/api/v1/projects/close")
            assert close.status_code == 200 and close.json()["closed"] is True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    assert (dvds_home / "logs").is_dir(), "真实服务启动时应在指定 DVDS_HOME 下创建日志目录"
    assert (dvds_home / "logs" / "dvds.log.jsonl").is_file(), "lifespan 启动后应成功挂载 JSONL 文件日志"
    assert (proj_dir / "project.sqlite3").is_file()
