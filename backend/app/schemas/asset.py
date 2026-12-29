"""素材、不可变版本与引用关系 Schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from .base import BaseSchema, EntityMeta, ID_PATTERN

AssetType = Literal["image", "svg", "audio", "font", "effect", "other"]
AssetSource = Literal["user_import", "system_reference", "created_internal", "mock_interface"]


def validate_project_relative_path(value: str) -> str:
    """项目内部相对路径：必须正斜杠、无盘符、无 .. 段、非绝对路径。"""
    if not value or not value.strip():
        raise ValueError("相对路径不能为空")
    if "\\" in value:
        raise ValueError("项目内部相对路径必须使用正斜杠 '/'，不能包含反斜杠")
    if value.startswith("/") or (len(value) >= 2 and value[1] == ":"):
        raise ValueError("项目内部不允许绝对路径或盘符路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("相对路径不能包含空段、'.' 或 '..'")
    return value


class AssetEntity(EntityMeta):
    """素材对象统一元数据。type='asset' 表示对象大类，asset_type 表示素材种类。"""

    type: Literal["asset"] = "asset"
    asset_type: AssetType
    owner_character_id: str | None = None
    current_revision: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(ge=0)
    mime_type: str = Field(min_length=1)
    source: AssetSource
    contains_text: bool | None = None
    tags: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("tags")
    @classmethod
    def unique_tags(cls, tags: list[str]) -> list[str]:
        cleaned = [t.strip() for t in tags if t and t.strip()]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("tags 不能包含重复项")
        return cleaned


class AssetVersion(BaseSchema):
    """素材不可变版本记录（值对象）。"""

    asset_revision: int = Field(ge=1)
    relative_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(ge=0)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    duration_us: int | None = Field(default=None, ge=0)
    sample_rate: int | None = Field(default=None, gt=0)
    channels: int | None = Field(default=None, gt=0)

    @field_validator("relative_path")
    @classmethod
    def check_rel_path(cls, value: str) -> str:
        return validate_project_relative_path(value)


class ResourceRef(BaseSchema):
    kind: Literal["project_asset", "system_reference"]
    asset_id: str | None = None
    asset_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_ref(self) -> ResourceRef:
        if self.kind == "project_asset":
            if not self.asset_id or self.asset_revision is None:
                raise ValueError("project_asset 引用必须提供 asset_id 与 asset_revision")
        elif self.asset_id is not None or self.asset_revision is not None:
            raise ValueError("system_reference 引用不绑定项目 asset_id / asset_revision")
        return self


class AssetReference(BaseSchema):
    source_type: Literal[
        "project_font", "character_component", "expression_part", "scene_background", "scene_prop", "timeline_audio"
    ]
    source_id: str = Field(min_length=1)
    target_asset_id: str = Field(pattern=ID_PATTERN)
    target_asset_revision: int = Field(ge=1)
    ref_role: Literal["font_file", "component_image", "prop_image", "background_image", "audio_clip", "effect_file"]
