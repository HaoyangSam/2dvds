import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Divider,
  Empty,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Tree,
  Typography,
  message,
} from 'antd';
import { PlusOutlined, ReloadOutlined, SaveOutlined } from '@ant-design/icons';
import type { DataNode } from 'antd/es/tree';
import Konva from 'konva';

import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AssetLibraryItem,
  CharacterDefinition,
  CharacterListItem,
  CharacterSnapshotStatusResponse,
  CharacterComponentData,
  ProjectEntity,
} from '../../api/types.ts';
import { computeDisplaySize } from '../../core/transform.ts';
import type { HistoryScopeManager } from '../../editor/scopeHistory.ts';
import { characterAssemblyScope } from '../../editor/scopeHistory.ts';
import {
  addComponentToDraft,
  draftEquals,
  draftFromDefinition,
  orderedComponentIdsForRender,
  patchComponentInDraft,
  removeComponentFromDraft,
  reparentComponentInDraft,
  setDisplayWidthInDraft,
  shiftLayerOrderInDraft,
  type CharacterAssemblyDraft,
} from './characterDraftModel.ts';
import { useAssetPreviewBlob } from '../library/useAssetPreviewBlob.ts';

export interface CharacterEditorHandle {
  characterId: string | null;
  undo: () => boolean;
  redo: () => boolean;
  canUndo: () => boolean;
  canRedo: () => boolean;
  undoLabel: () => string | null;
  isDirty: () => boolean;
  save: () => Promise<boolean>;
}

interface Props {
  api: ApiClient;
  project: ProjectEntity | null;
  isActive: boolean;
  historyManager: HistoryScopeManager<CharacterAssemblyDraft>;
  onRegisterActiveEditor: (handle: CharacterEditorHandle | null) => void;
  onDirtyChange: (dirty: boolean) => void;
  onOpenLibrary: () => void;
}

const PART_TYPE_PRESETS = [
  { value: 'body', label: '身体', part_type: 'body' },
  { value: 'head', label: '头部', part_type: 'head' },
  { value: 'eye', label: '眼睛', part_type: 'eye' },
  { value: 'hair', label: '头发', part_type: 'hair' },
  { value: 'part', label: '其他部件', part_type: 'part' },
  { value: 'mouth', label: '嘴巴', part_type: 'mouth' },
];

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

function PartAssetThumb({ api, projectId, asset }: { api: ApiClient; projectId: string; asset: AssetLibraryItem }) {
  const { objectUrl } = useAssetPreviewBlob(
    `pick:${asset.asset_id}:${asset.current_revision}:${asset.sha256.slice(0, 12)}`,
    api.assetContentUrl(projectId, asset.asset_id, asset.current_revision),
  );
  return objectUrl ? (
    <img src={objectUrl} alt={asset.name} style={{ width: '100%', height: 88, objectFit: 'contain', background: '#fafafa' }} />
  ) : (
    <div style={{ height: 88, background: '#f5f5f5' }} />
  );
}

function CharacterKonvaCanvas(props: {
  api: ApiClient;
  projectId: string;
  projectWidth: number;
  projectHeight: number;
  components: CharacterComponentData[];
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onMoveEnd: (id: string, x: number, y: number) => void;
  onTransformEnd: (
    id: string,
    t: { x: number; y: number; rotation: number; scale_x: number; scale_y: number; anchor_x: number; anchor_y: number },
  ) => void;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<Konva.Stage | null>(null);
  const layerRef = useRef<Konva.Layer | null>(null);
  const sceneGroupRef = useRef<Konva.Group | null>(null);
  const transformerRef = useRef<Konva.Transformer | null>(null);
  const imageCacheRef = useRef<Map<string, HTMLImageElement>>(new Map());
  const [imageTick, setImageTick] = useState(0);
  const cbRef = useRef(props);
  cbRef.current = props;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const projW = cbRef.current.projectWidth;
    const projH = cbRef.current.projectHeight;
    const zoom = Math.min(840 / projW, 480 / projH, 1.5);
    const stage = new Konva.Stage({ container: el, width: Math.round(projW * zoom), height: Math.round(projH * zoom) });
    const layer = new Konva.Layer();
    const sceneGroup = new Konva.Group({ scaleX: zoom, scaleY: zoom });
    const transformer = new Konva.Transformer({ flipEnabled: false });
    layer.add(sceneGroup);
    sceneGroup.add(transformer);
    stage.add(layer);

    stage.on('mousedown touchstart', (e) => {
      if (e.target === stage || e.target.attrs.name === 'canvas-bg') {
        cbRef.current.onSelect(null);
      }
    });

    stageRef.current = stage;
    layerRef.current = layer;
    sceneGroupRef.current = sceneGroup;
    transformerRef.current = transformer;
    return () => {
      stage.destroy();
      stageRef.current = null;
      imageCacheRef.current.clear();
    };
  }, []);

  useEffect(() => {
    for (const c of props.components) {
      const key = `${c.asset_id}:${c.asset_revision}`;
      if (imageCacheRef.current.has(key)) continue;
      const im = new Image();
      im.src = props.api.assetContentUrl(props.projectId, c.asset_id, c.asset_revision);
      im.onload = () => setImageTick((v) => v + 1);
      imageCacheRef.current.set(key, im);
    }
  }, [props.components, props.api, props.projectId]);

  useEffect(() => {
    const sceneGroup = sceneGroupRef.current;
    const layer = layerRef.current;
    const transformer = transformerRef.current;
    if (!sceneGroup || !layer || !transformer) return;

    const projW = props.projectWidth;
    const projH = props.projectHeight;
    const zoom = Math.min(840 / projW, 480 / projH, 1.5);
    const stage = stageRef.current;
    if (stage) {
      stage.width(Math.round(projW * zoom));
      stage.height(Math.round(projH * zoom));
      sceneGroup.scaleX(zoom);
      sceneGroup.scaleY(zoom);
    }

    sceneGroup.destroyChildren();
    sceneGroup.add(transformer);

    const bg = new Konva.Rect({
      x: 0,
      y: 0,
      width: projW,
      height: projH,
      fill: '#fcfcfd',
      stroke: '#c9d1d9',
      strokeWidth: 2 / zoom,
      name: 'canvas-bg',
      listening: true,
    });
    sceneGroup.add(bg);

    const compById = new Map<string, CharacterComponentData>();
    for (const c of props.components) compById.set(c.component_id, c);

    const groups = new Map<string, Konva.Group>();
    for (const c of props.components) {
      const t = c.transform;
      const g = new Konva.Group({
        id: c.component_id,
        x: t.x,
        y: t.y,
        scaleX: t.scale_x,
        scaleY: t.scale_y,
        rotation: t.rotation,
        offsetX: t.anchor_x * c.geometry.base_width,
        offsetY: t.anchor_y * c.geometry.base_height,
        opacity: c.opacity,
        visible: c.layer.visible,
        draggable: !c.layer.locked,
      });
      const im = imageCacheRef.current.get(`${c.asset_id}:${c.asset_revision}`);
      if (im && im.complete && im.naturalWidth > 0) {
        g.add(new Konva.Image({ image: im, width: c.geometry.base_width, height: c.geometry.base_height }));
      } else {
        g.add(new Konva.Rect({ width: c.geometry.base_width, height: c.geometry.base_height, fill: '#e6f4ff', stroke: '#4096ff', dash: [6, 4] }));
      }

      g.on('click tap', (e) => {
        e.cancelBubble = true;
        cbRef.current.onSelect(c.component_id);
      });
      g.on('dragend', () => {
        cbRef.current.onMoveEnd(c.component_id, round4(g.x()), round4(g.y()));
      });
      g.on('transformend', () => {
        cbRef.current.onTransformEnd(c.component_id, {
          x: round4(g.x()),
          y: round4(g.y()),
          rotation: round4(g.rotation()),
          scale_x: round4(g.scaleX()),
          scale_y: round4(g.scaleY()),
          anchor_x: round4(g.offsetX() / c.geometry.base_width),
          anchor_y: round4(g.offsetY() / c.geometry.base_height),
        });
      });
      groups.set(c.component_id, g);
    }

    const order = orderedComponentIdsForRender(props.components);
    for (const cid of order) {
      const c = compById.get(cid)!;
      const g = groups.get(cid)!;
      if (c.parent_component_id && groups.has(c.parent_component_id)) groups.get(c.parent_component_id)!.add(g);
      else sceneGroup.add(g);
      bg.moveToBottom();
    }

    const selectedGroup = props.selectedId ? groups.get(props.selectedId) : undefined;
    const selectedComp = props.selectedId ? compById.get(props.selectedId) : undefined;
    if (selectedGroup && selectedComp && !selectedComp.layer.locked) {
      transformer.setNodes([selectedGroup]);
      transformer.keepRatio(Boolean(selectedComp.transform.lock_aspect_ratio));
    } else {
      transformer.setNodes([]);
    }
    transformer.zIndex(9999);
    layer.batchDraw();
  }, [props.components, props.selectedId, props.projectWidth, props.projectHeight, imageTick]);

  return (
    <div
      ref={containerRef}
      data-testid="character-canvas"
      style={{ border: '1px solid #e8e8e8', display: 'inline-block', lineHeight: 0 }}
    />
  );
}

export default function CharacterAssemblyPage({
  api,
  project,
  isActive,
  historyManager,
  onRegisterActiveEditor,
  onDirtyChange,
  onOpenLibrary,
}: Props) {
  const [list, setList] = useState<CharacterListItem[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [activeCharId, setActiveCharId] = useState<string | null>(null);
  const [committed, setCommitted] = useState<CharacterDefinition | null>(null);
  const [committedDraft, setCommittedDraft] = useState<CharacterAssemblyDraft | null>(null);
  const [draft, setDraft] = useState<CharacterAssemblyDraft | null>(null);
  const [selectedComponentId, setSelectedComponentId] = useState<string | null>(null);
  const [snapshotStatus, setSnapshotStatus] = useState<CharacterSnapshotStatusResponse | null>(null);
  const [saving, setSaving] = useState(false);
  const [, setHistoryTick] = useState(0);
  const [, setDirtyReport] = useState(false);

  const [assetMetaMap, setAssetMetaMap] = useState<Record<string, AssetLibraryItem>>({});
  const [versionOptions, setVersionOptions] = useState<Array<{ value: number; label: string }>>([]);

  const [createOpen, setCreateOpen] = useState(false);
  const [createName, setCreateName] = useState('新角色');
  const [createLod, setCreateLod] = useState('default');
  const [deriveOpen, setDeriveOpen] = useState(false);
  const [deriveName, setDeriveName] = useState('');
  const [deriveLod, setDeriveLod] = useState('lod1');
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerPreset, setPickerPreset] = useState('body');
  const [pickerCustomName, setPickerCustomName] = useState('');
  const [switchGuardTarget, setSwitchGuardTarget] = useState<string | null>(null);
  const [switchBusy, setSwitchBusy] = useState(false);
  const [conflictState, setConflictState] = useState<{ message: string; serverRevision: number | null } | null>(null);

  const draftRef = useRef<CharacterAssemblyDraft | null>(null);
  draftRef.current = draft;
  const committedDraftRef = useRef<CharacterAssemblyDraft | null>(null);
  committedDraftRef.current = committedDraft;
  const committedRef = useRef<CharacterDefinition | null>(null);
  committedRef.current = committed;
  const activeCharIdRef = useRef<string | null>(null);
  activeCharIdRef.current = activeCharId;

  const isDirtyNow = Boolean(draft && committedDraft && !draftEquals(draft, committedDraft));

  useEffect(() => {
    setDirtyReport(isDirtyNow);
    onDirtyChange(isDirtyNow);
  }, [isDirtyNow, onDirtyChange]);

  const refreshList = useCallback(async () => {
    if (!project) return;
    setListLoading(true);
    try {
      const p = await api.listCharacters(project.id, { limit: 200 });
      setList(p.items);
    } catch (err) {
      message.error(`加载角色列表失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setListLoading(false);
    }
  }, [api, project]);

  const refreshAssetMetas = useCallback(async () => {
    if (!project) return;
    try {
      const p = await api.listAssets(project.id, { asset_type: 'image', limit: 200 });
      const m: Record<string, AssetLibraryItem> = {};
      for (const it of p.items) m[it.asset_id] = it;
      setAssetMetaMap(m);
    } catch {
      // 素材元数据刷新失败不阻断编辑
    }
  }, [api, project]);

  const applyLoadedDefinition = useCallback(
    (defn: CharacterDefinition, clearScopeHistory: boolean) => {
      const d = draftFromDefinition(defn);
      if (clearScopeHistory) historyManager.clearScope(characterAssemblyScope(defn.id));
      setActiveCharId(defn.id);
      activeCharIdRef.current = defn.id;
      setCommitted(defn);
      committedRef.current = defn;
      setCommittedDraft(d);
      committedDraftRef.current = d;
      setDraft(d);
      draftRef.current = d;
      setSelectedComponentId(d.components.length > 0 ? orderedComponentIdsForRender(d.components)[0] : null);
      setHistoryTick((n) => n + 1);
      void api
        .getCharacterSnapshotStatus(project!.id, defn.id)
        .then((st) => setSnapshotStatus(st))
        .catch(() => setSnapshotStatus(null));
    },
    [api, historyManager, project],
  );

  const doOpenCharacter = useCallback(
    async (id: string) => {
      if (!project) return;
      const defn = await api.getCharacter(project.id, id);
      applyLoadedDefinition(defn, true);
    },
    [api, applyLoadedDefinition, project],
  );

  const requestOpenCharacter = useCallback(
    (id: string) => {
      if (id === activeCharIdRef.current) return;
      if (draftRef.current && committedDraftRef.current && !draftEquals(draftRef.current, committedDraftRef.current)) {
        setSwitchGuardTarget(id);
      } else {
        void doOpenCharacter(id).catch((err) => message.error(String(err)));
      }
    },
    [doOpenCharacter],
  );

  // 首次打开或切换项目（外层 key 变化会重挂载本组件）：拉取角色列表并打开首个角色
  useEffect(() => {
    if (!project) return;
    let cancelled = false;
    void (async () => {
      await refreshList();
      await refreshAssetMetas();
      try {
        const p = await api.listCharacters(project.id, { limit: 1 });
        if (cancelled) return;
        if (p.items.length > 0) {
          const defn = await api.getCharacter(project.id, p.items[0].character_id);
          if (!cancelled) applyLoadedDefinition(defn, true);
        }
      } catch (err) {
        if (!cancelled) message.error(`初始化角色列表失败：${String(err)}`);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project?.id]);

  // 切回本页签时刷新素材库最新版本号（便于检测“素材库已替换图片”的新版本提示）
  useEffect(() => {
    if (isActive) void refreshAssetMetas();
  }, [isActive, refreshAssetMetas]);

  // 选中部件变化时读取该素材的全部历史版本供钉住选择
  const selectedAssetId = useMemo(() => {
    const c = draft?.components.find((x) => x.component_id === selectedComponentId);
    return c?.asset_id ?? null;
  }, [draft, selectedComponentId]);

  useEffect(() => {
    if (!project || !selectedAssetId) {
      setVersionOptions([]);
      return;
    }
    let cancelled = false;
    void api
      .listAssetVersions(project.id, selectedAssetId)
      .then((res) => {
        if (cancelled) return;
        setVersionOptions(
          [...res.items]
            .sort((a, b) => a.asset_revision - b.asset_revision)
            .map((it) => ({ value: it.asset_revision, label: `v${it.asset_revision}${it.is_current ? '（素材最新）' : ''}` })),
        );
      })
      .catch(() => setVersionOptions([]));
    return () => {
      cancelled = true;
    };
  }, [api, project, selectedAssetId]);

  const commitDraftChange = useCallback(
    (next: CharacterAssemblyDraft, label: string, mergeKey: string | null = null) => {
      const cur = draftRef.current;
      const cid = activeCharIdRef.current;
      if (!cur || !cid) return;
      historyManager.record(characterAssemblyScope(cid), cur, next, { merge_key: mergeKey, label });
      draftRef.current = next;
      setDraft(next);
      setHistoryTick((n) => n + 1);
    },
    [historyManager],
  );

  const undoCurrent = useCallback((): boolean => {
    const cur = draftRef.current;
    const cid = activeCharIdRef.current;
    if (!cur || !cid) {
      message.info('请先选择或创建一个角色');
      return false;
    }
    const res = historyManager.undo(characterAssemblyScope(cid), cur);
    if (res.applied) {
      draftRef.current = res.state;
      setDraft(res.state);
      setHistoryTick((n) => n + 1);
      message.info(`已撤销：${res.label ?? '部件编辑'}（仅改本地角色草稿，不改 revision）`, 2);
      return true;
    }
    message.info('当前角色已无可撤销的操作', 2);
    return false;
  }, [historyManager]);

  const redoCurrent = useCallback((): boolean => {
    const cur = draftRef.current;
    const cid = activeCharIdRef.current;
    if (!cur || !cid) return false;
    const res = historyManager.redo(characterAssemblyScope(cid), cur);
    if (res.applied) {
      draftRef.current = res.state;
      setDraft(res.state);
      setHistoryTick((n) => n + 1);
      message.info(`已重做：${res.label ?? '部件编辑'}`, 2);
      return true;
    }
    message.info('当前角色已无可重做的操作', 2);
    return false;
  }, [historyManager]);

  const performSaveWithBase = useCallback(
    async (baseRevision: number): Promise<boolean> => {
      const cur = draftRef.current;
      const meta = committedRef.current;
      if (!project || !cur || !meta) {
        message.info('请先选择角色后再保存');
        return false;
      }
      if (!cur.name.trim()) {
        message.warning('角色名称不能为空');
        return false;
      }
      setSaving(true);
      try {
        const res = await api.saveCharacter(project.id, meta.id, {
          base_revision: baseRevision,
          command_id: `cmd_chr_${crypto.randomUUID().replace(/-/g, '').slice(0, 24)}`,
          name: cur.name.trim(),
          description: cur.description,
          view_key: cur.view_key,
          components: cur.components,
        });
        setCommitted(res.character);
        committedRef.current = res.character;
        // 更新 committed 基准并保留 undo 栈（路线 5.4：手动保存后仍可撤销本地编辑）
        const cd = draftFromDefinition(res.character);
        setCommittedDraft(cd);
        committedDraftRef.current = cd;
        setConflictState(null);
        try {
          setSnapshotStatus(await api.getCharacterSnapshotStatus(project.id, meta.id));
        } catch {
          // 忽略状态读取异常
        }
        void refreshList();
        if (res.snapshot_synced) {
          message.success(`角色已保存到 SQLite 并同步 JSON 快照（角色 revision r${res.revision}，项目 revision 不变）`);
        } else {
          message.warning(`角色已入库（r${res.revision}），但 JSON 快照导出失败，可点击「重试快照」重新导出`, 6);
        }
        setHistoryTick((n) => n + 1);
        return true;
      } catch (err) {
        if (err instanceof ApiClientError && err.status === 409 && err.code === 'REVISION_CONFLICT') {
          const revItem = err.details.find((d) => d.key === 'current_revision');
          setConflictState({ message: err.message, serverRevision: revItem ? Number(revItem.value) : null });
        } else {
          Modal.error({ title: '角色保存失败', content: err instanceof Error ? err.message : String(err) });
        }
        return false;
      } finally {
        setSaving(false);
      }
    },
    [api, project, refreshList],
  );

  const handleSaveCharacter = useCallback(async (): Promise<boolean> => {
    const meta = committedRef.current;
    if (!meta) {
      message.info('请先新建或选择一个角色');
      return false;
    }
    return performSaveWithBase(meta.revision);
  }, [performSaveWithBase]);

  // 向 App 注册当前角色编辑器句柄（仅在本页激活时接管 Ctrl+Z / Ctrl+Y / Ctrl+S）
  const handle = useMemo<CharacterEditorHandle>(
    () => ({
      characterId: activeCharId,
      undo: undoCurrent,
      redo: redoCurrent,
      canUndo: () => (activeCharIdRef.current ? historyManager.canUndo(characterAssemblyScope(activeCharIdRef.current)) : false),
      canRedo: () => (activeCharIdRef.current ? historyManager.canRedo(characterAssemblyScope(activeCharIdRef.current)) : false),
      undoLabel: () => (activeCharIdRef.current ? historyManager.lastUndoLabel(characterAssemblyScope(activeCharIdRef.current)) : null),
      isDirty: () =>
        Boolean(draftRef.current && committedDraftRef.current && !draftEquals(draftRef.current, committedDraftRef.current)),
      save: handleSaveCharacter,
    }),
    [activeCharId, historyManager, undoCurrent, redoCurrent, handleSaveCharacter, draft],
  );

  useEffect(() => {
    onRegisterActiveEditor(isActive ? handle : null);
    return () => onRegisterActiveEditor(null);
  }, [isActive, handle, onRegisterActiveEditor]);

  const selectedComp = draft?.components.find((c) => c.component_id === selectedComponentId) ?? null;

  const buildTreeData = (parentId: string | null): DataNode[] => {
    if (!draft) return [];
    return draft.components
      .filter((c) => c.parent_component_id === parentId)
      .sort((a, b) => (a.layer.layer_order !== b.layer.layer_order ? a.layer.layer_order - b.layer.layer_order : a.component_id.localeCompare(b.component_id)))
      .map((c) => ({
        key: c.component_id,
        title: `${c.name}（${c.part_type} · v${c.asset_revision}）`,
        children: buildTreeData(c.component_id),
      }));
  };

  if (!project) {
    return <Card><Alert type="info" showIcon message="请先打开项目" description="打开项目后可在这里创建角色、组装部件并保存角色 JSON 快照。" /></Card>;
  }

  const displaySize = selectedComp ? computeDisplaySize(selectedComp.geometry, selectedComp.transform) : null;
  const boundLatestAsset = selectedComp ? assetMetaMap[selectedComp.asset_id] : undefined;
  const hasNewerAsset = Boolean(
    selectedComp && boundLatestAsset && boundLatestAsset.current_revision > selectedComp.asset_revision,
  );

  return (
    <div data-testid="character-page" data-project-id={project.id}>
      <Row gutter={12}>
        {/* 左列：角色列表与部件树 */}
        <Col span={5} style={{ minWidth: 230 }}>
          <Card
            size="small"
            title="角色列表"
            extra={
              <Button size="small" icon={<PlusOutlined />} type="primary" onClick={() => setCreateOpen(true)} data-testid="create-character-btn">
                新建
              </Button>
            }
          >
            <Space direction="vertical" size={6} style={{ width: '100%' }}>
              <Button size="small" block onClick={() => setPickerOpen(true)} disabled={!draft} data-testid="open-asset-picker-btn">
                从素材添加部件
              </Button>
              <Space size={4} wrap>
                <Button size="small" disabled={!committed} onClick={() => { setDeriveName(`${committed?.name ?? ''}_低模`); setDeriveOpen(true); }} data-testid="derive-lod-btn">
                  派生 LOD
                </Button>
                {committed && (
                  <Popconfirm title="确认删除此角色定义？JSON 快照将移入隔离目录，素材原文件不受影响。" onConfirm={async () => {
                    try {
                      await api.deleteCharacter(project.id, committed.id);
                      historyManager.clearScope(characterAssemblyScope(committed.id));
                      setActiveCharId(null);
                      setCommitted(null);
                      setDraft(null);
                      setCommittedDraft(null);
                      await refreshList();
                      message.success('角色已删除，软件生成的角色 JSON 已移入隔离区');
                    } catch (err) {
                      if (err instanceof ApiClientError && err.code === 'CHARACTER_IN_USE') {
                        const sceneInfo = err.details.map((d) => `${d.key}: ${d.value}`).join('；');
                        Modal.error({
                          title: '角色被场景引用，禁止删除（CHARACTER_IN_USE）',
                          content: (
                            <div data-testid="char-in-use-error">
                              <p>{err.message}</p>
                              {sceneInfo && <p>引用场景信息：{sceneInfo}</p>}
                              <p>{err.suggestion ?? '请先移除场景中的该角色实例后再删除。'}</p>
                            </div>
                          ),
                        });
                      } else {
                        Modal.error({ title: `删除角色失败${err instanceof ApiClientError ? `（${err.code}）` : ''}`, content: err instanceof Error ? err.message : String(err) });
                      }
                    }
                  }}>
                    <Button size="small" danger data-testid="delete-character-btn">删除</Button>
                  </Popconfirm>
                )}
              </Space>

              {list.length === 0 ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{listLoading ? '加载中…' : '暂无角色，点击上方「新建」创建'}</Typography.Text>
              ) : (
                list.map((it) => (
                  <div
                    key={it.character_id}
                    data-testid={`character-item-${it.character_id}`}
                    onClick={() => requestOpenCharacter(it.character_id)}
                    style={{
                      cursor: 'pointer',
                      padding: '6px 8px',
                      borderRadius: 6,
                      border: `1px solid ${it.character_id === activeCharId ? '#1677ff' : '#e8e8e8'}`,
                      background: it.character_id === activeCharId ? '#e6f4ff' : '#fff',
                    }}
                  >
                    <div>
                      <Typography.Text strong>{it.name}</Typography.Text>{' '}
                      <Tag>{it.lod_label}</Tag>
                    </div>
                    <div style={{ fontSize: 12, color: '#666' }}>
                      r{it.revision} · {it.component_count} 个部件 · family …{it.family_id.slice(-6)}
                    </div>
                  </div>
                ))
              )}

              <Divider style={{ margin: '8px 0' }} />
              <Typography.Text strong>部件树</Typography.Text>
              <div data-testid="component-tree" style={{ maxHeight: 340, overflow: 'auto' }}>
                {draft && draft.components.length > 0 ? (
                  <Tree
                    treeData={buildTreeData(null)}
                    selectedKeys={selectedComponentId ? [selectedComponentId] : []}
                    defaultExpandAll
                    onSelect={(keys) => setSelectedComponentId(keys.length > 0 ? String(keys[0]) : null)}
                  />
                ) : (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无部件" />
                )}
              </div>
            </Space>
          </Card>
        </Col>

        {/* 中列：角色信息与 Konva 画布 */}
        <Col span={12} style={{ minWidth: 480 }}>
          <Card
            size="small"
            title={committed ? `角色装配：${committed.name}` : '角色装配'}
            extra={
              <Space wrap size={6}>
                <Button icon={<ReloadOutlined />} size="small" onClick={() => { void refreshAssetMetas(); void refreshList(); }}>刷新</Button>
                <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={() => void handleSaveCharacter()} disabled={!draft} data-testid="save-character-btn">
                  手动保存角色
                </Button>
              </Space>
            }
          >
            {draft && committed ? (
              <Space direction="vertical" size={8} style={{ width: '100%' }}>
                <Space wrap size={8}>
                  <Input
                    addonBefore="角色名"
                    value={draft.name}
                    onChange={(e) => commitDraftChange({ ...draft, name: e.target.value }, '修改角色名称', 'char:name')}
                    style={{ width: 240 }}
                    data-testid="character-name-input"
                  />
                  <Tag color="purple">lod_label: {committed.lod_label}</Tag>
                  <Tooltip title={`family_id（同一角色身份 LOD 共享）：${committed.family_id}`}>
                    <Tag>身份 …{committed.family_id.slice(-6)}</Tag>
                  </Tooltip>
                  <Tag color={isDirtyNow ? 'gold' : 'green'} data-testid="character-dirty-tag">
                    {isDirtyNow ? '有未保存草稿' : '已保存'}
                  </Tag>
                  <Tag color="blue" data-testid="character-revision-tag">角色 r{committed.revision}</Tag>
                  {snapshotStatus && (
                    <Tag color={snapshotStatus.status === 'synced' ? 'green' : snapshotStatus.status === 'export_failed' ? 'red' : 'orange'} data-testid="character-snapshot-status-tag">
                      快照 {snapshotStatus.status}
                    </Tag>
                  )}
                  {snapshotStatus && snapshotStatus.status !== 'synced' && (
                    <Button
                      size="small"
                      onClick={async () => {
                        const res = await api.retryCharacterSnapshot(project.id, committed.id);
                        setSnapshotStatus(await api.getCharacterSnapshotStatus(project.id, committed.id));
                        message[res.snapshot_synced ? 'success' : 'warning'](res.snapshot_synced ? '角色 JSON 快照重试导出成功' : '快照仍导出失败，请检查磁盘权限或剩余空间');
                      }}
                      data-testid="retry-snapshot-btn"
                    >
                      重试快照
                    </Button>
                  )}
                </Space>
                {snapshotStatus?.status === 'export_failed' && (
                  <Alert type="warning" showIcon message="角色主表已提交，但 JSON 快照导出失败（数据未丢失，SQLite 为唯一事实源）" description={snapshotStatus.last_error ?? undefined} />
                )}
                <div style={{ overflow: 'auto', background: '#f5f6f8', padding: 8, borderRadius: 6 }}>
                  <CharacterKonvaCanvas
                    api={api}
                    projectId={project.id}
                    projectWidth={project.settings.width}
                    projectHeight={project.settings.height}
                    components={draft.components}
                    selectedId={selectedComponentId}
                    onSelect={(id) => setSelectedComponentId(id)}
                    onMoveEnd={(id, x, y) => {
                      const cur = draftRef.current;
                      if (!cur) return;
                      commitDraftChange(
                        patchComponentInDraft(cur, id, (c) => ({ ...c, transform: { ...c.transform, x, y } })),
                        '拖动部件位置',
                        null,
                      );
                    }}
                    onTransformEnd={(id, t) => {
                      const cur = draftRef.current;
                      if (!cur) return;
                      commitDraftChange(
                        patchComponentInDraft(cur, id, (c) => ({
                          ...c,
                          transform: {
                            ...c.transform,
                            x: t.x, y: t.y, rotation: t.rotation,
                            scale_x: t.scale_x, scale_y: t.scale_y,
                            anchor_x: t.anchor_x, anchor_y: t.anchor_y,
                          },
                        })),
                        '画布控制柄变换部件',
                        null,
                      );
                    }}
                  />
                </div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  提示：所有画布/属性编辑只修改本地角色草稿，进入独立「角色部件撤销栈」，只有点击「手动保存角色」（或在本页按 Ctrl+S）才会递增角色 revision 并写 SQLite / JSON 快照。
                </Typography.Text>
              </Space>
            ) : (
              <Empty description="请选择左侧角色，或点击「新建」创建第一个角色" />
            )}
          </Card>
        </Col>

        {/* 右列：部件属性与素材版本 */}
        <Col span={7} style={{ minWidth: 300 }}>
          <Card size="small" title="部件属性与素材版本">
            {selectedComp && draft ? (
              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                <Input
                  addonBefore="部件名"
                  size="small"
                  value={selectedComp.name}
                  onChange={(e) => commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, name: e.target.value })), '修改部件名称', `cmp:${selectedComp.component_id}:name`)}
                  data-testid="component-name-input"
                />
                <div style={{ fontSize: 12, color: '#666' }} data-testid="selected-component-id">component_id：{selectedComp.component_id.slice(0, 12)}…</div>

                <Card size="small" title="素材绑定与版本钉住" style={{ background: '#fcfcfd' }}>
                  <Space direction="vertical" size={4} style={{ width: '100%' }}>
                    <div style={{ fontSize: 12 }} data-testid="component-asset-id-text">asset_id：…{selectedComp.asset_id.slice(-10)}</div>
                    <Space wrap>
                      <Tag color="blue" data-testid="bound-asset-revision-tag">绑定版本 v{selectedComp.asset_revision}</Tag>
                      <span style={{ fontSize: 12 }}>素材最新 v{boundLatestAsset?.current_revision ?? selectedComp.asset_revision}</span>
                    </Space>
                    {hasNewerAsset && boundLatestAsset && (
                      <Alert
                        type="warning"
                        showIcon
                        message={`素材库已有新版本 v${boundLatestAsset.current_revision}（当前部件仍使用 v${selectedComp.asset_revision} 旧图）`}
                        description={
                          <Button
                            size="small"
                            type="primary"
                            onClick={() =>
                              commitDraftChange(
                                patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, asset_revision: boundLatestAsset.current_revision })),
                                `升级素材版本 v${selectedComp.asset_revision}→v${boundLatestAsset.current_revision}`,
                              )
                            }
                            data-testid="upgrade-asset-version-btn"
                          >
                            升级到最新素材版本 v{boundLatestAsset.current_revision}
                          </Button>
                        }
                        data-testid="newer-asset-alert"
                      />
                    )}
                    <Select
                      size="small"
                      style={{ width: '100%' }}
                      value={selectedComp.asset_revision}
                      options={versionOptions}
                      onChange={(val) =>
                        commitDraftChange(
                          patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, asset_revision: val })),
                          `切换钉住素材版本到 v${val}`,
                        )
                      }
                      data-testid="pin-asset-version-select"
                    />
                    <Typography.Text type="secondary" style={{ fontSize: 11 }}>版本变更只改本地草稿，需「手动保存角色」后写入引用表</Typography.Text>
                  </Space>
                </Card>

                <Row gutter={[6, 4]}>
                  <Col span={12}><span style={{ fontSize: 12 }}>位置 X</span><InputNumber size="small" style={{ width: '100%' }} value={round4(selectedComp.transform.x)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, x: v } })), '修改位置 X', `cmp:${selectedComp.component_id}:x`)} data-testid="pos-x-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>位置 Y</span><InputNumber size="small" style={{ width: '100%' }} value={round4(selectedComp.transform.y)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, y: v } })), '修改位置 Y', `cmp:${selectedComp.component_id}:y`)} data-testid="pos-y-input" /></Col>
                  <Col span={24}><span style={{ fontSize: 12 }}>旋转角度 rotation（顺时针为正）</span><InputNumber size="small" style={{ width: '100%' }} value={round4(selectedComp.transform.rotation)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, rotation: v } })), '修改旋转角度', `cmp:${selectedComp.component_id}:rot`)} data-testid="rotation-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>scale_x（可负镜像）</span><InputNumber size="small" step={0.1} style={{ width: '100%' }} value={round4(selectedComp.transform.scale_x)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, scale_x: v } })), '修改 scale_x', `cmp:${selectedComp.component_id}:sx`)} data-testid="scale-x-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>scale_y</span><InputNumber size="small" step={0.1} style={{ width: '100%' }} value={round4(selectedComp.transform.scale_y)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, scale_y: v } })), '修改 scale_y', `cmp:${selectedComp.component_id}:sy`)} data-testid="scale-y-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>锚点 anchor_x (0~1)</span><InputNumber size="small" step={0.05} style={{ width: '100%' }} value={round4(selectedComp.transform.anchor_x)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, anchor_x: v } })), '修改锚点 X', `cmp:${selectedComp.component_id}:ax`)} data-testid="anchor-x-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>锚点 anchor_y (0~1)</span><InputNumber size="small" step={0.05} style={{ width: '100%' }} value={round4(selectedComp.transform.anchor_y)} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, anchor_y: v } })), '修改锚点 Y', `cmp:${selectedComp.component_id}:ay`)} data-testid="anchor-y-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>显示宽度 display_width</span><InputNumber size="small" style={{ width: '100%' }} value={round4(displaySize!.display_width)} onChange={(v) => v !== null && v >= 0 && commitDraftChange(setDisplayWidthInDraft(draft, selectedComp.component_id, v), '修改显示宽度换算 scale', `cmp:${selectedComp.component_id}:dw`)} data-testid="display-width-input" /></Col>
                  <Col span={12}><span style={{ fontSize: 12 }}>显示高度 display_height</span><InputNumber size="small" style={{ width: '100%' }} value={round4(displaySize!.display_height)} disabled={!selectedComp.transform.lock_aspect_ratio} onChange={(v) => {
                    if (v === null || v < 0) return;
                    const baseRatio = selectedComp.geometry.base_height / selectedComp.geometry.base_width;
                    commitDraftChange(setDisplayWidthInDraft(draft, selectedComp.component_id, v / baseRatio), '修改显示高度换算 scale', `cmp:${selectedComp.component_id}:dh`);
                  }} data-testid="display-height-input" /></Col>
                </Row>

                <Space wrap size={12}>
                  <span>水平镜像（负 scale_x）</span>
                  <Switch
                    size="small"
                    checked={selectedComp.transform.scale_x < 0}
                    onChange={(checked) =>
                      commitDraftChange(
                        patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, scale_x: (checked ? -1 : 1) * Math.abs(c.transform.scale_x || 1) } })),
                        '切换水平镜像 scale_x',
                      )
                    }
                    data-testid="mirror-x-switch"
                  />
                  <span style={{ fontSize: 12 }}>lock_aspect_ratio（锁定宽高比）</span>
                  <Switch
                    size="small"
                    checked={selectedComp.transform.lock_aspect_ratio}
                    onChange={(checked) =>
                      commitDraftChange(
                        patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, transform: { ...c.transform, lock_aspect_ratio: checked } })),
                        '开关 lock_aspect_ratio',
                      )
                    }
                    data-testid="lock-aspect-switch"
                  />
                </Space>

                <div style={{ fontSize: 12, background: '#f6ffed', padding: 6, borderRadius: 4 }} data-testid="base-geometry-text">
                  基础几何（不变）：base_width = {selectedComp.geometry.base_width}，base_height = {selectedComp.geometry.base_height}
                </div>

                <Row gutter={[6, 4]}>
                  <Col span={12}><span style={{ fontSize: 12 }}>不透明度 opacity</span><InputNumber size="small" min={0} max={1} step={0.1} style={{ width: '100%' }} value={selectedComp.opacity} onChange={(v) => v !== null && commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, opacity: v })), '修改不透明度', `cmp:${selectedComp.component_id}:op`)} /></Col>
                  <Col span={12}>
                    <Space size={4} style={{ marginTop: 16 }}>
                      <span style={{ fontSize: 12 }}>可见</span>
                      <Switch size="small" checked={selectedComp.layer.visible} onChange={(v) => commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, layer: { ...c.layer, visible: v } })), '切换部件可见性')} />
                    </Space>
                  </Col>
                </Row>

                <div style={{ fontSize: 12, marginTop: 4 }}>口型视素标签 viseme（仅标记嘴型部件，供 lip_sync 驱动显隐）</div>
                <div data-testid="comp-viseme-select">
                  <Select
                    size="small"
                    allowClear
                    placeholder="无（未设置）"
                    style={{ width: '100%' }}
                    value={selectedComp.viseme ?? '__none__'}
                    onChange={(v) => commitDraftChange(patchComponentInDraft(draft, selectedComp.component_id, (c) => ({ ...c, viseme: v === '__none__' ? null : v })), '修改视素标签', `cmp:${selectedComp.component_id}:viseme`)}
                    options={[{ value: '__none__', label: '无' }, { value: 'REST', label: 'REST' }, ...['A', 'E', 'I', 'O', 'U', 'MBP', 'FV'].map((v) => ({ value: v, label: v }))]}
                    data-testid="part-viseme-select"
                  />
                </div>

                <div style={{ fontSize: 12 }}>父级部件（保持合法树结构）</div>
                <Select
                  size="small"
                  style={{ width: '100%' }}
                  value={selectedComp.parent_component_id ?? '__root__'}
                  onChange={(val) => {
                    try {
                      const next = reparentComponentInDraft(draft, selectedComp.component_id, val === '__root__' ? null : val);
                      commitDraftChange(next, '修改父级部件');
                    } catch (err) {
                      message.error(`父级设置被拒绝：${err instanceof Error ? err.message : String(err)}`);
                    }
                  }}
                  options={[
                    { value: '__root__', label: '无（根级部件）' },
                    ...draft.components.filter((c) => c.component_id !== selectedComp.component_id).map((c) => ({ value: c.component_id, label: c.name })),
                  ]}
                  data-testid="parent-select"
                />

                <Space wrap size={4}>
                  <Button size="small" onClick={() => commitDraftChange(shiftLayerOrderInDraft(draft, selectedComp.component_id, -1), '部件层级上移')}>上移一层</Button>
                  <Button size="small" onClick={() => commitDraftChange(shiftLayerOrderInDraft(draft, selectedComp.component_id, 1), '部件层级下移')}>下移一层</Button>
                  <Popconfirm title="删除该部件？其子部件会自动提升到祖父级。" onConfirm={() => {
                    commitDraftChange(removeComponentFromDraft(draft, selectedComp.component_id), `删除部件 ${selectedComp.name}`);
                    setSelectedComponentId(null);
                  }}>
                    <Button size="small" danger data-testid="remove-component-btn">删除部件</Button>
                  </Popconfirm>
                </Space>
              </Space>
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="点击画布中的部件或左侧部件树进行选择" />
            )}
            <Divider style={{ margin: '10px 0' }} />
            <Button size="small" type="link" onClick={onOpenLibrary}>前往素材库管理/替换图片 →</Button>
          </Card>
        </Col>
      </Row>

      {/* 新建角色 */}
      <Modal
        title="新建角色定义"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={async () => {
          try {
            const res = await api.createCharacter(project.id, { name: createName.trim() || '新角色', lod_label: createLod.trim() || 'default', components: [] });
            setCreateOpen(false);
            historyManager.clearScope(characterAssemblyScope(res.character.id));
            await refreshList();
            applyLoadedDefinition(res.character, true);
            message.success(`角色「${res.character.name}」已创建（角色 r1），现在可添加部件`);
          } catch (err) {
            message.error(err instanceof Error ? err.message : String(err));
          }
        }}
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Input addonBefore="角色名称" value={createName} onChange={(e) => setCreateName(e.target.value)} data-testid="new-character-name-input" />
          <Input addonBefore="精细度 lod_label" value={createLod} onChange={(e) => setCreateLod(e.target.value)} data-testid="new-character-lod-input" />
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>未指定 family_id 时自动生成新角色身份；如需同一角色 LOD 变体请用「派生 LOD」。</Typography.Text>
        </Space>
      </Modal>

      {/* 派生 LOD */}
      <Modal
        title="派生 LOD 变体（共享 family_id，独立 character_id 与 revision=1）"
        open={deriveOpen}
        onCancel={() => setDeriveOpen(false)}
        onOk={async () => {
          if (!committed) return;
          try {
            const res = await api.deriveCharacterLod(project.id, committed.id, { name: deriveName.trim() || 'LOD 变体', lod_label: deriveLod.trim(), copy_components: true });
            setDeriveOpen(false);
            await refreshList();
            applyLoadedDefinition(res.character, true);
            message.success(`已派生 LOD 变体「${res.character.name}」（共享 family_id，lod_label=${res.character.lod_label}）`);
          } catch (err) {
            Modal.error({ title: '派生 LOD 失败', content: err instanceof Error ? err.message : String(err) });
          }
        }}
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Input addonBefore="变体名称" value={deriveName} onChange={(e) => setDeriveName(e.target.value)} data-testid="derive-name-input" />
          <Input addonBefore="lod_label" value={deriveLod} onChange={(e) => setDeriveLod(e.target.value)} data-testid="derive-lod-input" />
        </Space>
      </Modal>

      {/* 素材挑选器 */}
      <Modal title="从素材库添加部件（加入本地草稿，保存角色后生效）" open={pickerOpen} onCancel={() => setPickerOpen(false)} width={860} footer={[<Button key="done" type="primary" onClick={() => setPickerOpen(false)} data-testid="finish-add-parts-btn">完成添加</Button>]}>
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Space wrap>
            <span>部件用途预设：</span>
            <Select
              value={pickerPreset}
              onChange={setPickerPreset}
              options={PART_TYPE_PRESETS.map((p) => ({ value: p.value, label: `${p.label}（part_type=${p.part_type}）` }))}
              style={{ width: 250 }}
              data-testid="picker-preset-select"
            />
            <Input placeholder="可选：自定义部件名称（留空用预设名）" value={pickerCustomName} onChange={(e) => setPickerCustomName(e.target.value)} style={{ width: 280 }} data-testid="picker-name-input" />
            <Button onClick={onOpenLibrary}>去素材库上传图片</Button>
          </Space>
          <Row gutter={[10, 10]}>
            {Object.values(assetMetaMap).map((a) => (
              <Col span={6} key={a.asset_id}>
                <Card size="small" styles={{ body: { padding: 8 } }}>
                  <PartAssetThumb api={api} projectId={project.id} asset={a} />
                  <div style={{ fontSize: 12, marginTop: 4 }} title={a.name}><b>{a.name}</b> · v{a.current_revision}</div>
                  <Button
                    size="small"
                    type="primary"
                    block
                    style={{ marginTop: 4 }}
                    data-testid={`add-asset-part-${a.asset_id}`}
                    onClick={() => {
                      const preset = PART_TYPE_PRESETS.find((p) => p.value === pickerPreset) ?? PART_TYPE_PRESETS[4];
                      const name = pickerCustomName.trim() || preset.label;
                      const { next, component_id } = addComponentToDraft(draft ?? { name: committed?.name ?? '角色', description: '', view_key: 'front', components: [] }, {
                        asset_id: a.asset_id,
                        asset_revision: a.current_revision,
                        name,
                        base_width: a.width ?? 100,
                        base_height: a.height ?? 100,
                        part_type: preset.part_type,
                      });
                      commitDraftChange(next, `添加部件 ${name}`);
                      setSelectedComponentId(component_id);
                      setPickerCustomName('');
                    }}
                  >
                    添加为「{pickerCustomName.trim() || (PART_TYPE_PRESETS.find((p) => p.value === pickerPreset) ?? PART_TYPE_PRESETS[4]).label}」
                  </Button>
                </Card>
              </Col>
            ))}
          </Row>
        </Space>
      </Modal>

      {/* 切换角色未保存三选 */}
      <Modal
        title="当前角色有未保存草稿"
        open={switchGuardTarget !== null}
        onCancel={() => setSwitchGuardTarget(null)}
        footer={[
          <Button key="cancel" onClick={() => setSwitchGuardTarget(null)}>取消切换</Button>,
          <Button key="discard" danger loading={switchBusy} onClick={async () => {
            const target = switchGuardTarget;
            setSwitchGuardTarget(null);
            if (target) await doOpenCharacter(target);
          }}>放弃未保存更改并切换</Button>,
          <Button key="save" type="primary" loading={switchBusy} onClick={async () => {
            setSwitchBusy(true);
            const ok = await handleSaveCharacter();
            setSwitchBusy(false);
            const target = switchGuardTarget;
            setSwitchGuardTarget(null);
            if (ok && target) await doOpenCharacter(target);
          }}>保存后切换</Button>,
        ]}
      >
        <Alert type="warning" showIcon message="当前角色本地草稿尚未写入 SQLite，切换前请选择处理方式" />
      </Modal>

      {/* 角色 409 冲突 */}
      <Modal
        title="角色保存被拦截：版本冲突（409 REVISION_CONFLICT）"
        open={conflictState !== null}
        onCancel={() => setConflictState(null)}
        footer={[
          <Button key="keep" onClick={() => setConflictState(null)}>保留草稿继续编辑</Button>,
          <Button key="reload" onClick={async () => {
            if (!committed) return;
            const fresh = await api.getCharacter(project.id, committed.id);
            applyLoadedDefinition(fresh, true);
            setConflictState(null);
            message.success(`已重新加载服务端最新角色 r${fresh.revision}`);
          }} data-testid="character-conflict-reload-btn">重新加载服务端最新版本（放弃本地未保存修改）</Button>,
          <Button key="rebase" type="primary" onClick={async () => {
            if (!committed) return;
            const fresh = await api.getCharacter(project.id, committed.id);
            setCommitted(fresh);
            committedRef.current = fresh;
            await performSaveWithBase(fresh.revision);
          }} data-testid="character-conflict-rebase-btn">基于最新 r{conflictState?.serverRevision ?? '?'} 提交我的草稿</Button>,
        ]}
      >
        <Alert type="error" showIcon message="后端拒绝了过期 base_revision 写入，旧数据未被覆盖" description={conflictState?.message} />
      </Modal>
    </div>
  );
}
