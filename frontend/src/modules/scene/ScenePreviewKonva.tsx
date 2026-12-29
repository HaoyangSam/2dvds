import { useEffect, useMemo, useRef, useState } from 'react';
import Konva from 'konva';
import type { ApiClient } from '../../api/client.ts';
import type {
  CameraState, CharacterDefinition, ColorValueData, ExpressionMapping, ProjectFontItem, ProjectMediaSettings,
  SceneNode, SubtitleCueData, TextNodeLayoutItem,
} from '../../api/types.ts';
import { layeredDepthFirstOrder } from '../../core/transform.ts';
import { applyExpressionOverrides, applyVisemeOverrides, evaluateTimelinePreviewSafe, findOverridesForExpression, type EvalTimelineEvent } from '../motion/sceneEvalModel.ts';
import { cssFontFamilyForProjectFont, resolveNodeTextVisualAt, sceneNodeToTextEntity, type NodeTextVisual } from '../text/textPreviewModel.ts';
import { graphemeClusters } from '../text/textModel.ts';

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
  /** 阶段 4：项目已登记字体（用于 @font-face 真实字体加载与缺失预判） */
  projectFonts?: ProjectFontItem[];
  /** 阶段 4：字幕轨 cue（时间轴预览时按激活区间替换字幕节点文本） */
  subtitleCues?: SubtitleCueData[];
  audioAnchorStartsUs?: Record<string, number>;
  /** 外部手动触发文字布局重检的计数器 */
  textLayoutRefreshToken?: number;
  /** 将最近一次后端 layout 结果回传给父组件（用于属性面板 Alert） */
  onTextLayoutItemsChange?: (items: Record<string, TextNodeLayoutItem>) => void;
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
  const loadedCssFontsRef = useRef<Set<string>>(new Set());
  const seqRef = useRef(0);
  const [imgTick, setImgTick] = useState(0);
  const [fontTick, setFontTick] = useState(0);
  const [layoutMap, setLayoutMap] = useState<Record<string, TextNodeLayoutItem>>({});
  const [renderedSignature, setRenderedSignature] = useState('');
  const cbRef = useRef(props);
  cbRef.current = props;

  const stageW = props.stageWidth ?? 840;
  const stageH = props.stageHeight ?? 470;

  const fpsNum = props.media.fps_num;
  const fpsDen = props.media.fps_den;
  const subtitleCues = props.subtitleCues;
  const anchorStarts = props.audioAnchorStartsUs;

  // 每个文字节点在当前预览时刻的纯求值结果（逐字显示、高亮、字幕激活区间）
  const textVisuals = useMemo(() => {
    const out: Record<string, NodeTextVisual> = {};
    for (const n of props.nodes) {
      if (n.node_kind !== 'text' || !n.text) continue;
      const v = resolveNodeTextVisualAt(n, props.useTimelinePreview ? props.timelineEvents : [], subtitleCues, {
        useTimelinePreview: props.useTimelinePreview,
        timeUs: props.previewTimeUs,
        fpsNum,
        fpsDen,
        audioAnchorStartsUs: anchorStarts,
      });
      if (v) out[n.node_id] = v;
    }
    return out;
  }, [props.nodes, props.timelineEvents, props.useTimelinePreview, props.previewTimeUs, fpsNum, fpsDen, subtitleCues, anchorStarts]);

  // 文字布局签名（供 120ms 防抖 batch 与自动化核对）
  const layoutRequestKey = useMemo(() => {
    const textNodes = props.nodes.filter((n) => n.node_kind === 'text' && n.text);
    if (textNodes.length === 0) return '';
    const payload = textNodes.map((n) => {
      const v = textVisuals[n.node_id];
      const content = v ? v.renderedText : n.text!.content;
      return [n.node_id, content, n.geometry.base_width, n.geometry.base_height, n.text!.box_mode, n.text!.style];
    });
    return JSON.stringify({ nodes: payload, refresh: props.textLayoutRefreshToken ?? 0 });
  }, [props.nodes, textVisuals, props.textLayoutRefreshToken]);

  const visibleSummaryAttr = useMemo(() => {
    const nodesSummary: Record<string, unknown> = {};
    let hlCount = 0;
    for (const n of props.nodes) {
      if (n.node_kind !== 'text' || !n.text) continue;
      const v = textVisuals[n.node_id];
      if (!v) continue;
      if (v.highlight) hlCount += 1;
      nodesSummary[n.node_id] = {
        visible: graphemeClusters(v.renderedText).length,
        total: v.totalGraphemes,
        visibleCountFromAnim: v.visibleGraphemeCount,
        highlight: v.highlight ? [v.highlight.from_char, v.highlight.to_char] : null,
        text: v.renderedText,
        subtitleActive: v.subtitleActive,
        activeCueId: v.activeCueId,
      };
    }
    return JSON.stringify({ nodes: nodesSummary, highlightActiveCount: hlCount });
  }, [props.nodes, textVisuals]);

  // 120ms 防抖拉取后端真实字体布局；竞态保护只采纳最新请求
  useEffect(() => {
    const textNodes = props.nodes.filter((n) => n.node_kind === 'text' && n.text);
    if (textNodes.length === 0) {
      setLayoutMap({});
      setRenderedSignature('');
      cbRef.current.onTextLayoutItemsChange?.({});
      return;
    }
    const entities = textNodes.map((n) => {
      const v = textVisuals[n.node_id];
      return sceneNodeToTextEntity(n, v ? v.renderedText : n.text!.content);
    });
    const mySeq = ++seqRef.current;
    const timer = window.setTimeout(() => {
      cbRef.current.api.batchTextLayout(cbRef.current.projectId, entities)
        .then((res) => {
          if (mySeq !== seqRef.current) return;
          const map: Record<string, TextNodeLayoutItem> = {};
          for (const it of res.items) map[it.id] = it;
          setLayoutMap(map);
          setRenderedSignature(`batch_${mySeq}_${res.items.length}_${Math.round(res.elapsed_ms * 100)}`);
          cbRef.current.onTextLayoutItemsChange?.(map);
        })
        .catch((err) => {
          if (mySeq !== seqRef.current) return;
          const map: Record<string, TextNodeLayoutItem> = {};
          for (const n of textNodes) {
            map[n.node_id] = {
              id: n.node_id, ok: false, font_status: 'missing', font_face_info: null, layout: null,
              unsupported_characters: [], unsupported_features: [], warnings: [],
              error_code: err instanceof Error ? err.message : 'LAYOUT_BATCH_FAILED', message: '排版请求失败（网络或服务异常），未用替代字体绘制',
            };
          }
          setLayoutMap(map);
          setRenderedSignature(`batch_err_${mySeq}`);
          cbRef.current.onTextLayoutItemsChange?.(map);
        });
    }, 120);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layoutRequestKey, props.api, props.projectId]);

  // 导入字体通过受控 @font-face 加载（不覆盖系统字体名，避免同名冲突）；加载完成后重绘
  useEffect(() => {
    if (!props.projectFonts || props.projectFonts.length === 0) return;
    const usedIds = new Set(props.nodes.filter((n) => n.node_kind === 'text' && n.text).map((n) => n.text!.style.font.font_id));
    for (const pf of props.projectFonts) {
      if (!usedIds.has(pf.font_id) || pf.source_type !== 'project_imported') continue;
      if (loadedCssFontsRef.current.has(pf.font_id)) continue;
      loadedCssFontsRef.current.add(pf.font_id);
      const cssFam = cssFontFamilyForProjectFont(pf, pf.family_name);
      try {
        const ff = new FontFace(cssFam, `url("${props.api.importedFontFileUrl(props.projectId, pf.font_id, pf.expected_sha256)}")`, {
          weight: String(pf.weight || 400),
          style: pf.italic ? 'italic' : 'normal',
        });
        ff.load()
          .then((loaded) => {
            document.fonts.add(loaded);
            setFontTick((n) => n + 1);
          })
          .catch(() => { /* 字体文件缺失/损坏时保持缺字状态，由 batch font_status 呈现警示 */ });
      } catch { /* 忽略不支持 FontFace 的环境 */ }
    }
  }, [props.projectFonts, props.nodes, props.api, props.projectId, layoutMap]);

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
    return evaluateTimelinePreviewSafe(evs, props.nodes, props.camera, {
      timeUs: props.previewTimeUs, fpsNum: props.media.fps_num, fpsDen: props.media.fps_den,
      audioAnchorStartsUs: props.audioAnchorStartsUs,
    }).result;
  }, [props.useTimelinePreview, props.timelineEvents, props.nodes, props.camera, props.previewTimeUs, props.media.fps_num, props.media.fps_den, props.audioAnchorStartsUs]);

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
      } else if (node.node_kind === 'text' && node.text) {
        const st = node.text.style;
        const bw = node.geometry.base_width;
        const bh = node.geometry.base_height;
        const item = layoutMap[node.node_id];
        const pf = props.projectFonts?.find((f) => f.font_id === st.font.font_id);
        const isMissing = item ? item.font_status === 'missing' : Boolean(props.projectFonts && props.projectFonts.length > 0 && !pf);
        const v = textVisuals[node.node_id];
        // 透明热区矩形：保证拖拽/点击命中整个文本框
        g.add(new Konva.Rect({ x: 0, y: 0, width: bw, height: bh, fill: 'rgba(0,0,0,0.001)', listening: true }));

        if (isMissing) {
          // 缺字体：红色虚线警示框，绝不绘制替代字体的正文内容
          g.add(new Konva.Rect({ x: 0, y: 0, width: bw, height: bh, stroke: '#ff4d4f', strokeWidth: 2, dash: [8, 5], fill: 'rgba(255,77,79,0.08)', listening: false, name: 'text-missing-box' }));
          g.add(new Konva.Text({ text: '⚠ 字体缺失（未静默替换）', x: 6, y: 6, fontSize: Math.min(18, Math.max(11, bw / 30)), fill: '#cf1322', listening: false }));
        } else if (item && item.layout) {
          const layout = item.layout;
          if (v && v.subtitleActive) {
            const fontFamily = cssFontFamilyForProjectFont(pf, pf?.family_name || 'sans-serif');
            const fontStyle = st.italic ? (st.font_weight >= 600 ? 'bold italic' : 'italic') : (st.font_weight >= 600 ? 'bold' : 'normal');
            const baseCfg = {
              fontSize: st.font_size_px,
              fontFamily,
              fontStyle,
              letterSpacing: st.letter_spacing_px,
              lineHeight: st.line_height_ratio,
              align: 'left' as const,
              wrap: 'none' as const,
              strokeWidth: st.stroke ? st.stroke.width_px : 0,
              shadowColor: st.shadow ? rgbaCss(st.shadow.color) : undefined,
              shadowOffsetX: st.shadow?.offset_x_px ?? 0,
              shadowOffsetY: st.shadow?.offset_y_px ?? 0,
              shadowBlur: st.shadow?.blur_px ?? 0,
              opacity: st.opacity,
              listening: false,
            };
            for (const line of layout.lines) {
              for (const seg of line.segments) {
                const segW = Math.max(seg.width_px + st.letter_spacing_px + 8, 2);
                g.add(new Konva.Text({
                  ...baseCfg,
                  text: seg.text,
                  x: seg.x_offset,
                  y: line.y_offset,
                  width: segW,
                  fill: rgbaCss(st.fill_color),
                  stroke: st.stroke ? rgbaCss(st.stroke.color) : undefined,
                  name: seg.is_ellipsis ? 'text-ellipsis-seg' : 'text-seg',
                }));
                if (v.highlight && !seg.is_ellipsis) {
                  const hf = Math.max(seg.source_start_char, v.highlight.from_char);
                  const ht = Math.min(seg.source_end_char, v.highlight.to_char);
                  if (ht > hf) {
                    const clusters = graphemeClusters(seg.text);
                    const before = clusters.slice(0, Math.max(0, hf - seg.source_start_char)).join('');
                    const upTo = clusters.slice(0, Math.max(0, ht - seg.source_start_char)).join('');
                    const measureT = new Konva.Text({ ...baseCfg, text: upTo });
                    const preW = before ? measureT.measureSize(before).width : 0;
                    const upToW = measureT.measureSize(upTo).width;
                    const hlW = Math.max(0, upToW - preW);
                    measureT.destroy();
                    if (hlW > 0) {
                      const hlGroup = new Konva.Group({
                        x: seg.x_offset, y: line.y_offset,
                        clip: { x: preW, y: -4, width: hlW, height: st.font_size_px * st.line_height_ratio + 8 },
                        listening: false,
                        name: 'text-highlight-clip',
                      });
                      hlGroup.setAttr('highlightRange', [hf, ht]);
                      hlGroup.add(new Konva.Text({
                        ...baseCfg,
                        text: seg.text,
                        x: 0, y: 0,
                        width: segW,
                        fill: rgbaCss(v.highlight.color),
                        stroke: undefined,
                        shadowColor: undefined,
                        name: 'text-highlight-seg',
                      }));
                      g.add(hlGroup);
                    }
                  }
                }
              }
            }
            if (layout.truncated && st.overflow_policy === 'ellipsis') {
              g.add(new Konva.Rect({ x: 2, y: Math.max(0, bh - 22), width: 116, height: 20, fill: 'rgba(250,173,20,0.88)', cornerRadius: 3, listening: false }));
              g.add(new Konva.Text({ text: `省略截断 ${layout.truncated_graphemes} 字`, x: 6, y: Math.max(2, bh - 19), fontSize: 12, fill: '#000', listening: false }));
            }
          }
        }
      } else {
        const ch = props.charactersById[node.character_id ?? ''];
        if (ch) {
          const currentExpr = props.useTimelinePreview ? (exprMap.get(node.node_id) ?? node.base_expression) : node.base_expression;
          const mappings = props.expressionMapsByChar[ch.id] ?? [];
          const overrides = findOverridesForExpression(mappings, currentExpr);
          const currentViseme = props.useTimelinePreview ? (previewState.visemes.find((v) => v.node_id === node.node_id)?.viseme ?? null) : null;
          const overridden = currentViseme ? applyVisemeOverrides(applyExpressionOverrides(ch.components, overrides), currentViseme) : applyExpressionOverrides(ch.components, overrides);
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

    // 选中框高亮：文字节点单独按局部 (0,0,base_width,base_height) 绘制；非文字节点保持原逻辑不变
    if (props.selectedNodeId && groups.has(props.selectedNodeId)) {
      const sg = groups.get(props.selectedNodeId)!;
      const node = byId.get(props.selectedNodeId)!;
      if (node.node_kind === 'text') {
        sg.add(new Konva.Rect({
          x: 0, y: 0, width: node.geometry.base_width, height: node.geometry.base_height,
          stroke: '#1677ff', strokeWidth: 2, dash: [4, 2], listening: false, name: 'selection-highlight-text',
        }));
      } else {
        sg.add(new Konva.Rect({
          x: -node.geometry.base_width * node.transform.anchor_x,
          y: -node.geometry.base_height * node.transform.anchor_y,
          width: node.geometry.base_width, height: node.geometry.base_height,
          stroke: '#1677ff', strokeWidth: 3 / fit, listening: false, name: 'selection-highlight',
        }));
      }
    }

    // 拖动事件：dragend 只回写本地草稿，不直接写库
    for (const [nid, g] of groups.entries()) {
      g.on('dragend', () => {
        cbRef.current.onMoveNodeLocal?.(nid, round3(g.x()), round3(g.y()));
      });
    }
    layer.batchDraw();
  }, [props.width, props.height, props.bgColor, props.nodes, props.charactersById, props.expressionMapsByChar, previewState, props.useTimelinePreview, props.interactive, props.selectedNodeId, props.api, props.projectId, stageW, stageH, imgTick, layoutMap, fontTick, textVisuals, props.projectFonts]);

  const textNodeList = props.nodes.filter((n) => n.node_kind === 'text' && n.text);
  let missingCount = 0;
  let layoutCount = 0;
  const diagnostics: { missingIds: string[]; overflowIds: string[]; ellipsisIds: string[]; unsupportedIds: string[]; layoutCount: number } = {
    missingIds: [], overflowIds: [], ellipsisIds: [], unsupportedIds: [], layoutCount: 0,
  };
  for (const n of textNodeList) {
    const item = layoutMap[n.node_id];
    const pf = props.projectFonts?.find((f) => f.font_id === n.text!.style.font.font_id);
    const isMissing = item ? item.font_status === 'missing' : Boolean(props.projectFonts && props.projectFonts.length > 0 && !pf);
    if (isMissing) { missingCount += 1; diagnostics.missingIds.push(n.node_id); }
    if (item?.layout) { layoutCount += 1; diagnostics.layoutCount += 1; }
    if (item?.layout?.overflowed && n.text!.style.overflow_policy === 'warn') diagnostics.overflowIds.push(n.node_id);
    if (item?.layout?.truncated) diagnostics.ellipsisIds.push(n.node_id);
    if (item && (item.unsupported_characters.length > 0 || item.unsupported_features.length > 0)) diagnostics.unsupportedIds.push(n.node_id);
  }
  const positionsAttr = JSON.stringify(Object.fromEntries(textNodeList.map((n) => [n.node_id, {
    x: n.transform.x, y: n.transform.y, scale_x: n.transform.scale_x, scale_y: n.transform.scale_y,
    base_width: n.geometry.base_width, base_height: n.geometry.base_height,
  }])));

  return (
    <div
      ref={containerRef}
      data-testid="scene-preview-canvas"
      data-preview-time-us={props.previewTimeUs}
      data-selected-node-id={props.selectedNodeId ?? ''}
      data-text-layout-count={layoutCount}
      data-text-missing-count={missingCount}
      data-text-render-signature={renderedSignature}
      data-text-visible-summary={visibleSummaryAttr}
      data-text-diagnostics={JSON.stringify(diagnostics)}
      data-text-node-positions={positionsAttr}
      style={{ border: '1px solid #e2e8f0', background: '#f1f5f9', display: 'inline-block', lineHeight: 0 }}
    />
  );
}

export default ScenePreviewKonva;
