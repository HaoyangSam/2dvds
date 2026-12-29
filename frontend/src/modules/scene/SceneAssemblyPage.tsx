import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Button, Card, Col, Empty, Input, InputNumber, Modal, Popconfirm, Row, Select, Space, Switch, Tag, Typography, message,
} from 'antd';
import { ReloadOutlined, SaveOutlined } from '@ant-design/icons';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AssetLibraryItem, CharacterDefinition, CharacterListItem, ExpressionMapping, ProjectEntity, SceneDefinition, SceneListItem,
} from '../../api/types.ts';
import { EXPRESSION_OPTIONS } from '../../api/types.ts';
import type { HistoryScopeManager } from '../../editor/scopeHistory.ts';
import { sceneAssemblyScope } from '../../editor/scopeHistory.ts';
import {
  addSceneNodeToDraft, draftFromSceneDefinition, removeSceneNodesFromDraft, reparentSceneNodeInDraft,
  sceneDraftEquals, selectableParentOptions, setSceneNodeDisplayWidthInDraft, shiftSceneNodeLayerOrderInDraft,
  upgradeSceneAssetVersionInDraft, type SceneAssemblyDraft, type SceneTimelineDraft,
} from '../motion/stage3DraftModel.ts';
import type { ScenePreviewKonvaProps } from './ScenePreviewKonva.tsx';
import ScenePreviewKonva from './ScenePreviewKonva.tsx';

export interface SceneEditorHandle {
  sceneId: string | null;
  undo: () => boolean;
  redo: () => boolean;
  canUndo: () => boolean;
  canRedo: () => boolean;
  undoLabel: () => string | null;
  isDirty: () => boolean;
  save: () => Promise<boolean>;
}

function makeCommandId(): string {
  const bytes = new Uint8Array(12);
  globalThis.crypto.getRandomValues(bytes);
  return 'cmd_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

interface Props {
  api: ApiClient;
  project: ProjectEntity | null;
  isActive: boolean;
  sceneHistory: HistoryScopeManager<SceneAssemblyDraft>;
  timelineHistory: HistoryScopeManager<SceneTimelineDraft>;
  onRegisterActiveEditor: (handle: SceneEditorHandle | null) => void;
  onDirtyChange: (dirty: boolean) => void;
  onOpenLibrary: () => void;
}

export default function SceneAssemblyPage(props: Props) {
  const { api, project, isActive, sceneHistory, onRegisterActiveEditor, onDirtyChange } = props;
  const [list, setList] = useState<SceneListItem[]>([]);
  const [committed, setCommitted] = useState<SceneDefinition | null>(null);
  const [committedDraft, setCommittedDraft] = useState<SceneAssemblyDraft | null>(null);
  const [draft, setDraft] = useState<SceneAssemblyDraft | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [snapshotFailed, setSnapshotFailed] = useState(false);
  const [assets, setAssets] = useState<AssetLibraryItem[]>([]);
  const [characters, setCharacters] = useState<CharacterListItem[]>([]);
  const [charactersById, setCharactersById] = useState<Record<string, CharacterDefinition>>({});
  const [emByChar, setEmByChar] = useState<Record<string, ExpressionMapping[]>>({});
  const [savedTimelineEvents, setSavedTimelineEvents] = useState<SceneTimelineDraft['events']>([]);
  const [useSavedTimelinePreview, setUseSavedTimelinePreview] = useState(false);
  const [previewTimeUs, setPreviewTimeUs] = useState(0);

  const [bgPickId, setBgPickId] = useState<string | undefined>(undefined);
  const [propPickId, setPropPickId] = useState<string | undefined>(undefined);
  const [charPickId, setCharPickId] = useState<string | undefined>(undefined);
  const [createOpen, setCreateOpen] = useState(false);
  const [createName, setCreateName] = useState('新场景');
  const [switchTargetId, setSwitchTargetId] = useState<string | null>(null);
  const [switchBusy, setSwitchBusy] = useState(false);
  const [orphanConfirm, setOrphanConfirm] = useState<{ nodeId: string; eventIds: string[]; prevDraft: SceneAssemblyDraft } | null>(null);
  const [conflictModal, setConflictModal] = useState<{ serverRevision: string | null; localBase: number } | null>(null);

  const draftRef = useRef<SceneAssemblyDraft | null>(null);
  draftRef.current = draft;
  const committedDraftRef = useRef<SceneAssemblyDraft | null>(null);
  committedDraftRef.current = committedDraft;
  const committedRef = useRef<SceneDefinition | null>(null);
  committedRef.current = committed;

  const dirty = Boolean(draft && committedDraft && !sceneDraftEquals(draft, committedDraft));
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;

  useEffect(() => { onDirtyChange(dirty); }, [dirty, onDirtyChange]);

  const applyLoadedScene = useCallback((defn: SceneDefinition, clearHistory: boolean) => {
    const d = draftFromSceneDefinition(defn);
    if (clearHistory) sceneHistory.clearScope(sceneAssemblyScope(defn.id));
    setCommitted(defn);
    committedRef.current = defn;
    setCommittedDraft(d);
    committedDraftRef.current = d;
    setDraft(d);
    draftRef.current = d;
    setSnapshotFailed(false);
    setUseSavedTimelinePreview(false);
  }, [sceneHistory]);

  const loadSceneDetail = useCallback(async (sceneId: string) => {
    if (!project) return;
    const defn = await api.getScene(project.id, sceneId);
    applyLoadedScene(defn, true);
    setSelectedNodeId(null);
    try {
      const tl = await api.getSceneTimeline(project.id, sceneId);
      setSavedTimelineEvents(tl.events as unknown as SceneTimelineDraft['events']);
    } catch {
      setSavedTimelineEvents([]);
    }
  }, [api, project, applyLoadedScene]);

  const refreshList = useCallback(async () => {
    if (!project) return;
    try {
      const page = await api.listScenes(project.id, { limit: 200 });
      setList(page.items);
    } catch {
      setList([]);
    }
  }, [api, project]);

  const refreshAssetsAndChars = useCallback(async () => {    if (!project) return;
    try {
      const [ap, cp] = await Promise.all([
        api.listAssets(project.id, { asset_type: 'image', limit: 200 }),
        api.listCharacters(project.id, { limit: 200 }),
      ]);
      setAssets(ap.items);
      setCharacters(cp.items);
    } catch {
      setAssets([]);
      setCharacters([]);
    }
  }, [api, project]);

  useEffect(() => {
    if (!project) return;
    void refreshList();
    void refreshAssetsAndChars();
  }, [project?.id, refreshList, refreshAssetsAndChars]); // eslint-disable-line react-hooks/exhaustive-deps

  // 切回场景页时刷新可选素材与角色下拉候选（仅刷新候选列表，不触碰未保存本地草稿）
  useEffect(() => {
    if (isActive && project) void refreshAssetsAndChars();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isActive, project?.id]);

  // 初次挂载且尚无打开场景时自动选中列表首个场景（打开项目/恢复备份后立即可见）
  const autoPickedRef = useRef(false);
  useEffect(() => {
    if (!autoPickedRef.current && !committed && list.length > 0) {
      autoPickedRef.current = true;
      void loadSceneDetail(list[0].scene_id).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list]);

  // 角色部件定义与表情映射随场景内实例自动加载（静态预览也可正确呈现 base_expression）
  useEffect(() => {
    if (!project || !draft) return;
    const charIds = Array.from(new Set(draft.nodes.filter((n) => n.character_id).map((n) => n.character_id!)));
    for (const cid of charIds) {
      if (!charactersById[cid]) {
        api.getCharacter(project.id, cid).then((defn) => {
          setCharactersById((prev) => ({ ...prev, [cid]: defn }));
        }).catch(() => {});
      }
      if (!(cid in emByChar)) {
        api.getExpressionMap(project.id, cid).then((view) => {
          setEmByChar((prev) => ({ ...prev, [cid]: view.expressions }));
        }).catch(() => {});
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft?.nodes, project, api]);

  const applyDraftChange = useCallback((next: SceneAssemblyDraft, mergeKey: string | null, label: string) => {
    const cur = draftRef.current;
    const baseId = committedRef.current?.id;
    if (!cur || !baseId) return;
    sceneHistory.record(sceneAssemblyScope(baseId), cur, next, { merge_key: mergeKey, label });
    draftRef.current = next;
    setDraft(next);
  }, [sceneHistory]);

  const undoCurrent = useCallback((): boolean => {
    const cur = draftRef.current;
    const cid = committedRef.current?.id;
    if (!cur || !cid) return false;
    const res = sceneHistory.undo(sceneAssemblyScope(cid), cur);
    if (res.applied) {
      draftRef.current = res.state;
      setDraft(res.state);
      return true;
    }
    message.info('场景草稿无可撤销操作', 2);
    return false;
  }, [sceneHistory]);

  const redoCurrent = useCallback((): boolean => {
    const cur = draftRef.current;
    const cid = committedRef.current?.id;
    if (!cur || !cid) return false;
    const res = sceneHistory.redo(sceneAssemblyScope(cid), cur);
    if (res.applied) {
      draftRef.current = res.state;
      setDraft(res.state);
      return true;
    }
    message.info('场景草稿无可重做操作', 2);
    return false;
  }, [sceneHistory]);

  const performSave = useCallback(async (opts?: { removeOrphan?: boolean; nodesOverride?: SceneAssemblyDraft['nodes'] }): Promise<boolean> => {
    const d = draftRef.current;
    const meta = committedRef.current;
    if (!project || !d || !meta) {
      message.info('请先选择或新建一个场景');
      return false;
    }
    if (d.width % 2 !== 0 || d.height % 2 !== 0 || d.width <= 0 || d.height <= 0) {
      Modal.warning({ title: '场景尺寸不合法', content: 'width/height 必须为正偶数' });
      return false;
    }
    setSaving(true);
    try {
      const res = await api.saveScene(project.id, meta.id, {
        base_revision: meta.revision,
        command_id: makeCommandId(),
        name: d.name.trim() || '未命名场景',
        description: d.description,
        width: d.width,
        height: d.height,
        background_color: d.background_color,
        camera: d.camera,
        nodes: opts?.nodesOverride ?? d.nodes,
        remove_orphan_timeline_events: Boolean(opts?.removeOrphan),
      });
      applyLoadedScene(res.scene, false);
      setSnapshotFailed(!res.snapshot_synced);
      void refreshList();
      if (opts?.removeOrphan) {
        const tl = await api.getSceneTimeline(project.id, meta.id);
        setSavedTimelineEvents(tl.events as unknown as SceneTimelineDraft['events']);
      }
      const warnCodes = res.warnings.map((w) => w.code);
      message.success(
        res.snapshot_synced
          ? `场景已保存（revision r${res.revision}，快照已同步）${opts?.removeOrphan ? `，同步清理了 ${res.removed_timeline_event_count} 条孤立时间轴事件` : ''}`
          : `场景主表已保存到 r${res.revision}，但 JSON 快照导出失败（${warnCodes.join(',')}），数据已安全落库，可点击重试快照`,
        5,
      );
      if (res.warnings.length > 0 && warnCodes.includes('TIMELINE_ORPHAN_EVENTS_REMOVED')) {
        Modal.info({ title: '已同步清理时间轴引用事件', content: res.warnings.map((w) => w.message).join('\n') });
      }
      return true;
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409 && err.code === 'REVISION_CONFLICT') {
        const srv = err.details.find((d) => d.key === 'current_revision')?.value ?? null;
        setConflictModal({ serverRevision: srv, localBase: meta.revision });
      } else if (err instanceof ApiClientError && err.code === 'SCENE_NODE_REFERENCED_BY_TIMELINE') {
        Modal.confirm({
          title: '节点仍被时间轴事件引用（SCENE_NODE_REFERENCED_BY_TIMELINE）',
          content: `${err.message}。是否在同一事务中删除这些关联时间轴事件并保存？`,
          okText: '同步清理关联事件并保存',
          cancelText: '取消保存',
          onOk: () => performSave({ removeOrphan: true }),
        });
      } else {
        Modal.error({
          title: `场景保存失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
          content: <div data-testid="scene-save-error-text">{err instanceof Error ? err.message : String(err)}</div>,
        });
      }
      return false;
    } finally {
      setSaving(false);
    }
  }, [api, project, applyLoadedScene, refreshList]);

  // 切换场景未保存三选守卫
  const requestSwitchScene = (targetId: string) => {
    if (targetId === committed?.id) return;
    if (dirtyRef.current) {
      setSwitchTargetId(targetId);
    } else {
      void loadSceneDetail(targetId).catch((e) => message.error(String(e)));
    }
  };

  const handleDeleteSelectedNode = async () => {
    if (!draft || !selectedNodeId || !project || !committed) return;
    const nodeId = selectedNodeId;
    let referencingIds = savedTimelineEvents.filter((e) => e.target_instance_id === nodeId).map((e) => e.id);
    try {
      const tl = await api.getSceneTimeline(project.id, committed.id);
      referencingIds = (tl.events as unknown as SceneTimelineDraft['events']).filter((e) => e.target_instance_id === nodeId).map((e) => e.id);
    } catch { /* 保持已知引用 */ }
    const prevDraft = draft;
    const { next } = removeSceneNodesFromDraft(draft, [nodeId]);
    if (referencingIds.length > 0) {
      setOrphanConfirm({ nodeId, eventIds: referencingIds, prevDraft });
      // 暂存去除该节点后的草稿供确认后保存
      draftRef.current = next;
      setDraft(next);
    } else {
      applyDraftChange(next, null, '删除场景节点');
      setSelectedNodeId(null);
    }
  };

  const handleConfirmOrphanDelete = async () => {
    const d = draftRef.current;
    if (!d || !orphanConfirm) return;
    const targetId = orphanConfirm.nodeId;
    const ok = await performSave({ removeOrphan: true, nodesOverride: d.nodes });
    if (ok) {
      setOrphanConfirm(null);
      setSelectedNodeId(null);
      message.success('已确认删除节点并同步清理时间轴引用事件');
    } else {
      void targetId;
    }
  };

  // 注册编辑器句柄：仅在本页激活时接管 Ctrl+S / Ctrl+Z / Ctrl+Y
  const handle = useMemo<SceneEditorHandle>(() => ({
    sceneId: committed?.id ?? null,
    undo: undoCurrent,
    redo: redoCurrent,
    canUndo: () => (committed ? sceneHistory.canUndo(sceneAssemblyScope(committed.id)) : false),
    canRedo: () => (committed ? sceneHistory.canRedo(sceneAssemblyScope(committed.id)) : false),
    undoLabel: () => (committed ? sceneHistory.lastUndoLabel(sceneAssemblyScope(committed.id)) : null),
    isDirty: () => dirtyRef.current,
    save: () => performSave(),
  }), [committed, sceneHistory, undoCurrent, redoCurrent, performSave, draft]);

  useEffect(() => {
    onRegisterActiveEditor(isActive ? handle : null);
    return () => onRegisterActiveEditor(null);
  }, [isActive, handle, onRegisterActiveEditor]);

  const selectedNode = draft?.nodes.find((n) => n.node_id === selectedNodeId) ?? null;
  const selectedAssetMeta = selectedNode?.asset_id ? assets.find((a) => a.asset_id === selectedNode.asset_id) ?? null : null;
  const hasNewerVersion = Boolean(selectedAssetMeta && selectedNode?.asset_revision != null && selectedAssetMeta.current_revision > selectedNode.asset_revision);

  const canvasProps: ScenePreviewKonvaProps | null = project && draft ? {
    api, projectId: project.id, sceneId: committed?.id ?? 'draft_scene',
    width: draft.width, height: draft.height, bgColor: draft.background_color, camera: draft.camera,
    nodes: draft.nodes, charactersById, expressionMapsByChar: emByChar,
    timelineEvents: savedTimelineEvents, media: project.settings,
    previewTimeUs, useTimelinePreview: useSavedTimelinePreview,
    selectedNodeId, onSelectNode: setSelectedNodeId,
    onMoveNodeLocal: (nid, x, y) => {
      const cur = draftRef.current;
      if (!cur) return;
      applyDraftChange({ ...cur, nodes: cur.nodes.map((n) => (n.node_id === nid ? { ...n, transform: { ...n.transform, x, y } } : n)) }, `move:${nid}`, `移动节点 ${nid}`);
    },
    interactive: true,
  } : null;

  const bgAssets = assets.filter((a) => a.asset_type === 'image');
  const imageAssets = assets.filter((a) => a.asset_type === 'image');

  return (
    <div data-testid="scene-assembly-page" data-scene-id={committed?.id ?? ''} data-scene-revision={committed?.revision ?? 0}>
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        {useSavedTimelinePreview && (
          <Alert type="info" showIcon banner message="当前开启「按已保存时间轴预览」：拖动位置不会改动场景草稿；关闭开关即可恢复搭建编辑。" />
        )}
        <Row gutter={12}>
          <Col span={5}>
            <Card
              size="small"
              title="场景列表"
              extra={<Button size="small" type="primary" data-testid="new-scene-btn" onClick={() => { setCreateName(`场景_${list.length + 1}`); setCreateOpen(true); }}>新建场景</Button>}
            >
              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                {list.map((s) => (
                  <div
                    key={s.scene_id}
                    data-testid="scene-list-item"
                    data-scene-id={s.scene_id}
                    onClick={() => requestSwitchScene(s.scene_id)}
                    style={{
                      padding: '6px 8px', cursor: 'pointer', borderRadius: 6,
                      background: committed?.id === s.scene_id ? '#e6f4ff' : '#fafafa',
                      border: committed?.id === s.scene_id ? '1px solid #1677ff' : '1px solid #f0f0f0',
                    }}
                  >
                    <div style={{ fontWeight: committed?.id === s.scene_id ? 600 : 400 }}>{s.name} <Tag style={{ marginLeft: 4 }}>r{s.revision}</Tag></div>
                    <Typography.Text type="secondary" style={{ fontSize: 11 }}>{s.width}×{s.height} · {s.node_count} 节点</Typography.Text>
                  </div>
                ))}
                {list.length === 0 && <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无场景，点击「新建场景」创建</Typography.Text>}
                {committed && (
                  <Popconfirm title="确认删除当前场景？场景与时间轴 JSON 将移入隔离区，素材文件不受影响。" onConfirm={async () => {
                    await api.deleteScene(project!.id, committed.id);
                    sceneHistory.clearScope(sceneAssemblyScope(committed.id));
                    setCommitted(null);
                    setDraft(null);
                    setCommittedDraft(null);
                    setSelectedNodeId(null);
                    await refreshList();
                    message.success('场景已删除');
                  }}>
                    <Button size="small" danger block>删除当前场景</Button>
                  </Popconfirm>
                )}
              </Space>
            </Card>
          </Col>

          <Col span={13}>
            <Card
              size="small"
              title={committed ? `${draft?.name ?? committed.name}` : '未选择场景'}
              extra={
                <Space wrap size={6}>
                  <Button size="small" icon={<ReloadOutlined />} data-testid="refresh-scene-assets-btn" onClick={() => { void refreshList(); void refreshAssetsAndChars(); if (committed) void loadSceneDetail(committed.id); }}>刷新</Button>
                  <Button size="small" onClick={undoCurrent} data-testid="scene-undo-btn" disabled={!sceneHistory.canUndo(sceneAssemblyScope(committed?.id ?? '_'))}>撤销</Button>
                  <Button size="small" onClick={redoCurrent} data-testid="scene-redo-btn" disabled={!sceneHistory.canRedo(sceneAssemblyScope(committed?.id ?? '_'))}>重做</Button>
                  <Button type="primary" size="small" icon={<SaveOutlined />} loading={saving} disabled={!draft} onClick={() => void performSave()} data-testid="save-scene-btn">
                    手动保存场景
                  </Button>
                </Space>
              }
            >
              {draft && committed ? (
                <Space direction="vertical" size={10} style={{ width: '100%' }}>
                  <Space wrap size={8}>
                    <Tag data-testid="scene-revision-tag" color="blue">场景 revision: r{committed.revision}</Tag>
                    {dirty ? <Tag color="gold" data-testid="scene-dirty-tag">未保存更改（仅本地草稿）</Tag> : <Tag color="green" data-testid="scene-saved-tag">草稿已保存</Tag>}
                    {snapshotFailed && (
                      <Tag color="red" data-testid="scene-snapshot-failed-tag">
                        JSON 快照未同步 <Button size="small" type="link" onClick={async () => { const r = await api.retrySceneSnapshot(project!.id, committed.id); setSnapshotFailed(!r.snapshot_synced); if (r.snapshot_synced) message.success('场景快照已重试同步'); }} data-testid="retry-scene-snapshot-btn">重试快照</Button>
                      </Tag>
                    )}
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>项目 r{project?.revision}（保存场景不改变项目/角色/时间轴 revision）</Typography.Text>
                  </Space>
                  <Space wrap size={6}>
                    <Input addonBefore="场景名" size="small" style={{ width: 220 }} value={draft.name} onChange={(e) => applyDraftChange({ ...draft, name: e.target.value }, 'scene_name', '修改场景名')} data-testid="scene-name-input" />
                    <InputNumber size="small" addonBefore="宽" min={2} step={2} value={draft.width} style={{ width: 120 }} onChange={(v) => applyDraftChange({ ...draft, width: v ?? draft.width }, 'scene_w', '修改场景宽')} />
                    <InputNumber size="small" addonBefore="高" min={2} step={2} value={draft.height} style={{ width: 120 }} onChange={(v) => applyDraftChange({ ...draft, height: v ?? draft.height }, 'scene_h', '修改场景高')} />
                  </Space>
                  <Space wrap size={6} style={{ background: '#fafafa', padding: 8, borderRadius: 6 }}>
                    <Select size="small" style={{ width: 140 }} placeholder="选背景图" value={bgPickId} onChange={setBgPickId} showSearch optionFilterProp="label" data-testid="bg-asset-select"
                      options={bgAssets.map((a) => ({ value: a.asset_id, label: `${a.name} (v${a.current_revision})` }))} />
                    <Button size="small" data-testid="add-background-node-btn" onClick={() => {
                      const a = bgAssets.find((x) => x.asset_id === bgPickId);
                      if (!a) { message.info('请先选择背景图片素材'); return; }
                      const { next, nodeId } = addSceneNodeToDraft(draft, { kind: 'background_image', assetId: a.asset_id, assetRevision: a.current_revision, baseWidth: a.width ?? draft.width, baseHeight: a.height ?? draft.height, name: a.name });
                      applyDraftChange(next, null, '添加背景图');
                      setSelectedNodeId(nodeId);
                    }}>+ 背景图</Button>
                    <Select size="small" style={{ width: 140 }} placeholder="选道具图" value={propPickId} onChange={setPropPickId} showSearch optionFilterProp="label" data-testid="prop-asset-select"
                      options={imageAssets.map((a) => ({ value: a.asset_id, label: `${a.name} (v${a.current_revision})` }))} />
                    <Button size="small" data-testid="add-prop-node-btn" onClick={() => {
                      const a = imageAssets.find((x) => x.asset_id === propPickId);
                      if (!a) { message.info('请先选择道具图片素材'); return; }
                      const { next, nodeId } = addSceneNodeToDraft(draft, { kind: 'prop_image', assetId: a.asset_id, assetRevision: a.current_revision, baseWidth: a.width ?? 120, baseHeight: a.height ?? 100, name: a.name });
                      applyDraftChange(next, null, '添加道具图');
                      setSelectedNodeId(nodeId);
                    }}>+ 道具图</Button>
                    <Select size="small" style={{ width: 150 }} placeholder="选角色" value={charPickId} onChange={setCharPickId} showSearch optionFilterProp="label" data-testid="char-pick-select"
                      options={characters.map((c) => ({ value: c.character_id, label: `${c.name} (${c.lod_label})` }))} />
                    <Button size="small" data-testid="add-character-node-btn" onClick={() => {
                      const c = characters.find((x) => x.character_id === charPickId);
                      if (!c) { message.info('请先选择角色'); return; }
                      const { next, nodeId } = addSceneNodeToDraft(draft, { kind: 'character_instance', characterId: c.character_id, baseWidth: 120, baseHeight: 120, name: c.name });
                      applyDraftChange(next, null, '放置角色实例');
                      setSelectedNodeId(nodeId);
                    }}>+ 角色实例</Button>
                    <Button size="small" type="link" onClick={props.onOpenLibrary}>去素材库上传</Button>
                  </Space>
                  <Space wrap size={8}>
                    <Switch size="small" checked={useSavedTimelinePreview} onChange={setUseSavedTimelinePreview} data-testid="scene-preview-timeline-switch" />
                    <Typography.Text style={{ fontSize: 12 }}>按已保存时间轴预览</Typography.Text>
                    <InputNumber size="small" min={0} step={100000} addonBefore="预览 µs" value={previewTimeUs} style={{ width: 190 }} onChange={(v) => setPreviewTimeUs(v ?? 0)} data-testid="scene-preview-time-input" />
                  </Space>
                  {canvasProps && <ScenePreviewKonva {...canvasProps} />}
                </Space>
              ) : (
                <Empty description="请选择左侧场景或点击「新建场景」（新建场景默认尺寸继承项目尺寸）" />
              )}
            </Card>
          </Col>

          <Col span={6}>
            <Card size="small" title="节点与属性">
              {draft && (
                <Space wrap size={4} style={{ marginBottom: 8 }}>
                  {draft.nodes.map((n) => (
                    <Tag
                      key={n.node_id}
                      color={selectedNodeId === n.node_id ? 'blue' : undefined}
                      style={{ cursor: 'pointer' }}
                      onClick={() => setSelectedNodeId(n.node_id)}
                      data-testid="scene-node-chip"
                      data-node-id={n.node_id}
                    >
                      {n.name}
                    </Tag>
                  ))}
                </Space>
              )}
              {selectedNode && draft ? (
                <Space direction="vertical" size={8} style={{ width: '100%' }}>
                  <Typography.Text strong>{selectedNode.name}（{selectedNode.node_kind}）</Typography.Text>
                  <Input size="small" addonBefore="名称" value={selectedNode.name} onChange={(e) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, name: e.target.value } : n) }, `nn:${selectedNode.node_id}`, '节点改名')} />
                  {selectedNode.asset_id && (
                    <div>
                      <div style={{ fontSize: 12 }}>钉住素材版本：<Tag data-testid="node-asset-revision-tag">v{selectedNode.asset_revision}</Tag></div>
                      {hasNewerVersion ? (
                        <Space direction="vertical" size={4} style={{ marginTop: 4 }}>
                          <Tag color="orange" data-testid="scene-node-new-version-tag">素材已有新版本 v{selectedAssetMeta!.current_revision}</Tag>
                          <Button size="small" type="primary" ghost data-testid="upgrade-scene-node-asset-btn" onClick={() => {
                            const res = upgradeSceneAssetVersionInDraft(draftRef.current!, selectedNode.asset_id!, selectedAssetMeta!.current_revision);
                            applyDraftChange(res.next, null, '显式升级素材版本');
                            message.info(`已升级 ${res.upgradedNodeIds.length} 个节点的素材版本绑定到 v${selectedAssetMeta!.current_revision}（仅本地草稿，保存后生效）`);
                          }}>升级到最新素材版本</Button>
                        </Space>
                      ) : (
                        <Button size="small" disabled style={{ marginTop: 4 }}>已是最新素材版本</Button>
                      )}
                    </div>
                  )}
                  {selectedNode.node_kind === 'character_instance' && (
                    <>
                    <span style={{ fontSize: 12 }}>基础表情</span>
                    <Select
                      size="small" style={{ width: '100%' }} value={selectedNode.base_expression}
                      options={EXPRESSION_OPTIONS.map((e) => ({ value: e, label: `base_expression: ${e}` }))}
                      onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, base_expression: v } : n) }, null, '修改基础表情')}
                      data-testid="node-prop-base-expression"
                    />
                    </>
                  )}
                  <Space wrap size={6}>
                    <InputNumber size="small" addonBefore="X" value={round4(selectedNode.transform.x)} style={{ width: 130 }} onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, x: v ?? 0 } } : n) }, `x:${selectedNode.node_id}`, '改 X')} data-testid="node-prop-x" />
                    <InputNumber size="small" addonBefore="Y" value={round4(selectedNode.transform.y)} style={{ width: 130 }} onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, y: v ?? 0 } } : n) }, `y:${selectedNode.node_id}`, '改 Y')} data-testid="node-prop-y" />
                    <InputNumber size="small" addonBefore="角度" value={round4(selectedNode.transform.rotation)} style={{ width: 130 }} onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, rotation: v ?? 0 } } : n) }, `rot:${selectedNode.node_id}`, '改角度')} data-testid="node-prop-rotation" />
                    <InputNumber size="small" addonBefore="显示宽" value={round4(selectedNode.geometry.base_width * Math.abs(selectedNode.transform.scale_x))} style={{ width: 150 }} onChange={(v) => { if (v != null && v > 0) applyDraftChange(setSceneNodeDisplayWidthInDraft(draftRef.current!, selectedNode.node_id, v), `dw:${selectedNode.node_id}`, '改显示宽'); }} data-testid="node-prop-display-width" />
                  </Space>
                  <div style={{ fontSize: 11, color: '#888' }}>
                    基础几何 base_width={selectedNode.geometry.base_width} × base_height={selectedNode.geometry.base_height}（显示宽修改只换算 scale_x/scale_y，不改 base 尺寸）
                  </div>
                  <Space size={6}>
                    <span style={{ fontSize: 12 }}>父节点：</span>
                    <Select
                      size="small" style={{ width: 180 }} value={selectedNode.parent_node_id ?? ''}
                      options={[{ value: '', label: '（无父级 · 根层）' }, ...selectableParentOptions(draft, selectedNode.node_id).map((n) => ({ value: n.node_id, label: n.name }))]}
                      onChange={(v) => applyDraftChange(reparentSceneNodeInDraft(draftRef.current!, selectedNode.node_id, v || null), null, '重设父节点')}
                      data-testid="node-prop-parent-select"
                    />
                  </Space>
                  <Space size={6}>
                    <span style={{ fontSize: 12 }}>锁比例：</span>
                    <Switch size="small" checked={selectedNode.transform.lock_aspect_ratio} onChange={(c) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, lock_aspect_ratio: c } } : n) }, null, '切换锁比例')} data-testid="node-prop-lock-aspect" />
                    <Button size="small" onClick={() => applyDraftChange(shiftSceneNodeLayerOrderInDraft(draft, selectedNode.node_id, -1), null, '上移图层')}>上移层</Button>
                    <Button size="small" onClick={() => applyDraftChange(shiftSceneNodeLayerOrderInDraft(draft, selectedNode.node_id, 1), null, '下移图层')}>下移层</Button>
                  </Space>
                  <Button size="small" danger block onClick={() => void handleDeleteSelectedNode()} data-testid="delete-scene-node-btn">删除选中节点</Button>
                </Space>
              ) : (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>在画布或上方标签中选择节点以编辑位置/旋转/显示宽/父子关系。</Typography.Text>
              )}
            </Card>
          </Col>
        </Row>
      </Space>

      {/* 新建场景（立即在服务端建立 r1，默认尺寸继承项目） */}
      <Modal
        title="新建场景"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        okText="创建场景"
        cancelText="取消"
        data-testid="create-scene-modal"
        onOk={async () => {
          if (!project) return;
          try {
            const res = await api.createScene(project.id, { name: createName.trim() || '新场景', command_id: makeCommandId() });
            setCreateOpen(false);
            await refreshList();
            applyLoadedScene(res.scene, true);
            setSelectedNodeId(null);
            message.success(`场景「${res.scene.name}」已创建（r${res.scene.revision}，默认尺寸 ${res.scene.width}×${res.scene.height}）`);
          } catch (err) {
            Modal.error({ title: '新建场景失败', content: err instanceof Error ? err.message : String(err) });
          }
        }}
      >
        <Input addonBefore="场景名称" value={createName} onChange={(e) => setCreateName(e.target.value)} data-testid="new-scene-name-input" />
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>尺寸默认继承项目 {project?.settings.width}×{project?.settings.height}，可在属性栏改为其他正偶数。</Typography.Text>
      </Modal>

      {/* 切换场景未保存三选守卫 */}
      <Modal
        title="当前场景有未保存草稿，切换前请选择"
        open={switchTargetId !== null}
        onCancel={() => setSwitchTargetId(null)}
        footer={[
          <Button key="c" onClick={() => setSwitchTargetId(null)} data-testid="scene-switch-cancel-btn">取消</Button>,
          <Button key="d" danger loading={switchBusy} data-testid="scene-switch-discard-btn" onClick={async () => {
            const t = switchTargetId;
            setSwitchTargetId(null);
            if (t) await loadSceneDetail(t);
          }}>放弃更改并继续</Button>,
          <Button key="s" type="primary" loading={switchBusy} data-testid="scene-switch-save-btn" onClick={async () => {
            setSwitchBusy(true);
            const ok = await performSave();
            setSwitchBusy(false);
            const t = switchTargetId;
            setSwitchTargetId(null);
            if (ok && t) await loadSceneDetail(t);
          }}>保存并继续</Button>,
        ]}
      >
        <Alert type="warning" showIcon message="本地草稿尚未写入 SQLite，不会自动提交。" />
      </Modal>

      {/* 删除被时间轴引用节点的确认框 */}
      <Modal
        title="该节点被时间轴事件引用"
        open={orphanConfirm !== null}
        onCancel={() => {
          if (orphanConfirm) {
            draftRef.current = orphanConfirm.prevDraft;
            setDraft(orphanConfirm.prevDraft);
          }
          setOrphanConfirm(null);
        }}
        footer={[
          <Button key="cancel" onClick={() => { if (orphanConfirm) { draftRef.current = orphanConfirm.prevDraft; setDraft(orphanConfirm.prevDraft); } setOrphanConfirm(null); }} data-testid="cancel-delete-referenced-node-btn">取消（恢复节点草稿）</Button>,
          <Button key="ok" type="primary" danger loading={saving} onClick={() => void handleConfirmOrphanDelete()} data-testid="confirm-delete-referenced-node-btn">确认删除节点并清理关联事件</Button>,
        ]}
      >
        <div data-testid="orphan-node-confirm-content">
          该场景节点正被 <strong>{orphanConfirm?.eventIds.length ?? 0}</strong> 条已保存时间轴事件引用（事件 ID：{(orphanConfirm?.eventIds ?? []).join(', ')}）。确认后将在同一事务中删除该节点及这些关联时间轴事件，场景 revision +1 且时间轴 JSON 同步更新。
        </div>
      </Modal>

      {/* 乐观锁冲突 Modal */}
      <Modal
        title="保存场景被拦截：版本冲突（409 REVISION_CONFLICT）"
        open={conflictModal !== null}
        onCancel={() => setConflictModal(null)}
        footer={[
          <Button key="keep" onClick={() => setConflictModal(null)} data-testid="scene-conflict-keep-btn">取消（保留本地草稿）</Button>,
          <Button key="load" type="primary" onClick={async () => { const id = committed?.id; setConflictModal(null); if (id) await loadSceneDetail(id); }} data-testid="scene-conflict-reload-btn">加载服务端最新版本（丢弃本地未保存修改）</Button>,
        ]}
      >
        <Alert type="error" showIcon message={`服务端当前 revision：${conflictModal?.serverRevision ?? '未知'}；本地 base_revision：${conflictModal?.localBase ?? '-'}`} description="后端拒绝了过期写入，服务端数据未被覆盖。" />
      </Modal>
    </div>
  );
}
