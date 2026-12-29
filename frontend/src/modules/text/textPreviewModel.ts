/**
 * 阶段 4 文字节点求值与布局桥接纯模型（与后端 scene_ir / evaluate_text_events_at 同口径）。
 */
import type {
  ColorValueData, FontRefData, ProjectFontItem, SceneNode, TextEntityData, TextKind, TextStyleData,
} from '../../api/types.ts';
import { frameTimeUsExact } from '../../core/timebase.ts';
import { graphemeClusters, sliceGraphemes } from './textModel.ts';
import { evaluateSubtitlesAtLocal } from './subtitleDraftModel.ts';
import type { EvalTimelineEvent } from '../motion/sceneEvalModel.ts';
import { easingFactor } from '../motion/sceneEvalModel.ts';
import type { SubtitleCueData } from '../../api/types.ts';

export interface TextHighlightRange {
  from_char: number;
  to_char: number;
  color: ColorValueData;
}

export interface TextAnimEvalResult {
  visibleCount: number | null;
  highlight: TextHighlightRange | null;
}

function spanStartEndRat(span: { mode: 'microsecond'; start_us: number; duration_us: number } | { mode: 'frame'; start_frame: number; duration_frames: number }, fpsNum: number, fpsDen: number): [{ n: bigint; d: bigint }, { n: bigint; d: bigint }] {
  if (span.mode === 'microsecond') {
    return [{ n: BigInt(span.start_us), d: 1n }, { n: BigInt(span.start_us + span.duration_us), d: 1n }];
  }
  const s = frameTimeUsExact(span.start_frame, fpsNum, fpsDen);
  const e = frameTimeUsExact(span.start_frame + span.duration_frames, fpsNum, fpsDen);
  return [{ n: s.n, d: s.d }, { n: e.n, d: e.d }];
}

function halfUpFromFraction(val: number): number {
  return Math.floor(val + 0.5);
}

/** 与后端 evaluate_text_events_at 同规则：typewriter 延续终值/插值，highlight 单胜者且夹取到可见字数。 */
export function evaluateTextAnimationAt(
  timelineEvents: EvalTimelineEvent[],
  targetNodeId: string,
  totalGraphemes: number,
  opts: { timeUs: number; fpsNum: number; fpsDen: number },
): TextAnimEvalResult {
  const tRat = { n: BigInt(opts.timeUs), d: 1n };
  const items: Array<{ ev: EvalTimelineEvent; s: { n: bigint; d: bigint }; e: { n: bigint; d: bigint } }> = [];
  for (const ev of timelineEvents) {
    if (ev.event_kind !== 'text' || ev.target_instance_id !== targetNodeId) continue;
    const [s, e] = spanStartEndRat(ev.span as never, opts.fpsNum, opts.fpsDen);
    items.push({ ev, s, e });
  }
  const lt = (a: { n: bigint; d: bigint }, b: { n: bigint; d: bigint }) => a.n * b.d < b.n * a.d;
  const lte = (a: { n: bigint; d: bigint }, b: { n: bigint; d: bigint }) => a.n * b.d <= b.n * a.d;
  const tw = items.filter((it) => it.ev.channel === 'typewriter');
  const hl = items.filter((it) => it.ev.channel === 'highlight' && lte(it.s, tRat) && lt(tRat, it.e));
  const twTargetEnd = (it: { ev: EvalTimelineEvent }) => {
    const ec = it.ev.params.end_chars;
    return ec == null ? totalGraphemes : Number(ec);
  };
  // 排序优先级：priority 降 -> start 降 -> id 升（与后端 _event_sort_min_key 对齐；ended 取最近结束用 (end 降, id 升)）
  const startSort = (a: (typeof tw)[number], b: (typeof tw)[number]) => {
    const pd = (b.ev.priority ?? 0) - (a.ev.priority ?? 0);
    if (pd !== 0) return pd;
    const sc = b.s.n * a.s.d - a.s.n * b.s.d;
    if (sc !== 0n) return sc > 0n ? 1 : -1;
    return a.ev.id < b.ev.id ? -1 : a.ev.id > b.ev.id ? 1 : 0;
  };
  const endedSort = (a: (typeof tw)[number], b: (typeof tw)[number]) => {
    const ec = b.e.n * a.e.d - a.e.n * b.e.d;
    if (ec !== 0n) return ec > 0n ? 1 : -1;
    return a.ev.id < b.ev.id ? -1 : a.ev.id > b.ev.id ? 1 : 0;
  };

  let visibleCount: number | null = null;
  if (tw.length > 0) {
    const active = tw.filter((it) => lte(it.s, tRat) && lt(tRat, it.e)).sort(startSort);
    if (active.length > 0) {
      const win = active[0];
      const prior = tw.filter((it) => lte(it.e, win.s)).sort(endedSort);
      const startV = prior.length > 0 ? twTargetEnd(prior[0]) : Number(win.ev.params.start_chars ?? 0);
      const endV = twTargetEnd(win);
      const numBig = (tRat.n * win.s.d - win.s.n * tRat.d) * win.e.d;
      const denBig = (win.e.n * win.s.d - win.s.n * win.e.d) * win.s.d;
      const u = denBig > 0n ? Number(numBig) / Number(denBig) : 0;
      const k = easingFactor(win.ev.easing ?? 'linear', u);
      visibleCount = halfUpFromFraction(startV + (endV - startV) * k);
    } else {
      const ended = tw.filter((it) => lte(it.e, tRat)).sort(endedSort);
      if (ended.length > 0) visibleCount = twTargetEnd(ended[0]);
      else {
        const sortedByStart = [...tw].sort((a, b) => (lt(a.s, b.s) ? -1 : lt(b.s, a.s) ? 1 : a.ev.id < b.ev.id ? -1 : 1));
        visibleCount = Number(sortedByStart[0].ev.params.start_chars ?? 0);
      }
    }
    visibleCount = Math.max(0, Math.min(totalGraphemes, Math.trunc(visibleCount)));
  }

  let highlight: TextHighlightRange | null = null;
  if (hl.length > 0) {
    const winH = [...hl].sort((a, b) => {
      const pd = (b.ev.priority ?? 0) - (a.ev.priority ?? 0);
      if (pd !== 0) return pd;
      const sc = b.s.n * a.s.d - a.s.n * b.s.d;
      if (sc !== 0n) return sc > 0n ? 1 : -1;
      return a.ev.id < b.ev.id ? -1 : 1;
    })[0];
    const fc = Math.max(0, Math.min(totalGraphemes, Math.trunc(Number(winH.ev.params.from_char ?? 0))));
    const tc = Math.max(0, Math.min(totalGraphemes, Math.trunc(Number(winH.ev.params.to_char ?? 0))));
    if (tc > fc && winH.ev.params.color) {
      highlight = { from_char: fc, to_char: tc, color: winH.ev.params.color };
    }
  }
  return { visibleCount, highlight };
}

export interface NodeTextVisual {
  baseFullText: string;
  renderedText: string;
  totalGraphemes: number;
  visibleGraphemeCount: number | null;
  highlight: TextHighlightRange | null;
  subtitleManaged: boolean;
  subtitleActive: boolean;
  activeCueId: string | null;
}

export function resolveNodeTextVisualAt(
  node: SceneNode,
  timelineEvents: EvalTimelineEvent[],
  subtitleCues: SubtitleCueData[] | undefined,
  opts: { useTimelinePreview: boolean; timeUs: number; fpsNum: number; fpsDen: number; audioAnchorStartsUs?: Record<string, number> },
): NodeTextVisual | null {
  if (node.node_kind !== 'text' || !node.text) return null;
  const subEval = opts.useTimelinePreview
    ? evaluateSubtitlesAtLocal(subtitleCues ?? [], { timeUs: opts.timeUs, fpsNum: opts.fpsNum, fpsDen: opts.fpsDen, anchorStartsUs: opts.audioAnchorStartsUs })
    : null;
  const isSubManaged = Boolean(subEval && subEval.managedNodeIds.has(node.node_id));
  const subActive = isSubManaged ? Boolean(subEval && subEval.activeByNode.has(node.node_id)) : true;
  const fullText = isSubManaged && subEval && subEval.activeByNode.has(node.node_id)
    ? subEval.activeByNode.get(node.node_id)!
    : node.text.content;
  const totalG = graphemeClusters(fullText).length;
  const anim = opts.useTimelinePreview
    ? evaluateTextAnimationAt(timelineEvents, node.node_id, totalG, opts)
    : { visibleCount: null, highlight: null };
  const renderedText = anim.visibleCount !== null ? sliceGraphemes(fullText, anim.visibleCount) : fullText;
  let hl: TextHighlightRange | null = anim.highlight;
  if (hl && anim.visibleCount !== null) {
    const hf = Math.min(hl.from_char, anim.visibleCount);
    const ht = Math.min(hl.to_char, anim.visibleCount);
    hl = ht > hf ? { ...hl, from_char: hf, to_char: ht } : null;
  }
  const activeCueId = subEval
    ? (subEval.activeItems.find((it) => it.textNodeId === node.node_id)?.cueId ?? null)
    : null;
  return {
    baseFullText: fullText,
    renderedText,
    totalGraphemes: totalG,
    visibleGraphemeCount: anim.visibleCount,
    highlight: hl,
    subtitleManaged: isSubManaged,
    subtitleActive: subActive,
    activeCueId,
  };
}

export function sceneNodeToTextEntity(node: SceneNode, contentOverride?: string): TextEntityData {
  const text = node.text!;
  const now = new Date(0).toISOString();
  return {
    id: node.node_id,
    name: node.name || '文字',
    type: 'text',
    schema_version: 1,
    revision: 1,
    created_at: now,
    updated_at: now,
    text_kind: text.text_kind,
    content: contentOverride !== undefined ? contentOverride : text.content,
    geometry: { ...node.geometry },
    box_mode: text.box_mode,
    transform: { ...node.transform },
    layer: { ...node.layer },
    style: { ...structuredClone(text.style), font: { ...text.style.font } },
  };
}

export function cssFontFamilyForProjectFont(pf: ProjectFontItem | undefined, fallbackFamily: string): string {
  if (!pf) return fallbackFamily;
  if (pf.source_type === 'project_imported') return `DVDSFont_${pf.font_id.replace(/[^A-Za-z0-9_]/g, '_')}`;
  return pf.family_name || fallbackFamily;
}

export function defaultTextStyleForFont(font: FontRefData, fontSizePx = 48): TextStyleData {
  return {
    font: { ...font },
    font_size_px: fontSizePx,
    font_weight: 400,
    italic: false,
    fill_color: { r: 1, g: 1, b: 1, a: 1 },
    stroke: null,
    shadow: null,
    opacity: 1,
    letter_spacing_px: 0,
    line_height_ratio: 1.2,
    align_horizontal: 'left',
    align_vertical: 'top',
    wrap: true,
    overflow_policy: 'warn',
  };
}

/** 创建文字 SceneNode（本地草稿对象；保存仍走既有 saveScene 乐观锁）。 */
export function createTextSceneNode(input: {
  nodeId: string;
  name: string;
  textKind: TextKind;
  content: string;
  font: FontRefData;
  baseWidth: number;
  baseHeight: number;
  x: number;
  y: number;
  layerOrder: number;
  fontSizePx?: number;
}): SceneNode {
  const style = defaultTextStyleForFont(input.font, input.fontSizePx ?? (input.textKind === 'title' ? 48 : input.textKind === 'subtitle' ? 40 : 32));
  if (input.textKind === 'subtitle') {
    style.stroke = { color: { r: 0, g: 0, b: 0, a: 1 }, width_px: 3 };
    style.align_horizontal = 'center';
  }
  return {
    node_id: input.nodeId,
    node_kind: 'text',
    name: input.name,
    parent_node_id: null,
    asset_id: null,
    asset_revision: null,
    character_id: null,
    base_expression: 'normal',
    geometry: { base_width: input.baseWidth, base_height: input.baseHeight },
    transform: {
      x: input.x, y: input.y, scale_x: 1, scale_y: 1, rotation: 0,
      anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false,
    },
    layer: { layer_order: input.layerOrder, visible: true, locked: false },
    opacity: 1,
    text: {
      text_kind: input.textKind,
      content: input.content,
      box_mode: 'fixed',
      style,
    },
  };
}
