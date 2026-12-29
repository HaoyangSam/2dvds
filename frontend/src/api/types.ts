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
}

export interface OpenProjectResult {
  project: ProjectEntity;
  session_id: string;
  snapshots_repaired: boolean;
  warnings: ApiWarning[];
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
}

export interface CloseProjectResponse {
  closed: boolean;
  project_id: string | null;
  closed_cleanly: boolean;
}

export interface BackupResult {
  backup_id: string;
  relative_path: string;
  project_id: string;
  revision: number;
  created_at: string;
  kind: 'manual' | 'pre_restore';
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
