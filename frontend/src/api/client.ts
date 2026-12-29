/** 统一前端 API 客户端（1A-4）：request_id 透传、ErrorResponse 解析、warnings 回调、超时控制。 */
import type {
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
} from './types.ts';

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export interface ApiClientOptions {
  baseUrl?: string;
  fetchImpl?: FetchLike;
  timeoutMs?: number;
  onWarning?: (warnings: ApiWarning[], requestId: string | null) => void;
}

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

  private async request<T>(method: 'GET' | 'POST' | 'PUT', path: string, body?: unknown, requestId?: string): Promise<T> {
    const rid = requestId ?? generateRequestId();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers: {
          'Content-Type': 'application/json',
          'X-Request-ID': rid,
        },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
      });
    } catch (cause) {
      const isTimeout = cause instanceof Error && cause.name === 'AbortError';
      throw new ApiClientError({
        code: isTimeout ? 'REQUEST_TIMEOUT' : 'NETWORK_ERROR',
        message: isTimeout ? `请求超过 ${this.timeoutMs}ms 未响应` : `无法连接到后端服务：${cause instanceof Error ? cause.message : String(cause)}`,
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
}
