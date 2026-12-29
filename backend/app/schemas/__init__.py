"""核心 JSON Schema 导出清单。"""
from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter

from app.renderers.ir import RenderNode, RenderSceneSnapshot

from .asset import AssetEntity, AssetReference, AssetVersion, ResourceRef
from .api import AdapterSwitchConfig, ApiErrorPayload, ApiWarning, ErrorDetailItem, ErrorResponse
from .base import EntityMeta
from .font import FontDependencyReport, FontEntity, FontLicenseInfo, FontRef
from .geometry import Affine2D, DisplaySize, GeometrySize, HierarchyNode, LayerState, Transform2D
from .reliability import (
    AutosaveDraftContent,
    AutosaveDraftRequest,
    BackupListResponse,
    BackupManifestData,
    BackupResult,
    ExportDraftCopyResult,
    HeartbeatRequest,
    OrphanFileCandidate,
    OrphanResolveRequest,
    OrphanResolveResult,
    OrphanScanResponse,
    RecoveryDraftInfo,
    RecoveryDraftListResponse,
    RecoveryFieldDiffItem,
    RecoveryMergePreviewRequest,
    RecoveryMergePreviewResult,
    RecoveryMergedFields,
    RestoreBackupRequest,
    RestoreBackupResult,
    SaveAsRequest,
    SaveAsResult,
    SessionStatusResponse,
    SessionTakeoverRequest,
)
from .persistence import (
    CloseProjectResponse,
    CreateProjectRequest,
    CurrentProjectResponse,
    HealthResponse,
    OpenProjectRequest,
    OpenProjectResult,
    ProjectSnapshotFile,
    ProjectSnapshotHeader,
    SaveProjectRequest,
    SaveProjectResult,
)
from .project import ProjectEntity, ProjectMediaSettings, ProjectProvenance, VideoColorSettings
from .system import GpuDeviceInfo, HardwareAccelerationSettings, HardwareProfile, PluginInfo
from .text import ColorValue, ShadowStyle, StrokeStyle, TextEntity, TextStyle
from .time import (
    AudioAnchor,
    FrameSpan,
    MicrosecondSpan,
    OverlapConflict,
    RationalValue,
    SampleSpan,
    TimelineOverlapItem,
    TimeSpan,
)
from .timeline import (
    CameraMotionParams,
    CameraTimelineEvent,
    ExpressionEventParams,
    ExpressionTimelineEvent,
    LipSyncParams,
    LipSyncTimelineEvent,
    TimelineEventEntity,
    TransformMotionEvent,
    TransformMotionParams,
)

SCHEMA_EXPORTS: dict[str, Any] = {
    "EntityMeta": EntityMeta,
    "GeometrySize": GeometrySize,
    "Transform2D": Transform2D,
    "LayerState": LayerState,
    "DisplaySize": DisplaySize,
    "Affine2D": Affine2D,
    "HierarchyNode": HierarchyNode,
    "MicrosecondSpan": MicrosecondSpan,
    "FrameSpan": FrameSpan,
    "TimeSpan": TimeSpan,
    "SampleSpan": SampleSpan,
    "AudioAnchor": AudioAnchor,
    "RationalValue": RationalValue,
    "TimelineOverlapItem": TimelineOverlapItem,
    "OverlapConflict": OverlapConflict,
    "VideoColorSettings": VideoColorSettings,
    "ProjectMediaSettings": ProjectMediaSettings,
    "ProjectProvenance": ProjectProvenance,
    "ProjectEntity": ProjectEntity,
    "AssetEntity": AssetEntity,
    "AssetVersion": AssetVersion,
    "AssetReference": AssetReference,
    "ResourceRef": ResourceRef,
    "FontLicenseInfo": FontLicenseInfo,
    "FontRef": FontRef,
    "FontEntity": FontEntity,
    "FontDependencyReport": FontDependencyReport,
    "ColorValue": ColorValue,
    "StrokeStyle": StrokeStyle,
    "ShadowStyle": ShadowStyle,
    "TextStyle": TextStyle,
    "TextEntity": TextEntity,
    "TransformMotionParams": TransformMotionParams,
    "ExpressionEventParams": ExpressionEventParams,
    "CameraMotionParams": CameraMotionParams,
    "LipSyncParams": LipSyncParams,
    "TransformMotionEvent": TransformMotionEvent,
    "ExpressionTimelineEvent": ExpressionTimelineEvent,
    "CameraTimelineEvent": CameraTimelineEvent,
    "LipSyncTimelineEvent": LipSyncTimelineEvent,
    "TimelineEventEntity": TimelineEventEntity,
    "HardwareAccelerationSettings": HardwareAccelerationSettings,
    "GpuDeviceInfo": GpuDeviceInfo,
    "HardwareProfile": HardwareProfile,
    "PluginInfo": PluginInfo,
    "RenderNode": RenderNode,
    "RenderSceneSnapshot": RenderSceneSnapshot,
    "ErrorDetailItem": ErrorDetailItem,
    "ApiErrorPayload": ApiErrorPayload,
    "ErrorResponse": ErrorResponse,
    "ApiWarning": ApiWarning,
    "AdapterSwitchConfig": AdapterSwitchConfig,
    "ProjectSnapshotHeader": ProjectSnapshotHeader,
    "ProjectSnapshotFile": ProjectSnapshotFile,
    "CreateProjectRequest": CreateProjectRequest,
    "OpenProjectRequest": OpenProjectRequest,
    "SaveProjectRequest": SaveProjectRequest,
    "SaveProjectResult": SaveProjectResult,
    "OpenProjectResult": OpenProjectResult,
    "CurrentProjectResponse": CurrentProjectResponse,
    "CloseProjectResponse": CloseProjectResponse,
    "HealthResponse": HealthResponse,
    "BackupManifestData": BackupManifestData,
    "BackupResult": BackupResult,
    "BackupListResponse": BackupListResponse,
    "RestoreBackupRequest": RestoreBackupRequest,
    "RestoreBackupResult": RestoreBackupResult,
    "SaveAsRequest": SaveAsRequest,
    "SaveAsResult": SaveAsResult,
    "AutosaveDraftContent": AutosaveDraftContent,
    "AutosaveDraftRequest": AutosaveDraftRequest,
    "RecoveryDraftInfo": RecoveryDraftInfo,
    "RecoveryDraftListResponse": RecoveryDraftListResponse,
    "RecoveryFieldDiffItem": RecoveryFieldDiffItem,
    "RecoveryMergePreviewRequest": RecoveryMergePreviewRequest,
    "RecoveryMergePreviewResult": RecoveryMergePreviewResult,
    "RecoveryMergedFields": RecoveryMergedFields,
    "ExportDraftCopyResult": ExportDraftCopyResult,
    "HeartbeatRequest": HeartbeatRequest,
    "SessionStatusResponse": SessionStatusResponse,
    "SessionTakeoverRequest": SessionTakeoverRequest,
    "OrphanFileCandidate": OrphanFileCandidate,
    "OrphanScanResponse": OrphanScanResponse,
    "OrphanResolveRequest": OrphanResolveRequest,
    "OrphanResolveResult": OrphanResolveResult,
}


def build_json_schemas() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name, target in SCHEMA_EXPORTS.items():
        if isinstance(target, type):
            schema = target.model_json_schema()
        else:
            schema = TypeAdapter(target).json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        result[f"{name}.json"] = schema
    return result
