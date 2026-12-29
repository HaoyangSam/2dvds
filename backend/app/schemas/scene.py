"""场景定义、场景节点、相机与快照 Schema（强类型，无 dict/Any）。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from .api import ApiWarning
from .base import BaseSchema, EntityMeta, ID_PATTERN
from .character import COMMAND_ID_PATTERN
from .geometry import GeometrySize, LayerState, Transform2D
from .persistence import ProjectSnapshotHeader
from .text import ColorValue, TextNodeContent
from .timeline import ExpressionName

SceneNodeKind = Literal["background_image", "prop_image", "character_instance", "text"]


class CameraState(BaseSchema):
    """场景相机状态（世界坐标系下的观察点与缩放/旋转）。"""

    x: float = 0.0
    y: float = 0.0
    zoom: float = Field(default=1.0, gt=0.0)
    rotation_deg: float = 0.0


def default_scene_background_color() -> ColorValue:
    return ColorValue(r=0.11, g=0.13, b=0.17, a=1.0)


class SceneNode(BaseSchema):
    """场景节点：图片层（背景/道具）、角色实例引用或文字节点；变换为相对父节点局部变换。"""

    node_id: str = Field(pattern=ID_PATTERN)
    node_kind: SceneNodeKind
    name: str = Field(min_length=1, max_length=200)
    parent_node_id: str | None = Field(default=None, pattern=ID_PATTERN)
    asset_id: str | None = Field(default=None, pattern=ID_PATTERN)
    asset_revision: int | None = Field(default=None, ge=1)
    character_id: str | None = Field(default=None, pattern=ID_PATTERN)
    base_expression: ExpressionName = "normal"
    geometry: GeometrySize
    transform: Transform2D = Field(default_factory=Transform2D)
    layer: LayerState = Field(default_factory=LayerState)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    text: TextNodeContent | None = None

    @model_validator(mode="after")
    def check_kind_fields(self) -> SceneNode:
        if self.parent_node_id is not None and self.parent_node_id == self.node_id:
            raise ValueError("parent_node_id 不能等于自身 node_id（禁止自环）")
        if self.node_kind == "text":
            if self.text is None:
                raise ValueError("text 节点必须提供 text 内容定义")
            if self.asset_id is not None or self.asset_revision is not None or self.character_id is not None:
                raise ValueError("text 节点不允许携带 asset_id / asset_revision / character_id")
            if self.base_expression != "normal":
                raise ValueError("text 节点 base_expression 必须为 'normal'")
        elif self.node_kind == "character_instance":
            if self.text is not None:
                raise ValueError("非 text 节点不允许携带 text 字段")
            if self.character_id is None:
                raise ValueError("character_instance 必须提供 character_id")
            if self.asset_id is not None or self.asset_revision is not None:
                raise ValueError("character_instance 不允许携带 asset_id / asset_revision")
        else:
            if self.text is not None:
                raise ValueError("非 text 节点不允许携带 text 字段")
            if self.asset_id is None or self.asset_revision is None:
                raise ValueError(f"{self.node_kind} 必须同时提供 asset_id 与 asset_revision")
            if self.character_id is not None:
                raise ValueError(f"{self.node_kind} 不允许携带 character_id")
        return self


class SceneDefinition(EntityMeta):
    """场景聚合根；id 即 scene_id，不同场景 revision 与角色/时间轴相互独立。"""

    type: Literal["scene"] = "scene"
    description: str = Field(default="", max_length=2000)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    background_color: ColorValue = Field(default_factory=default_scene_background_color)
    camera: CameraState = Field(default_factory=CameraState)
    nodes: list[SceneNode] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def check_dims_and_unique_nodes(self) -> SceneDefinition:
        if self.width % 2 != 0 or self.height % 2 != 0:
            raise ValueError("场景 width/height 必须为正偶数")
        ids = [n.node_id for n in self.nodes]
        if len(set(ids)) != len(ids):
            raise ValueError("nodes 中存在重复 node_id")
        return self


class SceneListItem(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    name: str
    revision: int = Field(ge=1)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    node_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime


class ScenePage(BaseSchema):
    items: list[SceneListItem] = Field(default_factory=list)
    total: int = Field(ge=0)


class CreateSceneRequest(BaseSchema):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    background_color: ColorValue | None = None
    camera: CameraState | None = None
    nodes: list[SceneNode] = Field(default_factory=list, max_length=1000)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)

    @model_validator(mode="after")
    def check_even_dims(self) -> CreateSceneRequest:
        if self.width is not None and self.width % 2 != 0:
            raise ValueError("width 必须为正偶数")
        if self.height is not None and self.height % 2 != 0:
            raise ValueError("height 必须为正偶数")
        ids = [n.node_id for n in self.nodes]
        if len(set(ids)) != len(ids):
            raise ValueError("nodes 中存在重复 node_id")
        return self


class SaveSceneRequest(BaseSchema):
    """场景保存：base_revision=0 表示期望场景尚不存在（创建 revision=1）。"""

    base_revision: int = Field(ge=0)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    background_color: ColorValue = Field(default_factory=default_scene_background_color)
    camera: CameraState = Field(default_factory=CameraState)
    nodes: list[SceneNode] = Field(default_factory=list, max_length=1000)
    remove_orphan_timeline_events: bool = False
    remove_orphan_subtitle_cues: bool = False

    @model_validator(mode="after")
    def check_even_dims_and_ids(self) -> SaveSceneRequest:
        if self.width % 2 != 0 or self.height % 2 != 0:
            raise ValueError("场景 width/height 必须为正偶数")
        ids = [n.node_id for n in self.nodes]
        if len(set(ids)) != len(ids):
            raise ValueError("nodes 中存在重复 node_id")
        return self


class SaveSceneResult(BaseSchema):
    committed: bool
    snapshot_synced: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    scene: SceneDefinition
    timeline_revision: int | None = Field(default=None, ge=1)
    removed_timeline_event_count: int = Field(default=0, ge=0)
    removed_subtitle_cue_count: int = Field(default=0, ge=0)
    warnings: list[ApiWarning] = Field(default_factory=list)


class SceneDeleteResult(BaseSchema):
    deleted: bool
    scene_id: str = Field(pattern=ID_PATTERN)
    quarantined_files: list[str] = Field(default_factory=list)


class SceneSnapshotFile(BaseSchema):
    """scenes/<scene_id>.json 信封；序列化使用 by_alias=True 输出 _snapshot。"""

    snapshot_info: ProjectSnapshotHeader = Field(alias="_snapshot")
    data: SceneDefinition

    model_config = {
        **BaseSchema.model_config,
        "populate_by_name": True,
    }


class SceneSnapshotStatusResponse(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    relative_path: str
    db_revision: int = Field(ge=1)
    snapshot_revision: int | None = Field(default=None, ge=1)
    file_revision: int | None = Field(default=None, ge=1)
    status: Literal["pending_export", "synced", "export_failed"]
    content_sha256: str | None = None
    last_error: str | None = None


def scene_snapshot_relative_path(scene_id: str) -> str:
    from .asset import validate_project_relative_path

    return validate_project_relative_path(f"scenes/{scene_id}.json")


def scene_timeline_snapshot_relative_path(scene_id: str) -> str:
    from .asset import validate_project_relative_path

    return validate_project_relative_path(f"scenes/{scene_id}.timeline.json")
