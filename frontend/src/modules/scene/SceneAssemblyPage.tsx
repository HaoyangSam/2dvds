import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Button, Card, Col, Empty, Input, InputNumber, Modal, Popconfirm, Row, Select, Space, Switch, Tag, Typography, message,
} from 'antd';
import { ReloadOutlined, SaveOutlined } from '@ant-design/icons';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AssetLibraryItem, CharacterDefinition, CharacterListItem, ColorValueData, ExpressionMapping, ProjectEntity, ProjectFontItem,
  SceneDefinition, SceneListItem, SceneNode, TextKind, TextNodeLayoutItem, TextStyleData,
} from '../../api/types.ts';
import { EXPRESSION_OPTIONS } from '../../api/types.ts';
import type { HistoryScopeManager } from '../../editor/scopeHistory.ts';
import { sceneAssemblyScope } from '../../editor/scopeHistory.ts';
import {
  addSceneNodeToDraft, draftFromSceneDefinition, removeSceneNodesFromDraft, reparentSceneNodeInDraft,
  sceneDraftEquals, selectableParentOptions, setSceneNodeDisplayWidthInDraft, shiftSceneNodeLayerOrderInDraft,
  upgradeSceneAssetVersionInDraft, type SceneAssemblyDraft, type SceneTimelineDraft,
} from '../motion/stage3DraftModel.ts';
import { createTextSceneNode, sceneNodeToTextEntity } from '../text/textPreviewModel.ts';
import { makeId } from '../character/characterDraftModel.ts';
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

const TEXT_KIND_LABELS: Record<TextKind, string> = { title: '标题', subtitle: '字幕', label: '标签', dialogue: '对白' };

function colorToHex(c: ColorValueData): string {
  const to2 = (v: number) => Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16).padStart(2, '0');
  return `#${to2(c.r)}${to2(c.g)}${to2(c.b)}`;
}

function hexToColor(hex: string, a = 1): ColorValueData {
  const h = hex.replace('#', '');
  const r = parseInt(h.slice(0, 2), 16) / 255;
  const g = parseInt(h.slice(2, 4), 16) / 255;
  const b = parseInt(h.slice(4, 6), 16) / 255;
  return { r, g, b, a };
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
  onOpenFontPanel?: () => void;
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
  const [projectFonts, setProjectFonts] = useState<ProjectFontItem[]>([]);
  const [textLayouts, setTextLayouts] = useState<Record<string, TextNodeLayoutItem>>({});
  const [textKindPick, setTextKindPick] = useState<TextKind>('title');
  const [textLayoutRefresh, setTextLayoutRefresh] = useState(0);
  const [sampleLoading, setSampleLoading] = useState(false);
  const [sampleModal, setSampleModal] = useState<{ url: string; fontStatus: string; lineCount: number } | null>(null);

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

  const refreshFonts = useCallback(async () => {
    if (!project) return;
    try {
      const page = await api.listProjectFonts(project.id, { limit: 200 });
      setProjectFonts(page.items);
    } catch {
      setProjectFonts([]);
    }
  }, [api, project]);

  useEffect(() => {
    if (!project) return;
    void refreshFonts();
  }, [project?.id, refreshFonts]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (isActive && project) void refreshFonts();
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

  const performSave = useCallback(async (opts?: { removeOrphan?: boolean; removeOrphanSubtitle?: boolean; nodesOverride?: SceneAssemblyDraft['nodes'] }): Promise<boolean> => {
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
        remove_orphan_subtitle_cues: Boolean(opts?.removeOrphanSubtitle),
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
      } else if (err instanceof ApiClientError && err.code === 'SCENE_NODE_REFERENCED_BY_SUBTITLE') {
        Modal.confirm({
          title: '文字节点仍被字幕句引用（SCENE_NODE_REFERENCED_BY_SUBTITLE）',
          content: `${err.message}。确认后将在同一事务中删除引用这些文字节点的字幕句并保存场景（字幕轨 revision 也会提升）。`,
          okText: '同步删除引用字幕句并保存',
          cancelText: '取消保存',
          onOk: () => performSave({ removeOrphan: opts?.removeOrphan, removeOrphanSubtitle: true, nodesOverride: opts?.nodesOverride }),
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

  const patchTextStyle = (updater: (s: TextStyleData) => TextStyleData, mergeKey: string | null, label: string) => {
    if (!draft || !selectedNode || !selectedNode.text) return;
    applyDraftChange({
      ...draft,
      nodes: draft.nodes.map((n) => (n.node_id === selectedNode.node_id && n.text ? { ...n, text: { ...n.text, style: updater(n.text.style) } } : n)),
    }, mergeKey, label);
  };

  const addTextNode = () => {
    if (!draft) return;
    if (projectFonts.length === 0) {
      Modal.warning({
        title: '项目尚未登记任何字体，无法创建文字节点',
        content: '请前往「项目主页 → 字体管理」导入字体或登记系统字体后再创建文字，系统不会替你猜测或替换字体。',
      });
      return;
    }
    const pf = projectFonts.find((f) => f.is_default) ?? projectFonts[0];
    const isTitle = textKindPick === 'title';
    const isSub = textKindPick === 'subtitle';
    const countSame = draft.nodes.filter((n) => n.node_kind === 'text').length;
    const node = createTextSceneNode({
      nodeId: makeId('sno'),
      name: `${TEXT_KIND_LABELS[textKindPick]}_${countSame + 1}`,
      textKind: textKindPick,
      content: isTitle ? '新建标题文字' : isSub ? '字幕占位文本' : TEXT_KIND_LABELS[textKindPick],
      font: { font_id: pf.font_id, source_type: pf.source_type },
      baseWidth: Math.round(draft.width * 0.6),
      baseHeight: isTitle || isSub ? 120 : 96,
      x: draft.camera?.x ?? 0,
      y: (draft.camera?.y ?? 0) + (isTitle ? -Math.round(draft.height * 0.28) : isSub ? Math.round(draft.height * 0.32) : 0),
      layerOrder: Math.max(0, ...draft.nodes.filter((n) => n.parent_node_id === null).map((n) => n.layer.layer_order)) + 1,
    });
    applyDraftChange({ ...draft, nodes: [...draft.nodes, node] }, null, '添加文字节点');
    setSelectedNodeId(node.node_id);
    message.info(`已添加${TEXT_KIND_LABELS[textKindPick]}文字节点（字体：${pf.family_name}，仅本地草稿，保存后生效）`);
  };

  const openTextSampleModal = async () => {
    const n = draftRef.current?.nodes.find((x) => x.node_id === selectedNodeId);
    if (!project || !n || n.node_kind !== 'text' || !n.text) return;
    setSampleLoading(true);
    try {
      const res = await api.renderTextPreviewPng(project.id, { entity: sceneNodeToTextEntity(n), scale: 1 });
      if (sampleModal) URL.revokeObjectURL(sampleModal.url);
      const url = URL.createObjectURL(res.blob);
      setSampleModal({ url, fontStatus: res.fontStatus, lineCount: res.lineCount });
    } catch (err) {
      Modal.error({
        title: `样张渲染失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`,
        content: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSampleLoading(false);
    }
  };

  const selTextItem = selectedNode?.node_kind === 'text' ? textLayouts[selectedNode.node_id] : undefined;
  const selTextPf = selectedNode?.text ? projectFonts.find((f) => f.font_id === selectedNode.text!.style.font.font_id) : undefined;
  const selTextMissing = selectedNode?.text ? (selTextItem ? selTextItem.font_status === 'missing' : Boolean(projectFonts.length > 0 && !selTextPf)) : false;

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
                  <Space wrap size={6} style={{ background: '#f9f5ff', padding: 8, borderRadius: 6 }}>
                    <Select size="small" style={{ width: 150 }} value={textKindPick} onChange={setTextKindPick} data-testid="text-kind-select"
                      options={(['title', 'subtitle', 'label', 'dialogue'] as TextKind[]).map((k) => ({ value: k, label: `${k} ${TEXT_KIND_LABELS[k]}` }))} />
                    <Button size="small" type="primary" ghost data-testid="add-text-node-btn" onClick={addTextNode}>+ 文字</Button>
                    {projectFonts.length > 0 ? (
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        默认字体：{(projectFonts.find((f) => f.is_default) ?? projectFonts[0]).family_name}（项目内已登记 {projectFonts.length} 款）
                      </Typography.Text>
                    ) : (
                      <Typography.Text type="warning" style={{ fontSize: 12 }}>项目暂无已登记字体，创建文字前请先在字体管理中导入或登记</Typography.Text>
                    )}
                  </Space>
                  <Space wrap size={8}>
                    <Switch size="small" checked={useSavedTimelinePreview} onChange={setUseSavedTimelinePreview} data-testid="scene-preview-timeline-switch" />
                    <Typography.Text style={{ fontSize: 12 }}>按已保存时间轴预览</Typography.Text>
                    <InputNumber size="small" min={0} step={100000} addonBefore="预览 µs" value={previewTimeUs} style={{ width: 190 }} onChange={(v) => setPreviewTimeUs(v ?? 0)} data-testid="scene-preview-time-input" />
                  </Space>
                  {selectedNode && selectedNode.node_kind === 'text' && selectedNode.text && (
                    <Space direction="vertical" size={4} style={{ width: '100%' }} data-testid="text-node-alerts" data-selected-node-id={selectedNode.node_id}>
                      <Space wrap size={6}>
                        <Button size="small" data-testid="text-sample-png-btn" loading={sampleLoading} onClick={() => void openTextSampleModal()}>后端真实字体样张</Button>
                        <Button size="small" data-testid="recheck-text-layout-btn" onClick={() => setTextLayoutRefresh((n) => n + 1)}>重新检测排版与字体</Button>
                        <Tag data-testid="text-overflow-summary-tag" color={selTextItem?.layout?.overflowed ? 'red' : 'default'}>
                          {selTextItem?.layout ? (selTextItem.layout.overflowed ? `overflow=true overflow_px_y=${Math.round(selTextItem.layout.overflow_px_y)}` : 'overflow=false') : 'layout 加载中'}
                        </Tag>
                      </Space>
                      {selTextMissing && (
                        <Alert
                          type="error" showIcon data-testid="text-missing-font-alert"
                          message="字体缺失：画布未使用任何替代字体绘制正文"
                          description={
                            <Space direction="vertical" size={4}>
                              <span>{selTextItem?.message || '未在当前项目字体列表中找到引用字体'}。请前往「项目主页 → 字体管理」恢复字体文件或重新导入/登记。</span>
                              {props.onOpenFontPanel && <Button size="small" onClick={props.onOpenFontPanel} data-testid="goto-font-panel-btn">去字体面板</Button>}
                            </Space>
                          }
                        />
                      )}
                      {selTextItem?.layout?.overflowed && selectedNode.text.style.overflow_policy === 'warn' && (
                        <Alert
                          type="warning" showIcon data-testid="text-overflow-alert"
                          message={`文本溢出警告（overflow_policy='warn'）：横向超出 ${round4(selTextItem.layout.overflow_px_x)}px，纵向超出 ${round4(selTextItem.layout.overflow_px_y)}px`}
                          description="未开启省略截断，文字超出文本框区域不会被裁掉；可扩大文本框、缩小字号或切换为 ellipsis。"
                        />
                      )}
                      {selTextItem?.layout?.truncated && (
                        <Alert
                          type="info" showIcon data-testid="text-ellipsis-alert"
                          message={`省略截断提示：已省略 ${selTextItem.layout.truncated_graphemes} 个字符（非阻断，不计入预检溢出）`}
                          description={`保留可见 ${selTextItem.layout.rendered_grapheme_count} / ${selTextItem.layout.total_grapheme_count} 个字形，末尾以 … 标识。`}
                        />
                      )}
                      {selTextItem && (selTextItem.unsupported_characters.length > 0 || selTextItem.unsupported_features.length > 0) && (
                        <Alert
                          type="warning" showIcon data-testid="text-unsupported-alert"
                          message="字体不支持部分字符或复杂塑形特征"
                          description={
                            <span>
                              {selTextItem.unsupported_characters.length > 0 && (
                                <span>缺字：{selTextItem.unsupported_characters.slice(0, 12).map((c) => `${c.character}(${c.codepoint_hex})`).join(' ')} </span>
                              )}
                              {selTextItem.unsupported_features.length > 0 && <span>特征：{selTextItem.unsupported_features.join(', ')}</span>}
                            </span>
                          }
                        />
                      )}
                    </Space>
                  )}
                  {canvasProps && (
                    <ScenePreviewKonva
                      {...canvasProps}
                      projectFonts={projectFonts}
                      textLayoutRefreshToken={textLayoutRefresh}
                      onTextLayoutItemsChange={setTextLayouts}
                    />
                  )}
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
                      {n.node_kind === 'text' ? `📝 ${n.name} · ${n.text?.text_kind ?? 'text'}` : n.name}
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
                  {selectedNode.node_kind === 'text' && selectedNode.text && (() => {
                    const tc = selectedNode.text;
                    const st = tc.style;
                    const patchText = (updater: (t: NonNullable<SceneNode['text']>) => NonNullable<SceneNode['text']>, mk: string | null, label: string) => {
                      applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => (n.node_id === selectedNode.node_id ? { ...n, text: updater(n.text ?? tc) } : n)) }, mk, label);
                    };
                    const colorInput = (val: ColorValueData, onChange: (c: ColorValueData) => void, testId: string) => (
                      <input type="color" value={colorToHex(val)} data-testid={testId} onChange={(e) => onChange(hexToColor(e.target.value, val.a))} style={{ width: 42, height: 24, padding: 0, border: '1px solid #d9d9d9' }} />
                    );
                    return (
                      <Card size="small" title="文字内容与样式（仅本地草稿）" style={{ background: '#fcfcff' }} data-testid="text-style-panel">
                        <Space direction="vertical" size={6} style={{ width: '100%' }}>
                          <Space wrap size={4}>
                            <span style={{ fontSize: 12 }}>文字类型</span>
                            <Select
                              size="small" style={{ width: 175 }} value={tc.text_kind} data-testid="text-kind-prop-select"
                              onChange={(v) => patchText((x) => ({ ...x, text_kind: v }), null, '切换 text_kind')}
                              options={(['title', 'subtitle', 'label', 'dialogue'] as TextKind[]).map((k) => ({ value: k, label: `${k}（${TEXT_KIND_LABELS[k]}）` }))}
                            />
                          </Space>
                          <Input.TextArea
                            size="small" autoSize={{ minRows: 3, maxRows: 8 }} value={tc.content}
                            onChange={(e) => patchText((t) => ({ ...t, content: e.target.value }), `tc:${selectedNode.node_id}`, '修改文字内容')}
                            data-testid="text-content-input"
                          />
                          <Space wrap size={4}>
                            <span style={{ fontSize: 12 }}>字体：</span>
                            <Select
                              size="small" style={{ width: 200 }} value={st.font.font_id} data-testid="text-font-select"
                              onChange={(fid) => {
                                const pf = projectFonts.find((f) => f.font_id === fid);
                                if (pf) patchTextStyle((s) => ({ ...s, font: { font_id: pf.font_id, source_type: pf.source_type } }), null, '更换文字字体');
                              }}
                              options={[
                                ...(projectFonts.some((f) => f.font_id === st.font.font_id) ? [] : [{ value: st.font.font_id, label: `缺失字体 ${st.font.font_id}`, disabled: true }]),
                                ...projectFonts.map((f) => ({ value: f.font_id, label: `${f.family_name} (${f.source_type === 'system' ? '系统' : '导入'})` })),
                              ]}
                            />
                            {selTextMissing && <Tag color="red" data-testid="text-font-missing-tag">字体缺失</Tag>}
                          </Space>
                          <Space wrap size={4}>
                            <InputNumber size="small" addonBefore="字号" min={4} value={st.font_size_px} style={{ width: 125 }} onChange={(v) => v != null && v > 0 && patchTextStyle((s) => ({ ...s, font_size_px: v }), `fs:${selectedNode.node_id}`, '改字号')} data-testid="text-font-size" />
                            <InputNumber size="small" addonBefore="字重" min={100} max={900} step={100} value={st.font_weight} style={{ width: 135 }} onChange={(v) => v != null && patchTextStyle((s) => ({ ...s, font_weight: v }), `fw:${selectedNode.node_id}`, '改字重')} data-testid="text-font-weight" />
                            <span style={{ fontSize: 12 }}>斜体</span>
                            <Switch size="small" checked={st.italic} onChange={(c) => patchTextStyle((s) => ({ ...s, italic: c }), null, '切换斜体')} data-testid="text-font-italic" />
                          </Space>
                          <Space wrap size={4}>
                            <span style={{ fontSize: 12 }}>填充</span>{colorInput(st.fill_color, (c) => patchTextStyle((s) => ({ ...s, fill_color: c }), null, '改填充色'), 'text-fill-color')}
                            <span style={{ fontSize: 12 }}>不透明度</span>
                            <InputNumber size="small" min={0} max={1} step={0.1} value={st.opacity} style={{ width: 90 }} onChange={(v) => v != null && patchTextStyle((s) => ({ ...s, opacity: v }), `op:${selectedNode.node_id}`, '改文字不透明度')} data-testid="text-style-opacity" />
                          </Space>
                          <Space wrap size={4}>
                            <span style={{ fontSize: 12 }}>描边</span>
                            <Switch size="small" checked={st.stroke !== null} onChange={(c) => patchTextStyle((s) => ({ ...s, stroke: c ? (s.stroke ?? { color: { r: 0, g: 0, b: 0, a: 1 }, width_px: 2 }) : null }), null, '切换描边')} data-testid="text-stroke-enabled" />
                            {st.stroke && (
                              <>
                                {colorInput(st.stroke.color, (c) => patchTextStyle((s) => ({ ...s, stroke: s.stroke ? { ...s.stroke, color: c } : s.stroke }), null, '改描边色'), 'text-stroke-color')}
                                <InputNumber size="small" addonBefore="宽" min={0.1} step={0.5} value={st.stroke.width_px} style={{ width: 105 }} onChange={(v) => v != null && v > 0 && patchTextStyle((s) => ({ ...s, stroke: s.stroke ? { ...s.stroke, width_px: v } : s.stroke }), `sw:${selectedNode.node_id}`, '改描边宽')} data-testid="text-stroke-width" />
                              </>
                            )}
                          </Space>
                          <Space wrap size={4}>
                            <span style={{ fontSize: 12 }}>阴影</span>
                            <Switch size="small" checked={st.shadow !== null} onChange={(c) => patchTextStyle((s) => ({ ...s, shadow: c ? (s.shadow ?? { color: { r: 0, g: 0, b: 0, a: 0.6 }, offset_x_px: 2, offset_y_px: 2, blur_px: 4 }) : null }), null, '切换阴影')} data-testid="text-shadow-enabled" />
                            {st.shadow && (
                              <>
                                {colorInput(st.shadow.color, (c) => patchTextStyle((s) => ({ ...s, shadow: s.shadow ? { ...s.shadow, color: c } : s.shadow }), null, '改阴影色'), 'text-shadow-color')}
                                <InputNumber size="small" addonBefore="X" value={st.shadow.offset_x_px} style={{ width: 95 }} onChange={(v) => patchTextStyle((s) => ({ ...s, shadow: s.shadow ? { ...s.shadow, offset_x_px: v ?? 0 } : s.shadow }), `sdx:${selectedNode.node_id}`, '改阴影X')} data-testid="text-shadow-dx" />
                                <InputNumber size="small" addonBefore="Y" value={st.shadow.offset_y_px} style={{ width: 95 }} onChange={(v) => patchTextStyle((s) => ({ ...s, shadow: s.shadow ? { ...s.shadow, offset_y_px: v ?? 0 } : s.shadow }), `sdy:${selectedNode.node_id}`, '改阴影Y')} data-testid="text-shadow-dy" />
                                <InputNumber size="small" addonBefore="模糊" min={0} value={st.shadow.blur_px} style={{ width: 105 }} onChange={(v) => patchTextStyle((s) => ({ ...s, shadow: s.shadow ? { ...s.shadow, blur_px: Math.max(0, v ?? 0) } : s.shadow }), `sbl:${selectedNode.node_id}`, '改阴影模糊')} data-testid="text-shadow-blur" />
                              </>
                            )}
                          </Space>
                          <Space wrap size={4}>
                            <InputNumber size="small" addonBefore="字间距" step={0.5} value={st.letter_spacing_px} style={{ width: 130 }} onChange={(v) => v != null && patchTextStyle((s) => ({ ...s, letter_spacing_px: v }), `ls:${selectedNode.node_id}`, '改字间距')} data-testid="text-letter-spacing" />
                            <InputNumber size="small" addonBefore="行距" min={0.5} step={0.05} value={st.line_height_ratio} style={{ width: 120 }} onChange={(v) => v != null && v > 0 && patchTextStyle((s) => ({ ...s, line_height_ratio: v }), `lh:${selectedNode.node_id}`, '改行距')} data-testid="text-line-height" />
                          </Space>
                          <Space wrap size={4}>
                            <Select size="small" style={{ width: 115 }} value={st.align_horizontal} onChange={(v) => patchTextStyle((s) => ({ ...s, align_horizontal: v }), null, '改水平对齐')} data-testid="text-align-h"
                              options={[{ value: 'left', label: '左对齐' }, { value: 'center', label: '居中' }, { value: 'right', label: '右对齐' }]} />
                            <Select size="small" style={{ width: 115 }} value={st.align_vertical} onChange={(v) => patchTextStyle((s) => ({ ...s, align_vertical: v }), null, '改垂直对齐')} data-testid="text-align-v"
                              options={[{ value: 'top', label: '顶部对齐' }, { value: 'middle', label: '垂直居中' }, { value: 'bottom', label: '底部对齐' }]} />
                            <span style={{ fontSize: 12 }}>自动换行</span>
                            <Switch size="small" checked={st.wrap} onChange={(c) => patchTextStyle((s) => ({ ...s, wrap: c }), null, '切换自动换行')} data-testid="text-wrap-switch" />
                          </Space>
                          <Space wrap size={4}>
                            <span style={{ fontSize: 12 }}>溢出策略</span>
                            <Select size="small" style={{ width: 130 }} value={st.overflow_policy} onChange={(v) => patchTextStyle((s) => ({ ...s, overflow_policy: v }), null, '改溢出策略')} data-testid="text-overflow-policy"
                              options={[{ value: 'warn', label: 'warn 警告' }, { value: 'ellipsis', label: 'ellipsis 省略' }]} />
                            <span style={{ fontSize: 12 }}>框模式</span>
                            <Select size="small" style={{ width: 115 }} value={tc.box_mode} onChange={(v) => patchText((t) => ({ ...t, box_mode: v }), null, '改 box_mode')} data-testid="text-box-mode"
                              options={[{ value: 'fixed', label: 'fixed 固定框' }, { value: 'auto', label: 'auto 自适应' }]} />
                          </Space>
                          <Space wrap size={4}>
                            <InputNumber size="small" addonBefore="基础宽" min={1} value={selectedNode.geometry.base_width} style={{ width: 135 }} onChange={(v) => v != null && v > 0 && applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, geometry: { ...n.geometry, base_width: v } } : n) }, `bw:${selectedNode.node_id}`, '改基础几何宽')} data-testid="text-base-width" />
                            <InputNumber size="small" addonBefore="基础高" min={1} value={selectedNode.geometry.base_height} style={{ width: 135 }} onChange={(v) => v != null && v > 0 && applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, geometry: { ...n.geometry, base_height: v } } : n) }, `bh:${selectedNode.node_id}`, '改基础几何高')} data-testid="text-base-height" />
                          </Space>
                        </Space>
                      </Card>
                    );
                  })()}
                  <Space wrap size={6}>
                    <InputNumber size="small" addonBefore="X" value={round4(selectedNode.transform.x)} style={{ width: 130 }} onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, x: v ?? 0 } } : n) }, `x:${selectedNode.node_id}`, '改 X')} data-testid="node-prop-x" />
                    <InputNumber size="small" addonBefore="Y" value={round4(selectedNode.transform.y)} style={{ width: 130 }} onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, y: v ?? 0 } } : n) }, `y:${selectedNode.node_id}`, '改 Y')} data-testid="node-prop-y" />
                    <InputNumber size="small" addonBefore="角度" value={round4(selectedNode.transform.rotation)} style={{ width: 130 }} onChange={(v) => applyDraftChange({ ...draft, nodes: draft.nodes.map((n) => n.node_id === selectedNode.node_id ? { ...n, transform: { ...n.transform, rotation: v ?? 0 } } : n) }, `rot:${selectedNode.node_id}`, '改角度')} data-testid="node-prop-rotation" />
                    <InputNumber size="small" addonBefore="显示宽" value={round4(selectedNode.geometry.base_width * Math.abs(selectedNode.transform.scale_x))} style={{ width: 150 }} onChange={(v) => { if (v != null && v > 0) applyDraftChange(setSceneNodeDisplayWidthInDraft(draftRef.current!, selectedNode.node_id, v), `dw:${selectedNode.node_id}`, '改显示宽'); }} data-testid="node-prop-display-width" />
                  </Space>
                  <div style={{ fontSize: 11, color: '#888' }}>
                    基础几何 base_width={selectedNode.geometry.base_width} × base_height={selectedNode.geometry.base_height}（显示宽修改只换算 scale_x/scale_y，不改 base 尺寸）
                  </div>
                  <div
                    data-testid="node-transform-summary"
                    data-scale-x={selectedNode.transform.scale_x}
                    data-scale-y={selectedNode.transform.scale_y}
                    data-base-width={selectedNode.geometry.base_width}
                    data-base-height={selectedNode.geometry.base_height}
                    data-pos-x={selectedNode.transform.x}
                    data-pos-y={selectedNode.transform.y}
                    style={{ fontSize: 11, color: '#1677ff' }}
                  >
                    transform: x={round4(selectedNode.transform.x)}, y={round4(selectedNode.transform.y)}, scale_x={round4(selectedNode.transform.scale_x)}, scale_y={round4(selectedNode.transform.scale_y)}；显示尺寸={round4(selectedNode.geometry.base_width * Math.abs(selectedNode.transform.scale_x))}×{round4(selectedNode.geometry.base_height * Math.abs(selectedNode.transform.scale_y))}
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

      <Modal
        title="后端真实字体样张（Pillow / FreeType 光栅渲染）"
        open={sampleModal !== null}
        onCancel={() => { if (sampleModal) URL.revokeObjectURL(sampleModal.url); setSampleModal(null); }}
        footer={null}
        width={760}
        data-testid="text-sample-modal"
      >
        {sampleModal && (
          <Space direction="vertical" size={8} style={{ width: '100%' }} data-testid="text-sample-modal-content">
            <Tag color={sampleModal.fontStatus === 'resolved' ? 'green' : 'orange'} data-testid="text-sample-font-status">font_status: {sampleModal.fontStatus} · 行数: {sampleModal.lineCount}</Tag>
            <div>
              <img src={sampleModal.url} alt="后端真实字体样张" data-testid="text-sample-img" data-font-status={sampleModal.fontStatus} style={{ maxWidth: '100%', background: '#fff', border: '1px solid #d9d9d9' }} />
            </div>
          </Space>
        )}
      </Modal>
    </div>
  );
}
