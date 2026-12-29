"""阶段 2 角色定义、部件装配与角色 JSON 快照强类型 Schema。

纪律：
- 区分角色资产定义（CharacterDefinition）与未来的场景实例（阶段 3 不在此处建模）；
- 部件只绑定项目内不可变素材版本 (asset_id, asset_revision)，不存图片绝对路径；
- 基础几何尺寸 GeometrySize 与显示尺寸分离，显示尺寸由 transform.scale 派生；
- 无 dict / Any 字段，extra='forbid'。
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .api import ApiWarning
from .asset import validate_project_relative_path
from .base import BaseSchema, EntityMeta, ID_PATTERN
from .geometry import GeometrySize, LayerState, Transform2D
from .persistence import ProjectSnapshotHeader
from .time import Viseme

COMMAND_ID_PATTERN = r"^[A-Za-z0-9_-]{8,128}$"
PART_TYPE_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
LOD_LABEL_PATTERN = r"^[A-Za-z0-9_-]{1,40}$"
VIEW_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,39}$"


class CharacterComponent(BaseSchema):
    """角色内部一个部件（组件定义，父指针只在同一角色内有效）。"""

    component_id: str = Field(pattern=ID_PATTERN)
    part_type: str = Field(pattern=PART_TYPE_PATTERN)
    name: str = Field(min_length=1, max_length=200)
    parent_component_id: str | None = Field(default=None, pattern=ID_PATTERN)
    asset_id: str = Field(pattern=ID_PATTERN)
    asset_revision: int = Field(ge=1)
    geometry: GeometrySize
    transform: Transform2D = Field(default_factory=Transform2D)
    layer: LayerState = Field(default_factory=LayerState)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    viseme: Viseme | None = None


class CharacterDefinition(EntityMeta):
    """角色资产定义聚合（EntityMeta.id 即 character_id）。family_id 标识跨 LOD 共享的角色身份。"""

    type: Literal["character"] = "character"
    family_id: str = Field(pattern=ID_PATTERN)
    lod_label: str = Field(default="default", pattern=LOD_LABEL_PATTERN)
    description: str = Field(default="", max_length=2000)
    view_key: str = Field(default="front", pattern=VIEW_KEY_PATTERN)
    components: list[CharacterComponent] = Field(default_factory=list, max_length=2000)


class CharacterListItem(BaseSchema):
    character_id: str = Field(pattern=ID_PATTERN)
    family_id: str = Field(pattern=ID_PATTERN)
    lod_label: str = Field(pattern=LOD_LABEL_PATTERN)
    name: str
    description: str = ""
    view_key: str = "front"
    schema_version: int = Field(ge=1)
    revision: int = Field(ge=1)
    component_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime


class CharacterPage(BaseSchema):
    items: list[CharacterListItem] = Field(default_factory=list)
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1, le=200)


class CreateCharacterRequest(BaseSchema):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    family_id: str | None = Field(default=None, pattern=ID_PATTERN)
    lod_label: str = Field(default="default", pattern=LOD_LABEL_PATTERN)
    view_key: str = Field(default="front", pattern=VIEW_KEY_PATTERN)
    components: list[CharacterComponent] = Field(default_factory=list, max_length=2000)


class DeriveLodRequest(BaseSchema):
    name: str = Field(min_length=1, max_length=200)
    lod_label: str = Field(pattern=LOD_LABEL_PATTERN)
    copy_components: bool = True


class SaveCharacterRequest(BaseSchema):
    base_revision: int = Field(ge=1)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    view_key: str = Field(default="front", pattern=VIEW_KEY_PATTERN)
    components: list[CharacterComponent] = Field(default_factory=list, max_length=2000)


class SaveCharacterResult(BaseSchema):
    committed: bool
    snapshot_synced: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    character: CharacterDefinition
    warnings: list[ApiWarning] = Field(default_factory=list)


class CharacterDeleteResult(BaseSchema):
    deleted: bool
    character_id: str = Field(pattern=ID_PATTERN)
    quarantined_snapshot: str | None = None


class CharacterSnapshotFile(BaseSchema):
    """characters/<character_id>.json 信封；序列化使用 by_alias=True 输出 _snapshot。"""

    snapshot_info: ProjectSnapshotHeader = Field(alias="_snapshot")
    data: CharacterDefinition

    model_config = {
        **BaseSchema.model_config,
        "populate_by_name": True,
    }


class CharacterSnapshotStatusResponse(BaseSchema):
    character_id: str = Field(pattern=ID_PATTERN)
    relative_path: str
    db_revision: int = Field(ge=1)
    snapshot_revision: int | None = Field(default=None, ge=1)
    file_revision: int | None = Field(default=None, ge=1)
    status: Literal["pending_export", "synced", "export_failed"]
    content_sha256: str | None = None
    last_error: str | None = None

    @property
    def is_file_synced(self) -> bool:
        return self.status == "synced" and self.snapshot_revision == self.db_revision and self.file_revision == self.db_revision


class CharacterPreviewRequest(BaseSchema):
    definition: CharacterDefinition
    time_us: int = Field(default=0, ge=0)
    seed: int = 0


def character_snapshot_relative_path(character_id: str) -> str:
    return validate_project_relative_path(f"characters/{character_id}.json")
