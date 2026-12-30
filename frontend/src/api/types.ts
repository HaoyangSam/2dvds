/** 与后端 1A-2 / 1A-3 API 响应及请求 Schema 对齐的前端 TypeScript 类型。 */
import type { Affine2D, LayerState, GeometrySize, TimeSpan, Transform2D } from '../types/core.ts';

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
  character_snapshots_repaired?: number;
  scene_snapshots_repaired?: number;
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

/* ---------------- 阶段 2：素材库 ---------------- */

export interface AssetLibraryItem {
  duration_us?: number | null;
  sample_rate?: number | null;
  channels?: number | null;
  asset_id: string;
  name: string;
  original_filename: string | null;
  asset_type: string;
  current_revision: number;
  sha256: string;
  byte_size: number;
  mime_type: string;
  source: string;
  owner_character_id: string | null;
  contains_text: boolean | null;
  tags: string[];
  width: number | null;
  height: number | null;
  relative_path: string;
  reference_count: number;
  created_at: string;
  updated_at: string;
}

export interface AssetLibraryPage {
  items: AssetLibraryItem[];
  total: number;
  offset: number;
  limit: number;
}

export interface AssetVersionItem {
  asset_id: string;
  asset_revision: number;
  relative_path: string;
  sha256: string;
  byte_size: number;
  width: number | null;
  height: number | null;
  created_at: string;
  is_current: boolean;
}

export interface AssetVersionListResponse {
  asset_id: string;
  current_revision: number;
  items: AssetVersionItem[];
}

export interface AssetImportResult {
  asset: AssetLibraryItem;
  deduplicated: boolean;
  message: string;
}

export interface ReplaceAssetVersionResult {
  asset: AssetLibraryItem;
  previous_revision: number;
  new_revision: number;
  reused_existing_version: boolean;
  message: string;
}

export interface AssetLibraryReferenceItem {
  source_type: string;
  source_id: string;
  ref_role: string;
  target_asset_id: string;
  target_asset_revision: number;
  label: string;
  character_id: string | null;
  character_name: string | null;
  component_id: string | null;
  component_name: string | null;
}

export interface AssetReferencesResponse {
  asset_id: string;
  references: AssetLibraryReferenceItem[];
  removable: boolean;
}

export interface RemoveAssetResult {
  removed: boolean;
  asset_id: string;
  retained_relative_paths: string[];
}

export interface UpdateAssetMetaRequest {
  name?: string | null;
  tags?: string[] | null;
  contains_text?: boolean | null;
}

export interface AssetIntegrityIssueItem {
  asset_id: string;
  asset_revision: number;
  relative_path: string;
  issue_kind: 'missing_file' | 'sha256_mismatch';
  detail: string;
}

export interface AssetIntegrityReport {
  scope: string;
  checked_count: number;
  issue_count: number;
  issues: AssetIntegrityIssueItem[];
}

/* ---------------- 阶段 2：角色装配 ---------------- */

export interface CharacterComponentData {
  component_id: string;
  part_type: string;
  name: string;
  parent_component_id: string | null;
  asset_id: string;
  asset_revision: number;
  geometry: { base_width: number; base_height: number };
  transform: {
    x: number;
    y: number;
    scale_x: number;
    scale_y: number;
    rotation: number;
    anchor_x: number;
    anchor_y: number;
    lock_aspect_ratio: boolean;
  };
  layer: { layer_order: number; visible: boolean; locked: boolean };
  opacity: number;  viseme?: string | null;
}

export interface CharacterDefinition {
  id: string;
  type: 'character';
  name: string;
  family_id: string;
  lod_label: string;
  description: string;
  view_key: string;
  schema_version: number;
  revision: number;
  created_at: string;
  updated_at: string;
  components: CharacterComponentData[];
}

export interface CharacterListItem {
  character_id: string;
  family_id: string;
  lod_label: string;
  name: string;
  description: string;
  view_key: string;
  schema_version: number;
  revision: number;
  component_count: number;
  created_at: string;
  updated_at: string;
}

export interface CharacterPage {
  items: CharacterListItem[];
  total: number;
  offset: number;
  limit: number;
}

export interface CreateCharacterRequest {
  name: string;
  description?: string;
  family_id?: string | null;
  lod_label?: string;
  view_key?: string;
  components?: CharacterComponentData[];
}

export interface DeriveLodRequest {
  name: string;
  lod_label: string;
  copy_components?: boolean;
}

export interface SaveCharacterRequest {
  base_revision: number;
  command_id: string;
  name: string;
  description?: string;
  view_key?: string;
  components: CharacterComponentData[];
}

export interface SaveCharacterResult {
  committed: boolean;
  snapshot_synced: boolean;
  idempotent_replay: boolean;
  revision: number;
  character: CharacterDefinition;
  warnings: Array<{ code: string; message: string; suggestion?: string | null }>;
}

export interface CharacterDeleteResult {
  deleted: boolean;
  character_id: string;
  quarantined_snapshot: string | null;
}

export interface CharacterSnapshotStatusResponse {
  character_id: string;
  relative_path: string;
  db_revision: number;
  snapshot_revision: number | null;
  file_revision: number | null;
  status: 'pending_export' | 'synced' | 'export_failed';
  content_sha256: string | null;
  last_error: string | null;
}

// ==================== 阶段 3：场景资产、动作与表情 ====================

export type SceneNodeKind = 'background_image' | 'prop_image' | 'character_instance' | 'text';

export interface ColorValueData {
  r: number;
  g: number;
  b: number;
  a: number;
}

export interface CameraState {
  x: number;
  y: number;
  zoom: number;
  rotation_deg: number;
}

export type ExpressionName =
  | 'normal'
  | 'happy'
  | 'sad'
  | 'angry'
  | 'surprised'
  | 'hesitant'
  | 'afraid'
  | 'embarrassed';

export const EXPRESSION_OPTIONS: ExpressionName[] = [
  'normal', 'happy', 'sad', 'angry', 'surprised', 'hesitant', 'afraid', 'embarrassed',
];

export interface SceneNode {
  node_id: string;
  node_kind: SceneNodeKind;
  name: string;
  parent_node_id: string | null;
  asset_id: string | null;
  asset_revision: number | null;
  character_id: string | null;
  base_expression: ExpressionName;
  geometry: GeometrySize;
  transform: Transform2D;
  layer: LayerState;
  opacity: number;
  text?: TextNodeContent | null;
}

export interface SceneDefinition {
  id: string;
  type: 'scene';
  name: string;
  description: string;
  schema_version: number;
  revision: number;
  created_at: string;
  updated_at: string;
  width: number;
  height: number;
  background_color: ColorValueData;
  camera: CameraState;
  nodes: SceneNode[];
}

export interface SceneListItem {
  scene_id: string;
  name: string;
  revision: number;
  width: number;
  height: number;
  node_count: number;
  created_at: string;
  updated_at: string;
}

export interface ScenePage {
  items: SceneListItem[];
  total: number;
}

export interface CreateSceneRequest {
  name: string;
  description?: string;
  width?: number | null;
  height?: number | null;
  background_color?: ColorValueData | null;
  camera?: CameraState | null;
  nodes?: SceneNode[];
  command_id: string;
}

export interface SaveSceneRequest {
  base_revision: number;
  command_id: string;
  name: string;
  description?: string;
  width: number;
  height: number;
  background_color: ColorValueData;
  camera: CameraState;
  nodes: SceneNode[];
  remove_orphan_timeline_events?: boolean;
  remove_orphan_subtitle_cues?: boolean;
}

export interface SaveSceneResult {
  committed: boolean;
  snapshot_synced: boolean;
  idempotent_replay: boolean;
  revision: number;
  scene: SceneDefinition;
  timeline_revision?: number | null;
  removed_timeline_event_count?: number;
  removed_subtitle_cue_count?: number;
  warnings: ApiWarning[];
}

export interface SceneDeleteResult {
  deleted: boolean;
  scene_id: string;
  quarantined_files: string[];
}

export interface SceneSnapshotStatusResponse {
  scene_id: string;
  relative_path: string;
  db_revision: number;
  snapshot_revision: number | null;
  file_revision: number | null;
  status: 'pending_export' | 'synced' | 'export_failed';
  content_sha256: string | null;
  last_error: string | null;
}

export interface SceneTimelineSnapshotStatusResponse {
  scene_id: string;
  relative_path: string;
  db_revision: number;
  snapshot_revision: number | null;
  file_revision: number | null;
  status: 'pending_export' | 'synced' | 'export_failed';
  content_sha256: string | null;
  last_error: string | null;
}

// ---- 表情映射 ----

export interface ExpressionPartOverride {
  component_id: string;
  asset_id?: string | null;
  asset_revision?: number | null;
  override_x?: number | null;
  override_y?: number | null;
  override_scale_x?: number | null;
  override_scale_y?: number | null;
  override_rotation?: number | null;
  override_opacity?: number | null;
  override_visible?: boolean | null;
}

export interface ExpressionMapping {
  expression: ExpressionName;
  overrides: ExpressionPartOverride[];
}

export interface ExpressionMapView {
  character_id: string;
  exists: boolean;
  revision: number;
  expressions: ExpressionMapping[];
  updated_at: string | null;
  idempotent_replay: boolean;
}

export interface SaveExpressionMapRequest {
  base_revision: number;
  command_id: string;
  expressions: ExpressionMapping[];
}

// ---- 动作模板 ----

export interface TransformMotionParams {
  kind: 'transform';
  target_x?: number | null;
  target_y?: number | null;
  target_scale_x?: number | null;
  target_scale_y?: number | null;
  target_rotation?: number | null;
  target_opacity?: number | null;
}

export interface ExpressionEventParams {
  kind: 'expression';
  expression: ExpressionName;
}

export interface CameraMotionParams {
  kind: 'camera_pan' | 'camera_zoom' | 'camera_shake';
  target_x?: number | null;
  target_y?: number | null;
  target_zoom?: number | null;
  seed?: number | null;
}

export type ActionPresetEvent =
  | { kind: 'motion'; channel: 'position' | 'rotation' | 'scale' | 'opacity'; span: TimeSpan; easing: string; priority: number; allow_overlap: boolean; params: TransformMotionParams }
  | { kind: 'expression'; channel: 'expression'; span: TimeSpan; easing: string; priority: number; allow_overlap: boolean; params: ExpressionEventParams }
  | { kind: 'camera'; channel: 'camera'; span: TimeSpan; easing: string; priority: number; allow_overlap: boolean; params: CameraMotionParams };

export interface ActionPreset {
  action_id: string;
  builtin: boolean;
  name: string;
  description: string;
  duration_us: number;
  events: ActionPresetEvent[];
  schema_version: number;
  revision: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface ActionPresetListResponse {
  builtin_items: ActionPreset[];
  custom_items: ActionPreset[];
}

export interface CreateActionPresetRequest {
  name: string;
  description?: string;
  duration_us: number;
  events: ActionPresetEvent[];
  command_id: string;
}

export interface SaveActionPresetRequest {
  base_revision: number;
  command_id: string;
  name: string;
  description?: string;
  duration_us: number;
  events: ActionPresetEvent[];
}

export interface ActionPresetDeleteResult {
  deleted: boolean;
  action_id: string;
}

// ---- 场景时间轴 ----

export type TimelineEventData =
  | { id: string; target_instance_id: string; track_id: string; channel: string; span: TimeSpan; anchor: { anchor_mode: 'absolute' | 'audio_relative'; audio_clip_instance_id?: string | null; offset_us?: number }; priority: number; allow_overlap: boolean; easing: string; event_kind: 'motion'; params: TransformMotionParams }
  | { id: string; target_instance_id: string; track_id: string; channel: string; span: TimeSpan; anchor: { anchor_mode: 'absolute' | 'audio_relative'; audio_clip_instance_id?: string | null; offset_us?: number }; priority: number; allow_overlap: boolean; easing: string; event_kind: 'expression'; params: ExpressionEventParams }
  | { id: string; target_instance_id: string; track_id: string; channel: string; span: TimeSpan; anchor: { anchor_mode: 'absolute' | 'audio_relative'; audio_clip_instance_id?: string | null; offset_us?: number }; priority: number; allow_overlap: boolean; easing: string; event_kind: 'camera'; params: CameraMotionParams }
  | { id: string; target_instance_id: string; track_id: string; channel: string; span: TimeSpan; anchor: { anchor_mode: 'absolute' | 'audio_relative'; audio_clip_instance_id?: string | null; offset_us?: number }; priority: number; allow_overlap: boolean; easing: string; event_kind: 'text'; params: TextTypewriterParamsData | TextHighlightParamsData };

export interface SceneTimelineView {
  scene_id: string;
  exists: boolean;
  duration_us: number;
  events: TimelineEventData[];
  revision: number;
  updated_at: string | null;
  idempotent_replay: boolean;
}

export interface SaveSceneTimelineRequest {
  base_revision: number;
  command_id: string;
  duration_us: number;
  events: TimelineEventData[];
  ai_origin?: AiGenerationOrigin | null;
}

export interface SaveSceneTimelineResult {
  committed: boolean;
  snapshot_synced: boolean;
  idempotent_replay: boolean;
  revision: number;
  timeline: SceneTimelineView;
  warnings: ApiWarning[];
  ai_generation_record?: AiGenerationRecord | null;
}

export interface SceneTimelinePreviewRequest {
  scene: SceneDefinition;
  timeline_events: TimelineEventData[];
  time_us: number;
  frame_index?: number | null;
  seed?: number;
  subtitle_cues?: SubtitleCueData[] | null;
  audio_anchor_starts_us?: AudioAnchorOffsetItem[];
}

export interface RenderNodeData {
  id: string;
  kind: 'background' | 'image' | 'character_part';
  local_matrix: Affine2D;
  world_matrix: Affine2D;
  opacity: number;
  layer_path: number[];
  visible: boolean;
  color?: ColorValueData | null;
  asset_ref?: { kind: string; asset_id: string; asset_revision: number } | null;
}

export interface RenderSceneSnapshotData {
  scene_id: string;
  time_us: number;
  frame_index: number | null;
  media: ProjectMediaSettings;
  seed: number;
  nodes: RenderNodeData[];
}


// ==================== 阶段 4：文字系统与字幕轨 ====================

export type TextKind = 'subtitle' | 'title' | 'label' | 'dialogue';
export type TextBoxMode = 'fixed' | 'auto';
export type TextOverflowPolicy = 'warn' | 'ellipsis';

export interface FontRefData {
  font_id: string;
  source_type: 'system' | 'project_imported';
}

export interface StrokeStyleData {
  color: ColorValueData;
  width_px: number;
}

export interface ShadowStyleData {
  color: ColorValueData;
  offset_x_px: number;
  offset_y_px: number;
  blur_px: number;
}

export interface TextStyleData {
  font: FontRefData;
  font_size_px: number;
  font_weight: number;
  italic: boolean;
  fill_color: ColorValueData;
  stroke: StrokeStyleData | null;
  shadow: ShadowStyleData | null;
  opacity: number;
  letter_spacing_px: number;
  line_height_ratio: number;
  align_horizontal: 'left' | 'center' | 'right';
  align_vertical: 'top' | 'middle' | 'bottom';
  wrap: boolean;
  overflow_policy: TextOverflowPolicy;
}

export interface TextNodeContent {
  text_kind: TextKind;
  content: string;
  box_mode: TextBoxMode;
  style: TextStyleData;
}

export interface TextEntityData {
  id: string;
  name: string;
  type: 'text';
  schema_version: number;
  revision: number;
  created_at: string;
  updated_at: string;
  text_kind: TextKind;
  content: string;
  geometry: GeometrySize;
  box_mode: TextBoxMode;
  transform: Transform2D;
  layer: LayerState;
  style: TextStyleData;
}

export interface UnsupportedCharItem {
  character: string;
  codepoint: number;
  codepoint_hex: string;
}

export interface TextLayoutSegmentData {
  text: string;
  x_offset: number;
  width_px: number;
  source_start_char: number;
  source_end_char: number;
  is_ellipsis: boolean;
}

export interface TextLayoutLineData {
  line_index: number;
  text: string;
  source_start_char: number;
  source_end_char: number;
  x_offset: number;
  y_offset: number;
  width_px: number;
  is_truncated: boolean;
  segments: TextLayoutSegmentData[];
}

export interface TextLayoutResultData {
  layout_width: number;
  layout_height: number;
  content_width_px: number;
  content_height_px: number;
  line_height_px: number;
  line_count: number;
  total_grapheme_count: number;
  rendered_grapheme_count: number;
  overflow_x: boolean;
  overflow_y: boolean;
  overflowed: boolean;
  overflow_px_x: number;
  overflow_px_y: number;
  truncated: boolean;
  truncated_graphemes: number;
  lines: TextLayoutLineData[];
}

export interface TextFaceInfoData {
  family_name: string;
  subfamily_name: string;
  postscript_name: string;
  face_index: number;
  registered_weight: number;
  requested_weight: number;
}

export interface TextNodeLayoutItem {
  id: string;
  ok: boolean;
  font_status: 'resolved' | 'missing' | 'version_mismatch';
  font_face_info: TextFaceInfoData | null;
  layout: TextLayoutResultData | null;
  unsupported_characters: UnsupportedCharItem[];
  unsupported_features: string[];
  warnings: ApiWarning[];
  error_code: string | null;
  message: string;
}

export interface TextNodeLayoutBatchResponse {
  items: TextNodeLayoutItem[];
  elapsed_ms: number;
}

export interface TextRenderPreviewRequest {
  entity: TextEntityData;
  scale?: number;
}

export interface TextRenderPreviewPngResult {
  blob: Blob;
  fontStatus: string;
  lineCount: number;
}

export interface AudioAnchorData {
  anchor_mode: 'absolute' | 'audio_relative';
  audio_clip_instance_id: string | null;
  offset_us: number;
}

export interface SubtitleCueData {
  cue_id: string;
  scene_id: string;
  text_node_id: string;
  content: string;
  span: TimeSpan;
  anchor: AudioAnchorData;
  priority: number;
  allow_overlap: boolean;
  enabled: boolean;
  note: string;
}

export interface AudioAnchorOffsetItem {
  audio_clip_instance_id: string;
  start_us: number;
}

export interface SubtitleTrackView {
  scene_id: string;
  exists: boolean;
  revision: number;
  cues: SubtitleCueData[];
  updated_at: string | null;
  idempotent_replay: boolean;
}

export interface SaveSubtitleTrackRequest {
  base_revision: number;
  command_id: string;
  cues: SubtitleCueData[];
  audio_anchor_starts_us?: AudioAnchorOffsetItem[];
}

export interface SaveSubtitleTrackResult {
  committed: boolean;
  snapshot_synced: boolean;
  idempotent_replay: boolean;
  revision: number;
  track: SubtitleTrackView;
  warnings: ApiWarning[];
}

export interface SubtitleTrackSnapshotStatusResponse {
  scene_id: string;
  relative_path: string;
  db_revision: number;
  snapshot_revision: number | null;
  file_revision: number | null;
  status: 'pending_export' | 'synced' | 'export_failed';
  content_sha256: string | null;
  last_error: string | null;
}

export interface SubtitleShiftRequest {
  base_revision: number;
  timeline_base_revision?: number | null;
  text_node_id?: string | null;
  delta_us: number;
  sync_timeline_events?: boolean;
  command_id: string;
}

export interface SubtitleShiftResult {
  track_revision: number;
  timeline_revision: number | null;
  shifted_cue_count: number;
  shifted_event_count: number;
  track_snapshot_synced: boolean;
  timeline_snapshot_synced: boolean;
}

export interface SrtParsedCue {
  index_label: string;
  content: string;
  start_us: number;
  duration_us: number;
}

export interface SrtParseResponse {
  items: SrtParsedCue[];
  count: number;
}

export interface SrtExportRequest {
  audio_anchor_starts_us?: AudioAnchorOffsetItem[];
}

export interface TextPreflightRequest {
  scene?: SceneDefinition | null;
  timeline_events?: TimelineEventData[] | null;
  subtitle_cues?: SubtitleCueData[] | null;
  audio_anchor_starts_us?: AudioAnchorOffsetItem[];
  time_us?: number;
}

export interface TextPreflightFontIssue {
  font_id: string;
  family_name: string;
  source_type: string;
  text_node_ids: string[];
  cue_ids: string[];
  message: string;
}

export interface TextPreflightTextIssue {
  target_kind: 'text_node' | 'subtitle_cue';
  text_node_id: string;
  cue_id: string | null;
  font_id: string;
  overflow_px_x: number;
  overflow_px_y: number;
  truncated_graphemes: number;
  characters: string[];
  codepoints: string[];
  features: string[];
  message: string;
}

export interface TextPreflightReport {
  ready: boolean;
  scene_id: string;
  checked_text_node_count: number;
  checked_subtitle_cue_count: number;
  missing_fonts: TextPreflightFontIssue[];
  version_mismatch_fonts: TextPreflightFontIssue[];
  overflow_items: TextPreflightTextIssue[];
  ellipsis_truncated_items: TextPreflightTextIssue[];
  unsupported_char_items: TextPreflightTextIssue[];
  unsupported_feature_items: TextPreflightTextIssue[];
  unresolved_audio_anchor_cues: string[];
  warnings: ApiWarning[];
}


export interface TextTypewriterParamsData {
  kind: 'typewriter';
  start_chars: number;
  end_chars: number | null;
}

export interface TextHighlightParamsData {
  kind: 'subtitle_highlight';
  from_char: number;
  to_char: number;
  color: ColorValueData;
}


/** 阶段 5：音频元数据视图（与后端 AudioMetaView 对齐） */
export interface AudioMetaView {
  asset_id: string;
  asset_revision: number;
  format: 'wav' | 'mp3';
  mime_type: string;
  duration_us: number;
  duration_num: number;
  duration_den: number;
  total_samples: number;
  sample_rate: number;
  channels: number;
  bit_rate?: number | null;
  waveform_peaks?: number[] | null;
  waveform_source: 'backend_pcm' | 'browser_decode';
}

export interface AudioClipView {
  clip_instance_id: string;
  scene_id: string;
  asset_id: string;
  asset_revision: number;
  track_lane: number;
  start_us: number;
  duration_us: number;
  source_offset_sample: number;
  sample_rate: number;
  sample_count: number;
  volume: number;
  muted: boolean;
  label: string;
}

export interface AudioTrackView {
  scene_id: string;
  exists: boolean;
  revision: number;
  clips: AudioClipView[];
  duration_hint_us: number;
  updated_at?: string | null;
  idempotent_replay?: boolean;
}

export interface AudioClipInputPayload {
  clip_instance_id?: string | null;
  asset_id: string;
  asset_revision: number;
  track_lane: number;
  start_us: number;
  source_offset_sample: number;
  sample_rate: number;
  sample_count: number;
  volume: number;
  muted: boolean;
  label: string;
}

export interface SaveAudioTrackPayload {
  base_revision: number;
  command_id: string;
  clips: AudioClipInputPayload[];
  on_remove_anchor?: 'reject' | 'unanchor_to_absolute';
}

export interface SaveAudioTrackResultData {
  committed: boolean;
  snapshot_synced: boolean;
  idempotent_replay: boolean;
  revision: number;
  track: AudioTrackView;
  warnings: Array<{ code?: string; message?: string }>;
}

export interface AudioTrackSnapshotStatusView {
  scene_id: string;
  relative_path: string;
  db_revision: number;
  snapshot_revision?: number | null;
  file_revision?: number | null;
  status: 'pending_export' | 'synced' | 'export_failed';
  content_sha256?: string | null;
  last_error?: string | null;
}

export interface AudioAdapterInfoData {
  kind: 'tts' | 'alignment';
  adapter_name: string;
  enabled: boolean;
  device: 'cpu' | 'cuda' | 'auto';
  status_message: string;
  interface_methods: string[];
  notes: string;
}

export interface AudioAdaptersStatusView {
  adapters: AudioAdapterInfoData[];
  status_message: string;
}


/* ---------------- 阶段 6：模型适配器、DSL 与 AI 生成记录（snake_case 与后端一致） ---------------- */

export interface GpuSummaryItemView {
  name: string;
  adapter_vendor: string;
  dedicated_memory_mb: number | null;
  is_virtual_adapter: boolean;
  cuda_candidate: boolean;
}

export interface ModelHardwareSummaryView {
  cpu_logical_cores: number;
  total_memory_mb: number;
  gpus: GpuSummaryItemView[];
  has_nvidia_gpu: boolean;
}

export interface ModelPluginInfoView {
  category: string;
  name: string;
  plugin_version: string;
  api_version: string;
  runtime_kind: string;
  capability: string;
  provider: string;
  default_model: string;
  requires_api_key: boolean;
  description: string;
}

export interface ModelAdapterProfilePublic {
  profile_key: string;
  capability: string;
  plugin_name: string;
  provider: string;
  enabled: boolean;
  model_name: string;
  base_url: string;
  device: string;
  vram_budget_mb: number;
  allow_cpu_fallback: boolean;
  timeout_sec: number;
  seed: number;
  temperature: number;
  api_key_env_var: string;
  has_api_key: boolean;
  api_key_source: string;
  api_key_masked: string;
  device_resolved: string;
  device_fallback: boolean;
  device_note: string;
}

export interface ModelProfileListResponse {
  profiles: ModelAdapterProfilePublic[];
  plugins: ModelPluginInfoView[];
  hardware_summary: ModelHardwareSummaryView;
  audio_adapters_note: string;
  stage_boundary: string;
}

export interface ModelAdapterProfilePutRequest {
  plugin_name?: string;
  enabled: boolean;
  model_name: string;
  base_url: string;
  device: string;
  vram_budget_mb: number;
  allow_cpu_fallback: boolean;
  timeout_sec: number;
  seed: number;
  temperature: number;
  api_key_env_var: string;
  api_key?: string | null;
  clear_api_key?: boolean;
}

export interface ModelConnectionTestResult {
  profile_key: string;
  ok: boolean;
  mock: boolean;
  checked_locally: boolean;
  network_contacted: boolean;
  message: string;
  warnings: string[];
}

export interface TextGenerationRequest {
  profile_key: string;
  prompt: string;
  seed?: number | null;
  max_output_chars?: number;
}

export interface TextGenerationResponse {
  text: string;
  mock: boolean;
  provider: string;
  model_name: string;
  plugin_name: string;
  profile_key: string;
  seed: number;
  device_used: string;
  planned_device: string;
  device_fallback: boolean;
  prompt_sha256: string;
  output_sha256: string;
  elapsed_ms: number;
  notice: string;
}

export interface ImageGenerationRequest {
  profile_key: string;
  prompt: string;
  width?: number;
  height?: number;
  seed?: number | null;
}

export interface ImageGenerationResponse {
  image_data_uri: string;
  image_sha256: string;
  width: number;
  height: number;
  mock: boolean;
  persisted: false;
  provider: string;
  model_name: string;
  plugin_name: string;
  profile_key: string;
  seed: number;
  device_used: string;
  planned_device: string;
  device_fallback: boolean;
  elapsed_ms: number;
  notice: string;
}

export interface AnimationDslDocument {
  version: 1;
  name: string;
  seed: number;
  duration?: string | null;
  rounding?: string | null;
  items: Array<Record<string, unknown>>;
}

export interface DslResolvedItemInfoView {
  index: number;
  event_id: string;
  kind: string;
  target_instance_id: string;
  channel: string;
  start_us: number | null;
  end_us: number | null;
  start_frame: number | null;
  end_frame: number | null;
}

export interface DslCompileResult {
  events: TimelineEventData[];
  duration_us: number;
  items: DslResolvedItemInfoView[];
  warnings: ApiWarning[];
  source_sha256: string;
  fps_num: number;
  fps_den: number;
}

export interface HardConflictInfoView {
  code: string;
  message: string;
  target_instance_id: string;
  channel: string;
  event_ids: string[];
}

export interface DslPreflightIssueView {
  code: string;
  message: string;
  severity: string;
}

export interface DslCompilePreviewResponse {
  compile: DslCompileResult | null;
  hard_conflicts: HardConflictInfoView[];
  can_merge_cleanly: boolean;
  base_timeline_revision: number;
  current_event_count: number;
  preview_event_count: number;
  issues: DslPreflightIssueView[];
  persisted: false;
}

export interface CompileDslRequestPayload {
  dsl_text?: string | null;
  document?: AnimationDslDocument | null;
  merge_with_existing: boolean;
  semantic_check: boolean;
}

export interface ModelGenerationMetaView {
  plugin_name: string;
  provider: string;
  model_name: string;
  mock: boolean;
  device_used: string;
  elapsed_ms: number;
  prompt_sha256: string;
  notice: string;
}

export interface AiNodeRefSummaryView {
  node_id: string;
  name: string;
  node_kind: string;
  character_id: string | null;
}

export interface AiAudioClipRefSummaryView {
  clip_instance_id: string;
  label: string;
  start_us: number;
  duration_us: number;
}

export interface AiGenerationContextSummary {
  scene_id: string;
  scene_revision: number;
  fps_num: number;
  fps_den: number;
  node_refs: AiNodeRefSummaryView[];
  audio_clip_refs: AiAudioClipRefSummaryView[];
}

export interface AiTimelineProposalRequestPayload {
  prompt: string;
  profile_key: string;
  seed?: number | null;
  base_timeline_revision?: number;
  anchor_audio_clip_instance_id?: string | null;
  merge_with_existing?: boolean;
}

export interface AiTimelineProposalResponse {
  proposal_sha256: string;
  dsl_text: string;
  document: AnimationDslDocument;
  compile: DslCompileResult | null;
  proposed_events: TimelineEventData[];
  base_timeline_revision: number;
  existing_event_count: number;
  projected_event_count: number;
  can_apply: boolean;
  conflicts: HardConflictInfoView[];
  warnings: ApiWarning[];
  adapter: ModelGenerationMetaView;
  notice: string;
  persisted: false;
}

export interface AiGenerationOrigin {
  origin_kind: 'ai_prompt_dsl' | 'manual_dsl' | 'mock_text_api';
  profile_key: string;
  plugin_name: string;
  provider: string;
  model_name: string;
  mock: boolean;
  device_used: string;
  seed: number;
  prompt_text: string;
  prompt_sha256: string;
  dsl_document: AnimationDslDocument;
  proposal_sha256: string;
  candidate_event_ids: string[];
  context_summary?: AiGenerationContextSummary | null;
}

export interface AiGenerationRecord {
  record_id: string;
  scene_id: string;
  origin_kind: string;
  profile_key: string;
  plugin_name: string;
  provider: string;
  model_name: string;
  mock: boolean;
  device_used: string;
  seed: number;
  prompt_text: string;
  prompt_sha256: string;
  dsl_document: AnimationDslDocument;
  proposal_sha256: string;
  applied_event_ids: string[];
  context_summary: AiGenerationContextSummary | null;
  timeline_revision_before: number;
  timeline_revision: number;
  command_id: string;
  created_at: string;
}

export interface AiGenerationRecordListResponse {
  records: AiGenerationRecord[];
  total: number;
}

export interface AiGenerationVerifyResult {
  record_id: string;
  proposal_hash_valid: boolean;
  events_present_in_saved_timeline: boolean;
  current_timeline_revision: number;
  record_timeline_revision: number;
  detail: string;
}

/* ---------------- 阶段 7：视频制作（分镜、FFmpeg 自检、导出与核验） ---------------- */
export type Stage7VideoEncoderMode = 'auto' | 'cpu' | 'hardware';
export type Stage7ExportStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface StoryboardShotData {
  shot_id: string;
  scene_id: string;
  scene_timeline_revision: number;
  trim_start_us: number;
  duration_us: number;
  fade_in_us: number;
  fade_out_us: number;
  label: string;
}

export interface StoryboardViewData {
  exists: boolean;
  shots: StoryboardShotData[];
  revision: number;
  total_duration_us: number;
  total_frames: number;
  updated_at: string | null;
  idempotent_replay: boolean;
}

export interface SaveStoryboardRequestData {
  base_revision: number;
  command_id: string;
  shots: StoryboardShotData[];
}

export interface SaveStoryboardResultData {
  committed: boolean;
  idempotent_replay: boolean;
  revision: number;
  storyboard: StoryboardViewData;
  warnings: ApiWarning[];
}

export interface FfmpegMachineConfigData {
  ffmpeg_path: string | null;
}

export interface FfmpegCandidateItemData {
  path: string;
  source: string;
}

export interface FfmpegCandidatesResponseData {
  candidates: FfmpegCandidateItemData[];
}

export interface FfmpegProbeRequestData {
  ffmpeg_path?: string | null;
  video_encoder_mode?: Stage7VideoEncoderMode | null;
  preferred_encoder?: 'auto' | 'libx264' | 'h264_nvenc' | 'h264_qsv' | 'h264_amf' | null;
}

export interface FfmpegCapabilityReportData {
  ffmpeg_path: string;
  version_line: string;
  encoders_listed: string[];
  decoders_listed: string[];
  aac_listed: boolean;
  mp3_decoder_listed: boolean;
  ffprobe_path: string | null;
  probes: Array<{ encoder: string; listed_in_ffmpeg: boolean; one_frame_self_check_passed: boolean; note: string }>;
  selection: {
    selected_encoder: string;
    pixel_format: string;
    color_primaries: string;
    color_matrix: string;
    used_fallback: boolean;
    reason: string;
  };
  probed_duration_ms: number;
  notes: string[];
}

export interface ExportOptionsData {
  output_dir: string;
  filename: string;
  width?: number | null;
  height?: number | null;
  crf?: number;
  include_audio?: boolean;
  burn_subtitles?: boolean;
  overwrite_existing?: boolean;
  video_encoder_mode?: Stage7VideoEncoderMode | null;
  preferred_encoder?: 'auto' | 'libx264' | 'h264_nvenc' | 'h264_qsv' | 'h264_amf' | null;
}

export interface ExportShotPlanData {
  shot_id: string;
  scene_id: string;
  scene_timeline_revision: number;
  order_index: number;
  global_start_us: number;
  global_end_us: number;
  duration_us: number;
  trim_start_us: number;
  frame_count: number;
}

export interface ExportPreflightIssueData {
  code: string;
  severity: 'error' | 'warning';
  message: string;
  shot_id?: string | null;
  scene_id?: string | null;
}

export interface ExportPreflightReportData {
  can_export: boolean;
  issues: ExportPreflightIssueData[];
  shot_plans: ExportShotPlanData[];
  total_duration_us: number;
  total_frames: number;
  width: number;
  height: number;
  fps_num: number;
  fps_den: number;
  audio_sample_rate: number;
  audio_channels: number;
  estimated_video_bytes_uncompressed_per_frame: number;
  free_disk_bytes: number | null;
  suggested_output_dir: string;
  encoder_summary: {
    ffmpeg_path: string;
    ffmpeg_version: string;
    selected_encoder: string;
    used_fallback: boolean;
    listed_hardware_encoders: string[];
    self_check_passed_encoders: string[];
  };
}

export interface ExportJobViewData {
  export_id: string;
  status: Stage7ExportStatus;
  output_path: string;
  output_dir: string;
  filename: string;
  file_sha256: string | null;
  file_size_bytes: number | null;
  selected_encoder: string | null;
  used_fallback: boolean;
  decision_reason: string;
  requested_options: ExportOptionsData;
  source_fingerprint: {
    storyboard_revision: number;
    scene_timeline_revisions: Array<{ scene_id: string; revision: number }>;
    audio_track_revisions: Array<{ scene_id: string; revision: number }>;
    total_frames: number;
    total_duration_us: number;
  };
  total_frames: number;
  encoded_frames: number;
  video_duration_us: number;
  audio_duration_us: number;
  container_duration_us: number;
  error_code: string | null;
  error_message: string;
  attempts: Array<{ encoder: string; returncode: number; note: string }>;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface ExportJobListResponseData {
  items: ExportJobViewData[];
  total: number;
}

export interface ExportVerifyResultData {
  export_id: string;
  exists: boolean;
  sha256_matches: boolean;
  sha256_actual: string | null;
  decode_self_check_passed: boolean;
  container_duration_us: number | null;
  expected_duration_us: number;
  width: number | null;
  height: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  message: string;
}
