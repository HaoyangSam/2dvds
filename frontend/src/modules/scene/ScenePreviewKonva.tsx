import { useEffect, useMemo, useRef, useState } from 'react';
import Konva from 'konva';
import type { ApiClient } from '../../api/client.ts';
import type { CameraState, CharacterDefinition, ColorValueData, ExpressionMapping, ProjectMediaSettings, SceneNode } from '../../api/types.ts';
import { layeredDepthFirstOrder } from '../../core/transform.ts';
import { applyExpressionOverrides, evaluateTimelineAt, findOverridesForExpression, type EvalTimelineEvent } from '../motion/sceneEvalModel.ts';

export interface ScenePreviewKonvaProps {
  api: ApiClient;
  projectId: string;
  sceneId: string;
  width: number;
  height: number;
  bgColor: ColorValueData;
  camera: CameraState;
  nodes: SceneNode[];
  charactersById: Record<string, CharacterDefinition>;
  expressionMapsByChar: Record<string, ExpressionMapping[]>;
  timelineEvents: EvalTimelineEvent[];
  media: ProjectMediaSettings;
  previewTimeUs: number;
  useTimelinePreview: boolean;
  selectedNodeId?: string | null;
  onSelectNode?: (nodeId: string | null) => void;
  onMoveNodeLocal?: (nodeId: string, x: number, y: number) => void;
  onTransformNodeLocal?: (nodeId: string, patch: { x: number; y: number; rotation: number; scale_x: number; scale_y: number }) => void;
  interactive: boolean;
  stageWidth?: number;
  stageHeight?: number;
}

function round3(n: number): number {
  return Math.round(n * 1000) / 1000;
}

function rgbaCss(c: ColorValueData): string {
  const to255 = (v: number) => Math.round(Math.max(0, Math.min(1, v)) * 255);
  return `rgba(${to255(c.r)},${to255(c.g)},${to255(c.b)},${Math.max(0, Math.min(1, c.a))})`;
}

/** 在父 Group 下渲染一组角色部件（嵌套 Group 表达父子变换）。 */
function renderCharacterParts(
  parentGroup: Konva.Group,
  components: CharacterDefinition['components'],
  images: Map<string, HTMLImageElement>,
  getUrl: (aid: string, rev: number) => string,
  onImageLoaded: () => void,
) {
  const byParent = new Map<string | null, CharacterDefinition['components']>();
  for (const c of components) {
    const arr = byParent.get(c.parent_component_id) ?? [];
    arr.push(c);
    byParent.set(c.parent_component_id, arr);
  }
  for (const arr of byParent.values()) arr.sort((a, b) => (a.layer.layer_order !== b.layer.layer_order ? a.layer.layer_order - b.layer.layer_order : a.component_id < b.component_id ? -1 : 1));
  const compGroups = new Map<string, Konva.Group>();
  const walk = (pid: string | null, container: Konva.Group) => {
    for (const c of byParent.get(pid) ?? []) {
      const t = c.transform;
      const g = new Konva.Group({
        x: t.x, y: t.y, scaleX: t.scale_x, scaleY: t.scale_y, rotation: t.rotation,
        offsetX: t.anchor_x * c.geometry.base_width, offsetY: t.anchor_y * c.geometry.base_height,
        opacity: c.opacity, visible: c.layer.visible, listening: false,
      });
      const im = images.get(`${c.asset_id}:${c.asset_revision}`);
      if (im && im.complete && im.naturalWidth > 0) {
        g.add(new Konva.Image({ image: im, width: c.geometry.base_width, height: c.geometry.base_height, listening: false }));
      } else {
        g.add(new Konva.Rect({ width: c.geometry.base_width, height: c.geometry.base_height, stroke: '#94a3b8', dash: [4, 4], listening: false }));
      }
      container.add(g);
      compGroups.set(c.component_id, g);
      walk(c.component_id, g);
    }
  };
  walk(null, parentGroup);
  void getUrl; void onImageLoaded;
}

export function ScenePreviewKonva(props: ScenePreviewKonvaProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<Konva.Stage | null>(null);
  const layerRef = useRef<Konva.Layer | null>(null);
  const rootGroupRef = useRef<Konva.Group | null>(null);
  const imagesRef = useRef<Map<string, HTMLImageElement>>(new Map());
  const [imgTick, setImgTick] = useState(0);
  const cbRef = useRef(props);
  cbRef.current = props;

  const stageW = props.stageWidth ?? 840;
  const stageH = props.stageHeight ?? 470;

  // 预加载场景中全部可能用到的图片版本（部件默认图 + 当前可能覆盖图）
  useEffect(() => {
    const want = new Set<string>();
    for (const n of props.nodes) if (n.asset_id && n.asset_revision) want.add(`${n.asset_id}:${n.asset_revision}`);
    for (const ch of Object.values(props.charactersById)) {
      for (const c of ch.components) want.add(`${c.asset_id}:${c.asset_revision}`);
    }
    for (const mappings of Object.values(props.expressionMapsByChar)) {
      for (const m of mappings) {
        for (const o of m.overrides) if (o.asset_id && o.asset_revision) want.add(`${o.asset_id}:${o.asset_revision}`);
      }
    }
    for (const key of Array.from(want)) {
      if (imagesRef.current.has(key)) continue;
      const sep = key.indexOf(':');
      const aid = key.slice(0, sep);
      const rev = Number(key.slice(sep + 1));
      const im = new Image();
      im.crossOrigin = 'anonymous';
      im.src = props.api.assetContentUrl(props.projectId, aid, rev);
      im.onload = () => setImgTick((n) => n + 1);
      imagesRef.current.set(key, im);
    }
  }, [props.nodes, props.charactersById, props.expressionMapsByChar, props.api, props.projectId]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const stage = new Konva.Stage({ container: el, width: stageW, height: stageH });
    const layer = new Konva.Layer();
    const rootGroup = new Konva.Group({ name: 'scene-root' });
    layer.add(rootGroup);
    stage.add(layer);
    stage.on('mousedown touchstart', (e) => {
      let cur: Konva.Node | null = e.target;
      while (cur) {
        if (cur.getAttr('sceneNodeRoot')) {
          cbRef.current.onSelectNode?.(String(cur.id()));
          return;
        }
        cur = cur.getParent();
      }
      cbRef.current.onSelectNode?.(null);
    });
    stageRef.current = stage;
    layerRef.current = layer;
    rootGroupRef.current = rootGroup;
    return () => {
      stage.destroy();
      stageRef.current = null;
      layerRef.current = null;
      rootGroupRef.current = null;
      imagesRef.current.clear();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const previewState = useMemo(() => {
    const evs = props.useTimelinePreview ? props.timelineEvents : [];
    return evaluateTimelineAt(evs, props.nodes, props.camera, {
      timeUs: props.previewTimeUs, fpsNum: props.media.fps_num, fpsDen: props.media.fps_den,
    });
  }, [props.useTimelinePreview, props.timelineEvents, props.nodes, props.camera, props.previewTimeUs, props.media.fps_num, props.media.fps_den]);

  useEffect(() => {
    const rootGroup = rootGroupRef.current;
    const layer = layerRef.current;
    const stage = stageRef.current;
    if (!rootGroup || !layer || !stage) return;
    stage.width(stageW);
    stage.height(stageH);
    rootGroup.destroyChildren();

    const fit = Math.min(stageW / Math.max(1, props.width), stageH / Math.max(1, props.height));
    const outer = new Konva.Group({ scaleX: fit, scaleY: fit });
    rootGroup.add(outer);
    outer.add(new Konva.Rect({ x: 0, y: 0, width: props.width, height: props.height, fill: rgbaCss(props.bgColor), stroke: '#94a3b8', strokeWidth: 2 / fit, listening: true }));

    // 相机视图组：与 M_view = T(W/2,H/2)·S(zoom)·R(-rot)·T(-cam.x,-cam.y) 等价（zoom 均匀缩放满足交换）
    const cam = previewState.camera;
    const camGroup = new Konva.Group({
      x: props.width / 2, y: props.height / 2,
      scaleX: cam.zoom, scaleY: cam.zoom, rotation: -cam.rotation_deg,
      offsetX: cam.x, offsetY: cam.y,
    });
    outer.add(camGroup);

    const motionMap = new Map(previewState.motions.map((m) => [m.node_id, m]));
    const exprMap = new Map(previewState.expressions.map((e) => [e.node_id, e.expression]));
    const effTransforms = new Map(props.nodes.map((n) => {
      const m = motionMap.get(n.node_id);
      return [n.node_id, m ? { ...n.transform, x: m.x, y: m.y, scale_x: m.scale_x, scale_y: m.scale_y, rotation: m.rotation } : n.transform] as const;
    }));
    const hier = props.nodes.map((n) => ({ id: n.node_id, parent_id: n.parent_node_id, transform: effTransforms.get(n.node_id)!, geometry: n.geometry, layer_order: n.layer.layer_order }));
    const drawOrder = layeredDepthFirstOrder(hier);
    const byId = new Map(props.nodes.map((n) => [n.node_id, n]));
    const effVisCache = new Map<string, boolean>();
    const isEffVisible = (n: SceneNode): boolean => {
      if (effVisCache.has(n.node_id)) return effVisCache.get(n.node_id)!;
      const pv = n.parent_node_id && byId.has(n.parent_node_id) ? isEffVisible(byId.get(n.parent_node_id)!) : true;
      const res = pv && n.layer.visible;
      effVisCache.set(n.node_id, res);
      return res;
    };

    const groups = new Map<string, Konva.Group>();
    const getUrl = (aid: string, rev: number) => props.api.assetContentUrl(props.projectId, aid, rev);

    for (const nid of drawOrder) {
      const node = byId.get(nid)!;
      const t = effTransforms.get(nid)!;
      const m = motionMap.get(nid);
      const parentGroup = node.parent_node_id && groups.has(node.parent_node_id) ? groups.get(node.parent_node_id)! : camGroup;
      const g = new Konva.Group({
        id: node.node_id,
        x: t.x, y: t.y, scaleX: t.scale_x, scaleY: t.scale_y, rotation: t.rotation,
        offsetX: t.anchor_x * node.geometry.base_width, offsetY: t.anchor_y * node.geometry.base_height,
        opacity: m ? m.opacity : node.opacity,
        visible: isEffVisible(node),
        draggable: props.interactive && !node.layer.locked && props.useTimelinePreview === false,
        name: 'scene-node-root',
      });
      g.setAttr('sceneNodeRoot', true);
      g.setAttr('nodeKind', node.node_kind);
      groups.set(node.node_id, g);
      parentGroup.add(g);

      if (node.node_kind === 'background_image' || node.node_kind === 'prop_image') {
        const im = node.asset_id && node.asset_revision ? imagesRef.current.get(`${node.asset_id}:${node.asset_revision}`) : undefined;
        if (im && im.complete && im.naturalWidth > 0) {
          g.add(new Konva.Image({ image: im, width: node.geometry.base_width, height: node.geometry.base_height, listening: true }));
        } else {
          g.add(new Konva.Rect({ width: node.geometry.base_width, height: node.geometry.base_height, fill: '#cbd5e1', stroke: '#64748b', dash: [5, 4], listening: true }));
        }
      } else {
        const ch = props.charactersById[node.character_id ?? ''];
        if (ch) {
          const currentExpr = props.useTimelinePreview ? (exprMap.get(node.node_id) ?? node.base_expression) : node.base_expression;
          const mappings = props.expressionMapsByChar[ch.id] ?? [];
          const overrides = findOverridesForExpression(mappings, currentExpr);
          const overridden = applyExpressionOverrides(ch.components, overrides);
          let cx = 0, cy = 0;
          if (ch.components.length > 0) {
            const xs = ch.components.map((c) => c.transform.x);
            const ys = ch.components.map((c) => c.transform.y);
            cx = (Math.min(...xs) + Math.max(...xs)) / 2;
            cy = (Math.min(...ys) + Math.max(...ys)) / 2;
          }
          const inner = new Konva.Group({ x: -cx, y: -cy, listening: true });
          g.add(inner);
          renderCharacterParts(inner, overridden, imagesRef.current, getUrl, () => setImgTick((v) => v + 1));
        }
      }
    }

    // 选中框高亮（简单矩形边框随 Group 变换，避免 Transformer 与嵌套层级冲突；拖拽拖动位置稳定可靠）
    if (props.selectedNodeId && groups.has(props.selectedNodeId)) {
      const sg = groups.get(props.selectedNodeId)!;
      const node = byId.get(props.selectedNodeId)!;
      sg.add(new Konva.Rect({
        x: -node.geometry.base_width * node.transform.anchor_x,
        y: -node.geometry.base_height * node.transform.anchor_y,
        width: node.geometry.base_width, height: node.geometry.base_height,
        stroke: '#1677ff', strokeWidth: 3 / fit, listening: false, name: 'selection-highlight',
      }));
    }

    // 拖动事件：dragend 只回写本地草稿，不直接写库
    for (const [nid, g] of groups.entries()) {
      g.on('dragend', () => {
        cbRef.current.onMoveNodeLocal?.(nid, round3(g.x()), round3(g.y()));
      });
    }
    layer.batchDraw();
  }, [props.width, props.height, props.bgColor, props.nodes, props.charactersById, props.expressionMapsByChar, previewState, props.useTimelinePreview, props.interactive, props.selectedNodeId, props.api, props.projectId, stageW, stageH, imgTick]);

  return (
    <div
      ref={containerRef}
      data-testid="scene-preview-canvas"
      data-preview-time-us={props.previewTimeUs}
      data-selected-node-id={props.selectedNodeId ?? ''}
      style={{ border: '1px solid #e2e8f0', background: '#f1f5f9', display: 'inline-block', lineHeight: 0 }}
    />
  );
}

export default ScenePreviewKonva;
