import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Card, Col, Input, InputNumber, Modal, Row, Select, Slider, Space, Switch, Tag, message } from 'antd';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AudioAdapterInfoData,
  AudioMetaView,
  AssetLibraryItem,
  CharacterDefinition,
  ExpressionMapping,
  ProjectEntity,
  ProjectFontItem,
  SceneDefinition,
  SubtitleCueData,
} from '../../api/types.ts';
import { HistoryScopeManager, audioTrackScope } from '../../editor/scopeHistory.ts';
import { AudioBufferLruCache, computePeakBuckets } from '../audio/audioModel.ts';
import {
  addAudioClipToDraft,
  audioTrackDraftEquals,
  buildAudioAnchorStartMap,
  clipDurationUs,
  draftFromAudioTrackView,
  draftToAudioClipInputs,
  newClipInstanceId,
  patchAudioClipInDraft,
  removeAudioClipFromDraft,
  findAudioClipOverlapsLocal,
  type AudioClipDraft,
  type AudioTrackDraft,
} from '../audio/audioTrackDraftModel.ts';
import { applyVisemeOverrides, compileSceneIr, evaluateTimelinePreviewSafe, type EvalTimelineEvent } from './sceneEvalModel.ts';
import { evaluateSubtitlesAtLocal } from '../text/subtitleDraftModel.ts';
import ScenePreviewKonva from '../scene/ScenePreviewKonva.tsx';

interface SubEditorHandle {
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
  projectFonts?: ProjectFontItem[];
  isVisible: boolean;
  onHandle: (h: SubEditorHandle | null) => void;
  onDirtyReport: (d: boolean) => void;
  onOpenScenes?: () => void;
}

function makeCommandId(): string {
  return `cmd_${crypto.randomUUID().replace(/-/g, '').slice(0, 24)}`;
}

export default function AudioTrackTab({ api, project, projectFonts = [], isVisible, onHandle, onDirtyReport }: Props) {
  const historyRef = useRef(new HistoryScopeManager<AudioTrackDraft>());
  const history = historyRef.current;

  const [scenes, setScenes] = useState<import('../../api/types.ts').SceneListItem[]>([]);
  const [scene, setScene] = useState<SceneDefinition | null>(null);
  const [audioAssets, setAudioAssets] = useState<AssetLibraryItem[]>([]);
  const [metaByKey, setMetaByKey] = useState<Record<string, AudioMetaView>>({});
  const [view, setView] = useState<import('../../api/types.ts').AudioTrackView | null>(null);
  const [draft, setDraft] = useState<AudioTrackDraft | null>(null);
  const [committed, setCommitted] = useState<AudioTrackDraft | null>(null);
  const [saving, setSaving] = useState(false);
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [peaksByKey, setPeaksByKey] = useState<Record<string, number[]>>({});
  const [selectedAssetId, setSelectedAssetId] = useState<string>('');
  const [newLane, setNewLane] = useState(0);
  const [newStartUs, setNewStartUs] = useState(0);
  const [newOffsetSample, setNewOffsetSample] = useState(0);
  const [newCount, setNewCount] = useState<number | null>(null);
  const [newLabel, setNewLabel] = useState('');

  const [conflictModal, setConflictModal] = useState<{ message: string; serverRevision?: number } | null>(null);
  const [overlapModal, setOverlapModal] = useState<{ message: string; clipIds: string[] } | null>(null);
  const [inUseModal, setInUseModal] = useState<{ message: string; details: string } | null>(null);
  const [switchTarget, setSwitchTarget] = useState<string | null>(null);
  const [adapters, setAdapters] = useState<AudioAdapterInfoData[]>([]);

  const [timelineEvents, setTimelineEvents] = useState<EvalTimelineEvent[]>([]);
  const [subtitleCues, setSubtitleCues] = useState<SubtitleCueData[]>([]);
  const [charactersById, setCharactersById] = useState<Record<string, CharacterDefinition>>({});
  const [emByChar, setEmByChar] = useState<Record<string, ExpressionMapping[]>>({});

  const draftRef = useRef<AudioTrackDraft | null>(null);
  draftRef.current = draft;
  const viewRef = useRef(view);
  viewRef.current = view;
  const sceneRef = useRef<SceneDefinition | null>(null);
  sceneRef.current = scene;

  const dirty = Boolean(draft && committed && !audioTrackDraftEquals(draft, committed));
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => { onDirtyReport(dirty); }, [dirty, onDirtyReport]);

  const scope = scene ? audioTrackScope(scene.id) : audioTrackScope('none');

  const ensureMeta = useCallback(async (assetId: string, rev: number) => {
    const k = `${assetId}:${rev}`;
    if (metaByKey[k]) return metaByKey[k];
    try {
      const m = await api.getAudioMeta(project.id, assetId, rev, 96);
      setMetaByKey((prev) => ({ ...prev, [`${m.asset_id}:${m.asset_revision}`]: m }));
      return m;
    } catch {
      return null;
    }
  }, [api, project.id, metaByKey]);

  const applyServerTrack = useCallback((track: import('../../api/types.ts').AudioTrackView, clearHistory: boolean) => {
    setView(track);
    setSnapshotFailed(false);
    const d = draftFromAudioTrackView(track);
    setDraft(d);
    setCommitted(structuredClone(d));
    draftRef.current = d;
    if (clearHistory) history.clearScope(audioTrackScope(track.scene_id));
  }, [history]);

  const loadSceneAudio = useCallback(async (sid: string, clearHistory = true) => {
    const defn = await api.getScene(project.id, sid);
    setScene(defn);
    sceneRef.current = defn;
    const track = await api.getAudioTrack(project.id, sid);
    applyServerTrack(track, clearHistory);
    try {
      const tl = await api.getSceneTimeline(project.id, sid);
      setTimelineEvents(tl.events as unknown as EvalTimelineEvent[]);
    } catch {
      setTimelineEvents([]);
    }
    try {
      const st = await api.getSubtitleTrack(project.id, sid);
      setSubtitleCues(st.cues);
    } catch {
      setSubtitleCues([]);
    }
    const charIds = Array.from(new Set(defn.nodes.filter((n) => n.character_id).map((n) => n.character_id!)));
    const nextChars: Record<string, CharacterDefinition> = {};
    const nextMaps: Record<string, ExpressionMapping[]> = {};
    for (const cid of charIds) {
      try { nextChars[cid] = await api.getCharacter(project.id, cid); } catch { /* 忽略单角色失败 */ }
      try { nextMaps[cid] = (await api.getExpressionMap(project.id, cid)).expressions; } catch { nextMaps[cid] = []; }
    }
    setCharactersById(nextChars);
    setEmByChar(nextMaps);
  }, [api, project.id, applyServerTrack]);

  useEffect(() => {
    void (async () => {
      try {
        const sp = await api.listScenes(project.id, { limit: 200 });
        setScenes(sp.items);
        if (sp.items.length > 0) await loadSceneAudio(sp.items[0].scene_id, true);
      } catch (err) {
        message.error(`音频轨加载失败：${err instanceof Error ? err.message : String(err)}`);
      }
      try {
        const ap = await api.listAssets(project.id, { asset_type: 'audio', limit: 200 });
        setAudioAssets(ap.items);
      } catch { setAudioAssets([]); }
      try {
        const ad = await api.getAudioAdapters();
        setAdapters(ad.adapters);
      } catch { setAdapters([]); }
    })();
  }, [api, project.id, loadSceneAudio]);

  const refreshAssetOptions = useCallback(async () => {
    try {
      const ap = await api.listAssets(project.id, { asset_type: 'audio', limit: 200 });
      setAudioAssets(ap.items);
      if (!selectedAssetId && ap.items[0]) {
        setSelectedAssetId(ap.items[0].asset_id);
        const m = await ensureMeta(ap.items[0].asset_id, ap.items[0].current_revision);
        if (m) setNewCount(m.total_samples);
      }
    } catch { /* 忽略 */ }
  }, [api, project.id, selectedAssetId, ensureMeta]);

  // 为音轨色块解码真实 PCM 峰值（WAV/MP3 统一浏览器 decodeAudioData + computePeakBuckets；未解码完成前只显示加载态不画假波形）
  useEffect(() => {
    let cancelled = false;
    const keys = Array.from(new Set((draft?.clips ?? []).map((c) => `${c.asset_id}:${c.asset_revision}`)));
    const missing = keys.filter((k) => !(k in peaksByKey));
    if (missing.length === 0) return;
    (async () => {
      const Ctor = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new Ctor();
      try {
        for (const k of missing) {
          const [aid, revStr] = k.split(':');
          try {
            const raw = await api.fetchAssetBinary(project.id, aid, Number(revStr));
            const buf = await ctx.decodeAudioData(raw.slice(0));
            const chans: Float32Array[] = [];
            for (let c = 0; c < buf.numberOfChannels; c++) chans.push(buf.getChannelData(c));
            const peaks = computePeakBuckets(chans, 64);
            if (!cancelled) setPeaksByKey((prev) => ({ ...prev, [k]: peaks }));
          } catch { /* 解码失败保持加载/无波形，不伪造 */ }
        }
      } finally {
        void ctx.close();
      }
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, project.id, (draft?.clips ?? []).map((c) => `${c.asset_id}:${c.asset_revision}`).sort().join(',')]);

  // 草稿变更时补齐涉及素材的元数据用于时长/源采样提示
  useEffect(() => {
    if (!draft) return;
    for (const c of draft.clips) {
      if (!metaByKey[`${c.asset_id}:${c.asset_revision}`]) void ensureMeta(c.asset_id, c.asset_revision);
    }
  }, [draft, metaByKey, ensureMeta]);

  const recordLocal = useCallback((next: AudioTrackDraft, label: string) => {
    const before = draftRef.current;
    if (!before) return;
    draftRef.current = next;
    setDraft(next);
    history.record(scope, before, next, { label });
  }, [history, scope]);

  const undoLocal = useCallback(() => {
    const cur = draftRef.current;
    if (!cur) return false;
    const res = history.undo(scope, cur);
    if (!res.applied) return false;
    draftRef.current = res.state;
    setDraft(res.state);
    return true;
  }, [history, scope]);

  const redoLocal = useCallback(() => {
    const cur = draftRef.current;
    if (!cur) return false;
    const res = history.redo(scope, cur);
    if (!res.applied) return false;
    draftRef.current = res.state;
    setDraft(res.state);
    return true;
  }, [history, scope]);

  const handleSave = useCallback(async (onRemoveAnchor: 'reject' | 'unanchor_to_absolute' = 'reject'): Promise<boolean> => {
    const sid = sceneRef.current?.id;
    const cur = draftRef.current;
    const v = viewRef.current;
    if (!sid || !cur || !v || saving) return false;
    setSaving(true);
    try {
      const res = await api.saveAudioTrack(project.id, sid, {
        base_revision: v.revision,
        command_id: makeCommandId(),
        clips: draftToAudioClipInputs(cur),
        on_remove_anchor: onRemoveAnchor,
      });
      applyServerTrack(res.track, true);
      setSnapshotFailed(!res.snapshot_synced);
      setConflictModal(null);
      setOverlapModal(null);
      setInUseModal(null);
      message.success(`已保存音频轨（revision r${res.revision}${res.snapshot_synced ? '' : '，快照待同步'}）`);
      return true;
    } catch (err) {
      if (err instanceof ApiClientError) {
        if (err.code === 'REVISION_CONFLICT') {
          setConflictModal({ message: err.message, serverRevision: Number(err.details.find((d) => d.key === 'current_revision')?.value ?? NaN) || undefined });
          return false;
        }
        if (err.code === 'AUDIO_CLIP_OVERLAP_CONFLICT') {
          const detailText = err.details.map((d) => `${d.key}=${d.value}`).join('；') || err.message;
          const ids = new Set<string>(detailText.match(/acl_[0-9a-f]{32}/g) ?? []);
          for (const p of findAudioClipOverlapsLocal(cur.clips)) { ids.add(p.clipAId); ids.add(p.clipBId); }
          setOverlapModal({ message: `${err.message}（${detailText}）`, clipIds: Array.from(ids) });
          return false;
        }
        if (err.code === 'AUDIO_CLIP_IN_USE') {
          setInUseModal({ message: err.message, details: err.details.map((d) => `${d.key}: ${d.value}`).join('\n') });
          return false;
        }
      }
      Modal.error({ title: '保存音频轨失败', content: err instanceof Error ? err.message : String(err) });
      return false;
    } finally {
      setSaving(false);
    }
  }, [api, project.id, saving, applyServerTrack]);

  const handleReloadServer = async () => {
    const sid = sceneRef.current?.id;
    if (!sid) return;
    const t = await api.getAudioTrack(project.id, sid);
    applyServerTrack(t, true);
    setConflictModal(null);
    message.success(`已加载服务端最新音频轨（r${t.revision}）`);
  };

  const handleOverwriteServer = async () => {
    const sid = sceneRef.current?.id;
    const cur = draftRef.current;
    if (!sid || !cur) return;
    try {
      const fresh = await api.getAudioTrack(project.id, sid);
      setSaving(true);
      const res = await api.saveAudioTrack(project.id, sid, {
        base_revision: fresh.revision,
        command_id: makeCommandId(),
        clips: draftToAudioClipInputs(cur),
        on_remove_anchor: 'reject',
      });
      applyServerTrack(res.track, true);
      setConflictModal(null);
      message.success(`已基于最新 r${fresh.revision} 覆盖保存为 r${res.revision}`);
    } catch (err) {
      message.error(`覆盖保存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  const handle = useMemo<SubEditorHandle>(() => ({
    save: () => handleSave('reject'),
    undo: undoLocal,
    redo: redoLocal,
    isDirty: () => dirtyRef.current,
    canUndo: () => history.canUndo(scope),
    canRedo: () => history.canRedo(scope),
  }), [handleSave, undoLocal, redoLocal, history, scope]);

  useEffect(() => {
    onHandle(isVisible ? handle : null);
    return () => onHandle(null);
  }, [isVisible, handle, onHandle]);

  const handleAddClip = async () => {
    if (!draft || !selectedAssetId) { message.warning('请先选择要添加的音频素材'); return; }
    const asset = audioAssets.find((a) => a.asset_id === selectedAssetId);
    const rev = asset?.current_revision ?? 1;
    const m = await ensureMeta(selectedAssetId, rev);
    if (!m) { message.error('无法读取音频元数据，无法精确添加片段'); return; }
    const offset = Math.max(0, Math.trunc(newOffsetSample));
    const count = Math.max(1, Math.trunc(newCount ?? (m.total_samples - offset)));
    const next = addAudioClipToDraft(draft, {
      clip_instance_id: newClipInstanceId(),
      asset_id: m.asset_id,
      asset_revision: m.asset_revision,
      track_lane: Math.max(0, Math.min(15, Math.trunc(newLane))),
      start_us: Math.max(0, Math.trunc(newStartUs)),
      source_offset_sample: offset,
      sample_rate: m.sample_rate,
      sample_count: count,
      volume: 1,
      muted: false,
      label: newLabel.trim() || asset?.name || '音频片段',
    });
    recordLocal(next, '添加音频片段');
  };

  const audioAnchorMap = useMemo(() => buildAudioAnchorStartMap(draft?.clips ?? []), [draft?.clips]);
  const maxVisualUs = useMemo(() => Math.max(1_000_000, ...(draft?.clips ?? []).map((c) => c.start_us + clipDurationUs(c))), [draft?.clips]);
  const laneNums = useMemo(() => {
    const s = new Set<number>([0, 1]);
    for (const c of draft?.clips ?? []) s.add(c.track_lane);
    return Array.from(s).sort((a, b) => a - b);
  }, [draft?.clips]);

  return (
    <div data-testid="audio-track-tab" data-revision={view?.revision ?? 0} data-dirty={dirty ? 'true' : 'false'}>
      <Space wrap size={8} style={{ marginBottom: 12 }}>
        <span>场景：</span>
        <Select
          style={{ width: 240 }}
          value={scene?.id}
          data-testid="audio-scene-select"
          onChange={(sid) => {
            if (sid === scene?.id) return;
            if (dirty) setSwitchTarget(sid);
            else void loadSceneAudio(sid, true);
          }}
          options={scenes.map((s) => ({ value: s.scene_id, label: `${s.name}（${s.scene_id.slice(0, 12)}）` }))}
        />
        <Tag color="blue" data-testid="audio-revision-tag">音频轨 revision: r{view?.revision ?? 0}</Tag>
        {dirty ? <Tag color="gold" data-testid="audio-dirty-tag">音频草稿未保存</Tag> : <Tag color="green">草稿已同步</Tag>}
        <span data-testid="audio-save-status" data-revision={view?.revision ?? 0} data-dirty={dirty ? 'true' : 'false'}>
          {dirty ? '草稿未保存（本地更改未写入数据库）' : `已保存（当前音频轨 revision r${view?.revision ?? 0}）`}
        </span>
        <Button size="small" onClick={undoLocal} disabled={!history.canUndo(scope)} data-testid="audio-track-undo-btn">撤销</Button>
        <Button size="small" onClick={redoLocal} disabled={!history.canRedo(scope)} data-testid="audio-track-redo-btn">重做</Button>
        <Button type="primary" loading={saving} onClick={() => void handleSave('reject')} data-testid="audio-track-save-btn">保存音频轨</Button>
      </Space>

      {snapshotFailed && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 10 }}
          data-testid="audio-snapshot-failed-alert"
          message="JSON 快照导出失败，可重试（SQLite 事实数据已提交保留）"
          action={<Button size="small" onClick={async () => {
            if (!scene) return;
            try {
              const st = await api.retryAudioTrackSnapshot(project.id, scene.id);
              if (st.status === 'synced') { setSnapshotFailed(false); message.success('音频轨 JSON 快照重试成功'); }
            } catch (e) { message.error(e instanceof Error ? e.message : String(e)); }
          }} data-testid="audio-retry-snapshot-btn">重试快照</Button>}
        />
      )}

      {!scene && <Alert type="info" showIcon message="暂无场景" description="请先在场景搭建中创建场景，再回来编排音频轨。" />}

      {scene && draft && (
        <Row gutter={[12, 12]}>
          <Col span={24}>
            <Card size="small" title="添加音频片段（从素材库音频资产钉住版本加入）" extra={<Button size="small" onClick={() => void refreshAssetOptions()}>刷新音频素材</Button>}>
              <Space wrap size={8}>
                <Select
                  style={{ width: 260 }}
                  placeholder="选择音频素材"
                  value={selectedAssetId || undefined}
                  onChange={async (aid) => {
                    setSelectedAssetId(aid);
                    const asset = audioAssets.find((a) => a.asset_id === aid);
                    if (asset) {
                      const m = await ensureMeta(asset.asset_id, asset.current_revision);
                      if (m) { setNewCount(m.total_samples); setNewLabel(asset.name); }
                    }
                  }}
                  options={audioAssets.map((a) => ({ value: a.asset_id, label: `${a.name}（v${a.current_revision}）` }))}
                  data-testid="audio-add-asset-select"
                />
                <InputNumber size="small" addonBefore="lane" min={0} max={15} value={newLane} onChange={(v) => setNewLane(v ?? 0)} data-testid="audio-new-lane-input" />
                <InputNumber size="small" addonBefore="起点µs" min={0} step={100000} value={newStartUs} onChange={(v) => setNewStartUs(v ?? 0)} data-testid="audio-new-start-input" />
                <InputNumber size="small" addonBefore="源偏移采样" min={0} value={newOffsetSample} onChange={(v) => setNewOffsetSample(v ?? 0)} data-testid="audio-new-offset-input" />
                <InputNumber size="small" addonBefore="采样数" min={1} value={newCount ?? undefined} placeholder="默认全长" onChange={(v) => setNewCount(v)} data-testid="audio-new-count-input" />
                <Input size="small" placeholder="片段标签" value={newLabel} onChange={(e) => setNewLabel(e.target.value)} data-testid="audio-new-label-input" style={{ width: 150 }} />
                <Button type="primary" onClick={() => void handleAddClip()} data-testid="audio-add-clip-btn">添加音频片段</Button>
              </Space>
            </Card>
          </Col>

          <Col span={13}>
            <Card size="small" title={`音轨泳道视图（共 ${draft.clips.length} 个片段，同 lane 重叠将被 409 拒绝）`}>
              <div data-testid="audio-track-timeline">
              <div data-testid="audio-lanes-visual">
                {laneNums.map((ln) => (
                  <div key={ln} style={{ display: 'flex', alignItems: 'center', marginBottom: 6 }} data-testid={`audio-lane-${ln}`} data-lane={ln}>
                    <div style={{ width: 52, fontSize: 12, color: '#555' }}>lane {ln}</div>
                    <div style={{ position: 'relative', flex: 1, height: 34, background: '#f1f5f9', borderRadius: 4 }}>
                      {draft.clips.filter((c) => c.track_lane === ln).map((c) => {
                        const dur = clipDurationUs(c);
                        const left = (c.start_us / maxVisualUs) * 100;
                        const width = Math.max(0.5, (dur / maxVisualUs) * 100);
                        const peaks = peaksByKey[`${c.asset_id}:${c.asset_revision}`];
                        return (
                          <div
                            key={c.clip_instance_id}
                            title={`${c.label} (${c.clip_instance_id})`}
                            data-testid="audio-clip-block" 
                            data-clip-id={c.clip_instance_id}
                            data-lane={ln}
                            data-start-us={c.start_us}
                            data-duration-us={dur}
                            style={{
                              position: 'absolute', left: `${left}%`, width: `${width}%`, top: 3, height: 28,
                              background: c.muted ? '#cbd5e1' : (ln % 2 === 0 ? '#6366f1' : '#0ea5e9'),
                              color: '#fff', fontSize: 11, borderRadius: 3, overflow: 'hidden', padding: '2px 4px',
                            }}
                          >
                            {peaks ? (
                              <BlockWaveformCanvas peaks={peaks} />
                            ) : (
                              <span style={{ fontSize: 9 }}>解码波形中…</span>
                            )}
                            <span>{c.label || c.clip_instance_id.slice(4, 10)}</span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
              </div>
            </Card>
          </Col>

          <Col span={11}>
            <Card size="small" title="TTS / 强制对齐接口预留状态" data-testid="audio-adapter-status-card">
              <div data-testid="audio-adapter-status-text" style={{ marginBottom: 8, fontWeight: 600 }}>
                接口预留 · 模型功能尚未配置
              </div>
              <Space wrap size={6}>
                {(adapters.length ? adapters : [{ kind: 'tts', adapter_name: 'TTS Adapter', enabled: false }, { kind: 'alignment', adapter_name: 'Alignment Adapter', enabled: false } as AudioAdapterInfoData]).map((a) => (
                  <Tag key={a.kind} data-testid={`audio-adapter-tag-${a.kind}`} data-enabled={String(Boolean(a.enabled))}>
                    {a.kind === 'tts' ? 'TTS' : '强制对齐'}：{a.enabled ? '已启用' : '模型功能尚未配置'}
                  </Tag>
                ))}
              </Space>
              <div style={{ fontSize: 12, color: '#666', marginTop: 8 }}>
                阶段 5 仅提供 TTS 与强制对齐适配器接口契约，默认禁用（device=cpu），不生成任何伪造配音或伪造对齐时间戳。未来模型接入后，需经用户审阅编辑再手动「应用到字幕轨/时间轴」。
              </div>
            </Card>
          </Col>

          <Col span={24}>
            <Card size="small" title={`音频片段参数编辑（可精调 lane、起点、源采样偏移/采样数、音量与静音）`}>
              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                {draft.clips.map((c) => (
                  <div key={c.clip_instance_id} data-testid={`audio-clip-row-${c.clip_instance_id}`} data-clip-id={c.clip_instance_id} style={{ border: '1px solid #eef2f7', borderRadius: 4, padding: 6 }}>
                    <Space wrap size={6}>
                      <Tag color="geekblue" data-testid={`audio-clip-id-tag-${c.clip_instance_id}`}>{c.clip_instance_id.slice(0, 14)}…</Tag>
                      <Input size="small" addonBefore="标签" value={c.label} style={{ width: 170 }} onChange={(e) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, label: e.target.value })), '改片段标签')} data-testid="audio-clip-label-input" data-clip-id={c.clip_instance_id} />
                      <InputNumber size="small" addonBefore="lane" min={0} max={15} value={c.track_lane} onChange={(v) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, track_lane: v ?? 0 })), '改 lane')} data-testid="audio-clip-lane-input" data-clip-id={c.clip_instance_id} />
                      <InputNumber size="small" addonBefore="起点µs" min={0} step={100000} value={c.start_us} onChange={(v) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, start_us: v ?? 0 })), '改起点')} data-testid="audio-clip-start-input" data-clip-id={c.clip_instance_id} />
                      <InputNumber size="small" addonBefore="源偏移" min={0} value={c.source_offset_sample} onChange={(v) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, source_offset_sample: v ?? 0 })), '改源偏移')} data-testid="audio-clip-offset-input" data-clip-id={c.clip_instance_id} />
                      <InputNumber size="small" addonBefore="采样数" min={1} value={c.sample_count} onChange={(v) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, sample_count: Math.max(1, Math.trunc(v ?? 1)) })), '改采样数')} data-testid="audio-clip-count-input" data-clip-id={c.clip_instance_id} />
                      <InputNumber size="small" addonBefore="音量" min={0} max={2} step={0.1} value={c.volume} onChange={(v) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, volume: v ?? 1 })), '改音量')} data-testid="audio-clip-volume-input" data-clip-id={c.clip_instance_id} />
                      <span style={{ fontSize: 12 }}>静音 <Switch size="small" checked={c.muted} onChange={(m) => recordLocal(patchAudioClipInDraft(draft, c.clip_instance_id, (x) => ({ ...x, muted: m })), '切换静音')} data-testid="audio-clip-mute-switch" data-clip-id={c.clip_instance_id} /></span>
                      <span style={{ fontSize: 12, color: '#666' }}>时长 {clipDurationUs(c)}µs</span>
                      <Button size="small" danger onClick={() => recordLocal(removeAudioClipFromDraft(draft, c.clip_instance_id), '删除音频片段')} data-testid="audio-clip-remove-btn" data-clip-id={c.clip_instance_id}>从草稿移除</Button>
                    </Space>
                  </div>
                ))}
              </Space>
            </Card>
          </Col>

          <Col span={24}>
            <AudioSyncPreviewPanel
              api={api}
              project={project}
              scene={scene}
              clips={draft.clips}
              timelineEvents={timelineEvents}
              subtitleCues={subtitleCues}
              charactersById={charactersById}
              expressionMapsByChar={emByChar}
              projectFonts={projectFonts}
              audioAnchorMap={audioAnchorMap}
            />
          </Col>
        </Row>
      )}

      {/* 乐观锁 revision 冲突三选弹窗 */}
      <Modal
        open={conflictModal !== null}
        title="音频轨保存冲突（REVISION_CONFLICT）"
        onCancel={() => setConflictModal(null)}
        footer={null}
      >
        <div data-testid="audio-conflict-modal">
          <p>{conflictModal?.message}</p>
          <p>本地草稿基于旧 revision；请选择处理方式：</p>
          <Space direction="vertical" style={{ width: '100%' }}>
            <Button block type="primary" onClick={() => void handleReloadServer()} data-testid="audio-conflict-reload-btn">加载服务端/放弃本地</Button>
            <Button block onClick={() => setConflictModal(null)} data-testid="audio-conflict-keep-btn">保留本地草稿继续编辑</Button>
            <Button block onClick={() => void handleOverwriteServer()} data-testid="audio-conflict-overwrite-btn">基于最新服务端 revision 覆盖保存</Button>
          </Space>
        </div>
      </Modal>

      {/* 同 lane 重叠 409 阻断弹窗 */}
      <Modal
        open={overlapModal !== null}
        title="音频片段重叠冲突（AUDIO_CLIP_OVERLAP_CONFLICT）"
        onCancel={() => setOverlapModal(null)}
        footer={<Button type="primary" onClick={() => setOverlapModal(null)} data-testid="audio-overlap-close-btn">返回修改草稿</Button>}
      >
        <div data-testid="audio-overlap-modal">
          <p>{overlapModal?.message}</p>
          <div>冲突片段 ID：</div>
          <ul>
            {(overlapModal?.clipIds ?? []).map((id) => <li key={id} data-testid="audio-overlap-clip-id">{id}</li>)}
          </ul>
          <p style={{ fontSize: 12, color: '#666' }}>提示：同 track_lane 内半开区间不允许重叠；可调整冲突片段的 lane（0..15）或 start_us 起点后再保存。</p>
        </div>
      </Modal>

      {/* 删除被引用片段 409 阻断与解锚确认弹窗 */}
      <Modal
        open={inUseModal !== null}
        title="音频片段仍被字幕/时间轴锚点引用（AUDIO_CLIP_IN_USE）"
        onCancel={() => setInUseModal(null)}
        footer={[
          <Button key="cancel" onClick={() => setInUseModal(null)} data-testid="audio-in-use-cancel-btn">取消（保留草稿）</Button>,
          <span key="unanchor" data-testid="audio-unanchor-confirm-btn"><Button type="primary" danger loading={saving} onClick={() => void handleSave('unanchor_to_absolute')} data-testid="audio-track-unanchor-delete-btn">解锚引用后删除（unanchor_to_absolute）</Button></span>,
        ]}
      >
        <div data-testid="audio-clip-in-use-modal">
          <p>{inUseModal?.message}</p>
          <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12, background: '#f8fafc', padding: 8 }}>{inUseModal?.details}</pre>
          <p style={{ fontSize: 12, color: '#666' }}>直接删除被拒绝（未写入任何数据）。若选择「解锚引用后删除」，服务端会把相关 audio_relative 字幕/事件按当前锚点起点改写为绝对时间后再原子删除。</p>
        </div>
      </Modal>

      {/* 切换场景本地脏草稿保护 */}
      <Modal
        open={switchTarget !== null}
        title="当前音频轨草稿尚未保存"
        onCancel={() => setSwitchTarget(null)}
        onOk={() => {
          const sid = switchTarget;
          setSwitchTarget(null);
          if (sid) void loadSceneAudio(sid, true);
        }}
        okText="放弃本地更改并切换"
        cancelText="继续编辑本地草稿"
      >
        <div data-testid="audio-switch-dirty-modal">切换场景将放弃本地未保存的音频轨草稿更改，是否继续？</div>
      </Modal>
    </div>
  );
}

function AudioSyncPreviewPanel({
  api, project, scene, clips, timelineEvents, subtitleCues, charactersById, expressionMapsByChar, projectFonts, audioAnchorMap,
}: {
  api: ApiClient;
  project: ProjectEntity;
  scene: SceneDefinition;
  clips: AudioClipDraft[];
  timelineEvents: EvalTimelineEvent[];
  subtitleCues: SubtitleCueData[];
  charactersById: Record<string, CharacterDefinition>;
  expressionMapsByChar: Record<string, ExpressionMapping[]>;
  projectFonts: ProjectFontItem[];
  audioAnchorMap: Record<string, number>;
}) {
  const [timeUs, setTimeUs] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [loop, setLoop] = useState(true);
  const [volume, setVolume] = useState(1);
  const [masterMuted, setMasterMuted] = useState(false);
  const [activeSources, setActiveSources] = useState(0);
  const [decodedCount, setDecodedCount] = useState(0);

  const ctxRef = useRef<AudioContext | null>(null);
  const masterGainRef = useRef<GainNode | null>(null);
  const bufferCacheRef = useRef(new AudioBufferLruCache<AudioBuffer>(8));
  const decodedMapRef = useRef<Record<string, AudioBuffer>>({});
  const sourcesRef = useRef<Map<AudioBufferSourceNode, GainNode>>(new Map());
  const playingRef = useRef(false);
  const timeUsRef = useRef(0);
  const anchorCtxTimeRef = useRef(0);
  const anchorPosUsRef = useRef(0);
  const rafRef = useRef<number | null>(null);
  const clipsRef = useRef(clips);
  clipsRef.current = clips;
  const loopRef = useRef(loop);
  loopRef.current = loop;

  const totalDurUs = useMemo(() => Math.max(1_000_000, ...clips.map((c) => c.start_us + clipDurationUs(c))), [clips]);
  const totalDurRef = useRef(totalDurUs);
  totalDurRef.current = totalDurUs;

  const ensureContext = () => {
    if (!ctxRef.current) {
      const Ctor = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new Ctor();
      const master = ctx.createGain();
      master.gain.value = volume;
      master.connect(ctx.destination);
      ctxRef.current = ctx;
      masterGainRef.current = master;
    }
    return ctxRef.current;
  };

  useEffect(() => {
    if (masterGainRef.current) masterGainRef.current.gain.value = masterMuted ? 0 : volume;
  }, [volume, masterMuted]);

  const ensureAllDecoded = useCallback(async () => {
    const ctx = ensureContext();
    if (ctx.state === 'suspended') await ctx.resume();
    const nextMap: Record<string, AudioBuffer> = {};
    for (const c of clipsRef.current) {
      const key = `${c.asset_id}:${c.asset_revision}`;
      if (decodedMapRef.current[key]) { nextMap[key] = decodedMapRef.current[key]; continue; }
      const cached = bufferCacheRef.current.get(key);
      if (cached) { nextMap[key] = cached; continue; }
      try {
        const raw = await api.fetchAssetBinary(project.id, c.asset_id, c.asset_revision);
        const buf = await ctx.decodeAudioData(raw.slice(0));
        bufferCacheRef.current.set(key, buf);
        nextMap[key] = buf;
      } catch {
        // 单个素材解码失败跳过该声部，不生成伪造声音
      }
    }
    decodedMapRef.current = nextMap;
    setDecodedCount(Object.keys(nextMap).length);
    return nextMap;
  }, [api, project.id]);

  // 预解码场景音频片段（真实 decodeAudioData）
  useEffect(() => {
    void ensureAllDecoded();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clips.map((c) => `${c.asset_id}:${c.asset_revision}`).join(',')]);

  const stopAllSources = useCallback(() => {
    for (const [src, g] of Array.from(sourcesRef.current.entries())) {
      src.onended = null;
      try { src.stop(); } catch { /* 已停止 */ }
      try { src.disconnect(); } catch { /* 忽略 */ }
      try { g.disconnect(); } catch { /* 忽略 */ }
    }
    sourcesRef.current.clear();
    setActiveSources(0);
  }, []);

  const cancelTick = () => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  };

  const scheduleFrom = useCallback((fromUs: number, buffers: Record<string, AudioBuffer>) => {
    const ctx = ensureContext();
    if (!ctx) return;
    stopAllSources();
    const master = masterGainRef.current!;
    const baseCtxTime = ctx.currentTime;
    anchorCtxTimeRef.current = baseCtxTime;
    anchorPosUsRef.current = fromUs;

    for (const c of clipsRef.current) {
      const durUs = clipDurationUs(c);
      const endUs = c.start_us + durUs;
      if (endUs <= fromUs) continue;
      const buf = buffers[`${c.asset_id}:${c.asset_revision}`];
      if (!buf) continue;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      const g = ctx.createGain();
      g.gain.value = c.muted ? 0 : c.volume;
      src.connect(g);
      g.connect(master);

      const delaySec = Math.max(0, (c.start_us - fromUs) / 1_000_000);
      const intoClipSec = Math.max(0, (fromUs - c.start_us) / 1_000_000);
      const offsetSec = Math.min(Math.max(0, buf.duration - 0.001), Math.max(0, c.source_offset_sample / c.sample_rate) + intoClipSec);
      const remainingSec = Math.max(0.001, (endUs - Math.max(fromUs, c.start_us)) / 1_000_000);

      src.onended = () => {
        if (sourcesRef.current.has(src)) {
          sourcesRef.current.delete(src);
          setActiveSources(sourcesRef.current.size);
        }
      };
      sourcesRef.current.set(src, g);
      try {
        src.start(baseCtxTime + delaySec + 0.003, offsetSec, remainingSec);
      } catch {
        sourcesRef.current.delete(src);
      }
    }
    setActiveSources(sourcesRef.current.size);
  }, [stopAllSources]);

  const startTick = useCallback(() => {
    cancelTick();
    const loopFn = () => {
      if (!playingRef.current) return;
      const ctx = ctxRef.current;
      if (!ctx) return;
      let nowUs = Math.round(anchorPosUsRef.current + (ctx.currentTime - anchorCtxTimeRef.current) * 1_000_000);
      if (nowUs >= totalDurRef.current) {
        if (loopRef.current) {
          const wrapped = nowUs % totalDurRef.current;
          timeUsRef.current = wrapped;
          setTimeUs(wrapped);
          scheduleFrom(wrapped, decodedMapRef.current);
          rafRef.current = requestAnimationFrame(loopFn);
          return;
        } else {
          nowUs = totalDurRef.current;
          timeUsRef.current = nowUs;
          setTimeUs(nowUs);
          playingRef.current = false;
          stopAllSources();
          setPlaying(false);
          return;
        }
      }
      timeUsRef.current = nowUs;
      setTimeUs(nowUs);
      rafRef.current = requestAnimationFrame(loopFn);
    };
    rafRef.current = requestAnimationFrame(loopFn);
  }, [scheduleFrom, stopAllSources]);

  const handlePlay = useCallback(async () => {
    const ctx = ensureContext();
    if (ctx.state === 'suspended') await ctx.resume();
    const buffers = await ensureAllDecoded();
    playingRef.current = false;
    cancelTick();
    stopAllSources();
    const from = timeUsRef.current >= totalDurRef.current ? 0 : timeUsRef.current;
    playingRef.current = true;
    setPlaying(true);
    scheduleFrom(from, buffers);
    startTick();
  }, [ensureAllDecoded, scheduleFrom, startTick, stopAllSources]);

  const handlePause = useCallback(() => {
    if (!playingRef.current) return;
    const ctx = ctxRef.current;
    if (ctx) {
      timeUsRef.current = Math.round(anchorPosUsRef.current + (ctx.currentTime - anchorCtxTimeRef.current) * 1_000_000);
    }
    playingRef.current = false;
    cancelTick();
    stopAllSources();
    setTimeUs(timeUsRef.current);
    setPlaying(false);
  }, [stopAllSources]);

  const handleStop = useCallback(() => {
    playingRef.current = false;
    cancelTick();
    stopAllSources();
    timeUsRef.current = 0;
    setTimeUs(0);
    setPlaying(false);
  }, [stopAllSources]);

  const handleSeek = useCallback((targetUs: number) => {
    const t = Math.max(0, Math.min(totalDurRef.current, Math.round(targetUs)));
    timeUsRef.current = t;
    setTimeUs(t);
    if (playingRef.current) {
      scheduleFrom(t, decodedMapRef.current);
    }
  }, [scheduleFrom]);

  useEffect(() => {
    const onVis = () => { if (document.hidden && playingRef.current) handlePause(); };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      document.removeEventListener('visibilitychange', onVis);
      playingRef.current = false;
      cancelTick();
      stopAllSources();
      const ctx = ctxRef.current;
      ctxRef.current = null;
      if (ctx) void ctx.close();
    };
  }, [stopAllSources, handlePause]);

  const [seekInput, setSeekInput] = useState<number>(0);

  // 纯前端本地 IR 求值：当前时刻视素、可见嘴型部件 ID 与激活字幕 cue
  const visemesAt = useMemo(() => {
    const res = evaluateTimelinePreviewSafe(timelineEvents, scene.nodes, scene.camera, {
      timeUs, fpsNum: project.settings.fps_num, fpsDen: project.settings.fps_den, audioAnchorStartsUs: audioAnchorMap,
    });
    return res.result.visemes;
  }, [timelineEvents, scene, timeUs, project.settings.fps_num, project.settings.fps_den, audioAnchorMap]);

  const visemeMapObj = useMemo(() => {
    const o: Record<string, string> = {};
    for (const v of visemesAt) o[v.node_id] = v.viseme;
    return o;
  }, [visemesAt]);

  const visibleMouthIds = useMemo(() => {
    const out: string[] = [];
    for (const n of scene.nodes) {
      if (n.node_kind !== 'character_instance' || !n.character_id) continue;
      const ch = charactersById[n.character_id];
      if (!ch) continue;
      const v = visemeMapObj[n.node_id];
      const comps = v ? applyVisemeOverrides(ch.components, v) : ch.components;
      for (const c of comps) {
        if (c.viseme && c.layer.visible) out.push(c.component_id);
      }
    }
    return out.sort();
  }, [scene.nodes, charactersById, visemeMapObj]);

  const subEval = useMemo(() => {
    return evaluateSubtitlesAtLocal(subtitleCues, {
      timeUs, fpsNum: project.settings.fps_num, fpsDen: project.settings.fps_den, anchorStartsUs: audioAnchorMap,
    });
  }, [subtitleCues, timeUs, project.settings.fps_num, project.settings.fps_den, audioAnchorMap]);
  const activeCueIds = useMemo(() => subEval.activeItems.map((x) => x.cueId).sort(), [subEval]);
  const activeCueTexts = useMemo(() => Array.from(subEval.activeByNode.values()).filter((x) => Boolean(x)).join(' / '), [subEval]);

  const localIrResult = useMemo(() => {
    try {
      const ir = compileSceneIr(scene, charactersById, timelineEvents, expressionMapsByChar, project.settings, {
        timeUs, audioAnchorStartsUs: audioAnchorMap,
      });
      const mouthIds = ir.nodes
        .filter((n) => n.kind === 'character_part' && n.visible && visibleMouthIds.some((id) => n.id.endsWith(`:${id}`)))
        .map((n) => n.id.split(':').slice(1).join(':'))
        .sort();
      return { mouthIds, error: '' };
    } catch (e) {
      return { mouthIds: [] as string[], error: e instanceof Error ? e.message : String(e) };
    }
  }, [scene, charactersById, timelineEvents, expressionMapsByChar, project.settings, timeUs, audioAnchorMap, visibleMouthIds]);
  const localIrVisibleMouthIds = localIrResult.mouthIds;

  const [httpIrMouthIds, setHttpIrMouthIds] = useState<string[]>([]);
  const irReqSeqRef = useRef(0);
  useEffect(() => {
    const seq = ++irReqSeqRef.current;
    const timer = window.setTimeout(() => {
      void api.previewSceneIrDraft(project.id, {
        scene,
        timeline_events: timelineEvents as unknown as import('../../api/types.ts').TimelineEventData[],
        time_us: timeUs,
        subtitle_cues: subtitleCues,
        audio_anchor_starts_us: Object.entries(audioAnchorMap).map(([audio_clip_instance_id, start_us]) => ({ audio_clip_instance_id, start_us })),
      }).then((snap) => {
        if (irReqSeqRef.current !== seq) return; // 过期响应丢弃防乱序
        const ids: string[] = [];
        for (const rn of snap.nodes) {
          if (rn.kind === 'character_part' && rn.visible) {
            const cid = rn.id.split(':').slice(1).join(':');
            if (visibleMouthIds.includes(cid)) ids.push(cid);
          }
        }
        setHttpIrMouthIds(ids.sort());
      }).catch(() => { /* 未保存草稿越界等预览错误由本地 IR 兜底显示 */ });
    }, 60);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, project.id, scene, timelineEvents, subtitleCues, JSON.stringify(audioAnchorMap), timeUs, visibleMouthIds.join(',')]);

  return (
    <Card size="small" title="有声同步合成预览（Web Audio 共享 AudioContext 时钟驱动声音、画面、嘴型与字幕）">
      <div
        data-testid="audio-sync-preview-player"
        data-time-us={timeUs}
        data-playing={playing ? 'true' : 'false'}
        data-active-sources={activeSources}
        data-decoded-count={decodedCount}
        data-total-clips={clips.length}
        data-ir-visible-mouth-ids={localIrVisibleMouthIds.join(',')}
        data-local-ir-error={localIrResult.error}
        data-http-ir-mouth-ids={httpIrMouthIds.join(',')}
      >
        <Space wrap size={8} style={{ marginBottom: 10 }}>
          <span data-testid="audio-sync-play-btn"><Button type="primary" onClick={() => void handlePlay()} data-testid="sync-preview-play-btn">播放</Button></span>
          <span data-testid="audio-sync-pause-btn"><Button onClick={handlePause} data-testid="sync-preview-pause-btn">暂停</Button></span>
          <span data-testid="audio-sync-stop-btn"><Button onClick={handleStop} data-testid="sync-preview-stop-btn">停止</Button></span>
          <InputNumber size="small" addonBefore="seek µs" min={0} value={seekInput} onChange={(v) => setSeekInput(v ?? 0)} data-testid="audio-sync-seek-us-input" style={{ width: 210 }} />
          <Button size="small" onClick={() => handleSeek(seekInput)} data-testid="audio-sync-seek-btn">跳转时刻</Button>
          <span style={{ fontSize: 12 }}>循环 <Switch size="small" checked={loop} onChange={setLoop} data-testid="sync-preview-loop-switch" /></span>
          <span style={{ fontSize: 12 }}>音量</span>
          <Slider min={0} max={1.5} step={0.05} value={volume} onChange={setVolume} style={{ width: 110 }} data-testid="audio-sync-volume-slider" />
          <span style={{ fontSize: 12 }}>主静音 <Switch size="small" checked={masterMuted} onChange={setMasterMuted} data-testid="sync-preview-mute-switch" /></span>
        </Space>
        <input
          type="range"
          min={0}
          max={totalDurUs}
          step={20000}
          value={Math.min(timeUs, totalDurUs)}
          onChange={(e) => handleSeek(Number(e.target.value))}
          data-testid="audio-sync-seek-slider"
          style={{ width: '100%', marginBottom: 8 }}
        />
        <div
          data-testid="audio-sync-status"
          data-time-us={timeUs}
          data-playing={playing ? 'true' : 'false'}
          data-active-sources={activeSources}
          data-visemes={JSON.stringify(visemeMapObj)}
          data-visible-mouth-ids={visibleMouthIds.join(',')}
          data-active-cue-ids={activeCueIds.join(',')}
          style={{ fontSize: 12, fontFamily: 'monospace', background: '#f8fafc', padding: '6px 8px', borderRadius: 4, marginBottom: 8 }}
        >
          游标 <span data-testid="sync-preview-time-us" data-time-us={timeUs}>{timeUs}</span> µs · {playing ? '播放中' : '已暂停/停止'} · 活动声源节点 {activeSources} · 已解码片段素材 {decodedCount}/{clips.length} · 视素 {JSON.stringify(visemeMapObj)} · 激活字幕 {activeCueIds.length} 条
        </div>
        <div data-testid="sync-preview-active-subtitles" data-count={activeCueIds.length} style={{ fontSize: 12, marginBottom: 4 }}>
          当前激活字幕：{activeCueTexts || '（无）'}
        </div>
        <div data-testid="sync-preview-visemes" style={{ fontSize: 12, marginBottom: 6 }}>
          当前角色视素：{Object.keys(visemeMapObj).length ? JSON.stringify(visemeMapObj) : '（无 lip_sync 目标）'}
        </div>
        <ScenePreviewKonva
          api={api}
          projectId={project.id}
          sceneId={scene.id}
          width={scene.width}
          height={scene.height}
          bgColor={scene.background_color}
          camera={scene.camera}
          nodes={scene.nodes}
          charactersById={charactersById}
          expressionMapsByChar={expressionMapsByChar}
          timelineEvents={timelineEvents}
          media={project.settings}
          previewTimeUs={timeUs}
          useTimelinePreview={true}
          subtitleCues={subtitleCues}
          audioAnchorStartsUs={audioAnchorMap}
          projectFonts={projectFonts}
          interactive={false}
          stageWidth={860}
          stageHeight={484}
        />
      </div>
    </Card>
  );
}

function BlockWaveformCanvas({ peaks }: { peaks: number[] }) {
  const ref = useRef<HTMLCanvasElement | null>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    const W = 240, H = 28;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = 'rgba(255,255,255,0.92)';
    const bw = W / Math.max(1, peaks.length);
    peaks.forEach((v, idx) => {
      const h = Math.max(1, Math.min(H, v * H));
      ctx.fillRect(idx * bw, (H - h) / 2, Math.max(1, bw * 0.7), h);
    });
  }, [peaks]);
  return <canvas ref={ref} width={240} height={28} data-testid="clip-block-waveform-canvas" style={{ display: 'block', width: '100%', height: 28 }} />;
}
