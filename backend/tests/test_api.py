"""FastAPI HTTP 接口、统一错误契约、request_id 与运行目录隔离测试。"""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import AppConfig, load_config_from_env
from app.main import create_app
from app.schemas.api import ErrorResponse
from app.schemas.persistence import (
    CloseProjectResponse,
    CurrentProjectResponse,
    HealthResponse,
    OpenProjectResult,
    SaveProjectResult,
)


def make_client(tmp_path: Path) -> TestClient:
    cfg = AppConfig(dvds_home=str(tmp_path / "isolated_dvds_home"), enable_file_logging=True)
    app = create_app(config=cfg)
    return TestClient(app)


def test_health_and_full_http_lifecycle(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    with client:
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        assert HealthResponse.model_validate(h.json()).status == "ok"
        assert h.headers.get("x-request-id")
        # 运行目录在 tmp 下创建
        assert (tmp_path / "isolated_dvds_home" / "logs").is_dir()

        proj_dir = tmp_path / "http_project"
        r_create = client.post(
            "/api/v1/projects",
            json={"directory": str(proj_dir), "name": "HTTP 项目", "settings": {"width": 1920, "height": 1080}},
        )
        assert r_create.status_code == 200, r_create.text
        opened = OpenProjectResult.model_validate(r_create.json())
        assert opened.project.revision == 1

        r_get = client.get("/api/v1/projects/current")
        assert r_get.status_code == 200
        current = CurrentProjectResponse.model_validate(r_get.json())
        assert current.project.name == "HTTP 项目"

        r_save = client.put(
            "/api/v1/projects/current",
            json={"base_revision": 1, "command_id": uuid.uuid4().hex, "description": "HTTP 修改"},
        )
        assert r_save.status_code == 200
        saved = SaveProjectResult.model_validate(r_save.json())
        assert saved.revision == 2 and saved.project.description == "HTTP 修改"

        r_close = client.post("/api/v1/projects/close")
        assert CloseProjectResponse.model_validate(r_close.json()).closed is True

        # 非项目目录返回 404 且符合统一 ErrorResponse
        not_proj = tmp_path / "plain_folder"
        not_proj.mkdir()
        r_404 = client.post("/api/v1/projects/open", json={"directory": str(not_proj)})
        assert r_404.status_code == 404
        err404 = ErrorResponse.model_validate(r_404.json())
        assert err404.error.code == "DB_NOT_FOUND"
        assert err404.error.request_id == r_404.headers["x-request-id"]

        # 重新打开并测试 revision 冲突 409
        r_reopen = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
        assert r_reopen.status_code == 200
        r_409 = client.put(
            "/api/v1/projects/current",
            json={"base_revision": 1, "command_id": uuid.uuid4().hex, "description": "过期版本"},
        )
        assert r_409.status_code == 409
        err409 = ErrorResponse.model_validate(r_409.json())
        assert err409.error.code == "REVISION_CONFLICT"
        assert err409.error.request_id == r_409.headers["x-request-id"]

        # 校验错误 422（奇数分辨率、未知多余字段）
        r_422 = client.put(
            "/api/v1/projects/current",
            json={
                "base_revision": 2,
                "command_id": uuid.uuid4().hex,
                "settings": {"width": 1281, "height": 720},
                "hacker_field": True,
            },
        )
        assert r_422.status_code == 422
        err422 = ErrorResponse.model_validate(r_422.json())
        assert err422.error.code == "REQUEST_VALIDATION_ERROR"
        assert len(err422.error.details) >= 1

        # 请求未打开项目时读取返回 409 PROJECT_NOT_OPEN
        client.post("/api/v1/projects/close")
        r_not_open = client.get("/api/v1/projects/current")
        assert r_not_open.status_code == 409
        assert ErrorResponse.model_validate(r_not_open.json()).error.code == "PROJECT_NOT_OPEN"
