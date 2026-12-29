"""字体元数据、许可信息（不含授权结论）与字体依赖报告 Schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from .base import BaseSchema, EntityMeta
from datetime import datetime


class FontRef(BaseSchema):
    font_id: str = Field(min_length=1)
    source_type: Literal["system", "project_imported"]


class FontLicenseInfo(BaseSchema):
    """只记录许可信息与用户自行核对状态，绝不输出商业/分发授权结论。"""

    fs_type: int | None = Field(default=None, ge=0, le=65535)
    fs_type_flags: list[str] = Field(default_factory=list, max_length=16)
    embedded_license_text: str | None = Field(default=None, max_length=4000)
    embedded_license_url: str | None = Field(default=None, max_length=2048)
    user_license_note: str = Field(default="", max_length=2000)
    user_reviewed_at: datetime | None = None

    @field_validator("user_reviewed_at")
    @classmethod
    def tz_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("user_reviewed_at 必须带时区")
        return value


class FontEntity(EntityMeta):
    type: Literal["font"] = "font"
    source_type: Literal["system", "project_imported"]
    font_asset_id: str | None = None
    family_name: str = Field(min_length=1, max_length=200)
    subfamily_name: str = Field(default="", max_length=200)
    postscript_name: str | None = Field(default=None, max_length=200)
    weight: int = Field(default=400, ge=1, le=1000)
    italic: bool = False
    face_index: int = Field(default=0, ge=0)
    is_variable: bool = False
    wght_min: float | None = None
    wght_max: float | None = None
    font_version: str | None = Field(default=None, max_length=100)
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    license: FontLicenseInfo = Field(default_factory=FontLicenseInfo)

    @model_validator(mode="after")
    def check_font(self) -> FontEntity:
        if self.source_type == "project_imported" and not self.font_asset_id:
            raise ValueError("project_imported 字体必须关联 font_asset_id")
        if self.is_variable and (self.wght_min is None or self.wght_max is None or self.wght_min > self.wght_max):
            raise ValueError("可变字体必须提供合法的 wght_min 与 wght_max（且 min <= max）")
        return self


FontDependencyStatus = Literal["resolved", "missing", "version_mismatch"]


class FontDependencyItem(BaseSchema):
    font_id: str
    status: FontDependencyStatus
    used_by: list[str] = Field(default_factory=list)
    message: str
    suggestion: str = ""


class FontDependencyReport(BaseSchema):
    project_id: str
    checked_at: datetime
    resolved_count: int = Field(ge=0)
    missing_count: int = Field(ge=0)
    version_mismatch_count: int = Field(ge=0)
    items: list[FontDependencyItem] = Field(default_factory=list)
