/** 与后端 1A-2 / 1A-3 API 响应及请求 Schema 对齐的前端 TypeScript 类型。 */

export interface ApiWarning {
  code: string;
  message: string;
  suggestion: string | null;
}

export interface ErrorDetailItem {
  key: string;
  value: string;
}

export interface ApiErrorPayload {
  code: string;
  category: string;
  message: string;
  source: string;
  suggestion: string | null;
  request_id: string | null;
  details: ErrorDetailItem[];
}

export interface ErrorResponse {
  error: ApiErrorPayload;
}

export interface HealthResponse {
  status: string;
  app_version: string;
  core_schema_version: number;
}

export interface ProjectColorSettings {
  working_color_space: string;
  output_primaries: string;
  output_transfer: string;
  output_matrix: string;
  pixel_format: string;
}

export interface ProjectMediaSettings {
  width: number;
  height: number;
  fps_num: number;
  fps_den: number;
  par_num: number;
  par_den: number;
  color: ProjectColorSettings;
  container: string;
  video_codec: string;
  audio_sample_rate: number;
  audio_channels: number;
  audio_codec: string;
}

export interface ProjectProvenance {
  origin_project_id: string;
  origin_revision: number;
}

export interface ProjectEntity {
  id: string;
  name: string;
  description: string;
  schema_version: number;
  revision: number;
  settings: ProjectMediaSettings;
  provenance: ProjectProvenance | null;
  created_at: string;
  updated_at: string;
}

export interface CreateProjectRequest {
  directory: string;
  name?: string | null;
  description?: string | null;
}

export interface OpenProjectRequest {
  directory: string;
  confirm_migration?: boolean;
}

export interface OpenProjectResult {
  project: ProjectEntity;
  session_id: string;
  snapshots_repaired: boolean;
  warnings: ApiWarning[];
  default_font_id: string | null;
  db_schema_version: number;
  migrated_from_db_version?: number | null;
}

export interface ProjectInspectResult {
  directory: string;
  project_id: string;
  name: string;
  revision: number;
  schema_version: number;
  db_schema_version: number;
  target_db_schema_version: number;
  requires_migration: boolean;
}

export interface SaveProjectRequest {
  command_id: string;
  base_revision: number;
  name?: string | null;
  description?: string | null;
  settings?: Partial<ProjectMediaSettings> | null;
  default_font_id?: string | null;
}

export interface SaveProjectResult {
  committed: boolean;
  snapshot_synced: boolean;
  idempotent_replay: boolean;
  revision: number;
  project: ProjectEntity;
  warnings: ApiWarning[];
}

export interface CurrentProjectResponse {
  project: ProjectEntity;
  open_directory: string;
  session_id: string | null;
  default_font_id: string | null;
  db_schema_version: number;
}

export interface CloseProjectResponse {
  closed: boolean;
}

export interface BackupResult {
  backup_id: string;
  relative_path: string;
  project_id: string;
  revision: number;
  created_at: string;
  kind: 'manual' | 'pre_restore' | 'pre_migrate';
  size_bytes: number;
  sha256: string;
  integrity_check_ok: boolean;
}

export interface BackupListResponse {
  backups: BackupResult[];
}

export interface RestoreBackupRequest {
  backup_id: string;
  confirm: boolean;
}

export interface RestoreBackupResult {
  restored: boolean;
  restored_revision: number;
  restored_backup_id: string;
  pre_restore_backup: BackupResult;
  warnings: ApiWarning[];
}

export interface SaveAsRequest {
  new_directory: string;
  new_name?: string | null;
}

export interface SaveAsResult {
  new_directory: string;
  new_project_id: string;
  origin_project_id: string;
  origin_revision: number;
  new_revision: number;
  copied_asset_files: number;
  copied_scene_files: number;
}

export interface AutosaveDraftContent {
  name?: string | null;
  description?: string | null;
  settings?: ProjectMediaSettings | null;
  default_font_id?: string | null;
}

export interface AutosaveDraftRequest {
  base_revision: number;
  content: AutosaveDraftContent;
  label?: string;
}

export type RecoveryClassification = 'clean_recovery' | 'stale_recovery_candidate';

export interface RecoveryDraftInfo {
  snapshot_id: string;
  base_revision: number;
  current_revision: number;
  classification: RecoveryClassification;
  status: string;
  label: string;
  created_at: string;
  content: AutosaveDraftContent;
}

export interface RecoveryDraftListResponse {
  current_revision: number;
  items: RecoveryDraftInfo[];
}

export type RecoveryFieldName = 'name' | 'description' | 'settings' | 'default_font_id';

export interface RecoveryMergePreviewRequest {
  selected_fields?: RecoveryFieldName[];
}

export interface RecoveryFieldDiffItem {
  field: RecoveryFieldName;
  selected: boolean;
  current_value: string;
  draft_value: string;
  will_apply: boolean;
  different: boolean;
}

export interface RecoveryMergedFields {
  name: string;
  description: string;
  settings: ProjectMediaSettings;
  default_font_id: string | null;
}

export interface RecoveryMergePreviewResult {
  snapshot_id: string;
  base_revision: number;
  current_revision: number;
  base_revision_for_editor: number;
  classification: RecoveryClassification;
  fields: RecoveryFieldDiffItem[];
  resulting_preview: RecoveryMergedFields;
  requires_manual_save: boolean;
  warnings: ApiWarning[];
}

export interface ExportDraftCopyResult {
  snapshot_id: string;
  exported_relative_path: string;
  exported_revision_basis: number;
}

export interface HeartbeatRequest {
  session_id: string;
}

export type SessionStatusKind = 'active' | 'closed' | 'superseded' | 'expired';

export interface SessionStatusResponse {
  session_id: string;
  status: SessionStatusKind;
  last_heartbeat_at: string;
  heartbeat_interval_sec: number;
  timeout_sec: number;
}

export interface SessionTakeoverRequest {
  target_session_id: string;
}

export type OrphanAction = 'recover_import' | 'quarantine' | 'abort_ledger';

export interface OrphanFileCandidate {
  operation_id: string;
  target_relative_path: string;
  expected_sha256: string;
  actual_sha256: string | null;
  size_bytes: number | null;
  state: 'ready_to_recover' | 'target_missing_or_mismatch';
  recommended_actions: OrphanAction[];
}

export interface OrphanScanResponse {
  candidates: OrphanFileCandidate[];
  untracked_file_count_info: number;
}

export interface OrphanResolveRequest {
  operation_id: string;
  action: OrphanAction;
}

export interface OrphanResolveResult {
  operation_id: string;
  action: OrphanAction;
  resolved: boolean;
  target_relative_path: string;
  moved_to_relative_path: string | null;
}

// ==================== 1B 扩展类型 ====================

export interface AppRuntimeSettings {
  max_font_upload_mb: number;
  autosave_enabled: boolean;
  autosave_interval_sec: number;
  include_imported_fonts_in_package: boolean;
  font_preview_cache_budget_mb: number;
}

export interface AppRuntimeSettingsPatch {
  max_font_upload_mb?: number | null;
  autosave_enabled?: boolean | null;
  autosave_interval_sec?: number | null;
  include_imported_fonts_in_package?: boolean | null;
  font_preview_cache_budget_mb?: number | null;
}

export interface HardwareAccelerationSettings {
  video_encoder_mode: 'auto' | 'cpu' | 'hardware';
  preferred_encoder: 'auto' | 'libx264' | 'h264_nvenc' | 'h264_qsv' | 'h264_amf';
  browser_render_mode: 'auto' | 'gpu' | 'cpu';
  max_parallel_frame_workers: number;
  frame_buffer_count: number;
}

export interface GpuDeviceInfo {
  name: string;
  adapter_vendor: string;
  driver_version: string | null;
  dedicated_memory_mb: number | null;
  is_virtual_adapter: boolean;
}

export interface HardwareProfile {
  cpu_logical_cores: number;
  total_memory_mb: number;
  gpus: GpuDeviceInfo[];
  ffmpeg_path_configured: string | null;
  probed_at: string;
  notes: string[];
}

export interface RecentProjectItem {
  project_id: string;
  name: string;
  root_path: string;
  last_opened_at: string | null;
  last_known_valid: boolean;
}

export interface RecentProjectListResponse {
  items: RecentProjectItem[];
}

export interface ProjectHealthCheckItem {
  check_key: string;
  label: string;
  status: 'ok' | 'warning' | 'error';
  detail: string;
}

export interface ProjectHealthCheckResult {
  project_id: string;
  checked_at: string;
  overall_status: 'ok' | 'warning' | 'error';
  items: ProjectHealthCheckItem[];
}

export interface ProjectSnapshotStatusResponse {
  status: string;
  revision: number;
  expected_revision: number;
  content_sha256: string | null;
  updated_at: string | null;
}

export interface FontLicenseInfo {
  fs_type: number | null;
  fs_type_flags: string[];
  embedded_license_text: string | null;
  embedded_license_url: string | null;
  user_license_note: string;
  user_reviewed_at: string | null;
}

export interface ProjectFontItem {
  font_id: string;
  font_asset_id: string | null;
  asset_revision: number | null;
  source_type: 'system' | 'project_imported';
  system_font_key: string | null;
  family_name: string;
  subfamily_name: string;
  postscript_name: string | null;
  weight: number;
  italic: boolean;
  face_index: number;
  is_variable: boolean;
  wght_min: number | null;
  wght_max: number | null;
  font_version: string | null;
  expected_sha256: string | null;
  relative_path: string | null;
  original_filename: string | null;
  is_default: boolean;
  license: FontLicenseInfo;
  created_at: string;
  updated_at: string;
}

export interface ProjectFontPage {
  total: number;
  offset: number;
  limit: number;
  items: ProjectFontItem[];
}

export interface SystemFontItem {
  font_key: string;
  family_name: string;
  subfamily_name: string;
  full_name?: string | null;
  postscript_name: string | null;
  weight: number;
  italic: boolean;
  face_index: number;
  is_variable: boolean;
  wght_min: number | null;
  wght_max: number | null;
  font_version: string | null;
  fs_type: number | null;
  fs_type_flags: string[];
  embedded_license_text: string | null;
  embedded_license_url: string | null;
  file_sha256: string | null;
  file_size: number;
  supported: boolean;
  unsupported_reason: string | null;
}

export interface SystemFontPage {
  total: number;
  offset: number;
  limit: number;
  items: SystemFontItem[];
}

export interface SystemFontScanSummary {
  scanned_files: number;
  parsed_font_files: number;
  cached_font_files_reused: number;
  skipped_unsupported_files: number;
  total_faces: number;
  supported_faces: number;
  duration_ms: number;
}

export interface FontImportResult {
  font: ProjectFontItem;
  deduplicated: boolean;
  message: string;
}

export interface FontLicenseUpdateRequest {
  user_license_note?: string | null;
  confirm_license_reviewed?: boolean;
}

export interface AssetReferenceItem {
  ref_kind: 'default_font' | 'asset_reference';
  source_type: string;
  source_id: string;
  label: string;
  target_asset_id: string;
  target_asset_revision: number;
}

export interface FontReferencesResponse {
  font_id: string;
  references: AssetReferenceItem[];
  removable: boolean;
}

export interface FontRemoveResult {
  removed: boolean;
  font_id: string;
  message: string;
}

export type FontDependencyStatus = 'resolved' | 'missing' | 'version_mismatch';

export interface FontDependencyItem {
  font_id: string;
  status: FontDependencyStatus;
  used_by: string[];
  message: string;
  suggestion: string;
}

export interface FontDependencyReport {
  project_id: string;
  checked_at: string;
  resolved_count: number;
  missing_count: number;
  version_mismatch_count: number;
  items: FontDependencyItem[];
}
