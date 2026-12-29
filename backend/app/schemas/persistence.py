"""持久化与项目服务相关的请求/响应 Schema（同样遵循强类型与严格字段约束）。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from .api import ApiWarning
from .base import BaseSchema
from .project import ProjectEntity, ProjectMediaSettings


class ProjectSnapshotHeader(BaseSchema):
    object_type: str
    object_id: str
    schema_version: int = Field(ge=1)
    revision: int = Field(ge=1)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProjectSnapshotFile(BaseSchema):
    """project.json 信封格式；序列化时使用 by_alias=True 输出 _snapshot。"""

    snapshot_info: ProjectSnapshotHeader = Field(alias="_snapshot")
    data: ProjectEntity

    model_config = {  # 与 BaseSchema 合并覆盖
        **BaseSchema.model_config,
        "populate_by_name": True,
    }


class CreateProjectRequest(BaseSchema):
    directory: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    settings: ProjectMediaSettings = Field(default_factory=ProjectMediaSettings)


class OpenProjectRequest(BaseSchema):
    directory: str = Field(min_length=1)
    # 旧版数据库结构升级（如 0001→0002）需用户显式确认；确认后先自动做在线保护备份再迁移
    confirm_migration: bool = False


class SaveProjectRequest(BaseSchema):
    base_revision: int = Field(ge=1)
    command_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,128}$")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    settings: ProjectMediaSettings | None = None
    default_font_id: str | None = Field(default=None, max_length=200)


class SaveProjectResult(BaseSchema):
    committed: bool
    snapshot_synced: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    project: ProjectEntity
    warnings: list[ApiWarning] = Field(default_factory=list)


class OpenProjectResult(BaseSchema):
    project: ProjectEntity
    session_id: str
    snapshots_repaired: bool = False
    warnings: list[ApiWarning] = Field(default_factory=list)
    default_font_id: str | None = None
    db_schema_version: int = Field(default=3, ge=1)
    migrated_from_db_version: int | None = None
    character_snapshots_repaired: int = Field(default=0, ge=0)
    scene_snapshots_repaired: int = Field(default=0, ge=0)


class CurrentProjectResponse(BaseSchema):
    project: ProjectEntity
    open_directory: str
    session_id: str | None = None
    default_font_id: str | None = None
    db_schema_version: int = Field(default=2, ge=1)


class CloseProjectResponse(BaseSchema):
    closed: bool


class HealthResponse(BaseSchema):
    status: Literal["ok"] = "ok"
    app_version: str = "0.1.0"
    core_schema_version: int = Field(default=1, ge=1)
