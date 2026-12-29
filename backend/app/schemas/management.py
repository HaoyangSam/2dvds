"""1B 基础管理：字体、应用级设置、项目预检/健康检查、硬件与编码器策略 Schema。

安全纪律：全部强类型、禁止 dict/Any 字段；字体许可只记录客观技术信息与用户自行核对时间戳。
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .base import BaseSchema
from .font import FontLicenseInfo
from .system import HardwareAccelerationSettings


# ---- 应用级全局运行设置（存入 DVDS_HOME/app.db 的 app_settings） ----

class AppRuntimeSettings(BaseSchema):
    max_font_upload_mb: int = Field(default=50, ge=1, le=500)
    autosave_enabled: bool = True
    autosave_interval_sec: int = Field(default=60, ge=1, le=3600)
    include_imported_fonts_in_package: bool = False  # 跨设备打包默认不含导入字体文件
    font_preview_cache_budget_mb: int = Field(default=128, ge=16, le=1024)


class AppRuntimeSettingsPatch(BaseSchema):
    max_font_upload_mb: int | None = Field(default=None, ge=1, le=500)
    autosave_enabled: bool | None = None
    autosave_interval_sec: int | None = Field(default=None, ge=1, le=3600)
    include_imported_fonts_in_package: bool | None = None
    font_preview_cache_budget_mb: int | None = Field(default=None, ge=16, le=1024)


# ---- 项目预检（只读）与路径健康检查 ----

class ProjectInspectRequest(BaseSchema):
    directory: str = Field(min_length=1)


class ProjectInspectResult(BaseSchema):
    directory: str
    project_id: str
    name: str
    revision: int = Field(ge=1)
    schema_version: int = Field(ge=1)
    db_schema_version: int = Field(ge=0)
    target_db_schema_version: int = Field(ge=1)
    requires_migration: bool


class ProjectHealthCheckItem(BaseSchema):
    check_key: str
    label: str
    status: Literal["ok", "warning", "error"]
    detail: str


class ProjectHealthCheckResult(BaseSchema):
    project_id: str
    checked_at: datetime
    overall_status: Literal["ok", "warning", "error"]
    items: list[ProjectHealthCheckItem] = Field(default_factory=list)


class RecentProjectItem(BaseSchema):
    project_id: str
    name: str
    root_path: str
    last_opened_at: str | None = None
    last_known_valid: bool = True


class RecentProjectListResponse(BaseSchema):
    items: list[RecentProjectItem] = Field(default_factory=list)


# ---- 系统字体扫描与缓存（font_file_path 绝对路径只在 app.db 内部保存，不下发前端） ----

class SystemFontItem(BaseSchema):
    font_key: str
    family_name: str
    subfamily_name: str
    postscript_name: str | None = None
    full_name: str | None = None
    weight: int = Field(ge=1, le=1000)
    italic: bool = False
    face_index: int = Field(ge=0)
    is_variable: bool = False
    wght_min: float | None = None
    wght_max: float | None = None
    font_version: str | None = None
    fs_type: int | None = None
    fs_type_flags: list[str] = Field(default_factory=list)
    embedded_license_text: str | None = None
    embedded_license_url: str | None = None
    file_sha256: str | None = None
    file_size: int = Field(ge=0)
    supported: bool = True
    unsupported_reason: str | None = None


class SystemFontPage(BaseSchema):
    items: list[SystemFontItem] = Field(default_factory=list)
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1, le=200)


class SystemFontScanSummary(BaseSchema):
    scanned_files: int = Field(ge=0)
    parsed_font_files: int = Field(ge=0)
    cached_font_files_reused: int = Field(ge=0)
    skipped_unsupported_files: int = Field(ge=0)
    total_faces: int = Field(ge=0)
    supported_faces: int = Field(ge=0)
    duration_ms: float = Field(ge=0)


class FontRegisterSystemRequest(BaseSchema):
    font_keys: list[str] = Field(min_length=1, max_length=200)


# ---- 项目字体列表、导入、许可维护与引用保护 ----

class ProjectFontItem(BaseSchema):
    font_id: str
    font_asset_id: str | None = None
    asset_revision: int | None = None
    source_type: Literal["system", "project_imported"]
    system_font_key: str | None = None
    family_name: str
    subfamily_name: str = ""
    postscript_name: str | None = None
    weight: int = Field(ge=1, le=1000)
    italic: bool = False
    face_index: int = Field(ge=0)
    is_variable: bool = False
    wght_min: float | None = None
    wght_max: float | None = None
    font_version: str | None = None
    expected_sha256: str | None = None
    relative_path: str | None = None
    original_filename: str | None = None
    license: FontLicenseInfo = Field(default_factory=FontLicenseInfo)
    is_default: bool = False
    created_at: str
    updated_at: str


class ProjectFontPage(BaseSchema):
    items: list[ProjectFontItem] = Field(default_factory=list)
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1, le=200)


class FontImportResult(BaseSchema):
    font: ProjectFontItem
    deduplicated: bool
    message: str


class FontLicenseUpdateRequest(BaseSchema):
    user_license_note: str | None = Field(default=None, max_length=2000)
    # 仅在用户显式勾选“我已自行核对字体的来源与使用/分发许可条款…”时置 True；只写时间戳
    confirm_license_reviewed: bool = False


class SetDefaultFontRequest(BaseSchema):
    font_id: str | None = Field(default=None, max_length=200)
    base_revision: int = Field(ge=1)


class ProjectSnapshotStatusResponse(BaseSchema):
    status: str
    revision: int = Field(ge=0)
    expected_revision: int = Field(ge=1)
    content_sha256: str | None = None
    updated_at: str | None = None


class AssetReferenceItem(BaseSchema):
    ref_kind: Literal["default_font", "asset_reference", "scene_text_font"]
    source_type: str
    source_id: str
    label: str
    target_asset_id: str
    target_asset_revision: int = Field(ge=1)


class FontReferencesResponse(BaseSchema):
    font_id: str
    references: list[AssetReferenceItem] = Field(default_factory=list)
    removable: bool


class FontRemoveResult(BaseSchema):
    removed: bool
    font_id: str
    message: str


# ---- 视频编码器选择纯函数契约（第 7 阶段导出才实际编码，当前仅 Mock 探测验证决策逻辑） ----

VideoEncoderName = Literal["h264_nvenc", "h264_qsv", "h264_amf", "libx264"]


class EncoderProbeResult(BaseSchema):
    encoder: VideoEncoderName
    listed_in_ffmpeg: bool = False
    one_frame_self_check_passed: bool = False
    note: str = ""


class EncoderSelectionDecision(BaseSchema):
    selected_encoder: VideoEncoderName
    pixel_format: Literal["yuv420p"] = "yuv420p"
    color_primaries: Literal["bt709"] = "bt709"
    color_matrix: Literal["bt709"] = "bt709"
    used_fallback: bool = False
    reason: str
    hardware_settings_used: HardwareAccelerationSettings
