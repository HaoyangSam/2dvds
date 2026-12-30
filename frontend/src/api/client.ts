/** 统一前端 API 客户端（1A-4）：request_id 透传、ErrorResponse 解析、warnings 回调、超时控制。 */
import type { AudioMetaView, AudioTrackView, SaveAudioTrackPayload, SaveAudioTrackResultData, AudioTrackSnapshotStatusView, AudioAdaptersStatusView,
  AppRuntimeSettings,
  AppRuntimeSettingsPatch,
  AssetImportResult,
  AssetIntegrityReport,
  AssetLibraryItem,
  AssetLibraryPage,
  AssetReferencesResponse,
  AssetVersionListResponse,
  CharacterDefinition,
  CharacterDeleteResult,
  CharacterPage,
  CharacterSnapshotStatusResponse,
  CreateCharacterRequest,
  DeriveLodRequest,
  RemoveAssetResult,
  ReplaceAssetVersionResult,
  SaveCharacterRequest,
  SaveCharacterResult,
  UpdateAssetMetaRequest,
  FontDependencyReport,
  FontImportResult,
  FontLicenseUpdateRequest,
  FontReferencesResponse,
  FontRemoveResult,
  HardwareAccelerationSettings,
  HardwareProfile,
  ProjectHealthCheckResult,
  ProjectInspectResult,
  ProjectSnapshotStatusResponse,
  ProjectFontItem,
  ProjectFontPage,
  RecentProjectListResponse,
  SystemFontPage,
  SystemFontScanSummary,
  ApiWarning,
  AutosaveDraftRequest,
  BackupListResponse,
  BackupResult,
  CloseProjectResponse,
  CreateProjectRequest,
  CurrentProjectResponse,
  ErrorResponse,
  ExportDraftCopyResult,
  HealthResponse,
  HeartbeatRequest,
  OpenProjectRequest,
  OpenProjectResult,
  OrphanResolveRequest,
  OrphanResolveResult,
  OrphanScanResponse,
  RecoveryDraftListResponse,
  RecoveryMergePreviewRequest,
  RecoveryDraftInfo,
  RecoveryMergePreviewResult,
  RestoreBackupRequest,
  RestoreBackupResult,
  SaveAsRequest,
  SaveAsResult,
  SaveProjectRequest,
  SaveProjectResult,
  SessionStatusResponse,
  SessionTakeoverRequest,
  ScenePage,
  SceneDefinition,
  SceneDeleteResult,
  SceneSnapshotStatusResponse,
  CreateSceneRequest,
  SaveSceneRequest,
  SaveSceneResult,
  SceneTimelinePreviewRequest,
  SceneTimelineView,
  SceneTimelineSnapshotStatusResponse,
  SaveSceneTimelineRequest,
  SaveSceneTimelineResult,
  RenderSceneSnapshotData,
  ExpressionMapView,
  SaveExpressionMapRequest,
  ActionPreset,
  ActionPresetListResponse,
  ActionPresetDeleteResult,
  CreateActionPresetRequest,
  SaveActionPresetRequest,
  TextEntityData,
  TextNodeLayoutBatchResponse,
  TextRenderPreviewRequest,
  TextRenderPreviewPngResult,
  TextPreflightRequest,
  TextPreflightReport,
  SubtitleTrackView,
  SaveSubtitleTrackRequest,
  SaveSubtitleTrackResult,
  SubtitleTrackSnapshotStatusResponse,
  SubtitleShiftRequest,
  SubtitleShiftResult,
  SrtParseResponse,
  SrtExportRequest,
  ModelProfileListResponse,
  ModelAdapterProfilePublic,
  ModelAdapterProfilePutRequest,
  ModelConnectionTestResult,
  TextGenerationRequest,
  TextGenerationResponse,
  ImageGenerationRequest,
  ImageGenerationResponse,
  CompileDslRequestPayload,
  DslCompilePreviewResponse,
  AiTimelineProposalRequestPayload,
  AiTimelineProposalResponse,
  AiGenerationRecordListResponse,
  AiGenerationVerifyResult,
} from './types.ts';

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export interface ApiClientOptions {
  baseUrl?: string;
  fetchImpl?: FetchLike;
  timeoutMs?: number;
  onWarning?: (warnings: ApiWarning[], requestId: string | null) => void;
}

import type {
  StoryboardViewData, SaveStoryboardRequestData, SaveStoryboardResultData, FfmpegMachineConfigData, FfmpegCandidatesResponseData,
  FfmpegProbeRequestData, FfmpegCapabilityReportData, ExportOptionsData, ExportPreflightReportData, ExportJobViewData,
  ExportJobListResponseData, ExportVerifyResultData,
} from './types.ts';

export class ApiClientError extends Error {
  readonly code: string;
  readonly category: string;
  readonly source: string;
  readonly suggestion: string | null;
  readonly requestId: string | null;
  readonly status: number;
  readonly details: Array<{ key: string; value: string }>;

  constructor(params: {
    code: string;
    message: string;
    category?: string;
    source?: string;
    suggestion?: string | null;
    requestId?: string | null;
    status: number;
    details?: Array<{ key: string; value: string }>;
  }) {
    super(params.message);
    this.name = 'ApiClientError';
    this.code = params.code;
    this.category = params.category ?? 'api';
    this.source = params.source ?? 'api_client';
    this.suggestion = params.suggestion ?? null;
    this.requestId = params.requestId ?? null;
    this.status = params.status;
    this.details = params.details ?? [];
  }
}

function generateRequestId(): string {
  // 32 位十六进制字符串，满足后端 8–64 位字母数字约束
  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function isErrorResponseShape(value: unknown): value is ErrorResponse {
  if (typeof value !== 'object' || value === null) return false;
  const err = (value as { error?: unknown }).error;
  if (typeof err !== 'object' || err === null) return false;
  const code = (err as { code?: unknown }).code;
  const message = (err as { message?: unknown }).message;
  return typeof code === 'string' && typeof message === 'string';
}

export class ApiClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: FetchLike;
  private readonly timeoutMs: number;
  private readonly onWarning?: (warnings: ApiWarning[], requestId: string | null) => void;

  constructor(options: ApiClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? '/api/v1').replace(/\/+$/, '');
    this.fetchImpl = options.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
    this.timeoutMs = options.timeoutMs ?? 15_000;
    this.onWarning = options.onWarning;
  }

  private async request<T>(
    method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
    path: string,
    body?: unknown,
    requestId?: string,
  ): Promise<T> {
    const rid = requestId ?? generateRequestId();
    const controller = new AbortController();
    const isFormData = typeof FormData !== 'undefined' && body instanceof FormData;
    const timeout = isFormData ? Math.max(this.timeoutMs, 60_000) : this.timeoutMs;
    const timer = setTimeout(() => controller.abort(), timeout);
    const headers: Record<string, string> = { 'X-Request-ID': rid };
    if (!isFormData) headers['Content-Type'] = 'application/json';
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers,
        body: isFormData ? (body as FormData) : body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
      });
    } catch (cause) {
      const isTimeout = cause instanceof Error && cause.name === 'AbortError';
      throw new ApiClientError({
        code: isTimeout ? 'REQUEST_TIMEOUT' : 'NETWORK_ERROR',
        message: isTimeout ? `请求超过 ${timeout}ms 未响应` : `无法连接到后端服务：${cause instanceof Error ? cause.message : String(cause)}`,
        category: 'network',
        source: 'api_client',
        requestId: rid,
        status: 0,
        suggestion: '请确认后端 Uvicorn 服务已启动且地址可达；若使用 Vite 代理请检查 /api 转发目标',
      });
    } finally {
      clearTimeout(timer);
    }

    const responseRid = response.headers.get('X-Request-ID') ?? rid;
    let payload: unknown = null;
    const text = await response.text();
    if (text.length > 0) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = null;
      }
    }

    if (!response.ok) {
      if (isErrorResponseShape(payload)) {
        const e = payload.error;
        throw new ApiClientError({
          code: e.code,
          message: e.message,
          category: e.category,
          source: e.source,
          suggestion: e.suggestion,
          requestId: e.request_id ?? responseRid,
          status: response.status,
          details: Array.isArray(e.details) ? e.details : [],
        });
      }
      throw new ApiClientError({
        code: `HTTP_${response.status}`,
        message: `后端返回非预期错误响应（HTTP ${response.status}）`,
        category: 'api',
        source: 'api_client',
        requestId: responseRid,
        status: response.status,
      });
    }

    if (payload !== null && typeof payload === 'object') {
      const warns = (payload as { warnings?: unknown }).warnings;
      if (Array.isArray(warns) && warns.length > 0 && this.onWarning) {
        this.onWarning(warns as ApiWarning[], responseRid);
      }
    }
    return payload as T;
  }

  health(): Promise<HealthResponse> {
    return this.request('GET', '/health');
  }

  createProject(req: CreateProjectRequest, requestId?: string): Promise<OpenProjectResult> {
    return this.request('POST', '/projects', req, requestId);
  }

  openProject(req: OpenProjectRequest, requestId?: string): Promise<OpenProjectResult> {
    return this.request('POST', '/projects/open', req, requestId);
  }

  getCurrentProject(): Promise<CurrentProjectResponse> {
    return this.request('GET', '/projects/current');
  }

  saveProject(req: SaveProjectRequest, requestId?: string): Promise<SaveProjectResult> {
    return this.request('PUT', '/projects/current', req, requestId);
  }

  closeProject(): Promise<CloseProjectResponse> {
    return this.request('POST', '/projects/close', {});
  }

  createBackup(): Promise<BackupResult> {
    return this.request('POST', '/projects/backup', {});
  }

  listBackups(): Promise<BackupListResponse> {
    return this.request('GET', '/projects/backups');
  }

  restoreBackup(req: RestoreBackupRequest): Promise<RestoreBackupResult> {
    return this.request('POST', '/projects/restore', req);
  }

  saveAsProject(req: SaveAsRequest): Promise<SaveAsResult> {
    return this.request('POST', '/projects/save-as', req);
  }

  autosave(req: AutosaveDraftRequest): Promise<RecoveryDraftInfo> {
    return this.request('POST', '/projects/autosave', req);
  }

  listRecoveryDrafts(includeSuperseded = false): Promise<RecoveryDraftListResponse> {
    const qs = includeSuperseded ? '?include_superseded=true' : '';
    return this.request('GET', `/projects/recovery/drafts${qs}`);
  }

  previewRecoveryDraft(snapshotId: string, req: RecoveryMergePreviewRequest): Promise<RecoveryMergePreviewResult> {
    return this.request('POST', `/projects/recovery/drafts/${encodeURIComponent(snapshotId)}/preview`, req);
  }

  exportRecoveryDraft(snapshotId: string): Promise<ExportDraftCopyResult> {
    return this.request('POST', `/projects/recovery/drafts/${encodeURIComponent(snapshotId)}/export`, {});
  }

  heartbeat(req: HeartbeatRequest): Promise<SessionStatusResponse> {
    return this.request('POST', '/sessions/heartbeat', req);
  }

  takeoverSession(req: SessionTakeoverRequest): Promise<SessionStatusResponse> {
    return this.request('POST', '/sessions/takeover', req);
  }

  scanOrphans(): Promise<OrphanScanResponse> {
    return this.request('POST', '/files/scan-orphans', {});
  }

  resolveOrphan(req: OrphanResolveRequest): Promise<OrphanResolveResult> {
    return this.request('POST', '/files/resolve-orphan', req);
  }

  inspectProject(directory: string): Promise<ProjectInspectResult> {
    return this.request('POST', '/projects/inspect', { directory });
  }

  discardRecoveryDraft(snapshotId: string): Promise<RecoveryDraftInfo> {
    return this.request('POST', `/projects/recovery/drafts/${encodeURIComponent(snapshotId)}/discard`, {});
  }

  getSnapshotStatus(): Promise<ProjectSnapshotStatusResponse> {
    return this.request('GET', '/projects/snapshot/status');
  }

  retrySnapshotSync(): Promise<ProjectSnapshotStatusResponse> {
    return this.request('POST', '/projects/snapshot/retry', {});
  }

  getProjectHealthCheck(): Promise<ProjectHealthCheckResult> {
    return this.request('GET', '/projects/health-check');
  }

  getRuntimeSettings(): Promise<AppRuntimeSettings> {
    return this.request('GET', '/system/settings');
  }

  updateRuntimeSettings(patch: AppRuntimeSettingsPatch): Promise<AppRuntimeSettings> {
    return this.request('PUT', '/system/settings', patch);
  }

  getHardwareProfile(): Promise<HardwareProfile> {
    return this.request('GET', '/system/hardware');
  }

  getHardwareSettings(): Promise<HardwareAccelerationSettings> {
    return this.request('GET', '/system/hardware-settings');
  }

  saveHardwareSettings(settings: HardwareAccelerationSettings): Promise<HardwareAccelerationSettings> {
    return this.request('PUT', '/system/hardware-settings', settings);
  }

  listRecentProjects(limit = 20): Promise<RecentProjectListResponse> {
    return this.request('GET', `/system/recent-projects?limit=${limit}`);
  }

  scanSystemFonts(): Promise<SystemFontScanSummary> {
    return this.request('POST', '/system/fonts/scan', {});
  }

  listSystemFonts(params: { offset?: number; limit?: number; q?: string; include_unsupported?: boolean } = {}): Promise<SystemFontPage> {
    const sp = new URLSearchParams();
    sp.set('offset', String(params.offset ?? 0));
    sp.set('limit', String(params.limit ?? 50));
    if (params.q) sp.set('q', params.q);
    if (params.include_unsupported) sp.set('include_unsupported', 'true');
    return this.request('GET', `/system/fonts?${sp.toString()}`);
  }

  registerSystemFonts(projectId: string, fontKeys: string[]): Promise<ProjectFontItem[]> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/fonts/register-system`, { font_keys: fontKeys });
  }

  listProjectFonts(
    projectId: string,
    params: { offset?: number; limit?: number; q?: string; source_type?: string } = {},
  ): Promise<ProjectFontPage> {
    const sp = new URLSearchParams();
    sp.set('offset', String(params.offset ?? 0));
    sp.set('limit', String(params.limit ?? 50));
    if (params.q) sp.set('q', params.q);
    if (params.source_type) sp.set('source_type', params.source_type);
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/fonts?${sp.toString()}`);
  }

  getProjectFont(projectId: string, fontId: string): Promise<ProjectFontItem> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/fonts/${encodeURIComponent(fontId)}`);
  }

  importedFontFileUrl(projectId: string, fontId: string, sha256?: string | null): string {
    const v = sha256 ? `?v=${encodeURIComponent(sha256.slice(0, 8))}` : '';
    return `${this.baseUrl}/projects/${encodeURIComponent(projectId)}/fonts/${encodeURIComponent(fontId)}/file${v}`;
  }

  uploadFont(
    projectId: string,
    file: File,
    options: { userLicenseNote?: string; confirmLicenseReviewed?: boolean; onProgress?: (percent: number) => void } = {},
  ): Promise<FontImportResult> {
    const form = new FormData();
    form.append('file', file);
    form.append('user_license_note', options.userLicenseNote ?? '');
    form.append('confirm_license_reviewed', options.confirmLicenseReviewed ? 'true' : 'false');
    const url = `${this.baseUrl}/projects/${encodeURIComponent(projectId)}/fonts/import`;
    if (typeof XMLHttpRequest === 'undefined') {
      return this.request('POST', `/projects/${encodeURIComponent(projectId)}/fonts/import`, form);
    }
    return new Promise<FontImportResult>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', url);
      xhr.setRequestHeader('X-Request-ID', generateRequestId());
      xhr.timeout = 120_000;
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && options.onProgress) {
          options.onProgress(Math.min(100, Math.round((ev.loaded / ev.total) * 100)));
        }
      };
      xhr.onload = () => {
        let payload: unknown = null;
        try {
          payload = JSON.parse(xhr.responseText);
        } catch {
          payload = null;
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(payload as FontImportResult);
          return;
        }
        if (isErrorResponseShape(payload)) {
          const e = payload.error;
          reject(
            new ApiClientError({
              code: e.code,
              message: e.message,
              category: e.category,
              source: e.source,
              suggestion: e.suggestion,
              requestId: e.request_id ?? xhr.getResponseHeader('X-Request-ID'),
              status: xhr.status,
              details: Array.isArray(e.details) ? e.details : [],
            }),
          );
        } else {
          reject(
            new ApiClientError({
              code: `HTTP_${xhr.status}`,
              message: `上传失败（HTTP ${xhr.status}）`,
              status: xhr.status,
              requestId: xhr.getResponseHeader('X-Request-ID'),
            }),
          );
        }
      };
      xhr.onerror = () =>
        reject(new ApiClientError({ code: 'NETWORK_ERROR', message: '字体上传网络连接失败', category: 'network', status: 0 }));
      xhr.ontimeout = () =>
        reject(new ApiClientError({ code: 'REQUEST_TIMEOUT', message: '字体上传超时（120s）', category: 'network', status: 0 }));
      xhr.send(form);
    });
  }

  setDefaultFont(projectId: string, fontId: string | null, baseRevision: number): Promise<SaveProjectResult> {
    return this.request('PUT', `/projects/${encodeURIComponent(projectId)}/fonts/default`, {
      font_id: fontId,
      base_revision: baseRevision,
    });
  }

  updateFontLicense(projectId: string, fontId: string, req: FontLicenseUpdateRequest): Promise<ProjectFontItem> {
    return this.request(
      'PATCH',
      `/projects/${encodeURIComponent(projectId)}/fonts/${encodeURIComponent(fontId)}/license`,
      req,
    );
  }

  getFontReferences(projectId: string, fontId: string): Promise<FontReferencesResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/fonts/${encodeURIComponent(fontId)}/references`);
  }

  removeProjectFont(projectId: string, fontId: string): Promise<FontRemoveResult> {
    return this.request('DELETE', `/projects/${encodeURIComponent(projectId)}/fonts/${encodeURIComponent(fontId)}`);
  }

  checkFontDependencies(projectId: string): Promise<FontDependencyReport> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/fonts/missing-check`);
  }

  /* ---------------- 阶段 2：素材库 API ---------------- */

  listAssets(
    projectId: string,
    params: { asset_type?: string; q?: string; tag?: string; offset?: number; limit?: number } = {},
  ): Promise<AssetLibraryPage> {
    const qs = new URLSearchParams();
    if (params.asset_type) qs.set('asset_type', params.asset_type);
    if (params.q) qs.set('q', params.q);
    if (params.tag) qs.set('tag', params.tag);
    qs.set('offset', String(params.offset ?? 0));
    qs.set('limit', String(params.limit ?? 50));
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/assets?${qs.toString()}`);
  }

  importImageAsset(projectId: string, file: File, tags = '', containsText?: boolean | null): Promise<AssetImportResult> {
    const fd = new FormData();
    fd.append('file', file, file.name);
    if (tags) fd.append('tags', tags);
    if (containsText !== undefined && containsText !== null) fd.append('contains_text', String(containsText));
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/assets/import`, fd);
  }

  getAsset(projectId: string, assetId: string): Promise<AssetLibraryItem> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}`);
  }

  listAssetVersions(projectId: string, assetId: string): Promise<AssetVersionListResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}/versions`);
  }

  replaceAssetFile(projectId: string, assetId: string, file: File, expectedRevision?: number): Promise<ReplaceAssetVersionResult> {
    const fd = new FormData();
    fd.append('file', file, file.name);
    if (expectedRevision !== undefined) fd.append('expected_asset_revision', String(expectedRevision));
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}/replace`, fd);
  }

  updateAssetMeta(projectId: string, assetId: string, req: UpdateAssetMetaRequest): Promise<AssetLibraryItem> {
    return this.request('PATCH', `/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}`, req);
  }

  removeAssetRecord(projectId: string, assetId: string): Promise<RemoveAssetResult> {
    return this.request('DELETE', `/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}`);
  }

  getAssetReferences(projectId: string, assetId: string): Promise<AssetReferencesResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}/references`);
  }

  checkAssetsIntegrity(projectId: string, assetId?: string): Promise<AssetIntegrityReport> {
    const qs = assetId ? `?asset_id=${encodeURIComponent(assetId)}` : '';
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/assets/integrity${qs}`);
  }

  assetContentUrl(projectId: string, assetId: string, assetRevision?: number): string {
    const rev = assetRevision !== undefined ? `?asset_revision=${assetRevision}` : '';
    return `${this.baseUrl}/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}/content${rev}`;
  }

  /* ---------------- 阶段 2：角色装配 API ---------------- */

  listCharacters(
    projectId: string,
    params: { family_id?: string; q?: string; offset?: number; limit?: number } = {},
  ): Promise<CharacterPage> {
    const qs = new URLSearchParams();
    if (params.family_id) qs.set('family_id', params.family_id);
    if (params.q) qs.set('q', params.q);
    qs.set('offset', String(params.offset ?? 0));
    qs.set('limit', String(params.limit ?? 50));
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/characters?${qs.toString()}`);
  }

  createCharacter(projectId: string, req: CreateCharacterRequest): Promise<SaveCharacterResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/characters`, req);
  }

  getCharacter(projectId: string, characterId: string): Promise<CharacterDefinition> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}`);
  }

  saveCharacter(projectId: string, characterId: string, req: SaveCharacterRequest): Promise<SaveCharacterResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}/save`, req);
  }

  deriveCharacterLod(projectId: string, characterId: string, req: DeriveLodRequest): Promise<SaveCharacterResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}/derive-lod`, req);
  }

  deleteCharacter(projectId: string, characterId: string): Promise<CharacterDeleteResult> {
    return this.request('DELETE', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}`);
  }

  listCharacterSnapshotsStatus(projectId: string): Promise<CharacterSnapshotStatusResponse[]> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/characters/snapshots/status`);
  }

  getCharacterSnapshotStatus(projectId: string, characterId: string): Promise<CharacterSnapshotStatusResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}/snapshot-status`);
  }

  retryCharacterSnapshot(projectId: string, characterId: string): Promise<SaveCharacterResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}/snapshot-retry`);
  }

  /* ---------------- 阶段 3：场景资产 API ---------------- */

  listScenes(projectId: string, params: { q?: string; offset?: number; limit?: number } = {}): Promise<ScenePage> {
    const qs = new URLSearchParams();
    if (params.q) qs.set('q', params.q);
    qs.set('offset', String(params.offset ?? 0));
    qs.set('limit', String(params.limit ?? 100));
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes?${qs.toString()}`);
  }

  createScene(projectId: string, req: CreateSceneRequest): Promise<SaveSceneResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes`, req);
  }

  getScene(projectId: string, sceneId: string): Promise<SceneDefinition> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}`);
  }

  saveScene(projectId: string, sceneId: string, req: SaveSceneRequest): Promise<SaveSceneResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/save`, req);
  }

  deleteScene(projectId: string, sceneId: string): Promise<SceneDeleteResult> {
    return this.request('DELETE', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}`);
  }

  previewSceneIrDraft(projectId: string, req: SceneTimelinePreviewRequest): Promise<RenderSceneSnapshotData> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/preview-ir`, req);
  }

  getSceneSnapshotStatus(projectId: string, sceneId: string): Promise<SceneSnapshotStatusResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/snapshot-status`);
  }

  retrySceneSnapshot(projectId: string, sceneId: string): Promise<SaveSceneResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/snapshot-retry`);
  }

  getTimelineSnapshotStatus(projectId: string, sceneId: string): Promise<SceneTimelineSnapshotStatusResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/timeline/snapshot-status`);
  }

  retryTimelineSnapshot(projectId: string, sceneId: string): Promise<SaveSceneResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/timeline/snapshot-retry`);
  }

  /* ---------------- 阶段 3：场景时间轴 API ---------------- */

  getSceneTimeline(projectId: string, sceneId: string): Promise<SceneTimelineView> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/timeline`);
  }

  saveSceneTimeline(projectId: string, sceneId: string, req: SaveSceneTimelineRequest): Promise<SaveSceneTimelineResult> {
    return this.request('PUT', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/timeline`, req);
  }

  /* ---------------- 阶段 6：模型适配器与 AI/DSL 时间轴 API ---------------- */

  getModelAdaptersOverview(): Promise<ModelProfileListResponse> {
    return this.request('GET', `/model-adapters/overview`);
  }

  putModelAdapterProfile(profileKey: string, req: ModelAdapterProfilePutRequest): Promise<ModelAdapterProfilePublic> {
    return this.request('PUT', `/model-adapters/profiles/${encodeURIComponent(profileKey)}`, req);
  }

  testModelAdapterProfile(profileKey: string): Promise<ModelConnectionTestResult> {
    return this.request('POST', `/model-adapters/profiles/${encodeURIComponent(profileKey)}/test`, {});
  }

  generateText(req: TextGenerationRequest): Promise<TextGenerationResponse> {
    return this.request('POST', `/model-adapters/text-generate`, req);
  }

  generateImage(req: ImageGenerationRequest): Promise<ImageGenerationResponse> {
    return this.request('POST', `/model-adapters/image-generate`, req);
  }

  compileSceneDsl(projectId: string, sceneId: string, req: CompileDslRequestPayload): Promise<DslCompilePreviewResponse> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/dsl/compile`, req);
  }

  proposeAiTimeline(projectId: string, sceneId: string, req: AiTimelineProposalRequestPayload): Promise<AiTimelineProposalResponse> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/ai-timeline/propose`, req);
  }

  listAiGenerations(projectId: string, sceneId: string, limit = 50, offset = 0): Promise<AiGenerationRecordListResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/ai-generations?limit=${encodeURIComponent(String(limit))}&offset=${encodeURIComponent(String(offset))}`);
  }

  verifyAiGeneration(projectId: string, sceneId: string, recordId: string): Promise<AiGenerationVerifyResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/ai-generations/${encodeURIComponent(recordId)}/verify`, {});
  }

  /* ---------------- 阶段 3：表情映射 API ---------------- */

  getExpressionMap(projectId: string, characterId: string): Promise<ExpressionMapView> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}/expression-map`);
  }

  saveExpressionMap(projectId: string, characterId: string, req: SaveExpressionMapRequest): Promise<ExpressionMapView> {
    return this.request('PUT', `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}/expression-map`, req);
  }

  /* ---------------- 阶段 3：动作模板 API ---------------- */

  listActionPresets(projectId: string): Promise<ActionPresetListResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/action-presets`);
  }

  createActionPreset(projectId: string, req: CreateActionPresetRequest): Promise<ActionPreset> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/action-presets`, req);
  }

  saveActionPreset(projectId: string, actionId: string, req: SaveActionPresetRequest): Promise<ActionPreset> {
    return this.request('PUT', `/projects/${encodeURIComponent(projectId)}/action-presets/${encodeURIComponent(actionId)}`, req);
  }

  deleteActionPreset(projectId: string, actionId: string): Promise<ActionPresetDeleteResult> {
    return this.request('DELETE', `/projects/${encodeURIComponent(projectId)}/action-presets/${encodeURIComponent(actionId)}`);
  }

  /* ---------------- 阶段 4：文字排版 / 样张 / 预检 API ---------------- */

  batchTextLayout(projectId: string, entities: TextEntityData[]): Promise<TextNodeLayoutBatchResponse> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/text-layout/batch`, { items: entities });
  }

  /** 后端真实字体 PNG 样张（二进制响应，返回 Blob 与响应头 X-Font-Status / X-Text-Layout-Lines）。 */
  async renderTextPreviewPng(projectId: string, req: TextRenderPreviewRequest): Promise<TextRenderPreviewPngResult> {
    const rid = generateRequestId();
    const response = await this.fetchImpl(`${this.baseUrl}/projects/${encodeURIComponent(projectId)}/text-render/preview-png`, {
      method: 'POST',
      headers: { 'X-Request-ID': rid, 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
    });
    if (!response.ok) {
      const text = await response.text();
      let payload: unknown = null;
      try { payload = text ? JSON.parse(text) : null; } catch { payload = null; }
      if (isErrorResponseShape(payload)) {
        const e = payload.error;
        throw new ApiClientError({
          code: e.code, message: e.message, category: e.category, source: e.source, suggestion: e.suggestion,
          requestId: e.request_id ?? response.headers.get('X-Request-ID') ?? rid, status: response.status,
          details: Array.isArray(e.details) ? e.details : [],
        });
      }
      throw new ApiClientError({ code: `HTTP_${response.status}`, message: `样张接口失败（HTTP ${response.status}）`, status: response.status, requestId: rid });
    }
    const blob = await response.blob();
    const fontStatus = response.headers.get('X-Font-Status') ?? 'resolved';
    const lineCount = Number(response.headers.get('X-Text-Layout-Lines') ?? '0') || 0;
    return { blob, fontStatus, lineCount };
  }

  runTextPreflight(projectId: string, sceneId: string, req: TextPreflightRequest = {}): Promise<TextPreflightReport> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/text-preflight`, req);
  }

  /* ---------------- 阶段 4：字幕轨 API（独立 revision） ---------------- */

  getSubtitleTrack(projectId: string, sceneId: string): Promise<SubtitleTrackView> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles`);
  }

  saveSubtitleTrack(projectId: string, sceneId: string, req: SaveSubtitleTrackRequest): Promise<SaveSubtitleTrackResult> {
    return this.request('PUT', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles`, req);
  }

  getSubtitleSnapshotStatus(projectId: string, sceneId: string): Promise<SubtitleTrackSnapshotStatusResponse> {
    return this.request('GET', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles/snapshot-status`);
  }

  retrySubtitleSnapshot(projectId: string, sceneId: string): Promise<SubtitleTrackSnapshotStatusResponse> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles/snapshot-retry`, {});
  }

  shiftSubtitleTrack(projectId: string, sceneId: string, req: SubtitleShiftRequest): Promise<SubtitleShiftResult> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles/shift`, req);
  }

  parseSubtitleSrt(projectId: string, sceneId: string, srtText: string): Promise<SrtParseResponse> {
    return this.request('POST', `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles/parse-srt`, { srt_text: srtText });
  }

  /** 导出 SRT 为纯文本（非 JSON，不经 request 的 JSON.parse），供浏览器 Blob 下载。 */
  async exportSubtitleTrackSrt(projectId: string, sceneId: string, req: SrtExportRequest = {}): Promise<{ text: string; filename: string }> {
    const rid = generateRequestId();
    const response = await this.fetchImpl(`${this.baseUrl}/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/subtitles/export-srt`, {
      method: 'POST',
      headers: { 'X-Request-ID': rid, 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
    });
    const text = await response.text();
    if (!response.ok) {
      let payload: unknown = null;
      try { payload = text ? JSON.parse(text) : null; } catch { payload = null; }
      if (isErrorResponseShape(payload)) {
        const e = payload.error;
        throw new ApiClientError({
          code: e.code, message: e.message, category: e.category, source: e.source, suggestion: e.suggestion,
          requestId: e.request_id ?? response.headers.get('X-Request-ID') ?? rid, status: response.status,
          details: Array.isArray(e.details) ? e.details : [],
        });
      }
      throw new ApiClientError({ code: `HTTP_${response.status}`, message: `SRT 导出失败（HTTP ${response.status}）`, status: response.status, requestId: rid });
    }
    const cd = response.headers.get('Content-Disposition') ?? '';
    const m = /filename="?([^";]+)"?/.exec(cd);
    return { text, filename: m ? m[1] : `${sceneId}.srt` };
  }

  // ---- 阶段 5：音频素材、音频轨、快照状态与模型接口预留 ----

  importAudioAsset(projectId: string, file: File, tags: string[] = []): Promise<AssetImportResult> {
    const form = new FormData();
    form.append('file', file, file.name);
    if (tags.length) form.append('tags', tags.join(','));
    return this.request<AssetImportResult>('POST', `/projects/${projectId}/assets/import-audio`, form);
  }

  getAudioMeta(projectId: string, assetId: string, assetRevision?: number, waveformBuckets = 128): Promise<AudioMetaView> {
    const qs = new URLSearchParams();
    if (assetRevision != null) qs.set('asset_revision', String(assetRevision));
    qs.set('waveform_buckets', String(waveformBuckets));
    return this.request<AudioMetaView>('GET', `/projects/${projectId}/assets/${assetId}/audio-meta?${qs.toString()}`);
  }

  getAudioTrack(projectId: string, sceneId: string): Promise<AudioTrackView> {
    return this.request<AudioTrackView>('GET', `/projects/${projectId}/scenes/${sceneId}/audio-track`);
  }

  saveAudioTrack(projectId: string, sceneId: string, body: SaveAudioTrackPayload): Promise<SaveAudioTrackResultData> {
    return this.request<SaveAudioTrackResultData>('PUT', `/projects/${projectId}/scenes/${sceneId}/audio-track`, body);
  }

  getAudioTrackSnapshotStatus(projectId: string, sceneId: string): Promise<AudioTrackSnapshotStatusView> {
    return this.request<AudioTrackSnapshotStatusView>('GET', `/projects/${projectId}/scenes/${sceneId}/audio-track/snapshot-status`);
  }

  retryAudioTrackSnapshot(projectId: string, sceneId: string): Promise<AudioTrackSnapshotStatusView> {
    return this.request<AudioTrackSnapshotStatusView>('POST', `/projects/${projectId}/scenes/${sceneId}/audio-track/snapshot-retry`);
  }

  getAudioAdapters(): Promise<AudioAdaptersStatusView> {
    return this.request<AudioAdaptersStatusView>('GET', `/audio-adapters`);
  }

  async fetchAssetBinary(projectId: string, assetId: string, assetRevision?: number): Promise<ArrayBuffer> {
    const resp = await fetch(this.assetContentUrl(projectId, assetId, assetRevision));
    if (!resp.ok) throw new Error(`音频内容读取失败（HTTP ${resp.status}）`);
    return resp.arrayBuffer();
  }

  /* ---------------- 阶段 7：视频制作 API ---------------- */
  getFfmpegConfig(): Promise<FfmpegMachineConfigData> {
    return this.request<FfmpegMachineConfigData>('GET', '/system/ffmpeg-config');
  }
  saveFfmpegConfig(body: FfmpegMachineConfigData): Promise<FfmpegMachineConfigData> {
    return this.request<FfmpegMachineConfigData>('PUT', '/system/ffmpeg-config', body);
  }
  getFfmpegCandidates(dir?: string): Promise<FfmpegCandidatesResponseData> {
    const qs = dir ? `?dir=${encodeURIComponent(dir)}` : '';
    return this.request<FfmpegCandidatesResponseData>('GET', `/system/ffmpeg-candidates${qs}`);
  }
  probeFfmpeg(body: FfmpegProbeRequestData = {}): Promise<FfmpegCapabilityReportData> {
    return this.request<FfmpegCapabilityReportData>('POST', '/system/ffmpeg-probe', body);
  }
  getStoryboard(projectId: string): Promise<StoryboardViewData> {
    return this.request<StoryboardViewData>('GET', `/projects/${encodeURIComponent(projectId)}/storyboard`);
  }
  saveStoryboard(projectId: string, body: SaveStoryboardRequestData): Promise<SaveStoryboardResultData> {
    return this.request<SaveStoryboardResultData>('POST', `/projects/${encodeURIComponent(projectId)}/storyboard/save`, body);
  }
  preflightExport(projectId: string, body: ExportOptionsData): Promise<ExportPreflightReportData> {
    return this.request<ExportPreflightReportData>('POST', `/projects/${encodeURIComponent(projectId)}/export/preflight`, body);
  }
  startExport(projectId: string, body: ExportOptionsData): Promise<ExportJobViewData> {
    return this.request<ExportJobViewData>('POST', `/projects/${encodeURIComponent(projectId)}/exports`, body);
  }
  listExportJobs(projectId: string, limit = 50, offset = 0): Promise<ExportJobListResponseData> {
    return this.request<ExportJobListResponseData>('GET', `/projects/${encodeURIComponent(projectId)}/exports?limit=${limit}&offset=${offset}`);
  }
  getExportJob(projectId: string, exportId: string): Promise<ExportJobViewData> {
    return this.request<ExportJobViewData>('GET', `/projects/${encodeURIComponent(projectId)}/exports/${encodeURIComponent(exportId)}`);
  }
  cancelExport(projectId: string, exportId: string): Promise<ExportJobViewData> {
    return this.request<ExportJobViewData>('POST', `/projects/${encodeURIComponent(projectId)}/exports/${encodeURIComponent(exportId)}/cancel`, {});
  }
  verifyExportJob(projectId: string, exportId: string): Promise<ExportVerifyResultData> {
    return this.request<ExportVerifyResultData>('POST', `/projects/${encodeURIComponent(projectId)}/exports/${encodeURIComponent(exportId)}/verify`, {});
  }
}
