import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Button, Card, Col, Input, InputNumber, Modal, Row, Select, Space, Switch, Tag, Typography, message,
} from 'antd';
import { SaveOutlined } from '@ant-design/icons';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  ProjectEntity, ProjectFontItem, SceneDefinition, SceneListItem, SubtitleTrackView, TextPreflightReport,
} from '../../api/types.ts';
import { frameIndexFromUsExplicit, frameTimeUsExact } from '../../core/timebase.ts';
import type { HistoryScopeManager } from '../../editor/scopeHistory.ts';
import { subtitleTrackScope } from '../../editor/scopeHistory.ts';
import {
  addCueToDraft, appendSrtItemsToDraft, buildNewCue, draftFromSubtitleView, findSubtitleOverlapsLocal,
  msToUsExact, patchCueInDraft, removeCueFromDraft, subtitleDraftEquals, usToMsRounded, type SubtitleTrackDraft,
} from '../text/subtitleDraftModel.ts';
import { createTextSceneNode } from '../text/textPreviewModel.ts';
import type { EvalTimelineEvent } from './sceneEvalModel.ts';
import ScenePreviewKonva from '../scene/ScenePreviewKonva.tsx';

interface SubTabHandle {
  save: () => Promise<boolean>;
  undo: () => boolean;
  redo: () => boolean;
  isDirty: () => boolean;
  canUndo: () => boolean;
  canRedo: () => boolean;
}

interface Props {
  api: ApiClient;
  project: ProjectEntity;
  isActive: boolean;
  isVisible: boolean;
  history: HistoryScopeManager<SubtitleTrackDraft>;
  onHandle: (h: SubTabHandle | null) => void;
  onDirtyReport: (dirty: boolean) => void;
  onOpenScenes: () => void;
}

function makeCommandId(): string {
  const bytes = new Uint8Array(12);
  globalThis.crypto.getRandomValues(bytes);
  return 'cmd_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function extractConflictCueIds(details: Array<{ key: string; value: string }>, message: string): string[] {
  const raw = `${JSON.stringify(details)} ${message}`;
  const ids = Array.from(new Set(raw.match(/scu_[0-9a-f]{32}/g) ?? []));
  return ids;
}

export default function SubtitleTrackTab(props: Props) {
  const { api, project, isActive, isVisible, history, onHandle, onDirtyReport, onOpenScenes } = props;
  const fpsNum = project.settings.fps_num;
  const fpsDen = project.settings.fps_den;

  const [scenes, setScenes] = useState<SceneListItem[]>([]);
  const [scene, setScene] = useState<SceneDefinition | null>(null);
  const [view, setView] = useState<SubtitleTrackView | null>(null);
  const [draft, setDraft] = useState<SubtitleTrackDraft | null>(null);
  const [committed, setCommitted] = useState<SubtitleTrackDraft | null>(null);
  const [selectedCueId, setSelectedCueId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [projectFonts, setProjectFonts] = useState<ProjectFontItem[]>([]);
  const [timelineEvents, setTimelineEvents] = useState<EvalTimelineEvent[]>([]);
  const [tlRevision, setTlRevision] = useState<number | null>(null);
  const charactersById = useMemo(() => ({} as Record<string, import('../../api/types.ts').CharacterDefinition>), []);

  const [bindTextNodeId, setBindTextNodeId] = useState<string>('');
  const [newCueContent, setNewCueContent] = useState('新字幕内容');
  const [newStartMs, setNewStartMs] = useState(0);
  const [newDurMs, setNewDurMs] = useState(2000);
  const [creatingSubNode, setCreatingSubNode] = useState(false);

  const [previewTimeUs, setPreviewTimeUs] = useState(0);
  const previewTimeUsRef = useRef(0);
  previewTimeUsRef.current = previewTimeUs;
  const [playing, setPlaying] = useState(false);

  const [anchorRows, setAnchorRows] = useState<Array<{ clip_id: string; start_us: number }>>([]);
  const anchorMap = useMemo(() => {
    const out: Record<string, number> = {};
    for (const r of anchorRows) if (r.clip_id.trim()) out[r.clip_id.trim()] = Math.trunc(r.start_us);
    return out;
  }, [anchorRows]);
  const [sceneAudioClips, setSceneAudioClips] = useState<import('../../api/types.ts').AudioClipView[]>([]);
  const effectiveAnchorMap = useMemo(() => {
    const out: Record<string, number> = {};
    for (const ac of sceneAudioClips) out[ac.clip_instance_id] = Math.round(ac.start_us);
    for (const [k, v] of Object.entries(anchorMap)) out[k] = v;
    return out;
  }, [sceneAudioClips, anchorMap]);

  const anchorOffsetItems = useMemo(
    () => Object.entries(anchorMap).map(([audio_clip_instance_id, start_us]) => ({ audio_clip_instance_id, start_us })),
    [anchorMap],
  );

  const [conflictModal, setConflictModal] = useState<{ serverRevision: string | null; localBase: number } | null>(null);
  const [overlapModal, setOverlapModal] = useState<{ message: string; cueIds: string[]; rawDetails: string } | null>(null);
  const [preflightModal, setPreflightModal] = useState<TextPreflightReport | null>(null);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const [shiftOpen, setShiftOpen] = useState(false);
  const [shiftDeltaUs, setShiftDeltaUs] = useState(1_000_000);
  const [shiftScopeNode, setShiftScopeNode] = useState<string>('');
  const [shiftSyncTl, setShiftSyncTl] = useState(true);
  const [shiftBusy, setShiftBusy] = useState(false);
  const [shiftResultText, setShiftResultText] = useState<string>('');

  const [switchTargetId, setSwitchTargetId] = useState<string | null>(null);
  const [switchBusy, setSwitchBusy] = useState(false);

  const draftRef = useRef<SubtitleTrackDraft | null>(null);
  draftRef.current = draft;
  const viewRef = useRef<SubtitleTrackView | null>(null);
  viewRef.current = view;
  const sceneRef = useRef<SceneDefinition | null>(null);
  sceneRef.current = scene;

  const dirty = Boolean(draft && committed && !subtitleDraftEquals(draft, committed));
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => { onDirtyReport(dirty); }, [dirty, onDirtyReport]);

  const subtitleNodes = useMemo(
    () => (scene?.nodes ?? []).filter((n) => n.node_kind === 'text' && n.text?.text_kind === 'subtitle'),
    [scene],
  );

  const loadSceneAndTrack = useCallback(async (sid: string, clearScopeHistory: boolean) => {
    const [defn, track] = await Promise.all([
      api.getScene(project.id, sid),
      api.getSubtitleTrack(project.id, sid),
    ]);
    setScene(defn);
    sceneRef.current = defn;
    setView(track);
    viewRef.current = track;
    const d = draftFromSubtitleView(track);
    setCommitted(structuredClone(d));
    setDraft(d);
    draftRef.current = d;
    if (clearScopeHistory) history.clearScope(subtitleTrackScope(sid));
    setSnapshotFailed(false);
    setPlaying(false);
    setPreviewTimeUs(0);

    const subN = defn.nodes.filter((n) => n.node_kind === 'text' && n.text?.text_kind === 'subtitle');
    setBindTextNodeId((cur) => (cur && subN.some((n) => n.node_id === cur) ? cur : (subN[0]?.node_id ?? '')));
    setSelectedCueId(track.cues[0]?.cue_id ?? null);

    try {
      const at = await api.getAudioTrack(project.id, sid);
      setSceneAudioClips(at.clips);
    } catch {
      setSceneAudioClips([]);
    }
    try {
      const tl = await api.getSceneTimeline(project.id, sid);
      setTimelineEvents(tl.events as unknown as EvalTimelineEvent[]);
      setTlRevision(tl.revision);
    } catch {
      setTimelineEvents([]);
      setTlRevision(null);
    }
    try {
      const fp = await api.listProjectFonts(project.id, { limit: 200 });
      setProjectFonts(fp.items);
    } catch { setProjectFonts([]); }
  }, [api, project.id, history]);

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

  useEffect(() => {
    void (async () => {
      const items = await refreshScenes();
      if (items.length > 0 && !sceneRef.current) await loadSceneAndTrack(items[0].scene_id, true);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id]);

  useEffect(() => {
    if (!isVisible) { setPlaying(false); return; }
    void refreshScenes();
    void (async () => {
      try {
        const fp = await api.listProjectFonts(project.id, { limit: 200 });
        setProjectFonts(fp.items);
      } catch { /* 忽略字体列表刷新失败 */ }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isVisible, project.id]);

  useEffect(() => { if (!isActive) setPlaying(false); }, [isActive]);

  // 播放时钟（rAF 单调时间增量只写预览 state，不改草稿）
  useEffect(() => {
    if (!playing || !isActive || !isVisible) return;
    const startPerf = performance.now();
    const baseUs = previewTimeUsRef.current;
    let raf = 0;
    const loop = () => {
      const maxCueEnd = Math.max(3_000_000, ...(draftRef.current?.cues ?? []).map((c) => (c.span.mode === 'microsecond' ? c.span.start_us + c.span.duration_us : 3_000_000)));
      const nextUs = Math.round(baseUs + (performance.now() - startPerf) * 1000);
      if (nextUs >= maxCueEnd) { setPreviewTimeUs(maxCueEnd); setPlaying(false); return; }
      setPreviewTimeUs(nextUs);
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [playing, isActive, isVisible]);

  const applyDraft = useCallback((next: SubtitleTrackDraft, mergeKey: string | null, label: string) => {
    const cur = draftRef.current;
    const sid = sceneRef.current?.id;
    if (!cur || !sid) return;
    history.record(subtitleTrackScope(sid), cur, next, { merge_key: mergeKey, label });
    draftRef.current = next;
    setDraft(next);
  }, [history]);

  const undoCurrent = useCallback((): boolean => {
    const sid = sceneRef.current?.id;
    const cur = draftRef.current;
    if (!sid || !cur) return false;
    const res = history.undo(subtitleTrackScope(sid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    message.info('字幕轨草稿无可撤销操作', 2);
    return false;
  }, [history]);

  const redoCurrent = useCallback((): boolean => {
    const sid = sceneRef.current?.id;
    const cur = draftRef.current;
    if (!sid || !cur) return false;
    const res = history.redo(subtitleTrackScope(sid), cur);
    if (res.applied) { draftRef.current = res.state; setDraft(res.state); return true; }
    message.info('字幕轨草稿无可重做操作', 2);
    return false;
  }, [history]);

  const saveTrack = useCallback(async (): Promise<boolean> => {
    const sid = sceneRef.current?.id;
    const d = draftRef.current;
    const v = viewRef.current;
    if (!sid || !d) { message.info('请先选择场景与字幕节点'); return false; }
    setSaving(true);
    try {
      const res = await api.saveSubtitleTrack(project.id, sid, {
        base_revision: v?.revision ?? 0,
        command_id: makeCommandId(),
        cues: d.cues.map((c) => ({ ...c, scene_id: sid })),
        audio_anchor_starts_us: anchorOffsetItems,
      });
      const tr = res.track;
      setView(tr); viewRef.current = tr;
      const nd = draftFromSubtitleView(tr);
      setCommitted(structuredClone(nd)); setDraft(nd); draftRef.current = nd;
      setSnapshotFailed(!res.snapshot_synced);
      const softCount = res.warnings.filter((w) => w.code === 'SUBTITLE_OVERLAP_WARNING').length;
      message.success(`字幕轨已保存（字幕 revision r${res.revision}，快照${res.snapshot_synced ? '已同步' : '导出失败可重试'}）${softCount > 0 ? `；含 ${softCount} 条软重叠提示（不阻断）` : ''}，场景 revision 不变`, 5);
      return true;
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409 && err.code === 'REVISION_CONFLICT') {
        setConflictModal({
          serverRevision: err.details.find((it) => it.key === 'current_revision')?.value ?? null,
          localBase: v?.revision ?? 0,
        });
      } else if (err instanceof ApiClientError && err.code === 'SUBTITLE_OVERLAP_CONFLICT') {
        setOverlapModal({
          message: err.message,
          cueIds: extractConflictCueIds(err.details, err.message),
          rawDetails: JSON.stringify(err.details),
        });
      } else {
        Modal.error({
          title: `字幕轨保存被拒绝${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
          content: <div data-testid="subtitle-save-error-text">{err instanceof Error ? err.message : String(err)}</div>,
        });
      }
      return false;
    } finally {
      setSaving(false);
    }
  }, [api, project.id, anchorOffsetItems]);

  const subHandle = useMemo<SubTabHandle>(() => ({
    save: saveTrack,
    undo: undoCurrent,
    redo: redoCurrent,
    isDirty: () => dirtyRef.current,
    canUndo: () => (sceneRef.current ? history.canUndo(subtitleTrackScope(sceneRef.current.id)) : false),
    canRedo: () => (sceneRef.current ? history.canRedo(subtitleTrackScope(sceneRef.current.id)) : false),
  }), [saveTrack, undoCurrent, redoCurrent, history, draft]);

  useEffect(() => {
    onHandle(isVisible ? subHandle : null);
    return () => onHandle(null);
  }, [isVisible, subHandle, onHandle]);

  const overlapLocal = useMemo(
    () => findSubtitleOverlapsLocal(draft?.cues ?? [], fpsNum, fpsDen, effectiveAnchorMap),
    [draft?.cues, fpsNum, fpsDen, effectiveAnchorMap],
  );

  const createDefaultSubtitleNode = async () => {
    const sid = sceneRef.current?.id;
    if (!sid || !scene) return;
    if (projectFonts.length === 0) {
      message.error('项目尚无已登记字体，请先在「项目主页 → 字体管理」导入或登记字体');
      return;
    }
    setCreatingSubNode(true);
    try {
      const fresh = await api.getScene(project.id, sid);
      const pf = projectFonts.find((f) => f.is_default) ?? projectFonts[0];
      const node = createTextSceneNode({
        nodeId: 'sno_' + Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join(''),
        name: `底部字幕_${fresh.nodes.filter((n) => n.node_kind === 'text').length + 1}`,
        textKind: 'subtitle',
        content: '底部字幕（字幕轨未激活时默认文本）',
        font: { font_id: pf.font_id, source_type: pf.source_type },
        baseWidth: Math.round(fresh.width * 0.7),
        baseHeight: 120,
        x: fresh.camera?.x ?? 0,
        y: (fresh.camera?.y ?? 0) + Math.round(fresh.height * 0.32),
        layerOrder: Math.max(0, ...fresh.nodes.map((n) => n.layer.layer_order)) + 1,
        fontSizePx: 40,
      });
      const res = await api.saveScene(project.id, sid, {
        base_revision: fresh.revision,
        command_id: makeCommandId(),
        name: fresh.name,
        description: fresh.description,
        width: fresh.width,
        height: fresh.height,
        background_color: fresh.background_color,
        camera: fresh.camera,
        nodes: [...fresh.nodes, node],
      });
      setScene(res.scene);
      sceneRef.current = res.scene;
      setBindTextNodeId(node.node_id);
      message.success(`已创建底部字幕节点并保存场景（场景 revision +1：r${fresh.revision} → r${res.revision}），可开始添加字幕句`, 5);
    } catch (err) {
      Modal.error({ title: '创建字幕节点失败', content: err instanceof Error ? err.message : String(err) });
    } finally {
      setCreatingSubNode(false);
    }
  };

  const runPreflight = async () => {
    if (!scene) return;
    setPreflightLoading(true);
    try {
      const freshScene = await api.getScene(project.id, scene.id);
      const report = await api.runTextPreflight(project.id, scene.id, {
        scene: freshScene,
        subtitle_cues: draft?.cues ?? null,
        audio_anchor_starts_us: anchorOffsetItems,
      });
      setPreflightModal(report);
    } catch (err) {
      Modal.error({ title: '导出前预检请求失败', content: err instanceof Error ? err.message : String(err) });
    } finally {
      setPreflightLoading(false);
    }
  };

  const stepFrame = (delta: -1 | 1) => {
    setPlaying(false);
    const curFrame = frameIndexFromUsExplicit(previewTimeUsRef.current, fpsNum, fpsDen, 'half_even');
    const r = frameTimeUsExact(Math.max(0, curFrame + delta), fpsNum, fpsDen);
    setPreviewTimeUs(Number((r.n * 2n + r.d) / (2n * r.d)));
  };

  const doShift = async () => {
    if (!scene || !view) return;
    if (dirtyRef.current) {
      message.warning('字幕草稿存在未保存修改，请先保存字幕轨或放弃本地修改后再执行服务端联动平移');
      return;
    }
    if (shiftDeltaUs === 0) { message.warning('delta_us 不能为 0'); return; }
    setShiftBusy(true);
    try {
      const res = await api.shiftSubtitleTrack(project.id, scene.id, {
        base_revision: view.revision,
        timeline_base_revision: shiftSyncTl ? (tlRevision ?? undefined) : null,
        text_node_id: shiftScopeNode || null,
        delta_us: Math.trunc(shiftDeltaUs),
        sync_timeline_events: shiftSyncTl,
        command_id: makeCommandId(),
      });
      await loadSceneAndTrack(scene.id, true);
      const txt = `平移成功：移动字幕 ${res.shifted_cue_count} 条、时间轴文字事件 ${res.shifted_event_count} 个；字幕 revision → r${res.track_revision}，时间轴 revision ${res.timeline_revision ? `→ r${res.timeline_revision}` : '未变动'}`;
      setShiftResultText(txt);
      message.success(txt, 6);
    } catch (err) {
      Modal.error({
        title: `字幕平移失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
        content: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setShiftBusy(false);
    }
  };

  const handleSrtFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !draft || !scene) return;
    if (!bindTextNodeId) { message.warning('请先选择或创建字幕节点，再导入 SRT'); return; }
    try {
      const text = await file.text();
      const parsed = await api.parseSubtitleSrt(project.id, scene.id, text);
      const res = appendSrtItemsToDraft(draftRef.current!, parsed.items, scene.id, bindTextNodeId);
      applyDraft(res.next, null, `SRT 导入 ${res.addedCount} 条字幕`);
      setSelectedCueId(res.cueIds[0] ?? null);
      message.success(`已解析 SRT「${file.name}」${res.addedCount} 句并加入本地字幕草稿（字幕 DB revision 未变，点击「保存字幕轨」后生效）`, 5);
    } catch (err) {
      Modal.error({ title: 'SRT 导入解析失败', content: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleSrtExport = async () => {
    if (!scene) return;
    try {
      const { text, filename } = await api.exportSubtitleTrackSrt(project.id, scene.id, { audio_anchor_starts_us: anchorOffsetItems });
      const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename || `${scene.id}.srt`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
      message.success(`已触发浏览器下载 ${a.download}（仅导出已保存的启用字幕句，共 ${text.length} 字符）`, 4);
    } catch (err) {
      Modal.error({ title: 'SRT 导出失败', content: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <div data-testid="subtitles-subtab">
      {!scene ? (
        <Alert
          type="info" showIcon message="当前项目还没有场景"
          description={<Space direction="vertical"><span>字幕轨挂在场景之下。请先在「场景资产」页创建并保存场景。</span><Button onClick={onOpenScenes} data-testid="subtitle-goto-scenes-btn">前往场景资产</Button></Space>}
        />
      ) : (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Space wrap size={8}>
            <span>场景：</span>
            <Select
              size="small" style={{ width: 220 }} value={scene.id} data-testid="subtitle-scene-select"
              options={scenes.map((s) => ({ value: s.scene_id, label: `${s.name} (r${s.revision})` }))}
              onChange={(v) => { if (dirtyRef.current) setSwitchTargetId(v); else void loadSceneAndTrack(v, true); }}
            />
            <Tag color="blue" data-testid="subtitle-revision-tag">字幕 revision: r{view?.revision ?? 0}</Tag>
            {dirty
              ? <Tag color="gold" data-testid="subtitle-dirty-tag">字幕草稿未保存</Tag>
              : <Tag color="green" data-testid="subtitle-saved-tag">字幕草稿已保存</Tag>}
            <Tag>场景 revision: r{scene.revision}（独立不变）</Tag>
            <Tag>时间轴 revision: {tlRevision !== null ? `r${tlRevision}` : '-'}</Tag>
            {snapshotFailed && (
              <Tag color="red" data-testid="subtitle-snapshot-failed-tag">
                字幕快照未同步 <Button size="small" type="link" onClick={async () => { await api.retrySubtitleSnapshot(project.id, scene.id); setSnapshotFailed(false); }} data-testid="retry-subtitle-snapshot-btn">重试快照</Button>
              </Tag>
            )}
            <Button size="small" onClick={() => void loadSceneAndTrack(scene.id, true)} data-testid="reload-subtitles-btn">重载服务端字幕</Button>
          </Space>

          {subtitleNodes.length === 0 ? (
            <Alert
              type="warning" showIcon data-testid="no-subtitle-node-alert"
              message="当前场景尚无 text_kind='subtitle' 的字幕文字节点"
              description={
                <Space direction="vertical" size={6}>
                  <span>字幕句必须绑定到一个字幕类型文字节点。点击下方按钮将由后端创建默认白字黑描边底部字幕节点并保存场景（场景 revision +1）。</span>
                  <Space>
                    <Button type="primary" loading={creatingSubNode} data-testid="create-default-subtitle-node-btn" onClick={() => void createDefaultSubtitleNode()}>创建默认字幕节点（将保存场景并升 revision）</Button>
                    <Button onClick={onOpenScenes}>去场景页自行创建字幕节点</Button>
                  </Space>
                </Space>
              }
            />
          ) : (
            <Space wrap size={8}>
              <span>绑定字幕节点（新建/导入 SRT 归属）：</span>
              <Select
                size="small" style={{ width: 260 }} value={bindTextNodeId || undefined} data-testid="subtitle-node-select"
                onChange={setBindTextNodeId}
                options={subtitleNodes.map((n) => ({ value: n.node_id, label: `${n.name} (${n.node_id.slice(0, 12)}…)` }))}
              />
              <Button size="small" loading={creatingSubNode} onClick={() => void createDefaultSubtitleNode()} data-testid="add-more-subtitle-node-btn">再建一个字幕节点（场景 r+1）</Button>
            </Space>
          )}

          <Row gutter={12}>
            <Col span={15}>
              <Card
                size="small"
                title="字幕句列表（本地草稿，保存时走字幕轨独立乐观锁）"
                extra={
                  <Space wrap size={4}>
                    <Button size="small" onClick={undoCurrent} disabled={!history.canUndo(subtitleTrackScope(scene.id))} data-testid="subtitle-undo-btn">撤销</Button>
                    <Button size="small" onClick={redoCurrent} disabled={!history.canRedo(subtitleTrackScope(scene.id))} data-testid="subtitle-redo-btn">重做</Button>
                    <Button type="primary" size="small" icon={<SaveOutlined />} loading={saving} onClick={() => void saveTrack()} data-testid="save-subtitle-btn">保存字幕轨</Button>
                  </Space>
                }
              >
                <Space direction="vertical" size={8} style={{ width: '100%' }}>
                  <Space wrap size={4} style={{ background: '#fafafa', padding: 8, borderRadius: 6 }}>
                    <Input size="small" style={{ width: 200 }} value={newCueContent} onChange={(e) => setNewCueContent(e.target.value)} data-testid="new-cue-content-input" placeholder="字幕内容" />
                    <InputNumber size="small" addonBefore="起ms" step={100} value={newStartMs} onChange={(v) => setNewStartMs(v ?? 0)} style={{ width: 135 }} data-testid="new-cue-start-ms" />
                    <InputNumber size="small" addonBefore="长ms" min={1} step={100} value={newDurMs} onChange={(v) => setNewDurMs(v ?? 2000)} style={{ width: 130 }} data-testid="new-cue-duration-ms" />
                    <Button size="small" type="primary" ghost onClick={() => {
                      const targetNode = bindTextNodeId || subtitleNodes[0]?.node_id;
                      if (!targetNode) { message.warning('请先创建或选择字幕节点'); return; }
                      if (!newCueContent.trim()) { message.warning('字幕内容不能为空'); return; }
                      const cue = buildNewCue({
                        sceneId: scene.id, textNodeId: targetNode, content: newCueContent.trim(),
                        startUs: msToUsExact(newStartMs), durationUs: msToUsExact(newDurMs),
                      });
                      const res = addCueToDraft(draft ?? { cues: [] }, cue);
                      applyDraft(res.next, null, '添加字幕句');
                      setSelectedCueId(res.cueId);
                    }} data-testid="add-subtitle-cue-btn">添加字幕句</Button>
                  </Space>

                  {overlapLocal.hard.length > 0 && (
                    <Alert
                      type="warning" showIcon data-testid="subtitle-local-overlap-alert"
                      message={`本地检测到 ${overlapLocal.hard.length} 组硬重叠（点击保存将由后端返回 409 SUBTITLE_OVERLAP_CONFLICT）：涉及 ${overlapLocal.hardCueIds.join(', ')}`}
                    />
                  )}
                  {overlapLocal.soft.length > 0 && (
                    <Alert type="info" showIcon data-testid="subtitle-soft-overlap-alert" message={`双方均开启允许重叠的软重叠 ${overlapLocal.soft.length} 组（保存时返回 SUBTITLE_OVERLAP_WARNING 警告，不阻断）`} />
                  )}

                  <div style={{ maxHeight: 320, overflowY: 'auto', width: '100%' }} data-testid="subtitle-cue-list" data-cue-count={draft?.cues.length ?? 0}>
                    <Space direction="vertical" size={6} style={{ width: '100%' }}>
                      {(draft?.cues ?? []).map((c) => (
                        <div
                          key={c.cue_id}
                          data-testid="subtitle-cue-row"
                          data-cue-id={c.cue_id}
                          onClick={() => setSelectedCueId(c.cue_id)}
                          style={{
                            padding: 6, borderRadius: 6, background: selectedCueId === c.cue_id ? '#e6f4ff' : '#fafafa',
                            border: `1px solid ${overlapLocal.hardCueIds.includes(c.cue_id) ? '#ff4d4f' : selectedCueId === c.cue_id ? '#1677ff' : '#f0f0f0'}`,
                          }}
                        >
                          <Space direction="vertical" size={4} style={{ width: '100%' }}>
                            <Space wrap size={4}>
                              <Typography.Text type="secondary" style={{ fontSize: 11 }}>{c.cue_id.slice(0, 12)}…</Typography.Text>
                              <span style={{ fontSize: 12 }}>启用</span>
                              <Switch size="small" checked={c.enabled} onChange={(v) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, enabled: v })), null, '切换字幕启用')} data-testid="cue-enabled-switch" />
                              <span style={{ fontSize: 12 }}>允许重叠</span>
                              <Switch size="small" checked={c.allow_overlap} onChange={(v) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, allow_overlap: v })), null, '切换允许重叠')} data-testid="cue-allow-overlap-switch" />
                              <Button size="small" type="link" danger onClick={(e) => { e.stopPropagation(); applyDraft(removeCueFromDraft(draft!, c.cue_id), null, '删除字幕句'); if (selectedCueId === c.cue_id) setSelectedCueId(null); }} data-testid="delete-cue-btn">删除</Button>
                            </Space>
                            <Input size="small" value={c.content} onChange={(e) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, content: e.target.value })), `cuec:${c.cue_id}`, '改字幕内容')} data-testid="cue-content-input" data-cue-id={c.cue_id} />
                            <Space wrap size={4}>
                              <InputNumber size="small" addonBefore="起ms" value={c.span.mode === 'microsecond' ? usToMsRounded(c.span.start_us) : 0} onChange={(v) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, span: { mode: 'microsecond', start_us: msToUsExact(v ?? 0), duration_us: x.span.mode === 'microsecond' ? x.span.duration_us : msToUsExact(2000) } })), `cues:${c.cue_id}`, '改字幕起点')} data-testid="cue-start-ms" data-cue-id={c.cue_id} style={{ width: 135 }} />
                              <InputNumber size="small" addonBefore="长ms" value={c.span.mode === 'microsecond' ? usToMsRounded(c.span.duration_us) : 0} onChange={(v) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, span: { mode: 'microsecond', start_us: x.span.mode === 'microsecond' ? x.span.start_us : 0, duration_us: Math.max(1000, msToUsExact(v ?? 2000)) } })), `cued:${c.cue_id}`, '改字幕时长')} data-testid="cue-duration-ms" data-cue-id={c.cue_id} style={{ width: 135 }} />
                              <Select
                                size="small" style={{ width: 150 }} value={c.anchor.anchor_mode} data-testid="cue-anchor-mode" data-cue-id={c.cue_id}
                                onChange={(m) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, anchor: { ...x.anchor, anchor_mode: m } })), null, '改字幕锚点模式')}
                                options={[{ value: 'absolute', label: 'absolute 绝对时间' }, { value: 'audio_relative', label: 'audio_relative 音频相对' }]}
                              />
                            </Space>
                            {c.anchor.anchor_mode === 'audio_relative' && (
                              <Space wrap size={4}>
                                <Input size="small" addonBefore="clip_id" value={c.anchor.audio_clip_instance_id ?? ''} placeholder="音频片段实例 ID" onChange={(e) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, anchor: { ...x.anchor, audio_clip_instance_id: e.target.value || null } })), `cuecl:${c.cue_id}`, '改音频锚点ID')} data-testid="cue-clip-id" data-cue-id={c.cue_id} style={{ width: 210 }} />
                                <Select
                                  size="small"
                                  style={{ width: 240 }}
                                  placeholder="绑定场景音频轨片段"
                                  showSearch
                                  optionFilterProp="label"
                                  value={c.anchor.audio_clip_instance_id ?? undefined}
                                  onChange={(cid) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, anchor: { ...x.anchor, audio_clip_instance_id: cid } })), `cuecl:${c.cue_id}`, '绑定音频片段')}
                                  options={sceneAudioClips.map((ac) => ({ value: ac.clip_instance_id, label: `${ac.label || ac.clip_instance_id.slice(0, 10)}（起点 ${(ac.start_us / 1e6).toFixed(3)}s）` }))}
                                  data-testid="subtitle-bind-audio-clip-select"
                                  data-cue-id={c.cue_id}
                                />
                                <InputNumber size="small" addonBefore="偏移µs" value={c.anchor.offset_us} onChange={(v) => applyDraft(patchCueInDraft(draft!, c.cue_id, (x) => ({ ...x, anchor: { ...x.anchor, offset_us: Math.trunc(v ?? 0) } })), `cueoff:${c.cue_id}`, '改音频锚点偏移')} data-testid="cue-offset-us" data-cue-id={c.cue_id} style={{ width: 180 }} />
                              </Space>
                            )}
                          </Space>
                        </div>
                      ))}
                      {(draft?.cues.length ?? 0) === 0 && <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无字幕句，可在上方添加或通过 SRT 导入。</Typography.Text>}
                    </Space>
                  </div>
                </Space>
              </Card>

              {/* SRT / Shift / 预检工具栏 */}
              <Card size="small" title="SRT 导入导出 / 整体平移 / 导出前预检" style={{ marginTop: 10 }}>
                <Space wrap size={8} style={{ marginBottom: 10 }}>
                  <span style={{ fontSize: 12 }}>选择 .srt 文件导入到草稿：</span>
                  <input type="file" accept=".srt,text/plain" onChange={(e) => void handleSrtFile(e)} data-testid="srt-import-input" style={{ fontSize: 12 }} />
                  <Button size="small" onClick={() => void handleSrtExport()} data-testid="srt-export-btn">导出 SRT</Button>
                </Space>
                <div style={{ fontSize: 11, color: '#888', marginBottom: 10 }}>
                  说明：SRT 导入先进入本地草稿（DB revision 不变），保存字幕轨后才写入 SQLite；SRT 导出按已保存字幕轨生成，仅包含 enabled=true 的句子（时间码为绝对时间或映射后的锚点绝对时间）。
                </div>
                <Space wrap size={8}>
                  <Button size="small" onClick={() => setShiftOpen(true)} data-testid="subtitle-shift-btn">整体平移 shift…</Button>
                  <Button size="small" type="primary" ghost loading={preflightLoading} onClick={() => void runPreflight()} data-testid="text-preflight-btn">导出前预检</Button>
                  {shiftResultText && <Tag color="green" data-testid="shift-result-tag">{shiftResultText}</Tag>}
                </Space>
              </Card>
            </Col>

            <Col span={9}>
              <Card size="small" title="音频锚点起点映射（用于 audio_relative 预览/预检）">
                <Space direction="vertical" size={6} style={{ width: '100%' }}>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    未提供音频锚点起点的 audio_relative 字幕句绝不会按 t=0 静默激活，预检会列入阻断。
                  </Typography.Text>
                  {anchorRows.map((r, idx) => (
                    <Space key={idx} size={4}>
                      <Input size="small" placeholder="clip_id" value={r.clip_id} onChange={(e) => setAnchorRows((prev) => prev.map((x, i) => (i === idx ? { ...x, clip_id: e.target.value } : x)))} data-testid="anchor-map-clip-input" data-index={idx} style={{ width: 130 }} />
                      <InputNumber size="small" placeholder="start_us" value={r.start_us} onChange={(v) => setAnchorRows((prev) => prev.map((x, i) => (i === idx ? { ...x, start_us: Math.trunc(v ?? 0) } : x)))} data-testid="anchor-map-start-us" data-index={idx} style={{ width: 150 }} />
                      <Button size="small" type="link" danger onClick={() => setAnchorRows((prev) => prev.filter((_, i) => i !== idx))}>移除</Button>
                    </Space>
                  ))}
                  <Button size="small" onClick={() => setAnchorRows((prev) => [...prev, { clip_id: '', start_us: 0 }])} data-testid="add-anchor-map-btn">+ 添加锚点起点映射</Button>
                </Space>
              </Card>
            </Col>
          </Row>

          {/* 字幕预览：复用场景画布 + 同源求值，绝不污染字幕草稿脏标记 */}
          <Card size="small" title="字幕轨时间游标与画布实时预览（只改预览 state，不改草稿/场景 revision）">
            <Space wrap size={6} style={{ marginBottom: 10 }}>
              <Button size="small" type={playing ? 'default' : 'primary'} onClick={() => setPlaying(true)} data-testid="subtitle-play-btn">{playing ? '播放中' : '播放'}</Button>
              <Button size="small" onClick={() => { setPlaying(false); setPreviewTimeUs(0); }} data-testid="subtitle-stop-btn">停止</Button>
              <Button size="small" onClick={() => stepFrame(-1)} data-testid="subtitle-prev-frame-btn">-1帧</Button>
              <Button size="small" onClick={() => stepFrame(1)} data-testid="subtitle-next-frame-btn">+1帧</Button>
              <InputNumber size="small" addonBefore="游标 µs" min={0} value={previewTimeUs} onChange={(v) => { setPlaying(false); setPreviewTimeUs(v ?? 0); }} style={{ width: 190 }} data-testid="subtitle-cursor-us-input" />
              <Tag color="geekblue" data-testid="subtitle-cursor-tag">t = {previewTimeUs} µs</Tag>
              <InputNumber size="small" addonBefore="游标秒" step={0.1} value={previewTimeUs / 1_000_000} onChange={(v) => { setPlaying(false); setPreviewTimeUs(msToUsExact(Math.round((v ?? 0) * 1000))); }} style={{ width: 130 }} data-testid="subtitle-cursor-sec-input" />
            </Space>
            <div data-testid="subtitle-preview-wrapper" data-active-cue-count={draft ? draft.cues.filter((c) => {
              if (!c.enabled || c.span.mode !== 'microsecond') return false;
              if (c.anchor.anchor_mode === 'audio_relative') {
                const clipId = c.anchor.audio_clip_instance_id ?? '';
                if (!(clipId in effectiveAnchorMap)) return false;
                const s = effectiveAnchorMap[clipId] + c.anchor.offset_us;
                return s <= previewTimeUs && previewTimeUs < s + c.span.duration_us;
              }
              return c.span.start_us <= previewTimeUs && previewTimeUs < c.span.start_us + c.span.duration_us;
            }).length : 0}>
              <ScenePreviewKonva
                api={api} projectId={project.id} sceneId={scene.id}
                width={scene.width} height={scene.height} bgColor={scene.background_color} camera={scene.camera}
                nodes={scene.nodes} charactersById={charactersById} expressionMapsByChar={{}}
                timelineEvents={timelineEvents} media={project.settings}
                previewTimeUs={previewTimeUs} useTimelinePreview={true}
                projectFonts={projectFonts}
                subtitleCues={draft?.cues ?? []}
                audioAnchorStartsUs={effectiveAnchorMap}
                interactive={false}
                stageWidth={880}
                stageHeight={490}
              />
            </div>
          </Card>
        </Space>
      )}

      {/* 切换场景未保存三选守卫 */}
      <Modal
        title="字幕轨草稿有未保存更改，切换场景前请选择"
        open={switchTargetId !== null}
        onCancel={() => setSwitchTargetId(null)}
        footer={[
          <Button key="c" onClick={() => setSwitchTargetId(null)} data-testid="subtitle-switch-cancel-btn">取消</Button>,
          <Button key="d" danger loading={switchBusy} onClick={async () => { const t = switchTargetId; setSwitchTargetId(null); if (t) await loadSceneAndTrack(t, true); }} data-testid="subtitle-switch-discard-btn">放弃字幕草稿并切换</Button>,
          <Button key="s" type="primary" loading={switchBusy} onClick={async () => { setSwitchBusy(true); const ok = await saveTrack(); setSwitchBusy(false); const t = switchTargetId; setSwitchTargetId(null); if (ok && t) await loadSceneAndTrack(t, true); }} data-testid="subtitle-switch-save-btn">保存字幕轨并继续</Button>,
        ]}
      >
        <Alert type="warning" showIcon message="字幕轨撤销栈键为 subtitle_track:<sceneId>，放弃更改将同时清空当前字幕轨草稿栈。" />
      </Modal>

      {/* 乐观锁冲突 Modal */}
      <Modal
        title="保存字幕轨被拦截：版本冲突（409 REVISION_CONFLICT）"
        open={conflictModal !== null}
        onCancel={() => setConflictModal(null)}
        footer={[
          <Button key="k" onClick={() => setConflictModal(null)} data-testid="subtitle-conflict-keep-btn">取消（保留本地字幕草稿）</Button>,
          <Button key="l" type="primary" onClick={async () => { const sid = sceneRef.current?.id; setConflictModal(null); if (sid) await loadSceneAndTrack(sid, true); }} data-testid="subtitle-conflict-reload-btn">加载服务端最新字幕轨（丢弃本地修改）</Button>,
        ]}
      >
        <div data-testid="subtitle-conflict-modal">
          <Alert type="error" showIcon message={`服务端字幕 revision：${conflictModal?.serverRevision ?? '未知'}；本地 base_revision：${conflictModal?.localBase ?? 0}`} description="后端拒绝了过期写入，服务端字幕轨未被覆盖。" />
        </div>
      </Modal>

      {/* 字幕硬重叠 409 Modal */}
      <Modal
        title="字幕轨保存被拒绝：硬重叠冲突（SUBTITLE_OVERLAP_CONFLICT）"
        open={overlapModal !== null}
        onCancel={() => setOverlapModal(null)}
        footer={[<Button key="ok" type="primary" onClick={() => setOverlapModal(null)} data-testid="subtitle-overlap-close-btn">关闭并返回修改时间</Button>]}
      >
        {overlapModal && (
          <Space direction="vertical" size={6} style={{ width: '100%' }} data-testid="subtitle-overlap-modal" data-conflict-cue-ids={overlapModal.cueIds.join(',')}>
            <Alert type="error" showIcon message="SUBTITLE_OVERLAP_CONFLICT（HTTP 409）" description={overlapModal.message} />
            <Typography.Text strong>冲突 cue ID：</Typography.Text>
            <div data-testid="subtitle-overlap-cue-ids">{overlapModal.cueIds.length > 0 ? overlapModal.cueIds.join(', ') : overlapModal.rawDetails}</div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>服务端字幕轨 revision 与字幕内容保持不变。请调整字幕起止时间错开重叠，或明确开启双方「允许重叠」。</Typography.Text>
          </Space>
        )}
      </Modal>

      {/* Shift 联动平移 Modal */}
      <Modal
        title="字幕轨整体平移 shift（独立字幕 revision + 可选时间轴联动）"
        open={shiftOpen}
        onCancel={() => setShiftOpen(false)}
        onOk={() => void doShift()}
        okText="执行平移并提交"
        cancelText="取消"
        confirmLoading={shiftBusy}
        okButtonProps={{ 'data-testid': 'shift-confirm-btn' } as never}
        data-testid="subtitle-shift-modal"
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <InputNumber size="small" addonBefore="delta_us" value={shiftDeltaUs} onChange={(v) => setShiftDeltaUs(Math.trunc(v ?? 0))} style={{ width: 260 }} data-testid="shift-delta-us" />
          <div style={{ fontSize: 12 }}>快捷偏移：
            <Button size="small" onClick={() => setShiftDeltaUs(1_000_000)} data-testid="shift-plus-1s-btn">+1 秒</Button>
            <Button size="small" onClick={() => setShiftDeltaUs(-1_000_000)} data-testid="shift-minus-1s-btn" style={{ marginLeft: 4 }}>-1 秒</Button>
          </div>
          <Select
            size="small" style={{ width: 280 }} value={shiftScopeNode} onChange={setShiftScopeNode} data-testid="shift-scope-select"
            options={[{ value: '', label: '全部字幕句（按 text_node_id 不过滤）' }, ...subtitleNodes.map((n) => ({ value: n.node_id, label: `仅字幕节点 ${n.name}` }))]}
          />
          <Space size={6}>
            <Switch size="small" checked={shiftSyncTl} onChange={setShiftSyncTl} data-testid="shift-sync-timeline-switch" />
            <span style={{ fontSize: 12 }}>同步平移关联的文字动画事件（typewriter/highlight 区间平移，时间轴 revision 随之 +1）</span>
          </Space>
          <Alert type="info" message="规则：microsecond 模式字幕修改 span.start_us；audio_relative 模式只修改 anchor.offset_us（不动 span.start_us）；frame 模式字幕或 frame 事件返回 422 不支持且整事务回滚。若结果负起点，整事务回滚。" />
          {shiftResultText && <Tag color="green" data-testid="shift-modal-result-tag">{shiftResultText}</Tag>}
        </Space>
      </Modal>

      {/* 导出前预检报告 Modal */}
      <Modal
        title="文字与字幕导出前预检报告"
        open={preflightModal !== null}
        onCancel={() => setPreflightModal(null)}
        footer={null}
        width={780}
        data-testid="text-preflight-modal"
      >
        {preflightModal && (
          <Space
            direction="vertical" size={8} style={{ width: '100%' }}
            data-testid="text-preflight-report"
            data-ready={String(preflightModal.ready)}
            data-missing-count={preflightModal.missing_fonts.length}
            data-overflow-count={preflightModal.overflow_items.length}
            data-ellipsis-count={preflightModal.ellipsis_truncated_items.length}
            data-unsupported-char-count={preflightModal.unsupported_char_items.length}
            data-unsupported-feature-count={preflightModal.unsupported_feature_items.length}
            data-unresolved-anchor-count={preflightModal.unresolved_audio_anchor_cues.length}
          >
            <Tag color={preflightModal.ready ? 'green' : 'red'} style={{ fontSize: 14, padding: '4px 10px' }} data-testid="preflight-ready-tag">
              {preflightModal.ready ? 'ready=true：预检通过，可进入导出' : 'ready=false：存在阻断项，禁止直接导出'}
            </Tag>
            <Space wrap size={6}>
              <Tag data-testid="preflight-missing-count">缺字体（阻断）: {preflightModal.missing_fonts.length}</Tag>
              <Tag data-testid="preflight-overflow-count">溢出 warn（阻断）: {preflightModal.overflow_items.length}</Tag>
              <Tag data-testid="preflight-unsupported-char-count">不支持字符（阻断）: {preflightModal.unsupported_char_items.length}</Tag>
              <Tag data-testid="preflight-unresolved-count">未解析音频锚点（阻断）: {preflightModal.unresolved_audio_anchor_cues.length}</Tag>
            </Space>
            <Space wrap size={6}>
              <Tag data-testid="preflight-ellipsis-count">省略截断（非阻断）: {preflightModal.ellipsis_truncated_items.length}</Tag>
              <Tag data-testid="preflight-version-mismatch-count">字体哈希差异（非阻断）: {preflightModal.version_mismatch_fonts.length}</Tag>
              <Tag data-testid="preflight-checked-count">检查文字节点 {preflightModal.checked_text_node_count} 个 / 字幕句 {preflightModal.checked_subtitle_cue_count} 条</Tag>
            </Space>
            {preflightModal.missing_fonts.length > 0 && (
              <Alert type="error" showIcon message="缺失字体列表" description={preflightModal.missing_fonts.map((f) => `${f.family_name} (${f.font_id})：${f.message}`).join('\n')} />
            )}
            {preflightModal.overflow_items.length > 0 && (
              <Alert type="warning" showIcon message="溢出项" description={preflightModal.overflow_items.map((it) => `${it.text_node_id}（超出 ${it.overflow_px_x}/${it.overflow_px_y}px）`).join('；')} />
            )}
            {preflightModal.unresolved_audio_anchor_cues.length > 0 && (
              <Alert type="error" showIcon message={`未解析音频锚点字幕句：${preflightModal.unresolved_audio_anchor_cues.join(', ')}`} />
            )}
          </Space>
        )}
      </Modal>
    </div>
  );
}
