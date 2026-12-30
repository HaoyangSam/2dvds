import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Button, Card, Col, Empty, Input, InputNumber, Modal, Row, Select, Slider, Space, Switch, Tabs, Tag, Typography, message,
} from 'antd';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  ActionPreset, ActionPresetEvent, AiGenerationOrigin, AiGenerationRecord, AiGenerationVerifyResult,
  AnimationDslDocument, AssetLibraryItem, CharacterDefinition, CharacterListItem, ExpressionMapView,
  ExpressionName, ModelAdapterProfilePublic, ProjectEntity, ProjectFontItem, SaveSceneTimelineRequest,
  SceneDefinition, SceneListItem, SceneTimelineView,
} from '../../api/types.ts';
import { EXPRESSION_OPTIONS } from '../../api/types.ts';
import { frameIndexFromUsExplicit, frameTimeUsExact } from '../../core/timebase.ts';
import type { HistoryScopeManager } from '../../editor/scopeHistory.ts';
import { actionPresetScope, expressionMapScope, sceneTimelineScope } from '../../editor/scopeHistory.ts';
import {
  actionPresetDraftEquals, actionPresetDraftFromTimelineSelection, addTimelineEventToDraft, alignSpanToFrameMode,
  draftFromActionPreset, draftFromExpressionMapView, draftFromTimelineView, expressionMapDraftEquals,
  instantiatePresetIntoTimelineDraft, patchTimelineEventInDraft, removeExpressionOverrideKeysInDraft,
  removeTimelineEventFromDraft, spanToMicrosecondMode, timelineDraftEquals, upsertExpressionOverrideInDraft,
  validateExpressionMapDraft, type ActionPresetDraft, type ExpressionMapDraft, type SceneTimelineDraft,
} from './stage3DraftModel.ts';
import { CAMERA_TARGET_ID, evaluateTimelinePreviewSafe, applyExpressionOverrides, validateSceneTimelineClient, type EvalTimelineEvent } from './sceneEvalModel.ts';
import ScenePreviewKonva from '../scene/ScenePreviewKonva.tsx';
import SubtitleTrackTab from './SubtitleTrackTab.tsx';
import type { SubtitleTrackDraft } from '../text/subtitleDraftModel.ts';
import AudioTrackTab from './AudioTrackTab.tsx';
import { VISEME_VALUES } from '../audio/audioModel.ts';
import { buildAudioAnchorStartMap } from '../audio/audioTrackDraftModel.ts';
import { buildAiGenerationOrigin, mergeProposalIntoTimelineDraft } from './aiDraftModel.ts';

export interface MotionEditorHandle {
  save: () => Promise<boolean>;
  undo: () => boolean;
  redo: () => boolean;
  isDirty: () => boolean;
  canUndo: () => boolean;
  canRedo: () => boolean;
}

interface SubEditorHandle {
  save: () => Promise<boolean>;
  undo: () => boolean;
  redo: () => boolean;
  isDirty: () => boolean;
  canUndo: () => boolean;
  canRedo: () => boolean;
}

function makeCommandId(): string {
  const bytes = new Uint8Array(12);
  globalThis.crypto.getRandomValues(bytes);
  return 'cmd_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function makeEvtId(): string {
  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
  return 'evt_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

function spanStart(ev: { span: { mode: 'microsecond'; start_us: number } | { mode: 'frame'; start_frame: number } }): number {
  return ev.span.mode === 'microsecond' ? ev.span.start_us : ev.span.start_frame;
}

function spanDur(ev: { span: { mode: 'microsecond'; duration_us: number } | { mode: 'frame'; duration_frames: number } }): number {
  return ev.span.mode === 'microsecond' ? ev.span.duration_us : ev.span.duration_frames;
}

/** 显示小数 InputNumber 通用属性编辑器行 */
function NullableNumInput(props: { label: string; value?: number | null; onChange: (v: number | null) => void; testId?: string; step?: number }) {
  return (
    <InputNumber
      size="small" addonBefore={props.label} value={props.value ?? null} placeholder="不覆盖" step={props.step ?? 1}
      style={{ width: 165 }} onChange={(v) => props.onChange(v)} data-testid={props.testId}
    />
  );
}

// ==================== 1. 场景时间轴子标签 ====================

interface TimelineTabProps {
  api: ApiClient;
  project: ProjectEntity;
  isActive: boolean;
  isVisible: boolean;
  history: HistoryScopeManager<SceneTimelineDraft>;
  onHandle: (h: SubEditorHandle | null) => void;
  onDirtyReport: (dirty: boolean) => void;
  onOpenScenes: () => void;
  projectFonts: ProjectFontItem[];
}

interface AiDslPreviewState {
  events: EvalTimelineEvent[];
  proposalSha256: string;
  canApply: boolean;
  issues: Array<{ code: string; message: string; severity: string }>;
  warnings: string[];
  existingCount: number;
  projectedCount: number;
  originKind: 'ai_prompt_dsl' | 'manual_dsl';
  profileKey: string;
  pluginName: string;
  provider: string;
  modelName: string;
  mock: boolean;
  seed: number;
  promptText: string;
  dslDocument: AnimationDslDocument | null;
  notice: string;
}

function spanStartUsOf(ev: EvalTimelineEvent, fpsNum: number, fpsDen: number): number {
  if (ev.span.mode === 'microsecond') return ev.span.start_us;
  return Math.floor((ev.span.start_frame * 1_000_000 * fpsDen) / fpsNum);
}

function sampleDslTextForScene(scene: SceneDefinition | null): string {
  const node = scene?.nodes.find((n) => n.node_kind !== 'background_image') ?? scene?.nodes[0];
  const target = node?.name ?? '角色';
  return JSON.stringify({
    version: 1,
    name: '手动 DSL 示例',
    seed: 42,
    items: [
      { kind: 'motion', target, start: '3.0', duration: '0.5', params: { kind: 'transform', target_x: 420 } },
    ],
  }, null, 2);
}

function TimelineTab({ api, project, isActive, isVisible, projectFonts, history, onHandle, onDirtyReport, onOpenScenes }: TimelineTabProps) {
  const [scenes, setScenes] = useState<SceneListItem[]>([]);
  const [scene, setScene] = useState<SceneDefinition | null>(null);
  const [tlView, setTlView] = useState<SceneTimelineView | null>(null);
  const [draft, setDraft] = useState<SceneTimelineDraft | null>(null);
  const [committed, setCommitted] = useState<SceneTimelineDraft | null>(null);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [newKind, setNewKind] = useState<'motion' | 'expression' | 'camera' | 'text' | 'lip_sync'>('motion');
  const [sceneAudioClips, setSceneAudioClips] = useState<import('../../api/types.ts').AudioClipView[]>([]);
  const [aiModalOpen, setAiModalOpen] = useState(false);
  const [aiProfiles, setAiProfiles] = useState<ModelAdapterProfilePublic[]>([]);
  const [aiProfileKey, setAiProfileKey] = useState('text.mock_dsl');
  const [aiMode, setAiMode] = useState<'prompt' | 'dsl'>('prompt');
  const [aiPrompt, setAiPrompt] = useState('主角开心 持续0.5秒；主角旋转45度 持续0.5秒；镜头推近到1.3 持续0.5秒');
  const [aiDslText, setAiDslText] = useState('');
  const [aiProposing, setAiProposing] = useState(false);
  const [aiPreview, setAiPreview] = useState<AiDslPreviewState | null>(null);
  const pendingAiOriginRef = useRef<AiGenerationOrigin | null>(null);
  const [aiRecords, setAiRecords] = useState<AiGenerationRecord[]>([]);
  const [aiRecordsTotal, setAiRecordsTotal] = useState(0);
  const [aiVerifyMap, setAiVerifyMap] = useState<Record<string, AiGenerationVerifyResult>>({});
  const [newTarget, setNewTarget] = useState<string>('');
  const [newChannel, setNewChannel] = useState<'position' | 'rotation' | 'scale' | 'opacity' | 'typewriter' | 'highlight'>('position');
  const [saving, setSaving] = useState(false);
  const [snapshotFailed, setSnapshotFailed] = useState(false);

  const [presets, setPresets] = useState<ActionPreset[]>([]);
  const [presetPickId, setPresetPickId] = useState<string | undefined>(undefined);
  const [presetTargetNodeId, setPresetTargetNodeId] = useState<string>('');

  const [previewTimeUs, setPreviewTimeUs] = useState(0);
  const previewTimeUsRef = useRef(0);
  previewTimeUsRef.current = previewTimeUs;
  const [playing, setPlaying] = useState(false);
  const [charactersById, setCharactersById] = useState<Record<string, CharacterDefinition>>({});
  const [emByChar, setEmByChar] = useState<Record<string, import('../../api/types.ts').ExpressionMapping[]>>({});

  const [switchTargetId, setSwitchTargetId] = useState<string | null>(null);
  const [conflictModal, setConflictModal] = useState<{ serverRevision: string | null; localBase: number } | null>(null);
  const [overlapModal, setOverlapModal] = useState<{ message: string; details: Array<{ key: string; value: string }> } | null>(null);

  const draftRef = useRef<SceneTimelineDraft | null>(null);
  draftRef.current = draft;
  const tlViewRef = useRef<SceneTimelineView | null>(null);
  tlViewRef.current = tlView;
  const sceneRef = useRef<SceneDefinition | null>(null);
  sceneRef.current = scene;

  const dirty = Boolean(draft && committed && !timelineDraftEquals(draft, committed));
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => { onDirtyReport(dirty); }, [dirty, onDirtyReport]);

  const refreshScenes = useCallback(async () => {
    try {
      const page = await api.listScenes(project.id, { limit: 200 });
      setScenes(page.items);
      return page.items;
    } catch {
      setScenes([]);
      return [];
    }
  }, [api, project.id]);

  const refreshPresets = useCallback(async () => {
    try {
      const res = await api.listActionPresets(project.id);
      const all = [...res.builtin_items, ...res.custom_items];
      setPresets(all);
      setPresetPickId((cur) => cur ?? all[0]?.action_id);
      return all;
    } catch {
      setPresets([]);
      return [];
    }
  }, [api, project.id]);

  const applyLoaded = useCallback((view: SceneTimelineView, clearScopeHistory: boolean) => {
    const sid = view.scene_id;
    if (clearScopeHistory) history.clearScope(sceneTimelineScope(sid));
    setTlView(view);
    const d = draftFromTimelineView(view);
    pendingAiOriginRef.current = null;
    setCommitted(structuredClone(d));
    setDraft(d);
    draftRef.current = d;
    setSnapshotFailed(false);
  }, [history]);

  const loadSceneTimeline = useCallback(async (sid: string) => {
    const [defn, tl] = await Promise.all([api.getScene(project.id, sid), api.getSceneTimeline(project.id, sid)]);
    setScene(defn);
    sceneRef.current = defn;
    applyLoaded(tl, true);
    setSelectedEventId(null);
    setPreviewTimeUs(0);
    setPlaying(false);
    const firstNode = defn.nodes.find((n) => n.node_kind === 'prop_image' || n.node_kind === 'background_image') ?? defn.nodes[0];
    if (firstNode) {
      setNewTarget(firstNode.node_id);
      setPresetTargetNodeId(firstNode.node_id);
    } else {
      setNewTarget(CAMERA_TARGET_ID);
      setPresetTargetNodeId('');
    }
    // 预加载角色与表情映射供时间轴预览
    const charIds = Array.from(new Set(defn.nodes.filter((n) => n.character_id).map((n) => n.character_id!)));
    const nextChars: Record<string, CharacterDefinition> = {};
    const nextMaps: Record<string, import('../../api/types.ts').ExpressionMapping[]> = {};
    for (const cid of charIds) {
      try {
        const ch = await api.getCharacter(project.id, cid);
        nextChars[cid] = ch;
      } catch { /* 忽略单角色加载失败 */ }
      try {
        const em = await api.getExpressionMap(project.id, cid);
        nextMaps[cid] = em.expressions;
      } catch { nextMaps[cid] = []; }
    }
    setCharactersById((prev) => ({ ...prev, ...nextChars }));
    setEmByChar((prev) => ({ ...prev, ...nextMaps }));
    try {
      const at = await api.getAudioTrack(project.id, sid);
      setSceneAudioClips(at.clips);
    } catch { setSceneAudioClips([]); }
  }, [api, project.id, applyLoaded]);

  useEffect(() => {
    void (async () => {
      const items = await refreshScenes();
      await refreshPresets();
      if (items.length > 0 && !sceneRef.current) {
        await loadSceneTimeline(items[0].scene_id);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id]);

  // 进入时间轴子标签时同步最新场景列表（若当前尚无场景则自动加载首个场景）
  useEffect(() => {
    if (!isVisible) return;
    void (async () => {
      const items = await refreshScenes();
      void refreshPresets();
      if (!sceneRef.current && items.length > 0) {
        await loadSceneTimeline(items[0].scene_id);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isVisible]);

  useEffect(() => {
    if (!isActive) setPlaying(false);
  }, [isActive]);

  const fetchAiRecords = useCallback(async (sid: string) => {
    try {
      const res = await api.listAiGenerations(project.id, sid, 20, 0);
      setAiRecords(res.records);
      setAiRecordsTotal(res.total);
    } catch {
      /* 列表失败不阻塞时间轴编辑 */
    }
  }, [api, project.id]);

  useEffect(() => {
    if (!scene?.id) return;
    void fetchAiRecords(scene.id);
  }, [scene?.id, fetchAiRecords]);

  const refreshAiProfiles = useCallback(async () => {
    try {
      const ov = await api.getModelAdaptersOverview();
      setAiProfiles(ov.profiles);
    } catch {
      setAiProfiles([]);
    }
  }, [api]);

  const openAiModal = useCallback(() => {
    setAiPreview(null);
    if (!aiDslText) setAiDslText(sampleDslTextForScene(scene));
    setAiModalOpen(true);
    void refreshAiProfiles();
  }, [aiDslText, scene, refreshAiProfiles]);

  const enableAiProfile = async (key: string) => {
    const p = aiProfiles.find((x) => x.profile_key === key);
    if (!p) return;
    try {
      await api.putModelAdapterProfile(key, {
        plugin_name: p.plugin_name, enabled: true, model_name: p.model_name, base_url: p.base_url,
        device: p.device, vram_budget_mb: p.vram_budget_mb, allow_cpu_fallback: p.allow_cpu_fallback,
        timeout_sec: p.timeout_sec, seed: p.seed, temperature: p.temperature,
        api_key_env_var: p.api_key_env_var, api_key: null, clear_api_key: false,
      });
      message.success(`已启用 ${key}（Mock 仅本地运行，不联网）`);
      await refreshAiProfiles();
    } catch (err) {
      message.error(`启用失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleAiPropose = async () => {
    if (!scene) return;
    setAiProposing(true);
    try {
      const res = await api.proposeAiTimeline(project.id, scene.id, {
        prompt: aiPrompt, profile_key: aiProfileKey, seed: null,
        base_timeline_revision: tlView?.revision ?? 0, merge_with_existing: true,
      });
      const evs = res.proposed_events as unknown as EvalTimelineEvent[];
      const curDraft = draftRef.current;
      const mergeCheck = curDraft
        ? mergeProposalIntoTimelineDraft(curDraft, evs, fpsNum, fpsDen, audioAnchorMap, curDraft.events, scene.nodes)
        : { ok: true, code: null, message: null, warningConflictIds: [] };
      const issues: Array<{ code: string; message: string; severity: string }> = res.conflicts.map((c) => ({ code: c.code, message: c.message, severity: 'error' }));
      if (!mergeCheck.ok) issues.push({ code: mergeCheck.code ?? 'TIMELINE_CONFLICT', message: mergeCheck.message ?? '客户端预检冲突', severity: 'error' });
      const warns = res.warnings.map((w) => w.message);
      setAiPreview({
        events: evs, proposalSha256: res.proposal_sha256,
        canApply: Boolean(res.can_apply) && mergeCheck.ok && evs.length > 0,
        issues, warnings: warns,
        existingCount: res.existing_event_count, projectedCount: res.projected_event_count,
        originKind: 'ai_prompt_dsl', profileKey: aiProfileKey,
        pluginName: res.adapter.plugin_name, provider: res.adapter.provider, modelName: res.adapter.model_name,
        mock: res.adapter.mock, seed: (aiProfiles.find((x) => x.profile_key === aiProfileKey)?.seed ?? 42), promptText: aiPrompt,
        dslDocument: res.document, notice: res.notice,
      });
      setAiDslText(res.dsl_text);
    } catch (err) {
      const code = err instanceof ApiClientError ? err.code : 'AI_PROPOSE_FAILED';
      const msg = err instanceof Error ? err.message : String(err);
      setAiPreview({
        events: [], proposalSha256: '', canApply: false,
        issues: [{ code, message: msg, severity: 'error' }], warnings: [],
        existingCount: draftRef.current?.events.length ?? 0, projectedCount: draftRef.current?.events.length ?? 0,
        originKind: 'ai_prompt_dsl', profileKey: aiProfileKey, pluginName: '', provider: '', modelName: '',
        mock: true, seed: 42, promptText: aiPrompt, dslDocument: null,
        notice: '提案被拒绝，未修改任何项目数据',
      });
    } finally {
      setAiProposing(false);
    }
  };

  const handleAiCompileDsl = async () => {
    if (!scene) return;
    setAiProposing(true);
    try {
      const res = await api.compileSceneDsl(project.id, scene.id, {
        dsl_text: aiDslText, merge_with_existing: true, semantic_check: false,
      });
      const evs = (res.compile?.events ?? []) as unknown as EvalTimelineEvent[];
      const curDraft = draftRef.current;
      const mergeCheck = curDraft
        ? mergeProposalIntoTimelineDraft(curDraft, evs, fpsNum, fpsDen, audioAnchorMap, curDraft.events, scene.nodes)
        : { ok: true, code: null, message: null, warningConflictIds: [] };
      const issues: Array<{ code: string; message: string; severity: string }> = res.issues.map((i) => ({ code: i.code, message: i.message, severity: i.severity }));
      if (!mergeCheck.ok) issues.push({ code: mergeCheck.code ?? 'TIMELINE_CONFLICT', message: mergeCheck.message ?? '客户端预检冲突', severity: 'error' });
      let parsedDoc: AnimationDslDocument | null = null;
      try { parsedDoc = JSON.parse(aiDslText) as AnimationDslDocument; } catch { parsedDoc = null; }
      setAiPreview({
        events: evs, proposalSha256: res.compile?.source_sha256 ?? '',
        canApply: res.can_merge_cleanly && mergeCheck.ok && evs.length > 0,
        issues, warnings: (res.compile?.warnings ?? []).map((w) => w.message),
        existingCount: res.current_event_count, projectedCount: res.preview_event_count,
        originKind: 'manual_dsl', profileKey: 'manual.dsl', pluginName: 'external_dsl_compiler',
        provider: 'local_dsl', modelName: 'dsl-v1', mock: true, seed: 42, promptText: '',
        dslDocument: parsedDoc, notice: '纯预览编译（未写库）',
      });
    } catch (err) {
      const code = err instanceof ApiClientError ? err.code : 'DSL_COMPILE_FAILED';
      const msg = err instanceof Error ? err.message : String(err);
      setAiPreview({
        events: [], proposalSha256: '', canApply: false,
        issues: [{ code, message: msg, severity: 'error' }], warnings: [],
        existingCount: draftRef.current?.events.length ?? 0, projectedCount: draftRef.current?.events.length ?? 0,
        originKind: 'manual_dsl', profileKey: 'manual.dsl', pluginName: 'external_dsl_compiler',
        provider: 'local_dsl', modelName: 'dsl-v1', mock: true, seed: 42, promptText: '',
        dslDocument: null, notice: '编译失败，未修改任何项目数据',
      });
    } finally {
      setAiProposing(false);
    }
  };

  const applyAiPreviewToDraft = () => {
    const curDraft = draftRef.current;
    if (!scene || !curDraft || !aiPreview || !aiPreview.canApply || aiPreview.events.length === 0 || !aiPreview.dslDocument) return;
    const merged = mergeProposalIntoTimelineDraft(curDraft, aiPreview.events, fpsNum, fpsDen, audioAnchorMap, curDraft.events, scene.nodes);
    if (!merged.ok) {
      message.error(`提案无法应用：${merged.message ?? merged.code}`, 5);
      return;
    }
    applyDraft(merged.nextDraft, null, 'AI/DSL 生成提案应用');
    pendingAiOriginRef.current = buildAiGenerationOrigin({
      originKind: aiPreview.originKind, profileKey: aiPreview.profileKey,
      pluginName: aiPreview.pluginName, provider: aiPreview.provider, modelName: aiPreview.modelName,
      mock: aiPreview.mock, seed: aiPreview.seed, promptText: aiPreview.promptText,
      dslDocument: aiPreview.dslDocument, proposalSha256: aiPreview.proposalSha256,
      candidateEventIds: merged.addedEventIds,
    });
    const firstStart = spanStartUsOf(aiPreview.events[0], fpsNum, fpsDen);
    setPreviewTimeUs(firstStart);
    setSelectedEventId(aiPreview.events[0].id);
    setAiModalOpen(false);
    message.success('已应用到本地时间轴草稿（尚未写入 SQLite，可撤销）', 5);
  };

  const handleVerifyRecord = async (recordId: string) => {
    if (!scene) return;
    try {
      const res = await api.verifyAiGeneration(project.id, scene.id, recordId);
      setAiVerifyMap((prev) => ({ ...prev, [recordId]: res }));
    } catch (err) {
      message.error(`核验失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const renderAiRecordsCard = () => {
    const latestVerify = Object.values(aiVerifyMap).slice(-1)[0] ?? null;
    return (
      <Card
        size="small" style={{ marginTop: 12 }} title="AI / DSL 生成记录（已落库）"
        extra={<Button size="small" onClick={() => scene && void fetchAiRecords(scene.id)} data-testid="ai-gen-refresh-btn">刷新记录</Button>}
        data-testid="ai-generation-records-card"
      >
        <div style={{ fontSize: 12, color: '#666', marginBottom: 8 }}>
          仅记录手动点击「保存时间轴」且携带 AI 来源的落库操作；纯预览与应用到草稿阶段零落库。当前共 <span data-testid="ai-generation-count">{aiRecordsTotal}</span> 条。
        </div>
        {aiRecords.length === 0 ? (
          <span style={{ fontSize: 12, color: '#888' }}>当前场景尚无已落库的 AI 生成记录。</span>
        ) : (
          <table style={{ width: '100%', fontSize: 12, borderCollapse: 'collapse' }} data-testid="ai-generation-records-table">
            <thead>
              <tr style={{ background: '#fafafa' }}>
                <th style={{ textAlign: 'left', padding: 4 }}>record_id</th>
                <th style={{ textAlign: 'left', padding: 4 }}>适配器 / 类型</th>
                <th style={{ textAlign: 'left', padding: 4 }}>提示摘要</th>
                <th style={{ textAlign: 'left', padding: 4 }}>时间轴 revision</th>
                <th style={{ textAlign: 'left', padding: 4 }}>核验</th>
              </tr>
            </thead>
            <tbody>
              {aiRecords.map((r) => (
                <tr key={r.record_id} style={{ borderTop: '1px solid #f0f0f0' }} data-testid={`ai-gen-row-${r.record_id}`}>
                  <td style={{ padding: 4, fontFamily: 'monospace' }}>{r.record_id.slice(0, 12)}…</td>
                  <td style={{ padding: 4 }}>
                    {r.plugin_name} <Tag color={r.mock ? 'blue' : 'orange'}>mock={String(r.mock)}</Tag>
                  </td>
                  <td style={{ padding: 4, maxWidth: 240, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={r.prompt_text}>
                    {r.prompt_text ? r.prompt_text.slice(0, 24) : '（手动 DSL）'}
                  </td>
                  <td style={{ padding: 4 }}>{r.timeline_revision_before} → {r.timeline_revision}</td>
                  <td style={{ padding: 4 }}>
                    <Button size="small" onClick={() => void handleVerifyRecord(r.record_id)} data-testid={`ai-gen-verify-${r.record_id}`}>核验</Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {latestVerify && (
          <Alert
            style={{ marginTop: 8 }} type={latestVerify.proposal_hash_valid && latestVerify.events_present_in_saved_timeline ? 'success' : 'warning'}
            showIcon data-testid="ai-gen-verify-result"
            message={`核验 ${latestVerify.record_id.slice(0, 12)}…：proposal_hash_valid=${String(latestVerify.proposal_hash_valid)} · events_present=${String(latestVerify.events_present_in_saved_timeline)}`}
            description={latestVerify.detail}
          />
        )}
      </Card>
    );
  };

  const selectedAiProfile = aiProfiles.find((p) => p.profile_key === aiProfileKey) ?? null;

  const renderAiDslModal = () => (
    <Modal
      title="AI / DSL 生成时间轴（提案 → 预检 → 本地草稿）"
      width={980}
      open={aiModalOpen}
      onCancel={() => setAiModalOpen(false)}
      footer={[
        <Button key="close" onClick={() => setAiModalOpen(false)} data-testid="ai-dsl-close-btn">关闭（不修改草稿）</Button>,
        <Button
          key="apply" type="primary" data-testid="ai-apply-draft-btn"
          disabled={!aiPreview || !aiPreview.canApply || aiPreview.events.length === 0 || !aiPreview.dslDocument}
          onClick={applyAiPreviewToDraft}
        >应用到本地草稿（可撤销）</Button>,
      ]}
    >
      <div data-testid="ai-dsl-modal">
        <Alert
          type="info" showIcon style={{ marginBottom: 10 }}
          message="AI 提案与 DSL 预检安全边界"
          description="应用只写入当前时间轴本地草稿并进入撤销栈（可 Ctrl+Z 撤销 / Ctrl+Y 重做），不会立即写库；手动点击「保存时间轴」后才写入 SQLite 并记录 AI 生成记录。Mock 仅本地规则解析，不会调用真实外部模型。"
        />
        <Space wrap size={8} style={{ marginBottom: 10 }}>
          <span style={{ fontSize: 12 }}>文本适配器：</span>
          <Select
            style={{ width: 280 }} value={aiProfileKey} onChange={setAiProfileKey} data-testid="ai-dsl-profile-select"
            options={(aiProfiles.length > 0 ? aiProfiles.filter((p) => p.profile_key.startsWith('text.')) : [{ profile_key: 'text.mock_dsl', plugin_name: 'mock' } as ModelAdapterProfilePublic]).map((p) => ({ value: p.profile_key, label: `${p.profile_key}（${p.enabled ? '已启用' : '未启用'}）` }))}
          />
          <span style={{ fontSize: 12 }} data-testid="ai-mock-enabled-status">
            当前档案 enabled={String(selectedAiProfile ? selectedAiProfile.enabled : true)}（不会调用真实外部模型）
          </span>
          {selectedAiProfile && !selectedAiProfile.enabled && selectedAiProfile.profile_key === 'text.mock_dsl' && (
            <Button size="small" type="dashed" onClick={() => void enableAiProfile('text.mock_dsl')} data-testid="ai-dsl-enable-mock-btn">
              一键启用内置 Mock 剧本适配器
            </Button>
          )}
        </Space>
        <Tabs
          activeKey={aiMode}
          onChange={(k) => setAiMode(k as 'prompt' | 'dsl')}
          items={[
            {
              key: 'prompt',
              label: '自然语言指令 → Mock DSL',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={6}>
                  <Input.TextArea rows={3} value={aiPrompt} onChange={(e) => setAiPrompt(e.target.value)} data-testid="ai-prompt-input" />
                  <Button type="primary" loading={aiProposing} onClick={() => void handleAiPropose()} data-testid="ai-propose-btn">
                    生成候选提案（预检）
                  </Button>
                </Space>
              ),
            },
            {
              key: 'dsl',
              label: '直接编辑 / 粘贴 DSL JSON',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={6}>
                  <Input.TextArea rows={8} value={aiDslText} onChange={(e) => setAiDslText(e.target.value)} data-testid="ai-dsl-json-input" style={{ fontFamily: 'monospace', fontSize: 12 }} />
                  <Space size={6}>
                    <Button type="primary" loading={aiProposing} onClick={() => void handleAiCompileDsl()} data-testid="ai-dsl-compile-btn">
                      编译并预检
                    </Button>
                    <Button size="small" onClick={() => setAiDslText(sampleDslTextForScene(scene))} data-testid="ai-dsl-sample-btn">填入示例 DSL</Button>
                  </Space>
                </Space>
              ),
            },
          ]}
        />
        <div style={{ marginTop: 12, border: '1px solid #e5e7eb', borderRadius: 6, padding: 10 }} data-testid="ai-dsl-preview-panel">
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}>
            <span style={{ fontWeight: 600, fontSize: 13 }}>预检结果：</span>
            <Tag color={aiPreview?.canApply ? 'green' : 'red'} data-testid="ai-can-apply-tag">
              can_apply={String(Boolean(aiPreview?.canApply))}
            </Tag>
            <Tag data-testid="ai-proposal-sha-tag">proposal_sha256: {aiPreview?.proposalSha256 ? `${aiPreview.proposalSha256.slice(0, 16)}…` : '无'}</Tag>
            <span style={{ fontSize: 12 }} data-testid="ai-preview-counts">
              新增事件数：{aiPreview?.events.length ?? 0} · 合并后事件数：{aiPreview ? aiPreview.projectedCount : (draft?.events.length ?? 0)}（现有 {aiPreview?.existingCount ?? (draft?.events.length ?? 0)}）
            </span>
          </div>
          {aiPreview?.notice && <div style={{ fontSize: 12, color: '#666', marginBottom: 4 }}>{aiPreview.notice}</div>}
          <div data-testid="ai-dsl-issues">
            {aiPreview && aiPreview.issues.length > 0 ? (
              <Space direction="vertical" size={2} style={{ width: '100%' }}>
                {aiPreview.issues.map((it, idx) => (
                  <Alert key={`${it.code}-${idx}`} type={it.severity === 'error' ? 'error' : 'warning'} message={`[${it.code}] ${it.message}`} />
                ))}
              </Space>
            ) : (
              <span style={{ fontSize: 12, color: aiPreview ? '#389e0d' : '#888' }}>
                {aiPreview ? '未检测到硬冲突（硬重叠/ID 冲突/精度溢出会阻止应用）。' : '尚未运行提案或编译预检。'}
              </span>
            )}
          </div>
          {aiPreview && aiPreview.warnings.length > 0 && (
            <div style={{ fontSize: 12, color: '#d46b08', marginTop: 4 }} data-testid="ai-dsl-warnings">
              警告：{aiPreview.warnings.join('；')}
            </div>
          )}
          {aiPreview && aiPreview.events.length > 0 && (
            <table style={{ width: '100%', fontSize: 12, marginTop: 8, borderCollapse: 'collapse' }} data-testid="ai-candidate-events-table">
              <thead>
                <tr style={{ background: '#fafafa' }}>
                  <th style={{ textAlign: 'left', padding: 3 }}>事件 ID</th>
                  <th style={{ textAlign: 'left', padding: 3 }}>target</th>
                  <th style={{ textAlign: 'left', padding: 3 }}>channel</th>
                  <th style={{ textAlign: 'left', padding: 3 }}>start → end (µs)</th>
                </tr>
              </thead>
              <tbody>
                {aiPreview.events.slice(0, 12).map((e) => {
                  const st = e.span.mode === 'microsecond' ? e.span.start_us : spanStartUsOf(e, fpsNum, fpsDen);
                  const en = e.span.mode === 'microsecond' ? e.span.start_us + e.span.duration_us : st + Math.ceil((e.span.duration_frames * 1_000_000 * fpsDen) / fpsNum);
                  return (
                    <tr key={e.id} style={{ borderTop: '1px solid #f0f0f0' }}>
                      <td style={{ padding: 3, fontFamily: 'monospace' }}>{e.id.slice(0, 14)}…</td>
                      <td style={{ padding: 3 }}>{e.target_instance_id}</td>
                      <td style={{ padding: 3 }}>{e.event_kind}/{e.channel}</td>
                      <td style={{ padding: 3 }}>{st} → {en}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </Modal>
  );

  const applyDraft = useCallback((next: SceneTimelineDraft, mergeKey: string | null, label: string) => {
    const cur = draftRef.current;
    if (!cur) return;
    history.record(sceneTimelineScope(sceneRef.current!.id), cur, next, { merge_key: mergeKey, label });
    draftRef.current = next;
    setDraft(next);
  }, [history]);

  const undoCurrent = useCallback((): boolean => {
    const sid = sceneRef.current?.id;
    const cur = draftRef.current;
    if (!sid || !cur) return false;
    const res = history.undo(sceneTimelineScope(sid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    message.info('时间轴草稿无可撤销操作', 2);
    return false;
  }, [history]);

  const redoCurrent = useCallback((): boolean => {
    const sid = sceneRef.current?.id;
    const cur = draftRef.current;
    if (!sid || !cur) return false;
    const res = history.redo(sceneTimelineScope(sid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    message.info('时间轴草稿无可重做操作', 2);
    return false;
  }, [history]);

  const saveTimeline = useCallback(async (): Promise<boolean> => {
    const sc = sceneRef.current;
    const d = draftRef.current;
    const view = tlViewRef.current;
    if (!sc || !d) { message.info('请先选择场景'); return false; }
    setSaving(true);
    try {
      const pendingAi = pendingAiOriginRef.current;
      const draftEvIds = new Set(d.events.map((e) => e.id));
      const aiOriginToSend = pendingAi
        ? { ...pendingAi, candidate_event_ids: pendingAi.candidate_event_ids.filter((id) => draftEvIds.has(id)) }
        : null;
      const saveBody: SaveSceneTimelineRequest = {
        base_revision: view?.revision ?? 0,
        command_id: makeCommandId(),
        duration_us: d.duration_us,
        events: d.events as unknown as SceneTimelineView['events'],
      };
      if (aiOriginToSend && aiOriginToSend.candidate_event_ids.length > 0) {
        saveBody.ai_origin = aiOriginToSend;
      }
      const res = await api.saveSceneTimeline(project.id, sc.id, saveBody);
      applyLoaded(res.timeline, false);
      setSnapshotFailed(!res.snapshot_synced);
      pendingAiOriginRef.current = null;
      void fetchAiRecords(sc.id);
      if (res.ai_generation_record) {
        message.success(`已保存并写入 AI 生成记录（record_id=${res.ai_generation_record.record_id.slice(0, 12)}…，生成记录 revision r${res.revision}）`, 6);
      } else {
        const hasSoftWarn = res.warnings.some((w) => w.code === 'TIMELINE_OVERLAP_WARNING');
        message.success(
          `时间轴已保存（revision r${res.revision}，JSON 快照${res.snapshot_synced ? '已同步' : '导出失败可重试'}）${hasSoftWarn ? '；含软重叠提示' : ''}，场景 revision 不变`,
          5,
        );
      }
      return true;
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409 && err.code === 'TIMELINE_OVERLAP_CONFLICT') {
        setOverlapModal({ message: err.message, details: err.details });
      } else if (err instanceof ApiClientError && err.status === 409 && err.code === 'REVISION_CONFLICT') {
        setConflictModal({ serverRevision: err.details.find((it) => it.key === 'current_revision')?.value ?? null, localBase: view?.revision ?? 0 });
      } else {
        Modal.error({
          title: `时间轴保存被拒绝${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
          content: <div data-testid="timeline-save-error-content">{err instanceof Error ? err.message : String(err)}</div>,
        });
      }
      return false;
    } finally {
      setSaving(false);
    }
  }, [api, project.id, applyLoaded]);

  // 播放时钟：rAF 单调时间增量每次四舍五入一次到整数微秒，只改预览 state
  useEffect(() => {
    if (!playing || !isActive || !isVisible) return;
    const startPerf = performance.now();
    const baseUs = previewTimeUsRef.current;
    let raf = 0;
    const loop = () => {
      const dur = Math.max(1_000_000, draftRef.current?.duration_us ?? 3_000_000);
      const nextUs = Math.round(baseUs + (performance.now() - startPerf) * 1000);
      if (nextUs >= dur) {
        setPreviewTimeUs(dur);
        setPlaying(false);
        return;
      }
      setPreviewTimeUs(nextUs);
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [playing, isActive, isVisible]);

  const stepFrame = (delta: -1 | 1) => {
    setPlaying(false);
    const fpsNum = project.settings.fps_num;
    const fpsDen = project.settings.fps_den;
    const curFrame = frameIndexFromUsExplicit(previewTimeUsRef.current, fpsNum, fpsDen, 'half_even');
    const targetFrame = Math.max(0, curFrame + delta);
    const r = frameTimeUsExact(targetFrame, fpsNum, fpsDen);
    const us = Number((r.n * 2n + r.d) / (2n * r.d));
    setPreviewTimeUs(us);
  };

  const subHandle = useMemo<SubEditorHandle>(() => ({
    save: saveTimeline,
    undo: undoCurrent,
    redo: redoCurrent,
    isDirty: () => dirtyRef.current,
    canUndo: () => (sceneRef.current ? history.canUndo(sceneTimelineScope(sceneRef.current.id)) : false),
    canRedo: () => (sceneRef.current ? history.canRedo(sceneTimelineScope(sceneRef.current.id)) : false),
  }), [saveTimeline, undoCurrent, redoCurrent, history, draft]);

  useEffect(() => {
    onHandle(isVisible ? subHandle : null);
    return () => onHandle(null);
  }, [isVisible, subHandle, onHandle]);

  const fpsNum = project.settings.fps_num;
  const fpsDen = project.settings.fps_den;

  const audioAnchorMap = useMemo(() => buildAudioAnchorStartMap(sceneAudioClips), [sceneAudioClips]);

  const overlapInfo = useMemo(() => {
    if (!draft || !scene) return { hardIds: new Set<string>(), warningIds: new Set<string>(), code: null as string | null };
    const check = validateSceneTimelineClient(scene.nodes, draft.events, fpsNum, fpsDen, audioAnchorMap);
    return { hardIds: new Set(check.ok ? [] : check.code === 'TIMELINE_OVERLAP_CONFLICT' ? check.conflictEventIds : []), warningIds: new Set(check.warningConflictIds), code: check.code };
  }, [draft, scene, fpsNum, fpsDen, audioAnchorMap]);

  const maxDuration = Math.max(1_000_000, draft?.duration_us ?? 0, ...(draft?.events ?? []).map((ev) => {
    if (ev.span.mode === 'microsecond') return ev.span.start_us + ev.span.duration_us;
    return Number((frameTimeUsExact(ev.span.start_frame + ev.span.duration_frames, fpsNum, fpsDen).n) / (frameTimeUsExact(ev.span.start_frame + ev.span.duration_frames, fpsNum, fpsDen).d));
  }));

  const tracks = useMemo(() => {
    const m = new Map<string, EvalTimelineEvent[]>();
    for (const ev of draft?.events ?? []) {
      const arr = m.get(ev.track_id) ?? [];
      arr.push(ev);
      m.set(ev.track_id, arr);
    }
    return Array.from(m.entries()).sort((a, b) => (a[0] < b[0] ? -1 : 1));
  }, [draft?.events]);

  const selectedEv = draft?.events.find((e) => e.id === selectedEventId) ?? null;

  const addEvent = () => {
    if (!scene || !draft) return;
    const dur = 1_000_000;
    if (newKind === 'lip_sync') {
      const charNodes = scene.nodes.filter((n) => n.node_kind === 'character_instance');
      const targetId = newTarget && charNodes.some((n) => n.node_id === newTarget) ? newTarget : charNodes[0]?.node_id;
      if (!targetId) { message.warning('请先在场景中放置角色实例（character_instance）后再添加 lip_sync 嘴型事件'); return; }
      const ev: EvalTimelineEvent = {
        id: makeEvtId(), target_instance_id: targetId, track_id: 'trk_lip_sync', channel: 'lip_sync',
        span: { mode: 'microsecond', start_us: 0, duration_us: dur }, anchor: { anchor_mode: 'absolute' }, priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'lip_sync', params: { kind: 'lip_sync', viseme: 'A' },
      };
      const res = addTimelineEventToDraft(draft, ev);
      applyDraft({ ...res.next, duration_us: Math.max(draft.duration_us, dur) }, null, '添加 lip_sync 事件');
      setSelectedEventId(res.eventId);
    } else if (newKind === 'motion') {
      const targetId = newTarget && scene.nodes.some((n) => n.node_id === newTarget) ? newTarget : (scene.nodes[0]?.node_id ?? '');
      if (!targetId) { message.warning('场景内暂无节点，请先在场景资产页添加节点'); return; }
      const ch = newChannel;
      const params = ch === 'position' ? { kind: 'transform' as const, target_x: 400 } : ch === 'rotation' ? { kind: 'transform' as const, target_rotation: 45 } : ch === 'scale' ? { kind: 'transform' as const, target_scale_x: 1.3, target_scale_y: 1.3 } : { kind: 'transform' as const, target_opacity: 0.5 };
      const ev: EvalTimelineEvent = {
        id: makeEvtId(), target_instance_id: targetId, track_id: `trk_${ch}`, channel: ch,
        span: { mode: 'microsecond', start_us: 0, duration_us: dur }, anchor: { anchor_mode: 'absolute' }, priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'motion', params,
      };
      const res = addTimelineEventToDraft(draft, ev);
      applyDraft({ ...res.next, duration_us: Math.max(draft.duration_us, dur) }, null, '添加 motion 事件');
      setSelectedEventId(res.eventId);
    } else if (newKind === 'expression') {
      const charNodes = scene.nodes.filter((n) => n.node_kind === 'character_instance');
      const targetId = newTarget && charNodes.some((n) => n.node_id === newTarget) ? newTarget : charNodes[0]?.node_id;
      if (!targetId) { message.warning('场景内暂无角色实例节点，请先放置角色实例'); return; }
      const ev: EvalTimelineEvent = {
        id: makeEvtId(), target_instance_id: targetId, track_id: 'trk_expression', channel: 'expression',
        span: { mode: 'microsecond', start_us: 0, duration_us: dur }, anchor: { anchor_mode: 'absolute' }, priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'expression', params: { kind: 'expression', expression: 'happy' },
      };
      const res = addTimelineEventToDraft(draft, ev);
      applyDraft({ ...res.next, duration_us: Math.max(draft.duration_us, dur) }, null, '添加 expression 事件');
      setSelectedEventId(res.eventId);
    } else if (newKind === 'text') {
      const textNodes = scene.nodes.filter((n) => n.node_kind === 'text');
      const targetId = newTarget && textNodes.some((n) => n.node_id === newTarget) ? newTarget : textNodes[0]?.node_id;
      if (!targetId) { message.warning('文字事件目标必须是文字节点：请先在场景页添加文字节点'); return; }
      const ch = newChannel === 'highlight' ? 'highlight' : 'typewriter';
      const params = ch === 'typewriter'
        ? { kind: 'typewriter', start_chars: 0, end_chars: null }
        : { kind: 'subtitle_highlight', from_char: 0, to_char: 4, color: { r: 1, g: 0.92, b: 0.2, a: 1 } };
      const ev: EvalTimelineEvent = {
        id: makeEvtId(), target_instance_id: targetId, track_id: ch === 'typewriter' ? 'trk_typewriter' : 'trk_highlight',
        channel: ch, span: { mode: 'microsecond', start_us: 0, duration_us: 2_000_000 }, anchor: { anchor_mode: 'absolute' },
        priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'text', params,
      };
      const res = addTimelineEventToDraft(draft, ev);
      applyDraft({ ...res.next, duration_us: Math.max(draft.duration_us, 2_000_000) }, null, `添加文字${ch === 'typewriter' ? '逐字' : '高亮'}事件`);
      setSelectedEventId(res.eventId);
    } else {
      const ev: EvalTimelineEvent = {
        id: makeEvtId(), target_instance_id: CAMERA_TARGET_ID, track_id: 'trk_camera', channel: 'camera',
        span: { mode: 'microsecond', start_us: 0, duration_us: dur }, anchor: { anchor_mode: 'absolute' }, priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'camera', params: { kind: 'camera_zoom', target_zoom: 1.4 },
      };
      const res = addTimelineEventToDraft(draft, ev);
      applyDraft({ ...res.next, duration_us: Math.max(draft.duration_us, dur) }, null, '添加 camera 事件');
      setSelectedEventId(res.eventId);
    }
  };

  const colorForEv = (ev: EvalTimelineEvent) => ev.event_kind === 'motion' ? '#1677ff' : ev.event_kind === 'expression' ? '#52c41a' : ev.event_kind === 'text' ? '#eb2f96' : '#722ed1';

  return (
    <div data-testid="timeline-subtab">
      {!scene ? (
        <Alert
          type="info" showIcon message="当前项目还没有场景"
          description={<Space direction="vertical"><span>请先在「场景资产」页创建并保存场景，再回到这里编排时间轴。</span><Button onClick={onOpenScenes} data-testid="goto-scenes-btn">前往场景资产</Button></Space>}
        />
      ) : (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Space wrap size={8}>
            <span>场景：</span>
            <Select
              size="small" style={{ width: 230 }} value={scene.id} data-testid="timeline-scene-select"
              options={scenes.map((s) => ({ value: s.scene_id, label: `${s.name} (r${s.revision})` }))}
              onChange={(v) => { if (dirtyRef.current) setSwitchTargetId(v); else void loadSceneTimeline(v); }}
            />
            <Tag color="blue" data-testid="timeline-revision-tag">时间轴 revision: r{tlView?.revision ?? 0}</Tag>
            {dirty ? <Tag color="gold" data-testid="timeline-dirty-tag">时间轴未保存更改</Tag> : <Tag color="green">时间轴草稿已保存</Tag>}
            {snapshotFailed && <Tag color="red">时间轴快照未同步 <Button size="small" type="link" onClick={async () => { const r = await api.retryTimelineSnapshot(project.id, scene.id); if (r.snapshot_synced) { setSnapshotFailed(false); message.success('时间轴快照重试成功'); } }} data-testid="retry-timeline-snapshot-btn">重试快照</Button></Tag>}
            <Button size="small" onClick={() => { void refreshScenes(); void refreshPresets(); }}>刷新列表</Button>
          </Space>

          <Row gutter={12}>
            <Col span={17}>
              <Card size="small" title="轨道时间标尺与事件色块" extra={
                <Space wrap size={6}>
                  <Select size="small" value={newKind} style={{ width: 135 }} onChange={(v) => {
                    setNewKind(v);
                    if (v === 'camera') setNewTarget(CAMERA_TARGET_ID);
                    else if (v === 'expression' || v === 'lip_sync') setNewTarget(scene.nodes.find((n) => n.node_kind === 'character_instance')?.node_id ?? '');
                    else if (v === 'text') { setNewTarget(scene.nodes.find((n) => n.node_kind === 'text')?.node_id ?? ''); setNewChannel('typewriter'); }
                    else setNewChannel('position');
                  }} options={[{ value: 'motion', label: 'motion 运动' }, { value: 'expression', label: 'expression 表情' }, { value: 'camera', label: 'camera 镜头' }, { value: 'text', label: 'text 文字' }, { value: 'lip_sync', label: 'lip_sync 嘴型' }]} data-testid="new-event-kind-select" />
                  {newKind === 'motion' && (
                    <Select size="small" value={newChannel} style={{ width: 110 }} onChange={setNewChannel} options={['position', 'rotation', 'scale', 'opacity'].map((c) => ({ value: c, label: c }))} data-testid="new-event-channel-select" />
                  )}
                  {newKind === 'text' && (
                    <Select size="small" value={newChannel} style={{ width: 150 }} onChange={setNewChannel} options={[{ value: 'typewriter', label: 'typewriter 逐字' }, { value: 'highlight', label: 'highlight 区间高亮' }]} data-testid="new-text-channel-select" />
                  )}
                  {newKind !== 'camera' && (
                    <Select size="small" style={{ width: 180 }} value={newTarget || undefined} placeholder="选择目标" onChange={setNewTarget} data-testid="new-event-target-select"
                      options={scene.nodes.filter((n) => (newKind === 'text' ? n.node_kind === 'text' : ((newKind === 'expression' || newKind === 'lip_sync') ? n.node_kind === 'character_instance' : (newKind === 'motion' || n.node_kind === 'character_instance')))).map((n) => ({ value: n.node_id, label: `${n.name} (${n.node_kind})` }))} />
                  )}
                  <Button size="small" type="primary" onClick={addEvent} data-testid="add-timeline-event-btn">添加事件</Button>
                  <Button size="small" onClick={openAiModal} data-testid="open-ai-dsl-btn">AI / DSL 生成时间轴</Button>
                </Space>
              }>
                <div style={{ marginBottom: 8, fontSize: 12, color: '#666', position: 'relative', height: 18 }} data-testid="timeline-ruler">
                  {[0, 0.25, 0.5, 0.75, 1].map((p) => (
                    <span key={p} style={{ position: 'absolute', left: `${p * 88}%` }}>{(maxDuration * p / 1_000_000).toFixed(2)}s</span>
                  ))}
                </div>
                <Space direction="vertical" size={6} style={{ width: '100%' }}>
                  {tracks.map(([trackId, evs]) => (
                    <div key={trackId} style={{ display: 'flex', alignItems: 'center', gap: 8 }} data-testid="timeline-track-row" data-track-id={trackId}>
                      <div style={{ width: 150, fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={trackId}>{trackId}</div>
                      <div style={{ flex: 1, position: 'relative', height: 30, background: '#f1f5f9', borderRadius: 4 }}>
                        {evs.map((ev) => {
                          const sUs = spanStart(ev) * (ev.span.mode === 'frame' ? (fpsDen * 1_000_000) / fpsNum : 1);
                          const dUs = spanDur(ev) * (ev.span.mode === 'frame' ? (fpsDen * 1_000_000) / fpsNum : 1);
                          const leftPct = Math.min(99, Math.max(0, (sUs / maxDuration) * 90));
                          const wPct = Math.min(90 - leftPct, Math.max(1.5, (dUs / maxDuration) * 90));
                          const isHard = overlapInfo.hardIds.has(ev.id);
                          return (
                            <div
                              key={ev.id}
                              data-testid={`timeline-bar-${ev.id}`}
                              data-event-id={ev.id}
                              data-hard-overlap={isHard ? 'true' : 'false'}
                              onClick={() => { setSelectedEventId(ev.id); setPresetTargetNodeId(ev.event_kind !== 'camera' ? ev.target_instance_id : presetTargetNodeId); }}
                              style={{
                                position: 'absolute', left: `${leftPct}%`, width: `${wPct}%`, height: 26, top: 2,
                                background: isHard ? '#ff4d4f' : colorForEv(ev), color: '#fff', fontSize: 11,
                                borderRadius: 4, padding: '3px 6px', cursor: 'pointer', overflow: 'hidden', whiteSpace: 'nowrap',
                                outline: selectedEventId === ev.id ? '2px solid #000' : 'none',
                              }}
                            >
                              {isHard ? '⚠重叠 ' : ''}{ev.event_kind}:{ev.channel}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                  {tracks.length === 0 && <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无时间轴事件，点击上方「添加事件」或从模板铺入。</Typography.Text>}
                </Space>

                {/* 精确播放与游标控制 */}
                <div style={{ marginTop: 14, paddingTop: 10, borderTop: '1px dashed #e5e7eb' }}>
                  <Space wrap size={6}>
                    <Button size="small" type={playing ? 'default' : 'primary'} onClick={() => setPlaying(true)} data-testid="timeline-play-btn">{playing ? '播放中' : '播放'}</Button>
                    <Button size="small" onClick={() => setPlaying(false)} data-testid="timeline-pause-btn">暂停</Button>
                    <Button size="small" onClick={() => { setPlaying(false); setPreviewTimeUs(0); }} data-testid="timeline-stop-btn">停止</Button>
                    <Button size="small" onClick={() => stepFrame(-1)} data-testid="timeline-prev-frame-btn">-1帧</Button>
                    <Button size="small" onClick={() => stepFrame(1)} data-testid="timeline-next-frame-btn">+1帧</Button>
                    <InputNumber size="small" addonBefore="游标 µs" min={0} value={previewTimeUs} style={{ width: 190 }} onChange={(v) => { setPlaying(false); setPreviewTimeUs(v ?? 0); }} data-testid="timeline-cursor-us-input" />
                    <Tag data-testid="timeline-cursor-tag" color="geekblue">t = {previewTimeUs} µs</Tag>
                  </Space>
                  <Slider min={0} max={maxDuration} value={Math.min(previewTimeUs, maxDuration)} onChange={(v) => { setPlaying(false); setPreviewTimeUs(Math.round(v)); }} data-testid="timeline-cursor-slider" style={{ marginTop: 6 }} />
                </div>
              </Card>

              {/* 动作模板铺入 */}
              <Card size="small" title="动作模板库铺入" style={{ marginTop: 10 }}>
                <Space wrap size={6}>
                  <Select
                    size="small" style={{ width: 240 }} value={presetPickId} onChange={setPresetPickId} data-testid="preset-instantiate-select"
                    options={presets.map((p) => ({ value: p.action_id, label: `${p.builtin ? '【内置】' : '【自定义】'}${p.name} (${p.duration_us / 10000 / 100}s)` }))}
                  />
                  <Select
                    size="small" style={{ width: 180 }} placeholder="motion/expression 目标节点" value={presetTargetNodeId || undefined} onChange={setPresetTargetNodeId} data-testid="preset-target-node-select"
                    options={scene.nodes.map((n) => ({ value: n.node_id, label: `${n.name} (${n.node_kind})` }))}
                  />
                  <Button size="small" type="primary" ghost data-testid="instantiate-preset-btn" onClick={() => {
                    const preset = presets.find((p) => p.action_id === presetPickId);
                    if (!preset || !draft) return;
                    const targetNode = presetTargetNodeId || scene.nodes.find((n) => n.node_kind === 'prop_image' || n.node_kind === 'character_instance')?.node_id || '';
                    const res = instantiatePresetIntoTimelineDraft(draft, preset, targetNode, { offsetUs: previewTimeUs, offsetFrames: 0, fpsNum, fpsDen });
                    applyDraft(res.next, null, `铺入动作模板「${preset.name}」`);
                    message.success(`已铺入模板「${preset.name}」，新增 ${res.createdEventIds.length} 个事件（仅本地草稿，保存后写入时间轴；删除模板不影响已铺入事件）`);
                  }}>铺入到时间轴草稿</Button>
                  <Button size="small" data-testid="fragment-to-preset-btn" onClick={async () => {
                    if (!draft) return;
                    const selected = selectedEventId ? draft.events.filter((e) => e.id === selectedEventId) : draft.events;
                    try {
                      const pDraft = actionPresetDraftFromTimelineSelection(selected, fpsNum, fpsDen, `片段_${selected.length}事件_${Date.now() % 10000}`);
                      await api.createActionPreset(project.id, { ...pDraft, command_id: makeCommandId() });
                      await refreshPresets();
                      message.success('已将选中/当前片段另存为自定义动作模板');
                    } catch (err) {
                      Modal.error({ title: '片段存为模板失败', content: err instanceof Error ? err.message : String(err) });
                    }
                  }}>选中/全部片段存为模板</Button>
                </Space>
              </Card>
            </Col>

            <Col span={7}>
              <Card size="small" title="事件精确参数编辑" extra={<Button size="small" type="primary" loading={saving} onClick={() => void saveTimeline()} data-testid="save-timeline-btn">保存时间轴</Button>}>
                {selectedEv && draft ? (
                  <Space direction="vertical" size={8} style={{ width: '100%' }} data-testid="timeline-event-editor" data-selected-event-id={selectedEv.id}>
                    <Tag color={colorForEv(selectedEv)}>{selectedEv.event_kind} / {selectedEv.channel}</Tag>
                    <div style={{ fontSize: 11, wordBreak: 'break-all' }}>ID: {selectedEv.id}<br />目标: {selectedEv.target_instance_id}</div>
                    <Space size={4}>
                      <Button size="small" onClick={() => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, span: alignSpanToFrameMode(ev.span, fpsNum, fpsDen) })), null, '显式对齐到帧')} data-testid="align-event-to-frame-btn">对齐到帧</Button>
                      <Button size="small" onClick={() => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, span: spanToMicrosecondMode(ev.span, fpsNum, fpsDen) })), null, '转为微秒')} data-testid="span-to-us-btn">转微秒</Button>
                    </Space>
                    {selectedEv.span.mode === 'microsecond' ? (
                      <Space wrap size={4}>
                        <InputNumber size="small" addonBefore="start_us" value={selectedEv.span.start_us} style={{ width: 170 }} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, span: { mode: 'microsecond', start_us: Math.max(0, v ?? 0), duration_us: ev.span.mode === 'microsecond' ? ev.span.duration_us : 33333 } })), `sus:${selectedEv.id}`, '改起点微秒')} data-testid="ev-start-us" />
                        <InputNumber size="small" addonBefore="duration_us" value={selectedEv.span.duration_us} style={{ width: 175 }} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, span: { mode: 'microsecond', start_us: ev.span.mode === 'microsecond' ? ev.span.start_us : 0, duration_us: Math.max(1, v ?? 1) } })), `dus:${selectedEv.id}`, '改时长微秒')} data-testid="ev-duration-us" />
                      </Space>
                    ) : (
                      <Space wrap size={4}>
                        <InputNumber size="small" addonBefore="start_frame" value={selectedEv.span.start_frame} style={{ width: 175 }} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, span: { mode: 'frame', start_frame: Math.max(0, v ?? 0), duration_frames: ev.span.mode === 'frame' ? ev.span.duration_frames : 15 } })), `sfr:${selectedEv.id}`, '改起始帧')} data-testid="ev-start-frame" />
                        <InputNumber size="small" addonBefore="duration_frames" value={selectedEv.span.duration_frames} style={{ width: 185 }} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, span: { mode: 'frame', start_frame: ev.span.mode === 'frame' ? ev.span.start_frame : 0, duration_frames: Math.max(1, v ?? 1) } })), `dfr:${selectedEv.id}`, '改帧数')} data-testid="ev-duration-frames" />
                      </Space>
                    )}

                    {selectedEv.event_kind === 'motion' && (
                      <Space wrap size={4}>
                        <NullableNumInput label="target_x" value={selectedEv.params.target_x} step={10} testId="ev-param-target_x" onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { ...ev.params, target_x: v } })), `px:${selectedEv.id}`, '改 target_x')} />
                        <NullableNumInput label="target_y" value={selectedEv.params.target_y} step={10} testId="ev-param-target_y" onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { ...ev.params, target_y: v } })), `py:${selectedEv.id}`, '改 target_y')} />
                        <NullableNumInput label="target_rotation" value={selectedEv.params.target_rotation} testId="ev-param-target_rotation" onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { ...ev.params, target_rotation: v } })), `pr:${selectedEv.id}`, '改 target_rotation')} />
                        <NullableNumInput label="target_opacity" value={selectedEv.params.target_opacity} step={0.1} testId="ev-param-target_opacity" onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { ...ev.params, target_opacity: v } })), `po:${selectedEv.id}`, '改 target_opacity')} />
                      </Space>
                    )}
                    {selectedEv.event_kind === 'expression' && (
                      <Select size="small" style={{ width: 200 }} value={selectedEv.params.expression} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { kind: 'expression', expression: v } })), null, '改表情事件')} options={EXPRESSION_OPTIONS.map((e) => ({ value: e, label: e }))} data-testid="ev-param-expression" />
                    )}
                    {selectedEv.event_kind === 'text' && (() => {
                      const ch = selectedEv.channel === 'highlight' ? 'highlight' : 'typewriter';
                      const p = selectedEv.params;
                      const patchP = (patch: Record<string, unknown>, mk: string | null, label: string, chOverride?: string, kindOverride?: string) => {
                        applyDraftChangeWrap(selectedEv.id, patch, mk, label, chOverride, kindOverride);
                      };
                      const applyDraftChangeWrap = (id: string, patch: Record<string, unknown>, mk: string | null, label: string, chOverride?: string, kindOverride?: string) => {
                        applyDraft({
                          ...draft,
                          events: draft.events.map((e) => (e.id === id ? { ...e, channel: chOverride ?? e.channel, params: { ...e.params, ...patch, ...(kindOverride ? { kind: kindOverride } : {}) } } : e)),
                        }, mk, label);
                      };
                      const hc = p.color ?? { r: 1, g: 0.92, b: 0.2, a: 1 };
                      const to2 = (v: number) => Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16).padStart(2, '0');
                      return (
                        <Card size="small" style={{ background: '#fcfcff' }} data-testid="text-event-params-panel" data-event-id={selectedEv.id} data-channel={ch}>
                          <Space direction="vertical" size={6} style={{ width: '100%' }}>
                            <Select
                              size="small" style={{ width: 200 }} value={ch} data-testid="ev-text-channel-select"
                              onChange={(nc) => {
                                if (nc === 'highlight') patchP({ from_char: 0, to_char: 4, color: { r: 1, g: 0.92, b: 0.2, a: 1 } }, null, '切换为高亮事件', 'highlight', 'subtitle_highlight');
                                else patchP({ start_chars: 0, end_chars: null }, null, '切换为逐字事件', 'typewriter', 'typewriter');
                              }}
                              options={[{ value: 'typewriter', label: 'typewriter 逐字显现' }, { value: 'highlight', label: 'highlight 字幕高亮' }]}
                            />
                            {ch === 'typewriter' ? (
                              <Space wrap size={4}>
                                <NullableNumInput label="start_chars" value={p.start_chars ?? 0} testId="ev-param-start-chars" onChange={(v) => patchP({ start_chars: Math.max(0, v ?? 0) }, `tsc:${selectedEv.id}`, '改起始字')} />
                                <InputNumber size="small" addonBefore="end_chars" value={p.end_chars ?? null} placeholder="null=全部" style={{ width: 170 }} onChange={(v) => patchP({ end_chars: v === null || v === undefined ? null : Math.max(0, v) }, `tec:${selectedEv.id}`, '改终止字')} data-testid="ev-param-end-chars" />
                                <Button size="small" onClick={() => patchP({ start_chars: 0, end_chars: null }, null, '逐字全部显现')} data-testid="typewriter-preset-all-btn">0→全部</Button>
                              </Space>
                            ) : (
                              <Space wrap size={4}>
                                <NullableNumInput label="from_char" value={p.from_char ?? 0} testId="ev-param-from-char" onChange={(v) => patchP({ from_char: Math.max(0, v ?? 0) }, `hfc:${selectedEv.id}`, '改高亮起始字')} />
                                <NullableNumInput label="to_char" value={p.to_char ?? 4} testId="ev-param-to-char" onChange={(v) => patchP({ to_char: Math.max(1, v ?? 1) }, `htc:${selectedEv.id}`, '改高亮结束字')} />
                                <input
                                  type="color" data-testid="ev-param-highlight-color"
                                  value={`#${to2(hc.r)}${to2(hc.g)}${to2(hc.b)}`}
                                  onChange={(e) => {
                                    const h = e.target.value.replace('#', '');
                                    patchP({ color: { r: parseInt(h.slice(0, 2), 16) / 255, g: parseInt(h.slice(2, 4), 16) / 255, b: parseInt(h.slice(4, 6), 16) / 255, a: 1 } }, null, '改高亮颜色');
                                  }}
                                  style={{ width: 40, height: 24, padding: 0, border: '1px solid #d9d9d9' }}
                                />
                              </Space>
                            )}
                            <div style={{ fontSize: 11, color: '#888' }}>目标 {selectedEv.target_instance_id}（必须指向 node_kind=text 的文字节点）；参数 kind={ch === 'typewriter' ? 'typewriter' : 'subtitle_highlight'}</div>
                          </Space>
                        </Card>
                      );
                    })()}
                    {selectedEv.event_kind === 'camera' && (
                      <Space wrap size={4}>
                        <Select size="small" style={{ width: 150 }} value={selectedEv.params.kind} onChange={(k) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: k === 'camera_zoom' ? { kind: 'camera_zoom', target_zoom: 1.3 } : k === 'camera_pan' ? { kind: 'camera_pan', target_x: 40 } : { kind: 'camera_shake', seed: 42 } })), null, '改镜头类型')} options={[{ value: 'camera_zoom', label: 'camera_zoom' }, { value: 'camera_pan', label: 'camera_pan' }, { value: 'camera_shake', label: 'camera_shake' }]} data-testid="ev-camera-kind" />
                        <NullableNumInput label="zoom" value={selectedEv.params.target_zoom} step={0.1} testId="ev-param-target_zoom" onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { ...ev.params, kind: 'camera_zoom', target_zoom: v } })), null, '改 zoom')} />
                        <NullableNumInput label="seed" value={selectedEv.params.seed} testId="ev-param-seed" onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { kind: 'camera_shake', seed: v ?? 0 } })), null, '改 seed')} />
                      </Space>
                    )}

                    {selectedEv.event_kind === 'lip_sync' && (
                      <Space wrap size={6}>
                        <span style={{ fontSize: 12 }}>目标视素 viseme：</span>
                        <Select size="small" style={{ width: 130 }} value={selectedEv.params.viseme ?? 'A'} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, params: { kind: 'lip_sync', viseme: v } })), null, '改 lip_sync 视素')} options={VISEME_VALUES.map((v) => ({ value: v, label: v }))} data-testid="lip-sync-viseme-select" />
                      </Space>
                    )}
                    <Space wrap size={6}>
                      <span style={{ fontSize: 12 }}>锚点模式：</span>
                      <Select
                        size="small" style={{ width: 200 }} value={selectedEv.anchor?.anchor_mode ?? 'absolute'}
                        onChange={(m) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({
                          ...ev,
                          anchor: { anchor_mode: m, audio_clip_instance_id: m === 'audio_relative' ? (ev.anchor?.audio_clip_instance_id ?? sceneAudioClips[0]?.clip_instance_id ?? null) : null, offset_us: ev.anchor?.offset_us ?? 0 },
                        })), null, '改事件锚点模式')}
                        options={[{ value: 'absolute', label: 'absolute 绝对时间' }, { value: 'audio_relative', label: 'audio_relative 音频相对' }]}
                        data-testid="ev-anchor-mode-select"
                      />
                      {selectedEv.anchor?.anchor_mode === 'audio_relative' && (
                        <>
                          <Select
                            size="small" style={{ width: 230 }} placeholder="绑定真实音频片段"
                            value={selectedEv.anchor.audio_clip_instance_id ?? undefined}
                            onChange={(cid) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: cid, offset_us: ev.anchor?.offset_us ?? 0 } })), null, '改事件音频锚点')}
                            options={sceneAudioClips.map((ac) => ({ value: ac.clip_instance_id, label: `${ac.label || ac.clip_instance_id.slice(0, 12)}（起点 ${(ac.start_us / 1e6).toFixed(3)}s）` }))}
                            data-testid="event-anchor-clip-select"
                          />
                          <InputNumber size="small" addonBefore="锚点偏移µs" value={selectedEv.anchor.offset_us ?? 0} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: ev.anchor?.audio_clip_instance_id ?? sceneAudioClips[0]?.clip_instance_id ?? null, offset_us: Math.trunc(v ?? 0) } })), null, '改锚点偏移')} data-testid="event-anchor-offset-us-input" style={{ width: 185 }} />
                        </>
                      )}
                    </Space>
                    <Space wrap size={6}>
                      <span style={{ fontSize: 12 }}>缓动：</span>
                      <Select size="small" style={{ width: 130 }} value={selectedEv.easing ?? 'linear'} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, easing: v })), null, '改缓动')} options={['linear', 'ease_in_out', 'ease_out'].map((e) => ({ value: e, label: e }))} data-testid="ev-easing-select" />
                    </Space>
                    <Space wrap size={6}>
                      <InputNumber size="small" addonBefore="优先级" value={selectedEv.priority ?? 0} style={{ width: 130 }} onChange={(v) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, priority: v ?? 0 })), null, '改优先级')} />
                      <span style={{ fontSize: 12 }}>允许重叠：</span>
                      <Switch size="small" checked={Boolean(selectedEv.allow_overlap)} onChange={(c) => applyDraft(patchTimelineEventInDraft(draft, selectedEv.id, (ev) => ({ ...ev, allow_overlap: c })), null, '改允许重叠')} data-testid="ev-allow-overlap-switch" />
                    </Space>
                    <Button size="small" danger onClick={() => { applyDraft(removeTimelineEventFromDraft(draft, selectedEv.id), null, '删除时间轴事件'); setSelectedEventId(null); }} data-testid="delete-timeline-event-btn">删除该事件</Button>
                  </Space>
                ) : (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>点击轨道色块选择事件以精确编辑微秒/帧参数。</Typography.Text>
                )}
                <div style={{ marginTop: 10, borderTop: '1px dashed #e5e7eb', paddingTop: 8 }}>
                  <div style={{ fontSize: 12, marginBottom: 6 }}>时间轴总时长 duration_us：</div>
                  <InputNumber size="small" min={0} step={100000} value={draft?.duration_us ?? 0} style={{ width: 200 }} onChange={(v) => { const cur = draftRef.current; if (cur) applyDraft({ ...cur, duration_us: v ?? 0 }, 'tl_dur', '改时间轴时长'); }} data-testid="timeline-duration-us-input" />
                  <div style={{ marginTop: 8, fontSize: 11, color: '#888' }}>
                    静态场景/项目 revision 不受时间轴编辑影响；本页预览由同源 TS 内核实时计算，不修改静态草稿属性。
                  </div>
                </div>
              </Card>
            </Col>
          </Row>

          {/* 实时预览画布 + 求值摘要（只读预览 state，绝不写草稿） */}
          {draft && (
            <Card
              size="small"
              title="实时求值预览（同源 TS 求值内核驱动画布）"
              extra={<Button size="small" onClick={() => void loadSceneTimeline(scene.id)} disabled={dirty}>重载服务端场景与时间轴</Button>}
            >
              {(() => {
                // 预读求值摘要供测试与状态透明核验（与 ScenePreviewKonva 内部同源函数一致）
                const exprs: string[] = [];
                for (const n of scene.nodes) if (n.node_kind === 'character_instance') exprs.push(`${n.node_id}:${n.base_expression}`);
                void exprs;
                return null;
              })()}
              <Row gutter={12} align="top">
                <Col span={13}>
                  <ScenePreviewKonva
                    api={api} projectId={project.id} sceneId={scene.id}
                    width={scene.width} height={scene.height} bgColor={scene.background_color} camera={scene.camera}
                    nodes={scene.nodes} charactersById={charactersById} expressionMapsByChar={emByChar}
                    timelineEvents={draft.events} media={project.settings}
                    previewTimeUs={previewTimeUs} useTimelinePreview={true} projectFonts={projectFonts} audioAnchorStartsUs={audioAnchorMap}
                    selectedNodeId={selectedEventId && draft.events.find((e) => e.id === selectedEventId)?.target_instance_id !== CAMERA_TARGET_ID ? draft.events.find((e) => e.id === selectedEventId)?.target_instance_id ?? null : null}
                    onSelectNode={(nid) => {
                      if (!nid) return;
                      setPresetTargetNodeId(nid);
                      const firstEv = draft.events.find((e) => e.target_instance_id === nid);
                      if (firstEv) setSelectedEventId(firstEv.id);
                    }}
                    interactive={false}
                    stageWidth={760}
                    stageHeight={430}
                  />
                </Col>
                <Col span={11}>
                  <TimelinePreviewSummary nodes={scene.nodes} events={draft.events} camera={scene.camera} timeUs={previewTimeUs} fpsNum={fpsNum} fpsDen={fpsDen} emByChar={emByChar} audioAnchorStartsUs={audioAnchorMap} />
                </Col>
              </Row>
            </Card>
          )}
          {scene && renderAiRecordsCard()}
        </Space>
      )}

      {renderAiDslModal()}

      {/* 切换场景未保存三选守卫 */}
      <Modal
        title="时间轴草稿未保存，切换场景前请选择"
        open={switchTargetId !== null}
        onCancel={() => setSwitchTargetId(null)}
        footer={[
          <Button key="c" onClick={() => setSwitchTargetId(null)} data-testid="motion-switch-cancel-btn">取消</Button>,
          <Button key="d" danger data-testid="motion-switch-discard-btn" onClick={async () => { const t = switchTargetId; setSwitchTargetId(null); if (t) await loadSceneTimeline(t); }}>放弃更改并继续</Button>,
          <Button key="s" type="primary" data-testid="motion-switch-save-btn" onClick={async () => { const ok = await saveTimeline(); const t = switchTargetId; setSwitchTargetId(null); if (ok && t) await loadSceneTimeline(t); }}>保存并继续</Button>,
        ]}
      >
        <Alert type="warning" showIcon message="当前场景时间轴本地草稿尚未写入 SQLite。" />
      </Modal>

      {/* 硬重叠冲突 Modal（E2E 断言冲突事件 ID 与 DB revision 不变） */}
      <Modal
        title="时间轴硬重叠冲突（409 TIMELINE_OVERLAP_CONFLICT）"
        open={overlapModal !== null}
        onCancel={() => setOverlapModal(null)}
        footer={<Button type="primary" onClick={() => setOverlapModal(null)} data-testid="timeline-overlap-close-btn">知道了（返回调整事件时间）</Button>}
      >
        <div data-testid="timeline-overlap-modal-content">
          <Alert type="error" showIcon message="保存被拒绝，数据库中时间轴数据未改动" description={overlapModal?.message} />
          <ul style={{ marginTop: 8 }}>
            {(overlapModal?.details ?? []).map((d) => <li key={d.key}><strong>{d.key}</strong>：{d.value}</li>)}
          </ul>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>提示：同一目标同一 channel 的时间区间不得重叠；可调整 start_us/duration_us 消除重叠后再次保存。</Typography.Text>
        </div>
      </Modal>

      {/* 乐观锁冲突 Modal */}
      <Modal
        title="时间轴保存版本冲突（409 REVISION_CONFLICT）"
        open={conflictModal !== null}
        onCancel={() => setConflictModal(null)}
        footer={[
          <Button key="k" onClick={() => setConflictModal(null)} data-testid="timeline-conflict-keep-btn">取消（保留本地草稿）</Button>,
          <Button key="l" type="primary" onClick={async () => { const sid = sceneRef.current?.id; setConflictModal(null); if (sid) await loadSceneTimeline(sid); }} data-testid="timeline-conflict-reload-btn">加载服务端最新版本（丢弃本地修改）</Button>,
        ]}
      >
        <Alert type="error" showIcon message={`服务端当前 revision：${conflictModal?.serverRevision ?? '未知'}；本地 base_revision：${conflictModal?.localBase ?? 0}`} />
      </Modal>
    </div>
  );
}

function TimelinePreviewSummary(props: {
  nodes: SceneDefinition['nodes'];
  events: EvalTimelineEvent[];
  camera: SceneDefinition['camera'];
  timeUs: number;
  fpsNum: number;
  fpsDen: number;
  emByChar: Record<string, import('../../api/types.ts').ExpressionMapping[]>;
  audioAnchorStartsUs?: Record<string, number>;
}) {
  const previewEval = evaluateTimelinePreviewSafe(props.events, props.nodes, props.camera, { timeUs: props.timeUs, fpsNum: props.fpsNum, fpsDen: props.fpsDen, audioAnchorStartsUs: props.audioAnchorStartsUs });
  const r = previewEval.result;
  return (
    <Card size="small" title="当前时刻求值结果（只读）" data-testid="timeline-preview-summary">
      <Space direction="vertical" size={4} style={{ width: '100%', fontSize: 12 }}>
        {!previewEval.ok && <Alert type="warning" showIcon data-testid="timeline-preview-anchor-warning" message={`预览锚点暂不可求值（${previewEval.errorCode}），画布暂显示基础状态；绑定有效音频片段后自动恢复`} />}
        <div>求值时间：<Tag data-testid="eval-time-us">time_us={r.time_us}</Tag></div>
        <div>相机：x={round4(r.camera.x)}, y={round4(r.camera.y)}, zoom={round4(r.camera.zoom)}</div>
        {props.nodes.map((n) => {
          const m = r.motions.find((x) => x.node_id === n.node_id)!;
          const ex = r.expressions.find((x) => x.node_id === n.node_id)!;
          return (
            <div key={n.node_id} data-testid="eval-node-summary" data-node-id={n.node_id} data-expr={ex.expression} data-x={round4(m.x)} data-y={round4(m.y)} data-scale-x={round4(m.scale_x)} data-rotation={round4(m.rotation)}>
              {n.name}：x={round4(m.x)}, y={round4(m.y)}, rot={round4(m.rotation)}, sx={round4(m.scale_x)}，表情={ex.expression}
            </div>
          );
        })}
        <Typography.Text type="secondary" style={{ fontSize: 11 }}>移动游标/播放只改预览时间 state，不修改场景或时间轴草稿，不会新增 dirty。</Typography.Text>
      </Space>
    </Card>
  );
}

// ==================== 2. 动作模板子标签 ====================

function PresetsTab({ api, project, isVisible, history, onHandle, onDirtyReport }: {
  api: ApiClient; project: ProjectEntity; isVisible: boolean;
  history: HistoryScopeManager<ActionPresetDraft>;
  onHandle: (h: SubEditorHandle | null) => void; onDirtyReport: (dirty: boolean) => void;
}) {
  const [builtin, setBuiltin] = useState<ActionPreset[]>([]);
  const [custom, setCustom] = useState<ActionPreset[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [committedPreset, setCommittedPreset] = useState<ActionPreset | null>(null);
  const [draft, setDraft] = useState<ActionPresetDraft | null>(null);
  const [committedDraft, setCommittedDraft] = useState<ActionPresetDraft | null>(null);
  const [createNewOpen, setCreateNewOpen] = useState(false);
  const [createNewName, setCreateNewName] = useState('新动作模板');

  const draftRef = useRef<ActionPresetDraft | null>(null);
  draftRef.current = draft;
  const committedRef = useRef<ActionPreset | null>(null);
  committedRef.current = committedPreset;

  const dirty = Boolean(draft && committedDraft && !actionPresetDraftEquals(draft, committedDraft));
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => { onDirtyReport(dirty); }, [dirty, onDirtyReport]);

  const refresh = useCallback(async () => {
    const res = await api.listActionPresets(project.id);
    setBuiltin(res.builtin_items);
    setCustom(res.custom_items);
    return res;
  }, [api, project.id]);

  useEffect(() => {
    void (async () => {
      const res = await refresh();
      if (!selectedId) {
        const first = res.custom_items[0] ?? res.builtin_items[0];
        if (first) openPreset(first);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id]);

  const openPreset = (p: ActionPreset, clearHistory = true) => {
    if (clearHistory) history.clearScope(actionPresetScope(p.action_id));
    setSelectedId(p.action_id);
    setCommittedPreset(p);
    committedRef.current = p;
    const d = draftFromActionPreset(p);
    setDraft(d);
    draftRef.current = d;
    setCommittedDraft(d);
  };

  const applyDraft = (next: ActionPresetDraft, mergeKey: string | null) => {
    const cur = draftRef.current;
    const pid = committedRef.current?.action_id;
    if (!cur || !pid) return;
    history.record(actionPresetScope(pid), cur, next, { merge_key: mergeKey, label: '编辑动作模板' });
    draftRef.current = next;
    setDraft(next);
  };

  const savePreset = useCallback(async (): Promise<boolean> => {
    const p = committedRef.current;
    const d = draftRef.current;
    if (!p || !d) return false;
    if (p.builtin) { message.info('内置动作模板为只读，请点击「复制为自定义模板」后修改'); return false; }
    try {
      const saved = await api.saveActionPreset(project.id, p.action_id, {
        base_revision: p.revision, command_id: makeCommandId(),
        name: d.name.trim() || '动作模板', description: d.description, duration_us: d.duration_us, events: d.events,
      });
      await refresh();
      openPreset(saved, false);
      message.success(`自定义动作模板已保存（r${saved.revision}）`);
      return true;
    } catch (err) {
      Modal.error({
        title: `动作模板保存失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
        content: <div data-testid="preset-save-error">{err instanceof Error ? err.message : String(err)}</div>,
      });
      return false;
    }
  }, [api, project.id, refresh]);

  const undoCurrent = useCallback((): boolean => {
    const pid = committedRef.current?.action_id;
    const cur = draftRef.current;
    if (!pid || !cur || committedRef.current?.builtin) return false;
    const res = history.undo(actionPresetScope(pid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    return false;
  }, [history]);

  const redoCurrent = useCallback((): boolean => {
    const pid = committedRef.current?.action_id;
    const cur = draftRef.current;
    if (!pid || !cur || committedRef.current?.builtin) return false;
    const res = history.redo(actionPresetScope(pid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    return false;
  }, [history]);

  const handle = useMemo<SubEditorHandle>(() => ({
    save: savePreset, undo: undoCurrent, redo: redoCurrent,
    isDirty: () => dirtyRef.current,
    canUndo: () => (committedRef.current && !committedRef.current.builtin ? history.canUndo(actionPresetScope(committedRef.current.action_id)) : false),
    canRedo: () => (committedRef.current && !committedRef.current.builtin ? history.canRedo(actionPresetScope(committedRef.current.action_id)) : false),
  }), [savePreset, undoCurrent, redoCurrent, history, draft]);

  useEffect(() => {
    onHandle(isVisible ? handle : null);
    return () => onHandle(null);
  }, [isVisible, handle, onHandle]);

  return (
    <div data-testid="presets-subtab">
      <Row gutter={12}>
        <Col span={7}>
          <Card size="small" title="模板列表（内置只读 + 自定义）" extra={<Button size="small" type="primary" onClick={() => { setCreateNewName(`动作模板_${custom.length + 1}`); setCreateNewOpen(true); }} data-testid="new-preset-btn">新建自定义</Button>}>
            <Typography.Text strong style={{ fontSize: 12 }}>自定义模板</Typography.Text>
            <Space direction="vertical" size={4} style={{ width: '100%', margin: '6px 0 12px' }}>
              {custom.map((p) => (
                <div key={p.action_id} onClick={() => openPreset(p)} data-testid="custom-preset-item" data-preset-id={p.action_id}
                  style={{ padding: 6, borderRadius: 4, cursor: 'pointer', background: selectedId === p.action_id ? '#e6f4ff' : '#fafafa', border: '1px solid #eee' }}>
                  {p.name} <Tag>r{p.revision}</Tag> <Typography.Text type="secondary" style={{ fontSize: 11 }}>{p.events.length} 事件</Typography.Text>
                </div>
              ))}
              {custom.length === 0 && <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无自定义模板（可在「场景时间轴」片段存为模板或点新建）</Typography.Text>}
            </Space>
            <Typography.Text strong style={{ fontSize: 12 }}>内置动作模板（{builtin.length} 个）</Typography.Text>
            <Space direction="vertical" size={4} style={{ width: '100%', marginTop: 6 }}>
              {builtin.map((p) => (
                <div key={p.action_id} onClick={() => openPreset(p)} data-testid="builtin-preset-item" data-preset-id={p.action_id}
                  style={{ padding: 6, borderRadius: 4, cursor: 'pointer', background: selectedId === p.action_id ? '#e6f4ff' : '#fafafa', border: '1px solid #eee' }}>
                  {p.name} <Tag color="geekblue">内置</Tag> <Typography.Text type="secondary" style={{ fontSize: 11 }}>{p.events.length} 事件 · {p.duration_us / 10000 / 100}s</Typography.Text>
                </div>
              ))}
            </Space>
          </Card>
        </Col>
        <Col span={17}>
          <Card
            size="small"
            title={committedPreset ? `${committedPreset.name} ${committedPreset.builtin ? '（内置只读）' : ''}` : '动作模板详情'}
            extra={committedPreset && !committedPreset.builtin ? (
              <Space size={6}>
                <Button size="small" danger onClick={async () => {
                  await api.deleteActionPreset(project.id, committedPreset.action_id);
                  const r = await refresh();
                  const nextP = r.custom_items[0] ?? r.builtin_items[0] ?? null;
                  if (nextP) openPreset(nextP); else { setCommittedPreset(null); setDraft(null); setSelectedId(null); }
                  message.success('已删除自定义动作模板（已铺入场景时间轴的事件不受影响）');
                }} data-testid="delete-preset-btn">删除模板</Button>
                <Button size="small" type="primary" loading={false} onClick={() => void savePreset()} data-testid="save-preset-btn">保存模板</Button>
              </Space>
            ) : undefined}
          >
            {committedPreset && draft ? (
              <Space direction="vertical" size={8} style={{ width: '100%' }}>
                {committedPreset.builtin && (
                  <Space>
                    <Alert type="info" showIcon message="内置模板只读不可修改或删除（后端对修改/删除返回 409 BUILTIN_PRESET_READONLY）。" />
                    <Button size="small" type="primary" onClick={async () => {
                      const created = await api.createActionPreset(project.id, {
                        name: `${committedPreset.name}_自定义副本`, description: committedPreset.description,
                        duration_us: committedPreset.duration_us, events: committedPreset.events, command_id: makeCommandId(),
                      });
                      await refresh();
                      openPreset(created);
                      message.success('已复制为可编辑的自定义动作模板');
                    }} data-testid="copy-builtin-preset-btn">复制为自定义模板</Button>
                  </Space>
                )}
                {dirty && <Tag color="gold" data-testid="preset-dirty-tag">模板草稿未保存</Tag>}
                <Space wrap size={8}>
                  <Input size="small" addonBefore="名称" value={draft.name} disabled={committedPreset.builtin} style={{ width: 240 }} onChange={(e) => applyDraft({ ...draft, name: e.target.value }, 'pname')} data-testid="preset-name-input" />
                  <InputNumber size="small" addonBefore="duration_us" value={draft.duration_us} disabled={committedPreset.builtin} style={{ width: 210 }} onChange={(v) => applyDraft({ ...draft, duration_us: v ?? 1 }, 'pdur')} data-testid="preset-duration-us-input" />
                </Space>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>事件数：{draft.events.length}（事件区间必须全部落在 [0, duration_us] 内，否则后端拒绝 422 ACTION_PRESET_EVENT_OUT_OF_RANGE）</Typography.Text>
                <Space direction="vertical" size={4} style={{ width: '100%', maxHeight: 360, overflow: 'auto' }}>
                  {draft.events.map((ev: ActionPresetEvent, idx: number) => (
                    <div key={idx} style={{ display: 'flex', gap: 6, alignItems: 'center', borderBottom: '1px solid #f5f5f5', paddingBottom: 4 }}>
                      <Tag>{ev.kind}</Tag>
                      {ev.span.mode === 'microsecond' ? (
                        <>
                          <InputNumber size="small" addonBefore="起µs" value={ev.span.start_us} disabled={committedPreset.builtin} style={{ width: 145 }} onChange={(v) => {
                            const evs = draft.events.map((e, i) => i === idx ? { ...e, span: { mode: 'microsecond' as const, start_us: v ?? 0, duration_us: e.span.mode === 'microsecond' ? e.span.duration_us : 100000 } } : e);
                            applyDraft({ ...draft, events: evs }, `pe:${idx}`);
                          }} />
                          <InputNumber size="small" addonBefore="长µs" value={ev.span.duration_us} disabled={committedPreset.builtin} style={{ width: 145 }} onChange={(v) => {
                            const evs = draft.events.map((e, i) => i === idx ? { ...e, span: { mode: 'microsecond' as const, start_us: e.span.mode === 'microsecond' ? e.span.start_us : 0, duration_us: v ?? 1 } } : e);
                            applyDraft({ ...draft, events: evs }, `pd:${idx}`);
                          }} />
                        </>
                      ) : (
                        <Typography.Text style={{ fontSize: 12 }}>帧模式 [{ev.span.start_frame}, {ev.span.start_frame + ev.span.duration_frames})</Typography.Text>
                      )}
                      {!committedPreset.builtin && (
                        <Button size="small" type="link" danger onClick={() => applyDraft({ ...draft, events: draft.events.filter((_, i) => i !== idx) }, null)}>移除</Button>
                      )}
                    </div>
                  ))}
                </Space>
              </Space>
            ) : <Empty description="请选择模板" />}
          </Card>
        </Col>
      </Row>

      <Modal title="新建自定义动作模板" open={createNewOpen} onCancel={() => setCreateNewOpen(false)} onOk={async () => {
        const created = await api.createActionPreset(project.id, { name: createNewName.trim() || '新动作模板', duration_us: 1_000_000, events: [], command_id: makeCommandId() });
        setCreateNewOpen(false);
        await refresh();
        openPreset(created);
        message.success('已创建自定义动作模板');
      }}>
        <Input value={createNewName} onChange={(e) => setCreateNewName(e.target.value)} data-testid="new-preset-name-input" />
      </Modal>
    </div>
  );
}

// ==================== 3. 角色表情映射子标签 ====================

function ExpressionMapTab({ api, project, isVisible, history, onHandle, onDirtyReport }: {
  api: ApiClient; project: ProjectEntity; isVisible: boolean;
  history: HistoryScopeManager<ExpressionMapDraft>;
  onHandle: (h: SubEditorHandle | null) => void; onDirtyReport: (dirty: boolean) => void;
}) {
  const [characters, setCharacters] = useState<CharacterListItem[]>([]);
  const [character, setCharacter] = useState<CharacterDefinition | null>(null);
  const [view, setView] = useState<ExpressionMapView | null>(null);
  const [draft, setDraft] = useState<ExpressionMapDraft | null>(null);
  const [committed, setCommitted] = useState<ExpressionMapDraft | null>(null);
  const [editExpr, setEditExpr] = useState<ExpressionName>('happy');
  const [previewExpr, setPreviewExpr] = useState<ExpressionName>('happy');
  const [assets, setAssets] = useState<AssetLibraryItem[]>([]);
  const [saving, setSaving] = useState(false);
  const [switchTargetId, setSwitchTargetId] = useState<string | null>(null);
  const [conflictModal, setConflictModal] = useState<{ serverRevision: string | null; localBase: number } | null>(null);

  const draftRef = useRef<ExpressionMapDraft | null>(null);
  draftRef.current = draft;
  const charRef = useRef<CharacterDefinition | null>(null);
  charRef.current = character;
  const viewRef = useRef<ExpressionMapView | null>(null);
  viewRef.current = view;

  const dirty = Boolean(draft && committed && !expressionMapDraftEquals(draft, committed));
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => { onDirtyReport(dirty); }, [dirty, onDirtyReport]);

  const loadCharMap = useCallback(async (cid: string) => {
    const [ch, vm] = await Promise.all([api.getCharacter(project.id, cid), api.getExpressionMap(project.id, cid)]);
    setCharacter(ch);
    charRef.current = ch;
    setView(vm);
    viewRef.current = vm;
    history.clearScope(expressionMapScope(cid));
    const d = draftFromExpressionMapView(vm);
    setDraft(d);
    draftRef.current = d;
    setCommitted(structuredClone(d));
  }, [api, project.id, history]);

  useEffect(() => {
    void (async () => {
      const [cp, ap] = await Promise.all([
        api.listCharacters(project.id, { limit: 200 }),
        api.listAssets(project.id, { asset_type: 'image', limit: 200 }),
      ]);
      setCharacters(cp.items);
      setAssets(ap.items);
      if (cp.items.length > 0 && !charRef.current) await loadCharMap(cp.items[0].character_id);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id]);

  useEffect(() => {
    if (!isVisible) return;
    void (async () => {
      const [cp, ap] = await Promise.all([
        api.listCharacters(project.id, { limit: 200 }),
        api.listAssets(project.id, { asset_type: 'image', limit: 200 }),
      ]);
      setCharacters(cp.items);
      setAssets(ap.items);
      if (!charRef.current && cp.items.length > 0) await loadCharMap(cp.items[0].character_id);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isVisible]);

  const applyDraft = useCallback((next: ExpressionMapDraft, mergeKey: string | null) => {
    const cur = draftRef.current;
    const cid = charRef.current?.id;
    if (!cur || !cid) return;
    history.record(expressionMapScope(cid), cur, next, { merge_key: mergeKey, label: '编辑表情映射' });
    draftRef.current = next;
    setDraft(next);
  }, [history]);

  const saveExpressionMap = useCallback(async (): Promise<boolean> => {
    const ch = charRef.current;
    const d = draftRef.current;
    const v = viewRef.current;
    if (!ch || !d) { message.info('请先选择角色'); return false; }
    const validComps = new Set(ch.components.map((c) => c.component_id));
    const issues = validateExpressionMapDraft(d, validComps, (aid, rev) => {
      const a = assets.find((x) => x.asset_id === aid);
      return Boolean(a && rev >= 1 && rev <= a.current_revision);
    });
    if (issues.length > 0) {
      Modal.warning({ title: '表情映射草稿存在不合规覆盖行（未写库）', content: <ul>{issues.map((s, i) => <li key={i}>{s}</li>)}</ul> });
      return false;
    }
    setSaving(true);
    try {
      // 发送前按服务端 canonical 语义排序
      const expressions = [...d.expressions].sort((a, b) => (a.expression < b.expression ? -1 : 1)).map((m) => ({
        ...m, overrides: [...m.overrides].sort((a, b) => (a.component_id < b.component_id ? -1 : 1)),
      }));
      const res = await api.saveExpressionMap(project.id, ch.id, { base_revision: v?.revision ?? 0, command_id: makeCommandId(), expressions });
      viewRef.current = res;
      setView(res);
      const nd = draftFromExpressionMapView(res);
      draftRef.current = nd;
      setDraft(nd);
      setCommitted(structuredClone(nd));
      message.success(`表情映射已保存（映射 revision r${res.revision}，角色本身 revision 保持 r${ch.revision} 不变）`, 5);
      return true;
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409 && err.code === 'REVISION_CONFLICT') {
        setConflictModal({ serverRevision: err.details.find((it) => it.key === 'current_revision')?.value ?? null, localBase: viewRef.current?.revision ?? 0 });
      } else {
        Modal.error({ title: `表情映射保存失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`, content: <div data-testid="em-save-error">{err instanceof Error ? err.message : String(err)}</div> });
      }
      return false;
    } finally {
      setSaving(false);
    }
  }, [api, project.id, assets]);

  const undoCurrent = useCallback((): boolean => {
    const cid = charRef.current?.id;
    const cur = draftRef.current;
    if (!cid || !cur) return false;
    const res = history.undo(expressionMapScope(cid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    return false;
  }, [history]);

  const redoCurrent = useCallback((): boolean => {
    const cid = charRef.current?.id;
    const cur = draftRef.current;
    if (!cid || !cur) return false;
    const res = history.redo(expressionMapScope(cid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    return false;
  }, [history]);

  const handle = useMemo<SubEditorHandle>(() => ({
    save: saveExpressionMap, undo: undoCurrent, redo: redoCurrent,
    isDirty: () => dirtyRef.current,
    canUndo: () => (charRef.current ? history.canUndo(expressionMapScope(charRef.current.id)) : false),
    canRedo: () => (charRef.current ? history.canRedo(expressionMapScope(charRef.current.id)) : false),
  }), [saveExpressionMap, undoCurrent, redoCurrent, history, draft]);

  useEffect(() => {
    onHandle(isVisible ? handle : null);
    return () => onHandle(null);
  }, [isVisible, handle, onHandle]);

  const currentExprMap = draft?.expressions.find((m) => m.expression === editExpr) ?? null;
  const previewOverrides = draft?.expressions.find((m) => m.expression === previewExpr)?.overrides ?? [];
  const previewedComponents = character ? applyExpressionOverrides(character.components, previewOverrides) : [];

  return (
    <div data-testid="expressions-subtab">
      <Space direction="vertical" size={10} style={{ width: '100%' }}>
        <Space wrap size={8}>
          <span>角色：</span>
          <Select size="small" style={{ width: 220 }} value={character?.id} placeholder="选择角色" onChange={(v) => { if (dirtyRef.current) setSwitchTargetId(v); else void loadCharMap(v); }} data-testid="em-character-select"
            options={characters.map((c) => ({ value: c.character_id, label: `${c.name} (${c.lod_label})` }))} />
          <span>正在编辑表情：</span>
          <Select size="small" style={{ width: 160 }} value={editExpr} onChange={(v) => { setEditExpr(v); setPreviewExpr(v); }} options={EXPRESSION_OPTIONS.map((e) => ({ value: e, label: e }))} data-testid="em-edit-expression-select" />
          <Tag color="blue" data-testid="em-revision-tag">映射 revision: r{view?.revision ?? 0}</Tag>
          {character && <Tag data-testid="em-char-revision-tag">角色 revision: r{character.revision}（不变）</Tag>}
          {dirty ? <Tag color="gold" data-testid="em-dirty-tag">表情映射未保存</Tag> : <Tag color="green">表情映射已保存</Tag>}
        </Space>

        {!character || !draft ? (
          <Alert type="info" showIcon message="请先在「角色资产」页创建角色后再配置表情映射" />
        ) : (
          <Row gutter={12}>
            <Col span={15}>
              <Card size="small" title={`「${editExpr}」部件覆盖编辑（支持换图或位移/旋转/透明度覆盖）`} extra={
                <Space size={6}>
                  <Button size="small" onClick={undoCurrent} data-testid="em-undo-btn">撤销</Button>
                  <Button size="small" onClick={redoCurrent} data-testid="em-redo-btn">重做</Button>
                  <Button size="small" type="primary" loading={saving} onClick={() => void saveExpressionMap()} data-testid="save-expression-map-btn">保存表情映射</Button>
                </Space>
              }>
                <Space direction="vertical" size={10} style={{ width: '100%' }}>
                  {character.components.map((c) => {
                    const ov = currentExprMap?.overrides.find((o) => o.component_id === c.component_id);
                    return (
                      <Card key={c.component_id} size="small" type="inner" title={`${c.name} (${c.component_id.slice(-6)})`} extra={
                        <Button size="small" type="link" data-testid={`em-clear-override-${c.component_id}`} onClick={() => applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['asset_id', 'asset_revision', 'override_x', 'override_y', 'override_scale_x', 'override_scale_y', 'override_rotation', 'override_opacity', 'override_visible']), null)}>清除该部件覆盖</Button>
                      }>
                        <Space wrap size={6}>
                          <Select
                            size="small" style={{ width: 170 }} allowClear placeholder="覆盖换图（可选）" value={ov?.asset_id ?? undefined} data-testid={`em-asset-select-${c.component_id}`}
                            options={assets.map((a) => ({ value: a.asset_id, label: `${a.name} (最新v${a.current_revision})` }))}
                            onChange={(aid) => {
                              if (!aid) applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['asset_id', 'asset_revision']), null);
                              else {
                                const a = assets.find((x) => x.asset_id === aid)!;
                                applyDraft(upsertExpressionOverrideInDraft(draft, editExpr, c.component_id, { asset_id: aid, asset_revision: a.current_revision }), null);
                              }
                            }}
                          />
                          <InputNumber size="small" addonBefore="版本v" value={ov?.asset_revision ?? null} style={{ width: 115 }} placeholder="版本" data-testid={`em-asset-rev-${c.component_id}`}
                            onChange={(rev) => {
                              if (rev == null) applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['asset_revision']), null);
                              else applyDraft(upsertExpressionOverrideInDraft(draft, editExpr, c.component_id, { asset_revision: rev }), null);
                            }} />
                          <NullableNumInput label="x" value={ov?.override_x} testId={`em-override-x-${c.component_id}`} onChange={(v) => {
                            if (v === null) applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['override_x']), null);
                            else applyDraft(upsertExpressionOverrideInDraft(draft, editExpr, c.component_id, { override_x: v }), `ex:${c.component_id}`);
                          }} />
                          <NullableNumInput label="y" value={ov?.override_y} onChange={(v) => {
                            if (v === null) applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['override_y']), null);
                            else applyDraft(upsertExpressionOverrideInDraft(draft, editExpr, c.component_id, { override_y: v }), `ey:${c.component_id}`);
                          }} />
                          <NullableNumInput label="旋转°" value={ov?.override_rotation} testId={`em-override-rot-${c.component_id}`} onChange={(v) => {
                            if (v === null) applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['override_rotation']), null);
                            else applyDraft(upsertExpressionOverrideInDraft(draft, editExpr, c.component_id, { override_rotation: v }), `erot:${c.component_id}`);
                          }} />
                          <NullableNumInput label="透明度" value={ov?.override_opacity} step={0.1} testId={`em-override-opacity-${c.component_id}`} onChange={(v) => {
                            if (v === null) applyDraft(removeExpressionOverrideKeysInDraft(draft, editExpr, c.component_id, ['override_opacity']), null);
                            else applyDraft(upsertExpressionOverrideInDraft(draft, editExpr, c.component_id, { override_opacity: v }), `eop:${c.component_id}`);
                          }} />
                        </Space>
                      </Card>
                    );
                  })}
                </Space>
              </Card>
            </Col>
            <Col span={9}>
              <Card
                size="small"
                title="表情覆盖实时画布预览"
                extra={
                  <Space size={4}>
                    <span style={{ fontSize: 12 }}>预览表情：</span>
                    <Select size="small" style={{ width: 130 }} value={previewExpr} onChange={setPreviewExpr} options={EXPRESSION_OPTIONS.map((e) => ({ value: e, label: e }))} data-testid="em-preview-expression-select" />
                  </Space>
                }
              >
                {(() => {
                  const synNode = {
                    node_id: 'sno_eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee', node_kind: 'character_instance' as const, name: '预览实例', parent_node_id: null,
                    asset_id: null, asset_revision: null, character_id: character.id, base_expression: previewExpr,
                    geometry: { base_width: 100, base_height: 100 },
                    transform: { x: 240, y: 180, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
                    layer: { layer_order: 0, visible: true, locked: false }, opacity: 1,
                  };
                  return (
                    <ScenePreviewKonva
                      api={api} projectId={project.id} sceneId="em_preview" width={480} height={360}
                      bgColor={{ r: 0.96, g: 0.97, b: 0.99, a: 1 }} camera={{ x: 0, y: 0, zoom: 1, rotation_deg: 0 }}
                      nodes={[synNode]} charactersById={{ [character.id]: character }} expressionMapsByChar={{ [character.id]: draft.expressions }}
                      timelineEvents={[]} media={project.settings} previewTimeUs={0} useTimelinePreview={false} interactive={false}
                      stageWidth={430} stageHeight={330}
                    />
                  );
                })()}
                <div data-testid="em-preview-summary" data-preview-expr={previewExpr} style={{ fontSize: 11, marginTop: 6 }}>
                  {previewedComponents.map((pc) => (
                    <div key={pc.component_id} data-testid="em-preview-comp" data-comp-id={pc.component_id} data-asset-id={pc.asset_id} data-asset-rev={pc.asset_revision} data-rot={round4(pc.transform.rotation)} data-x={round4(pc.transform.x)}>
                      {pc.name}: v{pc.asset_revision}, rot={round4(pc.transform.rotation)}°, x={round4(pc.transform.x)}
                    </div>
                  ))}
                </div>
              </Card>
            </Col>
          </Row>
        )}
      </Space>

      <Modal
        title="角色表情映射草稿未保存，切换角色前请选择"
        open={switchTargetId !== null}
        onCancel={() => setSwitchTargetId(null)}
        footer={[
          <Button key="c" onClick={() => setSwitchTargetId(null)} data-testid="em-switch-cancel-btn">取消</Button>,
          <Button key="d" danger data-testid="em-switch-discard-btn" onClick={async () => { const t = switchTargetId; setSwitchTargetId(null); if (t) await loadCharMap(t); }}>放弃更改并继续</Button>,
          <Button key="s" type="primary" data-testid="em-switch-save-btn" onClick={async () => { const ok = await saveExpressionMap(); const t = switchTargetId; setSwitchTargetId(null); if (ok && t) await loadCharMap(t); }}>保存并继续</Button>,
        ]}
      >
        <Alert type="warning" showIcon message="当前表情映射本地草稿尚未写入 SQLite。" />
      </Modal>

      <Modal
        title="表情映射保存冲突（409 REVISION_CONFLICT）"
        open={conflictModal !== null}
        onCancel={() => setConflictModal(null)}
        footer={[
          <Button key="k" onClick={() => setConflictModal(null)} data-testid="em-conflict-keep-btn">取消（保留本地草稿）</Button>,
          <Button key="l" type="primary" onClick={async () => { const cid = charRef.current?.id; setConflictModal(null); if (cid) await loadCharMap(cid); }} data-testid="em-conflict-reload-btn">加载服务端最新版本（丢弃本地修改）</Button>,
        ]}
      >
        <Alert type="error" showIcon message={`服务端当前 revision：${conflictModal?.serverRevision ?? '未知'}；本地 base_revision：${conflictModal?.localBase ?? 0}`} />
      </Modal>
    </div>
  );
}

// ==================== 主页面（统一 MotionEditorHandle 路由） ====================

interface MotionExpressionPageProps {
  api: ApiClient;
  project: ProjectEntity | null;
  isActive: boolean;
  timelineHistory: HistoryScopeManager<SceneTimelineDraft>;
  presetHistory: HistoryScopeManager<ActionPresetDraft>;
  emHistory: HistoryScopeManager<ExpressionMapDraft>;
  subtitleHistory: HistoryScopeManager<SubtitleTrackDraft>;
  onRegisterActiveEditor: (h: MotionEditorHandle | null) => void;
  onDirtyChange: (dirty: boolean) => void;
  onOpenScenes: () => void;
}

export default function MotionExpressionPage(props: MotionExpressionPageProps) {
  const { project, isActive, onRegisterActiveEditor, onDirtyChange } = props;
  const [tabKey, setTabKey] = useState<'timeline' | 'presets' | 'expressions' | 'subtitles' | 'audio'>('timeline');
  const [projectFonts, setProjectFonts] = useState<ProjectFontItem[]>([]);
  useEffect(() => {
    if (!project) { setProjectFonts([]); return; }
    let cancelled = false;
    props.api.listProjectFonts(project.id, { limit: 200 }).then((p) => { if (!cancelled) setProjectFonts(p.items); }).catch(() => { if (!cancelled) setProjectFonts([]); });
    return () => { cancelled = true; };
  }, [props.api, project]);
  const tabKeyRef = useRef(tabKey);
  tabKeyRef.current = tabKey;
  const handlesRef = useRef<Record<string, SubEditorHandle | null>>({});
  const [dirtyMap, setDirtyMap] = useState<Record<string, boolean>>({});

  const setDirtyFor = useCallback((key: string, d: boolean) => {
    setDirtyMap((prev) => (prev[key] === d ? prev : { ...prev, [key]: d }));
  }, []);

  const anyDirty = Boolean(dirtyMap.timeline || dirtyMap.presets || dirtyMap.expressions || dirtyMap.subtitles || dirtyMap.audio);
  useEffect(() => { onDirtyChange(anyDirty); }, [anyDirty, onDirtyChange]);

  const masterHandle = useMemo<MotionEditorHandle>(() => ({
    save: async () => {
      const h = handlesRef.current[tabKeyRef.current];
      return h ? h.save() : false;
    },
    undo: () => {
      const h = handlesRef.current[tabKeyRef.current];
      return h ? h.undo() : false;
    },
    redo: () => {
      const h = handlesRef.current[tabKeyRef.current];
      return h ? h.redo() : false;
    },
    isDirty: () => Boolean(handlesRef.current[tabKeyRef.current]?.isDirty()),
    canUndo: () => Boolean(handlesRef.current[tabKeyRef.current]?.canUndo()),
    canRedo: () => Boolean(handlesRef.current[tabKeyRef.current]?.canRedo()),
  }), [tabKey]);

  useEffect(() => {
    onRegisterActiveEditor(isActive ? masterHandle : null);
    return () => onRegisterActiveEditor(null);
  }, [isActive, masterHandle, onRegisterActiveEditor]);

  return (
    <div data-testid="motion-expression-page">
      <Tabs
        activeKey={tabKey}
        onChange={(k) => setTabKey(k as 'timeline' | 'presets' | 'expressions' | 'subtitles' | 'audio')}
        items={[
          { key: 'timeline', label: '场景时间轴' },
          { key: 'presets', label: '动作模板库' },
          { key: 'expressions', label: '角色表情映射' },
          { key: 'subtitles', label: '字幕轨' },
          { key: 'audio', label: '音频轨' },
        ]}
      />
      <div style={{ display: tabKey === 'timeline' ? 'block' : 'none' }} data-testid="tab-pane-timeline">
        {project && (
          <TimelineTab
            api={props.api} project={project} isActive={isActive} isVisible={tabKey === 'timeline'} projectFonts={projectFonts}
            history={props.timelineHistory}
            onHandle={(h) => { handlesRef.current.timeline = h; }}
            onDirtyReport={(d) => setDirtyFor('timeline', d)}
            onOpenScenes={props.onOpenScenes}
          />
        )}
      </div>
      <div style={{ display: tabKey === 'presets' ? 'block' : 'none' }} data-testid="tab-pane-presets">
        {project && (
          <PresetsTab
            api={props.api} project={project} isVisible={tabKey === 'presets'}
            history={props.presetHistory}
            onHandle={(h) => { handlesRef.current.presets = h; }}
            onDirtyReport={(d) => setDirtyFor('presets', d)}
          />
        )}
      </div>
      <div style={{ display: tabKey === 'subtitles' ? 'block' : 'none' }} data-testid="tab-pane-subtitles">
        {project && (
          <SubtitleTrackTab
            api={props.api} project={project} isActive={isActive} isVisible={tabKey === 'subtitles'}
            history={props.subtitleHistory}
            onHandle={(h) => { handlesRef.current.subtitles = h; }}
            onDirtyReport={(d) => setDirtyFor('subtitles', d)}
            onOpenScenes={props.onOpenScenes}
          />
        )}
      </div>
      <div style={{ display: tabKey === 'expressions' ? 'block' : 'none' }} data-testid="tab-pane-expressions">
        {project && (
          <ExpressionMapTab
            api={props.api} project={project} isVisible={tabKey === 'expressions'}
            history={props.emHistory}
            onHandle={(h) => { handlesRef.current.expressions = h; }}
            onDirtyReport={(d) => setDirtyFor('expressions', d)}
          />
        )}
      </div>
      <div style={{ display: tabKey === 'audio' ? 'block' : 'none' }} data-testid="tab-pane-audio">
        {project && (
          <AudioTrackTab
            api={props.api} project={project} isVisible={tabKey === 'audio'} projectFonts={projectFonts}
            onHandle={(h) => { handlesRef.current.audio = h; }}
            onDirtyReport={(d) => setDirtyFor('audio', d)}
            onOpenScenes={props.onOpenScenes}
          />
        )}
      </div>
    </div>
  );
}
