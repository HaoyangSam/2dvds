import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  ConfigProvider,
  Descriptions,
  Dropdown,
  Input,
  Layout,
  Menu,
  Modal,
  Radio,
  Space,
  Spin,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import zhCN from 'antd/locale/zh_CN';

import { ApiClient, ApiClientError } from './api/client.ts';
import type {
  AppRuntimeSettings,
  HealthResponse,
  OpenProjectResult,
  ProjectEntity,
  ProjectSnapshotStatusResponse,
  RecoveryDraftInfo,
} from './api/types.ts';
import { HistoryStack } from './editor/history.ts';
import { HistoryScopeManager } from './editor/scopeHistory.ts';
import { cloneValue } from './editor/patch.ts';
import { WORKSPACE_NAV_ITEMS } from './workspace/navConfig.ts';
import type { CharacterAssemblyDraft } from './modules/character/characterDraftModel.ts';
import type { CharacterEditorHandle } from './modules/character/CharacterAssemblyPage.tsx';
import type { SceneEditorHandle } from './modules/scene/SceneAssemblyPage.tsx';
import type { MotionEditorHandle } from './modules/motion/MotionExpressionPage.tsx';
import type { ActionPresetDraft, ExpressionMapDraft, SceneAssemblyDraft, SceneTimelineDraft } from './modules/motion/stage3DraftModel.ts';
import type { SubtitleTrackDraft } from './modules/text/subtitleDraftModel.ts';
import {
  applyRecoveryContentToDraft,
  describeRecoveryDraft,
  draftEquals,
  draftFromProject,
  validateDraftClient,
  type WorkspaceDraft,
} from './workspace/draftModel.ts';
import ModulePlaceholderPage from './modules/placeholder/ModulePlaceholderPage.tsx';

const OverviewSettingsTab = lazy(() => import('./modules/project/OverviewSettingsTab.tsx'));
const BackupAutosaveTab = lazy(() => import('./modules/project/BackupAutosaveTab.tsx'));
const FontPanel = lazy(() => import('./modules/font/FontPanel.tsx'));
const HealthHardwareTab = lazy(() => import('./modules/system/HealthHardwareTab.tsx'));
const CharacterAssemblyPage = lazy(() => import('./modules/character/CharacterAssemblyPage.tsx'));
const AssetLibraryPage = lazy(() => import('./modules/library/AssetLibraryPage.tsx'));
const SceneAssemblyPage = lazy(() => import('./modules/scene/SceneAssemblyPage.tsx'));
const MotionExpressionPage = lazy(() => import('./modules/motion/MotionExpressionPage.tsx'));
const ModelAdaptersTab = lazy(() => import('./modules/system/ModelAdaptersTab.tsx'));
const VideoProductionPage = lazy(() => import('./modules/video/VideoProductionPage.tsx'));

function makeCommandId(): string {
  const bytes = new Uint8Array(12);
  globalThis.crypto.getRandomValues(bytes);
  return 'cmd_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

interface ConflictInfo {
  message: string;
  serverRevision: string | null;
}

type ProjectDialogKind = 'create' | 'open' | 'saveAs' | null;

export default function App() {
  const [warnings, setWarnings] = useState<Array<{ code: string; message: string }>>([]);
  const clientRef = useRef<ApiClient | null>(null);
  if (clientRef.current === null) {
    clientRef.current = new ApiClient({
      baseUrl: '/api/v1',
      timeoutMs: 90_000,
      onWarning: (ws) => setWarnings((prev) => [...prev.slice(-30), ...ws]),
    });
  }
  const api = clientRef.current;

  // ---- 后端健康状态 ----
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);

  // ---- 项目三态模型与撤销栈 ----
  const [project, setProject] = useState<ProjectEntity | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [openDirectory, setOpenDirectory] = useState<string | null>(null);
  const [dbSchemaVersion, setDbSchemaVersion] = useState<number | null>(null);
  const [committedDraft, setCommittedDraft] = useState<WorkspaceDraft | null>(null);
  const [draft, setDraft] = useState<WorkspaceDraft | null>(null);
  const historyRef = useRef(new HistoryStack({ max_steps: 100, merge_window_ms: 500 }));
  const charHistoryRef = useRef(new HistoryScopeManager<CharacterAssemblyDraft>({ max_steps: 100, merge_window_ms: 500 }));
  const [activeCharHandle, setActiveCharHandle] = useState<CharacterEditorHandle | null>(null);
  const activeCharHandleRef = useRef<CharacterEditorHandle | null>(null);
  activeCharHandleRef.current = activeCharHandle;
  const [characterDirty, setCharacterDirty] = useState(false);
  const characterDirtyRef = useRef(false);
  characterDirtyRef.current = characterDirty;
  const [charLifecycleEpoch, setCharLifecycleEpoch] = useState(0);
  const [charCloseGuardOpen, setCharCloseGuardOpen] = useState(false);
  const [charCloseBusy, setCharCloseBusy] = useState(false);
  // 阶段 3 独立撤销作用域与生命周期隔离（不与 project_settings 或 character_assembly 串栈）
  const sceneHistoryRef = useRef(new HistoryScopeManager<SceneAssemblyDraft>({ max_steps: 100, merge_window_ms: 500 }));
  const sceneTimelineHistoryRef = useRef(new HistoryScopeManager<SceneTimelineDraft>({ max_steps: 100, merge_window_ms: 500 }));
  const actionPresetHistoryRef = useRef(new HistoryScopeManager<ActionPresetDraft>({ max_steps: 100, merge_window_ms: 500 }));
  const emHistoryRef = useRef(new HistoryScopeManager<ExpressionMapDraft>({ max_steps: 100, merge_window_ms: 500 }));
  const subtitleHistoryRef = useRef(new HistoryScopeManager<SubtitleTrackDraft>({ max_steps: 100, merge_window_ms: 500 }));
  const [activeSceneHandle, setActiveSceneHandle] = useState<SceneEditorHandle | null>(null);
  const activeSceneHandleRef = useRef<SceneEditorHandle | null>(null);
  activeSceneHandleRef.current = activeSceneHandle;
  const [activeMotionHandle, setActiveMotionHandle] = useState<MotionEditorHandle | null>(null);
  const activeMotionHandleRef = useRef<MotionEditorHandle | null>(null);
  activeMotionHandleRef.current = activeMotionHandle;
  const [sceneDirty, setSceneDirty] = useState(false);
  const sceneDirtyRef = useRef(false);
  sceneDirtyRef.current = sceneDirty;
  const [motionDirty, setMotionDirty] = useState(false);
  const motionDirtyRef = useRef(false);
  motionDirtyRef.current = motionDirty;
  const [sceneLifecycleEpoch, setSceneLifecycleEpoch] = useState(0);
  const [motionLifecycleEpoch, setMotionLifecycleEpoch] = useState(0);

  const clearAllWorkspaceHistories = useCallback(() => {
    charHistoryRef.current.clearAll();
    sceneHistoryRef.current.clearAll();
    sceneTimelineHistoryRef.current.clearAll();
    actionPresetHistoryRef.current.clearAll();
    emHistoryRef.current.clearAll();
    subtitleHistoryRef.current.clearAll();
    setCharacterDirty(false);
    setSceneDirty(false);
    setMotionDirty(false);
    setCharLifecycleEpoch((n) => n + 1);
    setSceneLifecycleEpoch((n) => n + 1);
    setMotionLifecycleEpoch((n) => n + 1);
  }, []);
  const [historyTick, setHistoryTick] = useState(0);
  const [savingState, setSavingState] = useState(false);

  // 最新值 ref 镜像（供键盘事件和定时器读取，避免闭包过期）
  const projectRef = useRef<ProjectEntity | null>(null);
  projectRef.current = project;
  const draftRef = useRef<WorkspaceDraft | null>(null);
  draftRef.current = draft;
  const committedRef = useRef<WorkspaceDraft | null>(null);
  committedRef.current = committedDraft;
  const sessionRef = useRef<string | null>(null);
  sessionRef.current = sessionId;

  // ---- 全局设置 / 快照 / 自动保存状态 ----
  const [runtimeSettings, setRuntimeSettings] = useState<AppRuntimeSettings | null>(null);
  const runtimeSettingsRef = useRef<AppRuntimeSettings | null>(null);
  runtimeSettingsRef.current = runtimeSettings;
  const [snapshotStatus, setSnapshotStatus] = useState<ProjectSnapshotStatusResponse | null>(null);
  const [lastAutosavedAt, setLastAutosavedAt] = useState<string | null>(null);
  const savingRef = useRef(false);
  const restoringRef = useRef(false);
  const lastAutosaveAttemptRef = useRef(0);
  const lastAutosaveWarnRef = useRef(0);
  const autosaveConflictNotifiedRef = useRef(false);
  const heartbeatStopRef = useRef(false);

  // ---- 界面布局与导航 ----
  const initialHash = typeof window !== 'undefined' ? window.location.hash.replace('#', '') : '';
  const [activeNav, setActiveNav] = useState<string>(
    WORKSPACE_NAV_ITEMS.some((i) => i.key === initialHash) ? initialHash : 'home',
  );
  const activeNavRef = useRef(activeNav);
  activeNavRef.current = activeNav;
  const [homeTabKey, setHomeTabKey] = useState<string>('overview');
  const [leftCollapsed, setLeftCollapsed] = useState(false);
  const [rightCollapsed, setRightCollapsed] = useState(false);

  // ---- 各类弹窗状态 ----
  const [projectDialog, setProjectDialog] = useState<ProjectDialogKind>(null);
  const [dirInput, setDirInput] = useState('');
  const [createNameInput, setCreateNameInput] = useState('我的 2D 项目');
  const [saveAsNameInput, setSaveAsNameInput] = useState('');
  const [dialogBusy, setDialogBusy] = useState(false);
  const [recentDirs, setRecentDirs] = useState<Array<{ root_path: string; name: string }>>([]);

  const [closeConfirmOpen, setCloseConfirmOpen] = useState(false);
  const [closeSecondConfirmOpen, setCloseSecondConfirmOpen] = useState(false);
  const [closeBusy, setCloseBusy] = useState(false);

  const [recoveryItems, setRecoveryItems] = useState<RecoveryDraftInfo[]>([]);
  const [recoveryOpen, setRecoveryOpen] = useState(false);
  const [selectedRecoveryId, setSelectedRecoveryId] = useState<string | null>(null);
  const [recoveryBusy, setRecoveryBusy] = useState(false);

  const [conflictInfo, setConflictInfo] = useState<ConflictInfo | null>(null);
  const [serverPreview, setServerPreview] = useState<ProjectEntity | null>(null);

  const isDirty = Boolean(committedDraft && draft && !draftEquals(committedDraft, draft));

  const refreshHealth = useCallback(async () => {
    setHealthLoading(true);
    setHealthError(null);
    try {
      const h = await api.health();
      setHealth(h);
    } catch (err) {
      setHealth(null);
      setHealthError(err instanceof Error ? err.message : String(err));
    } finally {
      setHealthLoading(false);
    }
  }, [api]);

  useEffect(() => {
    void refreshHealth();
    const timer = window.setInterval(() => void refreshHealth(), 12_000);
    return () => window.clearInterval(timer);
  }, [refreshHealth]);

  const refreshSnapshotStatus = useCallback(async () => {
    if (!projectRef.current) return;
    try {
      const s = await api.getSnapshotStatus();
      setSnapshotStatus(s);
    } catch {
      // 项目关闭或网络波动时由健康指示展示
    }
  }, [api]);

  const applyOpened = useCallback(
    async (res: OpenProjectResult | { project: ProjectEntity; session_id: string | null; default_font_id?: string | null; open_directory?: string; db_schema_version?: number }) => {
      const p = res.project;
      const df = res.default_font_id ?? null;
      const d = draftFromProject(p, df);
      projectRef.current = p;
      draftRef.current = d;
      committedRef.current = cloneValue(d);
      setProject(p);
      setDraft(d);
      setCommittedDraft(cloneValue(d));
      setSessionId(res.session_id);
      sessionRef.current = res.session_id;
      if ('open_directory' in res && res.open_directory) setOpenDirectory(res.open_directory);
      else setOpenDirectory(null);
      if ('db_schema_version' in res && res.db_schema_version) setDbSchemaVersion(res.db_schema_version);
      historyRef.current.clear();
      clearAllWorkspaceHistories();
      setHistoryTick((n) => n + 1);
      setLastAutosavedAt(null);
      setSnapshotStatus(null);
      setRuntimeSettings(null);
      heartbeatStopRef.current = false;
      autosaveConflictNotifiedRef.current = false;
      lastAutosaveAttemptRef.current = 0;
      try {
        setOpenDirectory(api.getCurrentProject ? (await api.getCurrentProject()).open_directory : null);
      } catch {
        // 保持已有 openDirectory
      }
      try {
        const s = await api.getSnapshotStatus();
        setSnapshotStatus(s);
      } catch {
        setSnapshotStatus(null);
      }
      if ('snapshots_repaired' in res) {
        const full = res as OpenProjectResult;
        const sceneRep = full.scene_snapshots_repaired ?? 0;
        const charRep = full.character_snapshots_repaired ?? 0;
        if (full.snapshots_repaired || sceneRep > 0 || charRep > 0 || (full.warnings && full.warnings.length > 0)) {
          const warnText = (full.warnings ?? []).map((w) => `${w.code}: ${w.message}`).join('\n');
          Modal.warning({
            title: '打开项目时已从 SQLite 核对并自动修复 JSON 快照',
            width: 660,
            content: (
              <div data-testid="open-snapshot-repair-notice">
                <p>快照修复结果：项目主快照 {full.snapshots_repaired ? '已修复' : '正常'}；角色快照修复 {charRep} 份；场景与时间轴快照修复 {sceneRep} 份（数据库事实源未回退）。</p>
                {warnText ? <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12, maxHeight: 220, overflow: 'auto' }}>{warnText}</pre> : null}
              </div>
            ),
            okText: '知道了',
          });
        }
      }
      try {
        const st = await api.getRuntimeSettings();
        setRuntimeSettings(st);
      } catch {
        // 默认按 60s 运行
      }
      // 查询是否存在未处理恢复草稿
      try {
        const drafts = await api.listRecoveryDrafts(false);
        setRecoveryItems(drafts.items);
        if (drafts.items.length > 0) {
          setSelectedRecoveryId(drafts.items[0].snapshot_id);
          setRecoveryOpen(true);
        } else {
          setRecoveryOpen(false);
          setSelectedRecoveryId(null);
        }
      } catch {
        setRecoveryItems([]);
      }
      setActiveNav('home');
      if (typeof window !== 'undefined') window.history.replaceState(null, '', '#home');
    },
    [api],
  );

  const performCloseSession = useCallback(async (): Promise<boolean> => {
    setCloseBusy(true);
    try {
      await api.closeProject();
      projectRef.current = null;
      draftRef.current = null;
      committedRef.current = null;
      sessionRef.current = null;
      setProject(null);
      setDraft(null);
      setCommittedDraft(null);
      setSessionId(null);
      setOpenDirectory(null);
      setSnapshotStatus(null);
      setRecoveryItems([]);
      setRecoveryOpen(false);
      historyRef.current.clear();
      clearAllWorkspaceHistories();
      setHistoryTick((n) => n + 1);
      setLastAutosavedAt(null);
      setCloseConfirmOpen(false);
      setCloseSecondConfirmOpen(false);
      return true;
    } catch (err) {
      const code = (err as { code?: string } | null)?.code;
      if (code === 'EXPORT_JOB_RUNNING') {
        Modal.warning({
          title: '当前有正在运行的导出任务，无法关闭项目',
          content: `后端拒绝关闭（错误码 EXPORT_JOB_RUNNING，HTTP 409）：${err instanceof Error ? err.message : String(err)}。请前往左侧「视频制作 → 导出任务与历史」点击「取消导出」或等待导出完成后再关闭项目。`,
        });
      } else {
        message.error(`关闭项目失败：${err instanceof Error ? err.message : String(err)}`);
      }
      return false;
    } finally {
      setCloseBusy(false);
    }
  }, [api]);

  const requestCloseProject = useCallback(() => {
    if (!projectRef.current) {
      message.info('当前没有已打开的项目');
      return;
    }
    const c = committedRef.current;
    const d = draftRef.current;
    if (!c || !d || draftEquals(c, d)) {
      if (characterDirtyRef.current || sceneDirtyRef.current || motionDirtyRef.current) {
        setCharCloseGuardOpen(true);
        return;
      }
      void performCloseSession().then((ok) => {
        if (ok) message.success('项目已正常关闭（WAL 已 checkpoint，会话标记为正常关闭）');
      });
      return;
    }
    setCloseConfirmOpen(true);
  }, [performCloseSession]);

  const doSave = useCallback(async (silent = false): Promise<boolean> => {
    const p = projectRef.current;
    const d = draftRef.current;
    if (!p || !d) {
      if (!silent) message.info('请先打开项目再执行保存');
      return false;
    }
    const issues = validateDraftClient(d);
    if (issues.length > 0) {
      if (!silent) {
        Modal.warning({
          title: '草稿参数暂不符合保存规则',
          content: (
            <ul>
              {issues.map((i) => (
                <li key={i.field}>{i.message}</li>
              ))}
            </ul>
          ),
        });
      }
      return false;
    }
    if (savingRef.current) return false;
    savingRef.current = true;
    setSavingState(true);
    try {
      const res = await api.saveProject({
        command_id: makeCommandId(),
        base_revision: p.revision,
        name: d.name.trim(),
        description: d.description,
        settings: d.settings,
        default_font_id: d.default_font_id,
      });
      projectRef.current = res.project;
      setProject(res.project);
      const nextCommitted: WorkspaceDraft = {
        name: res.project.name,
        description: res.project.description,
        settings: cloneValue(res.project.settings),
        default_font_id: d.default_font_id,
      };
      committedRef.current = nextCommitted;
      setCommittedDraft(nextCommitted);
      autosaveConflictNotifiedRef.current = false;
      void refreshSnapshotStatus();
      if (!silent) {
        message.success(
          res.snapshot_synced
            ? `已正式保存到 SQLite 并同步 JSON 快照（revision r${res.revision}）`
            : `主表已提交 r${res.revision}，但 JSON 快照导出失败（数据安全，可在快照状态卡手动重试）`,
          5,
        );
      }
      if (res.warnings.length > 0) {
        Modal.warning({ title: '保存警告', content: res.warnings.map((w) => w.message).join('\n') });
      }
      return true;
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409 && err.code === 'REVISION_CONFLICT') {
        const revDetail = err.details.find((it) => it.key === 'current_revision');
        setConflictInfo({ message: err.message, serverRevision: revDetail ? revDetail.value : null });
        setServerPreview(null);
      } else if (err instanceof ApiClientError && (err.code === 'SESSION_NOT_ACTIVE' || err.status === 409)) {
        Modal.warning({
          title: `保存未执行（${err.code}）`,
          content: `${err.message}\n${err.suggestion ?? ''}`,
        });
      } else if (!silent) {
        Modal.error({
          title: `保存失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
          content: err instanceof Error ? err.message : String(err),
        });
      }
      return false;
    } finally {
      savingRef.current = false;
      setSavingState(false);
    }
  }, [api, refreshSnapshotStatus]);

  const handleUndo = useCallback(() => {
    if (activeNavRef.current === 'characters' && activeCharHandleRef.current) {
      activeCharHandleRef.current.undo();
      setHistoryTick((n) => n + 1);
      return;
    }
    if (activeNavRef.current === 'scenes' && activeSceneHandleRef.current) {
      activeSceneHandleRef.current.undo();
      setHistoryTick((n) => n + 1);
      return;
    }
    if (activeNavRef.current === 'motions' && activeMotionHandleRef.current) {
      activeMotionHandleRef.current.undo();
      setHistoryTick((n) => n + 1);
      return;
    }
    const cur = draftRef.current;
    if (!cur || !projectRef.current) {
      message.info('请先打开项目后再使用撤销功能');
      return;
    }
    const res = historyRef.current.undo(cur);
    if (res.applied) {
      draftRef.current = res.state as WorkspaceDraft;
      setDraft(res.state as WorkspaceDraft);
      setHistoryTick((n) => n + 1);
      message.info(`已撤销：${res.label ?? '编辑'}（仅改本地草稿，不改 revision）`, 2);
    } else {
      message.info('当前已无可撤销的操作（撤销栈为空，未修改任何数据）', 3);
    }
  }, []);

  const handleRedo = useCallback(() => {
    if (activeNavRef.current === 'characters' && activeCharHandleRef.current) {
      activeCharHandleRef.current.redo();
      setHistoryTick((n) => n + 1);
      return;
    }
    if (activeNavRef.current === 'scenes' && activeSceneHandleRef.current) {
      activeSceneHandleRef.current.redo();
      setHistoryTick((n) => n + 1);
      return;
    }
    if (activeNavRef.current === 'motions' && activeMotionHandleRef.current) {
      activeMotionHandleRef.current.redo();
      setHistoryTick((n) => n + 1);
      return;
    }
    const cur = draftRef.current;
    if (!cur || !projectRef.current) {
      message.info('请先打开项目后再使用重做功能');
      return;
    }
    const res = historyRef.current.redo(cur);
    if (res.applied) {
      draftRef.current = res.state as WorkspaceDraft;
      setDraft(res.state as WorkspaceDraft);
      setHistoryTick((n) => n + 1);
      message.info(`已重做：${res.label ?? '编辑'}`, 2);
    } else {
      message.info('当前已无可重做的操作（重做栈为空）', 3);
    }
  }, []);

  // 快捷键 Ctrl+S / Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z
  const saveRef = useRef(doSave);
  saveRef.current = doSave;
  const undoRef = useRef(handleUndo);
  undoRef.current = handleUndo;
  const redoRef = useRef(handleRedo);
  redoRef.current = handleRedo;

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      const key = e.key.toLowerCase();
      if (key === 's') {
        e.preventDefault();
        if (activeNavRef.current === 'characters' && activeCharHandleRef.current) {
          void activeCharHandleRef.current.save();
        } else if (activeNavRef.current === 'scenes' && activeSceneHandleRef.current) {
          void activeSceneHandleRef.current.save();
        } else if (activeNavRef.current === 'motions' && activeMotionHandleRef.current) {
          void activeMotionHandleRef.current.save();
        } else {
          void saveRef.current(false);
        }
      } else if (key === 'z' && !e.shiftKey) {
        e.preventDefault();
        undoRef.current();
      } else if (key === 'y' || (key === 'z' && e.shiftKey)) {
        e.preventDefault();
        redoRef.current();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  // 自动保存定时器：仅在 dirty、页面可见、无保存/恢复执行中时按间隔发送
  useEffect(() => {
    const timer = window.setInterval(() => {
      const p = projectRef.current;
      const d = draftRef.current;
      const c = committedRef.current;
      const settings = runtimeSettingsRef.current;
      if (!p || !d || !c || draftEquals(d, c)) return;
      if (savingRef.current || restoringRef.current || closeConfirmOpen || conflictInfo !== null) return;
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
      const enabled = settings?.autosave_enabled ?? true;
      if (!enabled) return;
      const intervalSec = settings?.autosave_interval_sec ?? 60;
      const now = Date.now();
      if (now - lastAutosaveAttemptRef.current < intervalSec * 1000) return;
      lastAutosaveAttemptRef.current = now;
      void api
        .autosave({
          base_revision: p.revision,
          content: {
            name: d.name,
            description: d.description,
            settings: d.settings,
            default_font_id: d.default_font_id,
          },
          label: '前端自动保存保护',
        })
        .then((draftInfo) => {
          const dt = new Date(draftInfo.created_at);
          setLastAutosavedAt(Number.isNaN(dt.getTime()) ? draftInfo.created_at : dt.toLocaleTimeString());
          autosaveConflictNotifiedRef.current = false;
          // 状态卡仍保持 synced（由后端保证）
        })
        .catch((err: unknown) => {
          if (err instanceof ApiClientError) {
            if (err.status === 409 || err.code === 'REVISION_CONFLICT') {
              if (!autosaveConflictNotifiedRef.current) {
                autosaveConflictNotifiedRef.current = true;
                Modal.warning({
                  title: '项目已在别处更新，请刷新后再继续编辑',
                  content: `自动保存检测到版本冲突（base_revision=${p.revision}）：${err.message}。主表未被覆盖。`,
                  okText: '重新加载最新数据',
                  onOk: () => void reloadLatestFromServer(),
                });
              }
              return;
            }
            if (err.status === 422 || err.code === 'DRAFT_VALIDATION_FAILED') {
              if (now - lastAutosaveWarnRef.current > 30_000) {
                lastAutosaveWarnRef.current = now;
                message.warning('当前输入暂不符合规则，本次未写入恢复草稿（上一份有效恢复草稿保留）', 5);
              }
              return;
            }
          }
          if (now - lastAutosaveWarnRef.current > 60_000) {
            lastAutosaveWarnRef.current = now;
            message.warning(`自动保存保护暂未完成：${err instanceof Error ? err.message : String(err)}（不影响手动保存）`);
          }
        });
    }, 500);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, closeConfirmOpen, conflictInfo]);

  // 会话心跳定时器（默认每 15 秒）
  useEffect(() => {
    const timer = window.setInterval(() => {
      const sid = sessionRef.current;
      if (!sid || heartbeatStopRef.current) return;
      void api
        .heartbeat({ session_id: sid })
        .catch((err: unknown) => {
          if (err instanceof ApiClientError && err.code === 'SESSION_NOT_ACTIVE') {
            heartbeatStopRef.current = true;
            Modal.warning({
              title: '当前编辑会话已被关闭或接管',
              content: `${err.message}。为避免覆盖新数据，本页面的自动保存与心跳已暂停，请保存前重新加载最新项目。`,
              okText: '重新加载最新数据',
              onOk: () => void reloadLatestFromServer(),
            });
          }
        });
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [api]);

  // ---- 重新载入与恢复 ----
  const reloadLatestFromServer = useCallback(async () => {
    try {
      const cur = await api.getCurrentProject();
      const d = draftFromProject(cur.project, cur.default_font_id);
      projectRef.current = cur.project;
      draftRef.current = d;
      committedRef.current = cloneValue(d);
      setProject(cur.project);
      setDraft(d);
      setCommittedDraft(cloneValue(d));
      setOpenDirectory(cur.open_directory);
      setSessionId(cur.session_id);
      sessionRef.current = cur.session_id;
      setDbSchemaVersion(cur.db_schema_version);
      heartbeatStopRef.current = false;
      autosaveConflictNotifiedRef.current = false;
      historyRef.current.clear();
      clearAllWorkspaceHistories();
      setHistoryTick((n) => n + 1);
      setConflictInfo(null);
      setServerPreview(null);
      setRecoveryOpen(false);
      setRecoveryItems([]);
      await refreshSnapshotStatus();
      message.success(`已重新载入最新已保存数据（revision r${cur.project.revision}，本地撤销栈已清空）`);
    } catch (err) {
      message.error(`重新读取项目失败：${err instanceof Error ? err.message : String(err)}`);
    }
  }, [api, refreshSnapshotStatus]);

  const handleEditDraft = useCallback((next: WorkspaceDraft, mergeKey: string | null, label: string) => {
    const before = draftRef.current;
    if (!before) return;
    historyRef.current.record(before, next, { merge_key: mergeKey, label });
    draftRef.current = next;
    setDraft(next);
    setHistoryTick((n) => n + 1);
  }, []);

  // ---- 新建 / 打开 / 另存为 ----
  const openProjectDialog = async (kind: ProjectDialogKind) => {
    if (!kind) return;
    setProjectDialog(kind);
    setSaveAsNameInput(project ? `${project.name}_副本` : '');
    try {
      const recent = await api.listRecentProjects(10);
      setRecentDirs(recent.items.map((it) => ({ root_path: it.root_path, name: it.name })));
    } catch {
      setRecentDirs([]);
    }
  };

  const executeOpenByDirectory = async (directory: string, confirmMigration: boolean): Promise<OpenProjectResult> => {
    return api.openProject({ directory, confirm_migration: confirmMigration });
  };

  const confirmOpenFlow = async (directory: string, expectedKind: 'open' | 'create'): Promise<void> => {
    if (!directory.trim()) {
      message.info('请输入项目目录路径');
      return;
    }
    if (projectRef.current) {
      message.warning('当前已有项目处于打开状态，请先在「文件 → 关闭项目」中关闭后再执行新建或打开（避免未保存内容冲突）');
      return;
    }
    setDialogBusy(true);
    try {
      if (expectedKind === 'create') {
        const res = await api.createProject({ directory: directory.trim(), name: createNameInput.trim() || '未命名项目' });
        setProjectDialog(null);
        await applyOpened(res);
        message.success(`项目已创建并打开（目录 ${res.project.id}）`);
        return;
      }
      const dir = directory.trim();
      let confirmMigration = false;
      try {
        const inspect = await api.inspectProject(dir);
        if (inspect.requires_migration) {
          confirmMigration = await new Promise<boolean>((resolve) => {
            Modal.confirm({
              title: '检测到旧版数据库结构，需要确认升级',
              content: `该项目数据库迁移版本为 ${inspect.db_schema_version}，当前软件要求 ${inspect.target_db_schema_version}。点击继续后，系统会先自动创建可独立恢复的在线保护备份（pre_migrate），再执行迁移；原有 revision 与项目设置保持不变。是否继续？`,
              okText: '确认升级并打开（先自动备份）',
              cancelText: '取消打开',
              onOk: () => resolve(true),
              onCancel: () => resolve(false),
            });
          });
          if (!confirmMigration) {
            message.info('已取消升级，旧版项目未被改动');
            return;
          }
        }
      } catch (inspectErr) {
        if (inspectErr instanceof ApiClientError && inspectErr.code === 'DB_NOT_FOUND') {
          message.error(inspectErr.message);
          return;
        }
        // 预检异常时由正式 open 再次严格校验
      }
      const res = await executeOpenByDirectory(dir, confirmMigration);
      setProjectDialog(null);
      await applyOpened(res);
      message.success(
        res.migrated_from_db_version
          ? `旧版项目已安全升级（DB 迁移版本 ${res.migrated_from_db_version}→${res.db_schema_version}）并打开，revision r${res.project.revision}`
          : `已打开项目「${res.project.name}」（revision r${res.project.revision}）`,
      );
    } catch (err) {
      if (err instanceof ApiClientError && err.code === 'PROJECT_MIGRATION_REQUIRED') {
        Modal.confirm({
          title: '需要确认数据库结构升级',
          content: `${err.message}。是否立即自动备份后升级打开？`,
          okText: '确认自动备份并升级',
          cancelText: '取消',
          onOk: async () => {
            try {
              const r2 = await executeOpenByDirectory(directory.trim(), true);
              setProjectDialog(null);
              await applyOpened(r2);
              message.success('升级完成并已打开项目');
            } catch (e2) {
              Modal.error({ title: '升级失败', content: e2 instanceof Error ? e2.message : String(e2) });
            }
          },
        });
        return;
      }
      Modal.error({
        title: expectedKind === 'create' ? '新建项目失败' : '打开项目失败',
        content: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setDialogBusy(false);
    }
  };

  const executeSaveAs = async () => {
    if (!projectRef.current) {
      message.info('请先打开项目后再执行另存为');
      setProjectDialog(null);
      return;
    }
    if (!dirInput.trim()) {
      message.info('请输入另存为目标目录');
      return;
    }
    Modal.confirm({
      title: '确认另存为到目标目录？',
      content: `目标目录：${dirInput.trim()}。保护规则：目标目录必须不存在或为空目录；若非空目录，后端会直接拒绝（409/422），绝不会覆盖已有文件。另存副本拥有全新 project_id，原项目不受影响。`,
      okText: '确认另存为',
      cancelText: '取消',
      onOk: async () => {
        setDialogBusy(true);
        try {
          const res = await api.saveAsProject({ new_directory: dirInput.trim(), new_name: saveAsNameInput.trim() || null });
          setProjectDialog(null);
          Modal.success({
            title: '另存为成功',
            width: 620,
            content: `已另存为独立项目副本：${res.new_directory}（新 project_id=${res.new_project_id}，新 revision r${res.new_revision}，复制导入资产文件 ${res.copied_asset_files} 个，未复制 cache 临时目录）。`,
          });
        } catch (err) {
          Modal.error({ title: '另存为被拒绝（目标目录非空或路径不合法）', content: err instanceof Error ? err.message : String(err) });
        } finally {
          setDialogBusy(false);
        }
      },
    });
  };

  // ---- 恢复草稿三选 ----
  const selectedRecovery = useMemo(
    () => recoveryItems.find((r) => r.snapshot_id === selectedRecoveryId) ?? recoveryItems[0] ?? null,
    [recoveryItems, selectedRecoveryId],
  );

  const chooseLoadRecoveryDraft = () => {
    if (!selectedRecovery || !committedDraft) return;
    const merged = applyRecoveryContentToDraft(committedDraft, selectedRecovery.content);
    historyRef.current.clear();
      clearAllWorkspaceHistories(); // 载入恢复草稿清空撤销栈，防止旧补丁错套
    draftRef.current = merged;
    setDraft(merged);
    setHistoryTick((n) => n + 1);
    setRecoveryOpen(false);
    setActiveNav('home');
    setHomeTabKey('overview');
    message.warning('已载入异常前的草稿到编辑器草稿态（主表与 revision 未改动），请检查后点击“保存”正式生效', 8);
  };

  const chooseDiscardRecoveryDrafts = () => {
    Modal.confirm({
      title: '再次确认：放弃这些恢复草稿？',
      content: `将把 ${recoveryItems.length} 份未处理的恢复草稿标记为已放弃（保留历史记录行，不再弹出恢复提示）。SQLite 主表数据与 revision 完全保持最后保存状态，不做任何修改。`,
      okText: '确认放弃恢复草稿',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setRecoveryBusy(true);
        try {
          for (const item of recoveryItems) {
            await api.discardRecoveryDraft(item.snapshot_id);
          }
          setRecoveryItems([]);
          setRecoveryOpen(false);
          setSelectedRecoveryId(null);
          message.success('恢复草稿已放弃；主表保持最后保存状态');
        } catch (err) {
          message.error(`放弃恢复草稿失败：${err instanceof Error ? err.message : String(err)}`);
        } finally {
          setRecoveryBusy(false);
        }
      },
    });
  };

  const chooseDeferRecovery = () => {
    setRecoveryOpen(false);
    setActiveNav('home');
    setHomeTabKey('overview');
    message.info('已选择稍后决定：可在「项目概览与设置」顶部黄色提示条随时重新打开恢复草稿对话框');
  };

  const handleShowLatestPreview = async () => {
    try {
      const cur = await api.getCurrentProject();
      setServerPreview(cur.project);
    } catch (err) {
      message.error(`读取最新已保存版本失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  // ---- 顶部菜单 ----
  const menuBarItems = [
    {
      key: 'file',
      label: '文件',
      children: [
        { key: 'new-project', label: '新建项目…' },
        { key: 'open-project', label: '打开项目…（旧版自动提示迁移）' },
        { key: 'save', label: '保存（Ctrl+S）' },
        { key: 'save-as', label: '另存为…' },
        { type: 'divider' as const },
        { key: 'close-project', label: '关闭项目' },
      ],
    },
    {
      key: 'edit',
      label: '编辑',
      children: [
        {
          key: 'undo',
          label:
            activeNav === 'characters'
              ? `撤销角色部件草稿（Ctrl+Z）${activeCharHandle?.canUndo() ? `：${activeCharHandle.undoLabel() ?? '部件编辑'}` : ''}`
              : `撤销项目设置（Ctrl+Z）${historyRef.current.canUndo ? `：${historyRef.current.undoLabels().slice(-1)[0]}` : ''}`,
        },
        {
          key: 'redo',
          label:
            activeNav === 'characters'
              ? `重做角色部件草稿（Ctrl+Y）${activeCharHandle?.canRedo() ? '' : ''}`
              : `重做项目设置（Ctrl+Y）`,
        },
      ],
    },
    {
      key: 'project',
      label: '项目',
      children: [
        { key: 'goto-overview', label: '项目设置（概览与媒体规格）' },
        { key: 'goto-backup', label: '备份恢复与自动保存' },
        { key: 'goto-health', label: '路径健康检查' },
      ],
    },
    {
      key: 'view',
      label: '视图',
      children: [
        { key: 'toggle-left', label: leftCollapsed ? '展开左侧导航栏' : '折叠左侧导航栏' },
        { key: 'toggle-right', label: rightCollapsed ? '展开右侧信息侧栏' : '折叠右侧信息侧栏' },
      ],
    },
    {
      key: 'tools',
      label: '工具/设置',
      children: [
        { key: 'goto-fonts', label: '字体管理（当前已实现 · 1B）' },
        { key: 'goto-hardware', label: '硬件画像与加速偏好' },
        { key: 'future-ai-tools', label: '外部模型/AI 工具配置（模型与 AI 适配器）' },
      ],
    },
  ];

  const onTopMenuClick = ({ key }: { key: string }) => {
    const goHomeTab = (tab: string) => {
      setActiveNav('home');
      setHomeTabKey(tab);
      if (typeof window !== 'undefined') window.history.replaceState(null, '', '#home');
    };
    switch (key) {
      case 'new-project':
        void openProjectDialog('create');
        break;
      case 'open-project':
        void openProjectDialog('open');
        break;
      case 'save':
        if (activeNavRef.current === 'characters' && activeCharHandleRef.current) void activeCharHandleRef.current.save();
        else if (activeNavRef.current === 'scenes' && activeSceneHandleRef.current) void activeSceneHandleRef.current.save();
        else if (activeNavRef.current === 'motions' && activeMotionHandleRef.current) void activeMotionHandleRef.current.save();
        else void doSave(false);
        break;
      case 'save-as':
        if (!projectRef.current) message.info('请先打开项目后再执行另存为');
        else void openProjectDialog('saveAs');
        break;
      case 'close-project':
        requestCloseProject();
        break;
      case 'undo':
        handleUndo();
        break;
      case 'redo':
        handleRedo();
        break;
      case 'future-ai-tools':
        goHomeTab('adapters');
        break;
      case 'goto-overview':
        goHomeTab('overview');
        break;
      case 'goto-backup':
        goHomeTab('backup');
        break;
      case 'goto-fonts':
        goHomeTab('fonts');
        break;
      case 'goto-health':
        goHomeTab('health');
        break;
      case 'goto-hardware':
        goHomeTab('health');
        break;
      case 'toggle-left':
        setLeftCollapsed((v) => !v);
        break;
      case 'toggle-right':
        setRightCollapsed((v) => !v);
        break;
      default:
        message.info(`功能说明：${key}`);
    }
  };

  const activeLeftItem = WORKSPACE_NAV_ITEMS.find((i) => i.key === activeNav) ?? WORKSPACE_NAV_ITEMS[0];
  const handleRegisterCharEditor = useCallback((h: CharacterEditorHandle | null) => {
    activeCharHandleRef.current = h;
    setActiveCharHandle(h);
  }, []);

  const handleRegisterSceneEditor = useCallback((h: SceneEditorHandle | null) => {
    activeSceneHandleRef.current = h;
    setActiveSceneHandle(h);
  }, []);

  const handleRegisterMotionEditor = useCallback((h: MotionEditorHandle | null) => {
    activeMotionHandleRef.current = h;
    setActiveMotionHandle(h);
  }, []);

  const snapshotColor =
    snapshotStatus?.status === 'synced' ? 'green' : snapshotStatus?.status === 'export_failed' ? 'red' : snapshotStatus ? 'orange' : 'default';

  return (
    <ConfigProvider locale={zhCN}>
      <Layout style={{ minHeight: '100vh' }}>
        <Layout.Header
          style={{
            background: '#ffffff',
            borderBottom: '1px solid #e8e8e8',
            display: 'flex',
            alignItems: 'center',
            padding: '0 16px',
            height: 56,
            lineHeight: '56px',
            gap: 16,
          }}
        >
          <Typography.Title level={4} style={{ margin: 0, whiteSpace: 'nowrap' }}>
            2dvds 基础管理工作区
          </Typography.Title>
          <Dropdown menu={{ items: menuBarItems, onClick: onTopMenuClick }} trigger={['click']}>
            <Button data-testid="top-menu-trigger" style={{ marginTop: 11 }}>菜单（文件 / 编辑 / 项目 / 视图 / 工具设置）</Button>
          </Dropdown>
          <Space style={{ marginLeft: 'auto' }} size={12}>
            <span id="health-status" data-testid="health-status">
              {health ? <Tag color="green">后端正常 · {health.status}</Tag> : <Tag color="red">后端未连接</Tag>}
            </span>
            {health && (
              <span id="health-version" style={{ color: '#666', fontSize: 12 }}>
                v{health.app_version} · Schema {health.core_schema_version}
              </span>
            )}
            <Button size="small" onClick={() => void refreshHealth()} loading={healthLoading}>
              重新检测
            </Button>
            <Button size="small" onClick={() => setLeftCollapsed((v) => !v)} data-testid="btn-toggle-left">
              {leftCollapsed ? '展开左栏' : '收起左栏'}
            </Button>
            <Button size="small" onClick={() => setRightCollapsed((v) => !v)} data-testid="btn-toggle-right">
              {rightCollapsed ? '展开右栏' : '收起右栏'}
            </Button>
          </Space>
        </Layout.Header>

        {/* 显式水平菜单条（可见且每个菜单项可点击打开下拉，不隐藏任何菜单项） */}
        <div style={{ background: '#fff', borderBottom: '1px solid #eee', padding: '0 16px' }}>
          <Menu
            mode="horizontal"
            selectedKeys={[]}
            style={{ borderBottom: 'none', minHeight: 42, lineHeight: '42px' }}
            items={[
              { key: 'menu-file', label: '文件' },
              { key: 'menu-edit', label: '编辑' },
              { key: 'menu-project', label: '项目' },
              { key: 'menu-view', label: '视图' },
              { key: 'menu-tools', label: '工具/设置' },
            ].map((top) => {
              const matched = menuBarItems.find((m) => m.label === top.label);
              return { key: matched?.key ?? top.key, label: top.label, children: matched?.children };
            })}
            onClick={({ key }) => {
              onTopMenuClick({ key: String(key) });
            }}
          />
        </div>

        {!health && (
          <Alert
            type="error"
            showIcon
            banner
            message="后端未连接"
            description={`${healthError ?? '无法访问本地后端服务'}。请确认已运行 scripts/start_app.ps1 启动后端。`}
            action={<Button size="small" type="primary" onClick={() => void refreshHealth()}>重试连接</Button>}
          />
        )}

        <Layout>
          <Layout.Sider
            width={208}
            collapsedWidth={0}
            collapsed={leftCollapsed}
            theme="light"
            style={{ borderRight: '1px solid #eee' }}
          >
            <Menu
              mode="inline"
              selectedKeys={[activeNav]}
              style={{ height: '100%', borderRight: 0, paddingTop: 8 }}
              items={WORKSPACE_NAV_ITEMS.map((it) => ({
                key: it.key,
                label: it.label,
                title: it.stageLabel ?? '已开放',
              }))}
              onClick={({ key }) => {
                setActiveNav(key);
                if (typeof window !== 'undefined') window.history.replaceState(null, '', `#${key}`);
              }}
            />
            {!leftCollapsed && (
              <div style={{ padding: 12 }}>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  阶段 3 已开放「项目主页」「角色资产」「场景资产」「动作与表情」「素材库」；仅「视频制作」保留诚实占位（计划阶段 5）。
                  {characterDirty && activeNav !== 'characters' ? <div style={{ marginTop: 6 }}><Tag color="gold">角色有未保存草稿</Tag></div> : null}
                  {sceneDirty && activeNav !== 'scenes' ? <div style={{ marginTop: 6 }}><Tag color="gold">场景有未保存草稿</Tag></div> : null}
                  {motionDirty && activeNav !== 'motions' ? <div style={{ marginTop: 6 }}><Tag color="gold">动作/表情有未保存草稿</Tag></div> : null}
                </Typography.Text>
              </div>
            )}
          </Layout.Sider>

          <Layout.Content style={{ padding: 16, overflow: 'auto' }} data-testid="main-content">
            {project && (
              <div style={{ display: activeNav === 'characters' ? 'block' : 'none' }} data-testid="characters-mount-wrapper">
                <Suspense fallback={<Spin />}>
                  <CharacterAssemblyPage
                    key={`${project.id}:${charLifecycleEpoch}`}
                    api={api}
                    project={project}
                    isActive={activeNav === 'characters'}
                    historyManager={charHistoryRef.current}
                    onRegisterActiveEditor={handleRegisterCharEditor}
                    onDirtyChange={setCharacterDirty}
                    onOpenLibrary={() => {
                      setActiveNav('library');
                      window.history.replaceState(null, '', '#library');
                    }}
                  />
                </Suspense>
              </div>
            )}
            {project && (
              <div style={{ display: activeNav === 'scenes' ? 'block' : 'none' }} data-testid="scenes-mount-wrapper">
                <Suspense fallback={<Spin />}>
                  <SceneAssemblyPage
                    key={`${project.id}:${sceneLifecycleEpoch}`}
                    api={api}
                    project={project}
                    isActive={activeNav === 'scenes'}
                    sceneHistory={sceneHistoryRef.current}
                    timelineHistory={sceneTimelineHistoryRef.current}
                    onRegisterActiveEditor={handleRegisterSceneEditor}
                    onDirtyChange={setSceneDirty}
                    onOpenFontPanel={() => { setActiveNav('home'); setHomeTabKey('fonts'); }}
                    onOpenLibrary={() => { setActiveNav('library'); window.history.replaceState(null, '', '#library'); }}
                  />
                </Suspense>
              </div>
            )}
            {project && (
              <div style={{ display: activeNav === 'motions' ? 'block' : 'none' }} data-testid="motions-mount-wrapper">
                <Suspense fallback={<Spin />}>
                  <MotionExpressionPage
                    key={`${project.id}:${motionLifecycleEpoch}`}
                    api={api}
                    project={project}
                    isActive={activeNav === 'motions'}
                    timelineHistory={sceneTimelineHistoryRef.current}
                    presetHistory={actionPresetHistoryRef.current}
                    emHistory={emHistoryRef.current}
                    subtitleHistory={subtitleHistoryRef.current}
                    onRegisterActiveEditor={handleRegisterMotionEditor}
                    onDirtyChange={setMotionDirty}
                    onOpenScenes={() => { setActiveNav('scenes'); window.history.replaceState(null, '', '#scenes'); }}
                  />
                </Suspense>
              </div>
            )}
            {activeNav === 'home' ? (
              <TabsRouter
                activeKey={homeTabKey}
                onChange={setHomeTabKey}
                project={project}
                fallback={<Alert type="info" showIcon message="请先新建或打开一个项目" description="点击上方「文件 → 新建项目」或「打开项目」；也可以在未打开项目时浏览右侧后端状态或先配置机器级硬件偏好。" />}
                api={api}
                dbSchemaVersion={dbSchemaVersion}
                openDirectory={openDirectory}
                draft={draft}
                committedDraft={committedDraft}
                isDirty={isDirty}
                saving={savingState}
                onEditDraft={handleEditDraft}
                onSave={() => void doSave(false)}
                onUndo={handleUndo}
                onRedo={handleRedo}
                canUndo={historyRef.current.canUndo}
                canRedo={historyRef.current.canRedo}
                undoCount={historyRef.current.undoCount}
                redoCount={historyRef.current.redoCount}
                historyTick={historyTick}
                lastAutosavedAt={lastAutosavedAt}
                deferredRecoveryCount={recoveryItems.length}
                onShowRecoveryDrafts={() => setRecoveryOpen(true)}
                onReloadLatest={() => {
                  if (!projectRef.current) {
                    message.info('当前没有打开的项目');
                    return;
                  }
                  Modal.confirm({
                    title: '从 SQLite 重新载入最新已保存数据？',
                    content: '将放弃当前页面未保存草稿并用数据库最新状态替换，本地撤销栈也会清空。后端主表不会被修改。',
                    okText: '确认重新载入',
                    cancelText: '取消',
                    onOk: () => void reloadLatestFromServer(),
                  });
                }}
                runtimeSettings={runtimeSettings}
                onRuntimeSettingsUpdated={(s) => setRuntimeSettings(s)}
                onRestored={reloadLatestFromServer}
                onDefaultFontCommitted={(p, df) => {
                  projectRef.current = p;
                  setProject(p);
                  const nextDraft = draftRef.current ? { ...draftRef.current, default_font_id: df } : null;
                  const nextCommitted = committedRef.current ? { ...committedRef.current, default_font_id: df } : null;
                  if (nextDraft) { draftRef.current = nextDraft; setDraft(nextDraft); }
                  if (nextCommitted) { committedRef.current = nextCommitted; setCommittedDraft(nextCommitted); }
                  void refreshSnapshotStatus();
                }}
                onPickRecentDirectory={(dir) => {
                  setDirInput(dir);
                  void openProjectDialog('open');
                }}
              />
            ) : activeNav === 'characters' || activeNav === 'scenes' || activeNav === 'motions' ? null : activeNav === 'video' ? (
              <Suspense fallback={<Spin />}>
                <VideoProductionPage
                  key={project?.id ?? 'no-project'}
                  api={api}
                  project={project}
                  isActive={activeNav === 'video'}
                />
              </Suspense>
            ) : activeNav === 'library' ? (
              <Suspense fallback={<Spin />}>
                <AssetLibraryPage api={api} project={project} />
              </Suspense>
            ) : (
              <ModulePlaceholderPage
                item={{
                  key: activeLeftItem.key,
                  label: activeLeftItem.label,
                  implementedIn1B: false,
                  plannedStage: activeLeftItem.stageLabel?.match(/\d+/)?.[0] ?? null,
                  stageLabel: activeLeftItem.stageLabel,
                  description: activeLeftItem.description,
                }}
                onOpenHome={() => setActiveNav('home')}
                onOpenHomeFonts={() => { setActiveNav('home'); setHomeTabKey('fonts'); }}
              />
            )}
          </Layout.Content>

          <Layout.Sider
            width={280}
            collapsedWidth={0}
            collapsed={rightCollapsed}
            theme="light"
            style={{ borderLeft: '1px solid #eee', padding: rightCollapsed ? 0 : 12 }}
          >
            <Space direction="vertical" size={12} style={{ width: '100%' }}>
              <Card size="small" title="项目会话状态">
                {project ? (
                  <Descriptions column={1} size="small">
                    <Descriptions.Item label="名称">{project.name}</Descriptions.Item>
                    <Descriptions.Item label="主表 revision">{project.revision}</Descriptions.Item>
                    <Descriptions.Item label="草稿状态">
                      {isDirty ? <Tag color="gold">未保存更改</Tag> : <Tag color="green">已保存</Tag>}
                    </Descriptions.Item>
                    <Descriptions.Item label="数据库迁移版本">v{dbSchemaVersion ?? '-'}</Descriptions.Item>
                    <Descriptions.Item label="会话 ID 尾号">{sessionId ? sessionId.slice(-8) : '-'}</Descriptions.Item>
                  </Descriptions>
                ) : (
                  <Typography.Text type="secondary">未打开项目</Typography.Text>
                )}
              </Card>
              <Card size="small" title="快捷操作">
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Button block onClick={() => void openProjectDialog('create')}>新建项目</Button>
                  <Button block onClick={() => void openProjectDialog('open')}>打开项目</Button>
                  <Button block type="primary" onClick={() => void doSave(false)}>保存项目 (Ctrl+S)</Button>
                  <Button block data-testid="close-project-btn" onClick={requestCloseProject}>关闭项目</Button>
                </Space>
              </Card>
              {warnings.length > 0 && (
                <Card size="small" title="服务端提示（warnings）">
                  <ul id="warnings-list" style={{ margin: 0, paddingLeft: 18, fontSize: 12 }}>
                    {warnings.slice(-5).map((w, i) => (
                      <li key={`${w.code}-${i}`}>[{w.code}] {w.message}</li>
                    ))}
                  </ul>
                </Card>
              )}
            </Space>
          </Layout.Sider>
        </Layout>

        <Layout.Footer
          style={{
            padding: '8px 16px',
            background: '#fafafa',
            borderTop: '1px solid #e8e8e8',
            fontSize: 12,
          }}
          data-testid="status-bar"
        >
          <Space wrap size={16}>
            <span>
              后端状态：{health ? <Tag color="green">已连接</Tag> : <Tag color="red">后端未连接</Tag>}
            </span>
            <span data-testid="status-bar-save-state">
              编辑状态：
              {!project ? <Tag>未打开项目</Tag> : isDirty ? <Tag color="gold">有未保存更改</Tag> : <Tag color="green">已保存（r{project.revision}）</Tag>}
            </span>
            <span>
              自动保护：
              {project
                ? lastAutosavedAt
                  ? `草稿已于 ${lastAutosavedAt} 自动保存保护`
                  : runtimeSettings?.autosave_enabled === false
                    ? '自动保存已关闭'
                    : `自动保存开启（每 ${runtimeSettings?.autosave_interval_sec ?? 60}s）`
                : '-'}
            </span>
            <span>
              快照状态：
              {project ? <Tag color={snapshotColor}>{snapshotStatus?.status ?? '读取中'}</Tag> : <Tag>-</Tag>}
            </span>
            <span>
              撤销栈 {historyRef.current.undoCount} / 重做栈 {historyRef.current.redoCount}
            </span>
          </Space>
        </Layout.Footer>
      </Layout>

      {/* 新建 / 打开 / 另存为对话框 */}
      <Modal
        title={projectDialog === 'create' ? '新建项目' : projectDialog === 'open' ? '打开已有项目' : '项目另存为'}
        open={projectDialog !== null}
        onCancel={() => setProjectDialog(null)}
        confirmLoading={dialogBusy}
        footer={[
          <Button key="cancel" onClick={() => setProjectDialog(null)}>取消</Button>,
          <Button
            key="ok"
            type="primary"
            loading={dialogBusy}
            onClick={() => {
              if (projectDialog === 'create') void confirmOpenFlow(dirInput, 'create');
              else if (projectDialog === 'open') void confirmOpenFlow(dirInput, 'open');
              else void executeSaveAs();
            }}
          >
            {projectDialog === 'create' ? '创建并打开' : projectDialog === 'open' ? '检查并打开' : '执行另存为'}
          </Button>,
        ]}
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <div>
            <Typography.Text strong>
              {projectDialog === 'saveAs' ? '目标目录（须不存在或为空目录，非空会被拒绝覆盖）' : '项目目录路径（绝对路径）'}
            </Typography.Text>
            <Input
              id="project-dir-input"
              data-testid="dialog-dir-input"
              style={{ marginTop: 6 }}
              placeholder="例如 C:\Projects\MyAnimation 或 C:\Users\...\Temp\proj1"
              value={dirInput}
              onChange={(e) => setDirInput(e.target.value)}
            />
          </div>
          {projectDialog === 'create' && (
            <div>
              <Typography.Text strong>项目名称</Typography.Text>
              <Input
                data-testid="dialog-create-name"
                style={{ marginTop: 6 }}
                value={createNameInput}
                onChange={(e) => setCreateNameInput(e.target.value)}
              />
            </div>
          )}
          {projectDialog === 'saveAs' && (
            <div>
              <Typography.Text strong>新项目显示名称</Typography.Text>
              <Input
                style={{ marginTop: 6 }}
                value={saveAsNameInput}
                onChange={(e) => setSaveAsNameInput(e.target.value)}
              />
            </div>
          )}
          {projectDialog !== 'saveAs' && recentDirs.length > 0 && (
            <Card size="small" title="最近打开过的项目目录（点击填入）">
              <Space direction="vertical" size={4} style={{ width: '100%' }}>
                {recentDirs.slice(0, 5).map((r) => (
                  <Button key={r.root_path} type="link" size="small" style={{ textAlign: 'left', padding: 0 }} onClick={() => setDirInput(r.root_path)}>
                    {r.name} — {r.root_path}
                  </Button>
                ))}
              </Space>
            </Card>
          )}
        </Space>
      </Modal>

      {/* 角色/场景/动作未保存草稿关闭项目三选守卫 */}
      <Modal
        title="当前业务页有未保存草稿（角色 / 场景 / 时间轴 / 表情），关闭项目前请选择处理方式"
        open={charCloseGuardOpen}
        onCancel={() => setCharCloseGuardOpen(false)}
        footer={[
          <Button key="c" onClick={() => setCharCloseGuardOpen(false)}>取消关闭（继续编辑）</Button>,
          <Button key="d" danger loading={charCloseBusy} onClick={async () => {
            setCharCloseBusy(true);
            const ok = await performCloseSession();
            setCharCloseBusy(false);
            setCharCloseGuardOpen(false);
            if (ok) message.success('已放弃未保存本地草稿并关闭项目');
          }} data-testid="char-close-discard-btn">放弃草稿并关闭</Button>,
          <Button key="s" type="primary" loading={charCloseBusy} onClick={async () => {
            setCharCloseBusy(true);
            let saved = true;
            if (activeCharHandleRef.current) saved = (await activeCharHandleRef.current.save()) && saved;
            if (activeSceneHandleRef.current) saved = (await activeSceneHandleRef.current.save()) && saved;
            if (activeMotionHandleRef.current) saved = (await activeMotionHandleRef.current.save()) && saved;
            if (saved) {
              const ok = await performCloseSession();
              if (ok) message.success('当前激活页草稿已保存并正常关闭项目');
            } else {
              Modal.info({ title: '部分草稿未保存或未关闭', content: '部分非激活业务页仍有未保存草稿（未注销编辑器已安全拦截关闭），请切回对应页面保存后再关闭。' });
            }
            setCharCloseBusy(false);
            setCharCloseGuardOpen(false);
          }} data-testid="char-close-save-btn">保存草稿并关闭</Button>,
        ]}
      >
        <Alert type="warning" showIcon message="未保存的业务本地草稿尚未写入 SQLite。为避免丢失后台标签草稿，若后台页仍有 dirty 标记，系统不会静默关闭或误存项目设置。" />
      </Modal>

      {/* 关闭项目未保存三选 */}
      <Modal
        title="当前项目有未保存的更改"
        open={closeConfirmOpen}
        onCancel={() => setCloseConfirmOpen(false)}
        width={620}
        footer={[
          <Button key="cancel" onClick={() => setCloseConfirmOpen(false)}>取消（继续编辑）</Button>,
          <Button
            key="discard"
            danger
            onClick={() => setCloseSecondConfirmOpen(true)}
          >
            放弃未保存更改并关闭
          </Button>,
          <Button
            key="save"
            type="primary"
            loading={closeBusy}
            onClick={async () => {
              setCloseBusy(true);
              const saved = await doSave(true);
              if (saved) {
                const ok = await performCloseSession();
                if (ok) message.success('已保存并正常关闭项目');
              }
              setCloseBusy(false);
            }}
          >
            保存并关闭
          </Button>,
        ]}
      >
        <Alert
          type="warning"
          showIcon
          message="未保存的本地草稿尚未写入主表"
          description="选择「保存并关闭」会先正式提交主表与快照再关闭；选择「放弃未保存更改并关闭」需二次确认，放弃后主表保持最后保存状态且重开不再提示这些草稿。"
        />
      </Modal>
      <Modal
        title="二次确认：真的要放弃未保存更改并关闭吗？"
        open={closeSecondConfirmOpen}
        onCancel={() => setCloseSecondConfirmOpen(false)}
        footer={[
          <Button key="c" onClick={() => setCloseSecondConfirmOpen(false)}>再想想（保留草稿继续编辑）</Button>,
          <Button
            key="ok"
            danger
            type="primary"
            loading={closeBusy}
            onClick={async () => {
              const ok = await performCloseSession();
              if (ok) message.success('已放弃未保存草稿并关闭项目');
            }}
          >
            确认放弃并关闭
          </Button>,
        ]}
      >
        <Typography.Text>确认放弃当前未保存修改并关闭项目？主表数据将回退到最后一次正式保存的状态。</Typography.Text>
      </Modal>

      {/* 异常恢复草稿对话框：三选 */}
      <Modal
        title="发现异常退出前的恢复草稿（三选一）"
        open={recoveryOpen}
        onCancel={chooseDeferRecovery}
        width={760}
        maskClosable={false}
        data-testid="recovery-modal"
        footer={[
          <Button key="later" onClick={chooseDeferRecovery} data-testid="btn-recovery-later">
            稍后决定
          </Button>,
          <Button key="discard" danger onClick={chooseDiscardRecoveryDrafts} loading={recoveryBusy} data-testid="btn-recovery-discard">
            放弃草稿
          </Button>,
          <Button
            key="load"
            type="primary"
            onClick={chooseLoadRecoveryDraft}
            disabled={!selectedRecovery}
            data-testid="btn-recovery-load"
          >
            载入草稿到编辑器
          </Button>,
        ]}
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="自动保存草稿仅保存在 recovery_snapshots 中，从未改动主表"
            description="「载入草稿到编辑器」只会把草稿内容放入页面草稿态（显示黄色未保存标记），主表 revision 与 project.json 保持不变；只有你点击保存后才会正式提交生效。"
          />
          {committedDraft && recoveryItems.length > 0 && (
            <Radio.Group
              style={{ width: '100%' }}
              value={selectedRecovery?.snapshot_id ?? null}
              onChange={(e) => setSelectedRecoveryId(e.target.value as string)}
            >
              <Space direction="vertical" style={{ width: '100%' }}>
                {recoveryItems.map((it) => (
                  <Radio key={it.snapshot_id} value={it.snapshot_id} style={{ alignItems: 'flex-start' }}>
                    <div>
                      <Typography.Text strong>{describeRecoveryDraft(it, committedDraft)}</Typography.Text>
                      <div style={{ color: '#888', fontSize: 12 }}>草稿 ID：{it.snapshot_id}（base_revision={it.base_revision}）</div>
                    </div>
                  </Radio>
                ))}
              </Space>
            </Radio.Group>
          )}
        </Space>
      </Modal>

      {/* 409 乐观锁冲突弹窗 */}
      <Modal
        title="保存被拦截：版本冲突（409 REVISION_CONFLICT）"
        open={conflictInfo !== null}
        onCancel={() => { setConflictInfo(null); setServerPreview(null); }}
        width={700}
        footer={[
          <Button key="close" onClick={() => { setConflictInfo(null); setServerPreview(null); }}>保留本地草稿关闭提示</Button>,
          <Button key="view" onClick={() => void handleShowLatestPreview()}>查看当前最新已保存版本</Button>,
          <Button
            key="reload"
            type="primary"
            onClick={() => {
              Modal.confirm({
                title: '确认重新加载最新数据？',
                content: '将用服务端最新已保存数据替换当前草稿（放弃本地未保存覆盖尝试），不强行写库。',
                okText: '确认重新加载',
                cancelText: '取消',
                onOk: () => void reloadLatestFromServer(),
              });
            }}
            data-testid="btn-conflict-reload"
          >
            重新加载最新数据
          </Button>,
        ]}
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Alert
            type="error"
            showIcon
            message="旧数据未被覆盖，后端拒绝了本次过期写入"
            description={`${conflictInfo?.message ?? ''}。当前主表最新 revision：${conflictInfo?.serverRevision ?? '请点击查看'}。`}
          />
          {serverPreview && (
            <Descriptions bordered size="small" column={1} title="服务端当前最新已保存版本">
              <Descriptions.Item label="项目名称">{serverPreview.name}</Descriptions.Item>
              <Descriptions.Item label="Revision">{serverPreview.revision}</Descriptions.Item>
              <Descriptions.Item label="画面尺寸">{serverPreview.settings.width} × {serverPreview.settings.height}</Descriptions.Item>
              <Descriptions.Item label="更新时间">{serverPreview.updated_at}</Descriptions.Item>
            </Descriptions>
          )}
        </Space>
      </Modal>
    </ConfigProvider>
  );
}

interface TabsRouterProps {
  activeKey: string;
  onChange: (k: string) => void;
  project: ProjectEntity | null;
  fallback: JSX.Element;
  api: ApiClient;
  dbSchemaVersion: number | null;
  openDirectory: string | null;
  draft: WorkspaceDraft | null;
  committedDraft: WorkspaceDraft | null;
  isDirty: boolean;
  saving: boolean;
  onEditDraft: (next: WorkspaceDraft, mergeKey: string | null, label: string) => void;
  onSave: () => void;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  undoCount: number;
  redoCount: number;
  historyTick: number;
  lastAutosavedAt: string | null;
  deferredRecoveryCount: number;
  onShowRecoveryDrafts: () => void;
  onReloadLatest: () => void;
  runtimeSettings: AppRuntimeSettings | null;
  onRuntimeSettingsUpdated: (s: AppRuntimeSettings) => void;
  onRestored: () => Promise<void>;
  onDefaultFontCommitted: (project: ProjectEntity, defaultFontId: string | null) => void;
  onPickRecentDirectory: (dir: string) => void;
}

function TabsRouter(props: TabsRouterProps) {
  // 延迟加载三个重型子面板实现拆包，首次切换时自动加载 chunk
  void props.historyTick;
  if (!props.project || !props.draft || !props.committedDraft) {
    if (props.activeKey === 'adapters') {
      return (
        <Suspense fallback={<Spin />}>
          <ModelAdaptersTab api={props.api} />
        </Suspense>
      );
    }
    // 未打开项目时仍提供硬件偏好查看入口，所有按钮有响应
    return (
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        {props.fallback}
        <Suspense fallback={<Spin />}>
          <HealthHardwareTab api={props.api} projectOpen={false} onPickRecentDirectory={props.onPickRecentDirectory} />
        </Suspense>
      </Space>
    );
  }
  return (
    <Tabs
      activeKey={props.activeKey}
      onChange={props.onChange}
      items={[
        {
          key: 'overview',
          label: '项目概览与设置',
          children: (
            <Suspense fallback={<Spin />}>
              <OverviewSettingsTab
                project={props.project}
                dbSchemaVersion={props.dbSchemaVersion}
                openDirectory={props.openDirectory}
                draft={props.draft}
                committedDraft={props.committedDraft}
                isDirty={props.isDirty}
                saving={props.saving}
                canUndo={props.canUndo}
                canRedo={props.canRedo}
                undoCount={props.undoCount}
                redoCount={props.redoCount}
                lastAutosavedAt={props.lastAutosavedAt}
                deferredRecoveryCount={props.deferredRecoveryCount}
                onEditDraft={props.onEditDraft}
                onSave={props.onSave}
                onUndo={props.onUndo}
                onRedo={props.onRedo}
                onReloadLatest={props.onReloadLatest}
                onShowRecoveryDrafts={props.onShowRecoveryDrafts}
              />
            </Suspense>
          ),
        },
        {
          key: 'backup',
          label: '备份、恢复与自动保存',
          children: (
            <Suspense fallback={<Spin />}>
              <BackupAutosaveTab
                api={props.api}
                project={props.project}
                runtimeSettings={props.runtimeSettings}
                onRuntimeSettingsUpdated={props.onRuntimeSettingsUpdated}
                onRestored={props.onRestored}
              />
            </Suspense>
          ),
        },
        {
          key: 'fonts',
          label: '字体管理',
          children: (
            <Suspense fallback={<Spin />}>
              <FontPanel
                api={props.api}
                project={props.project}
                maxFontUploadMb={props.runtimeSettings?.max_font_upload_mb ?? 50}
                onDefaultFontCommitted={props.onDefaultFontCommitted}
                onReloadProject={props.onRestored}
              />
            </Suspense>
          ),
        },
        {
          key: 'health',
          label: '路径健康与硬件配置',
          children: (
            <Suspense fallback={<Spin />}>
              <HealthHardwareTab
                api={props.api}
                projectOpen={true}
                onPickRecentDirectory={props.onPickRecentDirectory}
              />
            </Suspense>
          ),
        },
        {
          key: 'adapters',
          label: '模型与 AI 适配器',
          children: (
            <Suspense fallback={<Spin />}>
              <ModelAdaptersTab api={props.api} />
            </Suspense>
          ),
        },
      ]}
    />
  );
}
