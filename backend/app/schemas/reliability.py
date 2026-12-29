"""1A-3 可靠性机制的强类型请求/响应 Schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from .api import ApiWarning
from .base import BaseSchema
from .project import ProjectMediaSettings


class BackupManifestData(BaseSchema):
    backup_id: str
    relative_path: str
    project_id: str
    revision: int = Field(ge=1)
    created_at: str
    kind: Literal["manual", "pre_restore", "pre_migrate"] = "manual"
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    integrity_check_ok: bool


class BackupResult(BaseSchema):
    backup_id: str
    relative_path: str
    project_id: str
    revision: int = Field(ge=1)
    created_at: str
    kind: Literal["manual", "pre_restore", "pre_migrate"] = "manual"
    size_bytes: int = Field(ge=0)
    sha256: str
    integrity_check_ok: bool


class BackupListResponse(BaseSchema):
    backups: list[BackupResult] = Field(default_factory=list)


class RestoreBackupRequest(BaseSchema):
    backup_id: str = Field(min_length=1)
    confirm: bool = False  # 必须显式 True 才执行覆盖恢复


class RestoreBackupResult(BaseSchema):
    restored: bool
    restored_revision: int = Field(ge=1)
    restored_backup_id: str
    pre_restore_backup: BackupResult
    warnings: list[ApiWarning] = Field(default_factory=list)


class SaveAsRequest(BaseSchema):
    new_directory: str = Field(min_length=1)
    new_name: str | None = Field(default=None, min_length=1, max_length=200)


class SaveAsResult(BaseSchema):
    new_directory: str
    new_project_id: str
    origin_project_id: str
    origin_revision: int = Field(ge=1)
    new_revision: int = Field(default=1, ge=1)
    copied_asset_files: int = Field(default=0, ge=0)
    copied_scene_files: int = Field(default=0, ge=0)


class AutosaveDraftContent(BaseSchema):
    """1A 阶段自动保存草稿字段块；后续阶段可按同样模式扩展场景/角色字段块。"""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    settings: ProjectMediaSettings | None = None
    default_font_id: str | None = Field(default=None, max_length=200)


class AutosaveDraftRequest(BaseSchema):
    base_revision: int = Field(ge=1)
    content: AutosaveDraftContent
    label: str = Field(default="自动保存", max_length=100)


class RecoveryDraftInfo(BaseSchema):
    snapshot_id: str
    base_revision: int = Field(ge=1)
    current_revision: int = Field(ge=1)
    classification: Literal["clean_recovery", "stale_recovery_candidate"]
    status: str
    label: str
    created_at: str
    content: AutosaveDraftContent


class RecoveryDraftListResponse(BaseSchema):
    current_revision: int = Field(ge=1)
    items: list[RecoveryDraftInfo] = Field(default_factory=list)


RecoveryFieldName = Literal["name", "description", "settings", "default_font_id"]


class RecoveryMergePreviewRequest(BaseSchema):
    # 默认不勾选任何字段，防止一键覆盖
    selected_fields: list[RecoveryFieldName] = Field(default_factory=list, max_length=4)


class RecoveryFieldDiffItem(BaseSchema):
    field: RecoveryFieldName
    selected: bool
    current_value: str
    draft_value: str
    will_apply: bool
    different: bool


class RecoveryMergedFields(BaseSchema):
    name: str
    description: str
    settings: ProjectMediaSettings
    default_font_id: str | None = None


class RecoveryMergePreviewResult(BaseSchema):
    snapshot_id: str
    base_revision: int = Field(ge=1)
    current_revision: int = Field(ge=1)
    base_revision_for_editor: int = Field(ge=1)
    classification: Literal["clean_recovery", "stale_recovery_candidate"]
    fields: list[RecoveryFieldDiffItem] = Field(default_factory=list)
    resulting_preview: RecoveryMergedFields
    requires_manual_save: bool = True
    warnings: list[ApiWarning] = Field(default_factory=list)


class ExportDraftCopyResult(BaseSchema):
    snapshot_id: str
    exported_relative_path: str
    exported_revision_basis: int = Field(ge=1)


class HeartbeatRequest(BaseSchema):
    session_id: str = Field(min_length=1)


class SessionStatusResponse(BaseSchema):
    session_id: str
    status: Literal["active", "closed", "superseded", "expired"]
    last_heartbeat_at: str
    heartbeat_interval_sec: float = Field(gt=0)
    timeout_sec: float = Field(gt=0)


class SessionTakeoverRequest(BaseSchema):
    target_session_id: str = Field(min_length=1)


OrphanAction = Literal["recover_import", "quarantine", "abort_ledger"]


class OrphanFileCandidate(BaseSchema):
    operation_id: str
    target_relative_path: str
    expected_sha256: str
    actual_sha256: str | None = None
    size_bytes: int | None = None
    state: Literal["ready_to_recover", "target_missing_or_mismatch"]
    recommended_actions: list[OrphanAction] = Field(default_factory=list)


class OrphanScanResponse(BaseSchema):
    candidates: list[OrphanFileCandidate] = Field(default_factory=list)
    untracked_file_count_info: int = Field(default=0, ge=0)


class OrphanResolveRequest(BaseSchema):
    operation_id: str = Field(min_length=1)
    action: OrphanAction


class OrphanResolveResult(BaseSchema):
    operation_id: str
    action: OrphanAction
    resolved: bool
    target_relative_path: str
    moved_to_relative_path: str | None = None
