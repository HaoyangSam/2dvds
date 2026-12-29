"""阶段 2 素材库强类型 Schema（复用 0002 assets/asset_revisions/asset_references 表，无 dict 字段）。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from .asset import AssetSource, AssetType
from .base import BaseSchema, ID_PATTERN

SHA256_PATTERN = r"^[0-9a-f]{64}$"


class AssetLibraryItem(BaseSchema):
    asset_id: str = Field(pattern=ID_PATTERN)
    name: str
    original_filename: str | None = None
    asset_type: AssetType
    current_revision: int = Field(ge=1)
    sha256: str = Field(pattern=SHA256_PATTERN)
    byte_size: int = Field(ge=0)
    mime_type: str
    source: AssetSource
    owner_character_id: str | None = None
    contains_text: bool | None = None
    tags: list[str] = Field(default_factory=list)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    duration_us: int | None = Field(default=None, gt=0)
    sample_rate: int | None = Field(default=None, gt=0)
    channels: int | None = Field(default=None, gt=0)
    relative_path: str
    reference_count: int = Field(default=0, ge=0)
    created_at: str
    updated_at: str


class AssetLibraryPage(BaseSchema):
    items: list[AssetLibraryItem] = Field(default_factory=list)
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1, le=200)


class AssetVersionItem(BaseSchema):
    asset_id: str = Field(pattern=ID_PATTERN)
    asset_revision: int = Field(ge=1)
    relative_path: str
    sha256: str = Field(pattern=SHA256_PATTERN)
    byte_size: int = Field(ge=0)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    created_at: str
    is_current: bool


class AssetVersionListResponse(BaseSchema):
    asset_id: str = Field(pattern=ID_PATTERN)
    current_revision: int = Field(ge=1)
    items: list[AssetVersionItem] = Field(default_factory=list)


class AssetLibraryReferenceItem(BaseSchema):
    source_type: str = Field(min_length=1, max_length=64)
    source_id: str = Field(min_length=1, max_length=200)
    ref_role: str = Field(min_length=1, max_length=64)
    target_asset_id: str = Field(pattern=ID_PATTERN)
    target_asset_revision: int = Field(ge=1)
    label: str
    character_id: str | None = None
    character_name: str | None = None
    component_id: str | None = None
    component_name: str | None = None


class AssetReferencesResponse(BaseSchema):
    asset_id: str = Field(pattern=ID_PATTERN)
    references: list[AssetLibraryReferenceItem] = Field(default_factory=list)
    removable: bool


class AssetImportResult(BaseSchema):
    asset: AssetLibraryItem
    deduplicated: bool
    message: str


class ReplaceAssetVersionResult(BaseSchema):
    asset: AssetLibraryItem
    previous_revision: int = Field(ge=1)
    new_revision: int = Field(ge=1)
    reused_existing_version: bool = False
    message: str


class UpdateAssetMetaRequest(BaseSchema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    tags: list[str] | None = Field(default=None, max_length=50)
    contains_text: bool | None = None

    @field_validator("tags")
    @classmethod
    def _dedup_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        seen: set[str] = set()
        result: list[str] = []
        for t in value:
            cleaned = t.strip()[:40]
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
        return result


class RemoveAssetResult(BaseSchema):
    removed: bool
    asset_id: str = Field(pattern=ID_PATTERN)
    retained_relative_paths: list[str] = Field(default_factory=list)


class AssetIntegrityIssueItem(BaseSchema):
    asset_id: str = Field(pattern=ID_PATTERN)
    asset_revision: int = Field(ge=1)
    relative_path: str
    issue_kind: Literal["missing_file", "sha256_mismatch"]
    detail: str


class AssetIntegrityReport(BaseSchema):
    scope: str
    checked_count: int = Field(ge=0)
    issue_count: int = Field(ge=0)
    issues: list[AssetIntegrityIssueItem] = Field(default_factory=list)
