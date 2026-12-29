/**
 * 阶段 3 草稿纯函数模型：场景搭建草稿、时间轴草稿、表情映射草稿、动作模板草稿。
 * 仅改本地草稿，不发请求、不改 revision；变换换算复用 core/transform.ts 与 core/timebase.ts。
 */
import type {
  ActionPreset,
  ActionPresetEvent,
  CameraState,
  ColorValueData,
  ExpressionMapView,
  ExpressionMapping,
  ExpressionName,
  ExpressionPartOverride,
  SceneDefinition,
  SceneNode,
} from '../../api/types.ts';
import type { TimeSpan } from '../../types/core.ts';
import type { SceneTimelineView } from '../../api/types.ts';
import { validateParentAssignment, scalesForDisplaySize } from '../../core/transform.ts';
import { frameIndexFromUsExplicit, frameTimeUsExact, spanEndUsExact, spanStartUsExact, type Rat } from '../../core/timebase.ts';
import { DomainError } from '../../core/errors.ts';
import { makeId } from '../character/characterDraftModel.ts';
import { CAMERA_TARGET_ID, type EvalTimelineEvent } from './sceneEvalModel.ts';

export interface SceneAssemblyDraft {
  name: string;
  description: string;
  width: number;
  height: number;
  background_color: ColorValueData;
  camera: CameraState;
  nodes: SceneNode[];
}

export interface SceneTimelineDraft {
  duration_us: number;
  events: EvalTimelineEvent[];
}

export interface ExpressionMapDraft {
  expressions: ExpressionMapping[];
}

export interface ActionPresetDraft {
  name: string;
  description: string;
  duration_us: number;
  events: ActionPresetEvent[];
}

export function draftFromSceneDefinition(defn: SceneDefinition): SceneAssemblyDraft {
  return {
    name: defn.name,
    description: defn.description,
    width: defn.width,
    height: defn.height,
    background_color: { ...defn.background_color },
    camera: { ...defn.camera },
    nodes: structuredClone(defn.nodes),
  };
}

export function sceneDraftEquals(a: SceneAssemblyDraft, b: SceneAssemblyDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function draftFromTimelineView(view: SceneTimelineView): SceneTimelineDraft {
  return {
    duration_us: view.duration_us,
    events: structuredClone(view.events) as unknown as EvalTimelineEvent[],
  };
}

export function timelineDraftEquals(a: SceneTimelineDraft, b: SceneTimelineDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function draftFromExpressionMapView(view: ExpressionMapView): ExpressionMapDraft {
  return { expressions: structuredClone(view.expressions) };
}

export function expressionMapDraftEquals(a: ExpressionMapDraft, b: ExpressionMapDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function draftFromActionPreset(preset: ActionPreset): ActionPresetDraft {
  return { name: preset.name, description: preset.description, duration_us: preset.duration_us, events: structuredClone(preset.events) };
}

export function actionPresetDraftEquals(a: ActionPresetDraft, b: ActionPresetDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

// ==================== 场景草稿 ====================

export function addSceneNodeToDraft(
  draft: SceneAssemblyDraft,
  input:
    | { kind: 'background_image' | 'prop_image'; assetId: string; assetRevision: number; name?: string; baseWidth: number; baseHeight: number }
    | { kind: 'character_instance'; characterId: string; name?: string; baseWidth: number; baseHeight: number; baseExpression?: ExpressionName },
  nodeId: string = makeId('sno'),
): { next: SceneAssemblyDraft; nodeId: string } {
  const topLayers = draft.nodes.filter((n) => n.parent_node_id === null).map((n) => n.layer.layer_order);
  const layerOrder = topLayers.length > 0 ? Math.max(...topLayers) + 1 : 0;
  const common = {
    node_id: nodeId,
    name: input.name ?? (input.kind === 'character_instance' ? '角色实例' : input.kind === 'background_image' ? '背景图' : '道具图'),
    parent_node_id: null,
    geometry: { base_width: input.baseWidth, base_height: input.baseHeight },
    transform: {
      x: Math.round(draft.width / 2),
      y: Math.round(draft.height / 2),
      scale_x: 1,
      scale_y: 1,
      rotation: 0,
      anchor_x: 0.5,
      anchor_y: 0.5,
      lock_aspect_ratio: false,
    },
    layer: { layer_order: layerOrder, visible: true, locked: false },
    opacity: 1,
  };
  let node: SceneNode;
  if (input.kind === 'character_instance') {
    node = { ...common, node_kind: 'character_instance', character_id: input.characterId, base_expression: input.baseExpression ?? 'normal', asset_id: null, asset_revision: null };
  } else {
    node = { ...common, node_kind: input.kind, asset_id: input.assetId, asset_revision: input.assetRevision, character_id: null, base_expression: 'normal' };
  }
  return { next: { ...draft, nodes: [...draft.nodes, node] }, nodeId };
}

export function patchSceneNodeInDraft(draft: SceneAssemblyDraft, nodeId: string, updater: (n: SceneNode) => SceneNode): SceneAssemblyDraft {
  return { ...draft, nodes: draft.nodes.map((n) => (n.node_id === nodeId ? updater(n) : n)) };
}

/** 修改显示宽度只换算 scale_x（并遵守 lock_aspect_ratio 联动 scale_y），不破坏 base_width/base_height 与镜像符号。 */
export function setSceneNodeDisplayWidthInDraft(draft: SceneAssemblyDraft, nodeId: string, newDisplayWidth: number): SceneAssemblyDraft {
  return patchSceneNodeInDraft(draft, nodeId, (n) => {
    const [sx, sy] = scalesForDisplaySize(n.geometry, n.transform, { newDisplayWidth });
    return { ...n, transform: { ...n.transform, scale_x: sx, scale_y: sy } };
  });
}

/** 删除节点（可多个）：子节点提升被删节点的父级，不留下悬空父引用。 */
export function removeSceneNodesFromDraft(draft: SceneAssemblyDraft, nodeIds: string[]): { next: SceneAssemblyDraft; removedIds: string[] } {
  const removeSet = new Set(nodeIds);
  const removedIds = draft.nodes.filter((n) => removeSet.has(n.node_id)).map((n) => n.node_id);
  const removedById = new Map(draft.nodes.filter((n) => removeSet.has(n.node_id)).map((n) => [n.node_id, n]));
  const finalParent = (pid: string | null): string | null => {
    let cur = pid;
    while (cur && removeSet.has(cur)) {
      cur = removedById.get(cur)?.parent_node_id ?? null;
    }
    return cur;
  };
  const nextNodes = draft.nodes
    .filter((n) => !removeSet.has(n.node_id))
    .map((n) => (n.parent_node_id && removeSet.has(n.parent_node_id) ? { ...n, parent_node_id: finalParent(n.parent_node_id) } : n));
  return { next: { ...draft, nodes: nextNodes }, removedIds };
}

export function reparentSceneNodeInDraft(draft: SceneAssemblyDraft, nodeId: string, newParentId: string | null): SceneAssemblyDraft {
  const hier = draft.nodes.map((n) => ({ id: n.node_id, parent_id: n.parent_node_id, transform: n.transform, geometry: n.geometry, layer_order: n.layer.layer_order }));
  validateParentAssignment(hier, nodeId, newParentId);
  return patchSceneNodeInDraft(draft, nodeId, (n) => ({ ...n, parent_node_id: newParentId }));
}

export function shiftSceneNodeLayerOrderInDraft(draft: SceneAssemblyDraft, nodeId: string, direction: -1 | 1): SceneAssemblyDraft {
  const target = draft.nodes.find((n) => n.node_id === nodeId);
  if (!target) return draft;
  const siblings = draft.nodes
    .filter((n) => n.parent_node_id === target.parent_node_id)
    .sort((a, b) => (a.layer.layer_order !== b.layer.layer_order ? a.layer.layer_order - b.layer.layer_order : a.node_id < b.node_id ? -1 : 1));
  const idx = siblings.findIndex((n) => n.node_id === nodeId);
  const swapIdx = idx + direction;
  if (idx < 0 || swapIdx < 0 || swapIdx >= siblings.length) return draft;
  const orderMap = new Map<string, number>();
  siblings.forEach((s, i) => orderMap.set(s.node_id, i));
  orderMap.set(siblings[idx].node_id, swapIdx);
  orderMap.set(siblings[swapIdx].node_id, idx);
  return {
    ...draft,
    nodes: draft.nodes.map((n) => (orderMap.has(n.node_id) ? { ...n, layer: { ...n.layer, layer_order: orderMap.get(n.node_id)! } } : n)),
  };
}

/** 显式把场景中引用某素材旧版本的节点升级到指定新版本（不会自动升级）。 */
export function upgradeSceneAssetVersionInDraft(draft: SceneAssemblyDraft, assetId: string, targetRevision: number): { next: SceneAssemblyDraft; upgradedNodeIds: string[] } {
  const upgradedNodeIds = draft.nodes.filter((n) => n.asset_id === assetId && n.asset_revision !== null && n.asset_revision < targetRevision).map((n) => n.node_id);
  if (upgradedNodeIds.length === 0) return { next: draft, upgradedNodeIds: [] };
  const set = new Set(upgradedNodeIds);
  return {
    next: { ...draft, nodes: draft.nodes.map((n) => (set.has(n.node_id) ? { ...n, asset_revision: targetRevision } : n)) },
    upgradedNodeIds,
  };
}

/** 可放到指定父节点下（用于属性面板下拉过滤，排除自身与后代防环）。 */
export function selectableParentOptions(draft: SceneAssemblyDraft, nodeId: string): SceneNode[] {
  const forbidden = new Set<string>([nodeId]);
  let changed = true;
  while (changed) {
    changed = false;
    for (const n of draft.nodes) {
      if (n.parent_node_id && forbidden.has(n.parent_node_id) && !forbidden.has(n.node_id)) {
        forbidden.add(n.node_id);
        changed = true;
      }
    }
  }
  return draft.nodes.filter((n) => !forbidden.has(n.node_id));
}

// ==================== 时间轴草稿 ====================

export function addTimelineEventToDraft(draft: SceneTimelineDraft, ev: EvalTimelineEvent): { next: SceneTimelineDraft; eventId: string } {
  const id = ev.id || makeId('evt');
  return { next: { ...draft, events: [...draft.events, { ...structuredClone(ev), id }] }, eventId: id };
}

export function patchTimelineEventInDraft(draft: SceneTimelineDraft, eventId: string, updater: (ev: EvalTimelineEvent) => EvalTimelineEvent): SceneTimelineDraft {
  return { ...draft, events: draft.events.map((ev) => (ev.id === eventId ? updater(ev) : ev)) };
}

export function removeTimelineEventFromDraft(draft: SceneTimelineDraft, eventId: string): SceneTimelineDraft {
  return { ...draft, events: draft.events.filter((ev) => ev.id !== eventId) };
}

export function removeTimelineEventsForTargetsInDraft(draft: SceneTimelineDraft, targetIds: string[]): SceneTimelineDraft {
  const set = new Set(targetIds);
  return { ...draft, events: draft.events.filter((ev) => !set.has(ev.target_instance_id)) };
}

/** 显式对齐到帧：把 span 起点与时长按当前 fps 精确换算为整数帧模式。 */
export function alignSpanToFrameMode(span: TimeSpan, fpsNum: number, fpsDen: number): TimeSpan {
  if (span.mode === 'frame') return span;
  const startFrame = frameIndexFromUsExplicit(span.start_us, fpsNum, fpsDen, 'half_even');
  const endFrame = frameIndexFromUsExplicit(span.start_us + span.duration_us, fpsNum, fpsDen, 'ceil');
  return { mode: 'frame', start_frame: startFrame, duration_frames: Math.max(1, endFrame - startFrame) };
}

/** 帧模式显式转回整数微秒（按起点帧精确时刻四舍五入到整数微秒）。 */
export function spanToMicrosecondMode(span: TimeSpan, fpsNum: number, fpsDen: number): TimeSpan {
  if (span.mode === 'microsecond') return span;
  const sRat = frameTimeUsExact(span.start_frame, fpsNum, fpsDen);
  const eRat = frameTimeUsExact(span.start_frame + span.duration_frames, fpsNum, fpsDen);
  const sUs = Number((sRat.n * 2n + sRat.d) / (2n * sRat.d));
  const eUs = Number((eRat.n * 2n + eRat.d) / (2n * eRat.d));
  return { mode: 'microsecond', start_us: sUs, duration_us: Math.max(1, eUs - sUs) };
}

export interface InstantiateOptions {
  offsetUs?: number;
  offsetFrames?: number;
  trackId?: string;
  fpsNum?: number;
  fpsDen?: number;
}

/** 模板铺入到时间轴草稿（纯函数）：生成全新唯一事件 ID、camera 固定 scene_camera、不修改模板与原草稿。 */
export function instantiatePresetIntoTimelineDraft(
  draft: SceneTimelineDraft,
  preset: ActionPreset,
  targetNodeId: string,
  opts: InstantiateOptions = {},
): { next: SceneTimelineDraft; createdEventIds: string[] } {
  const offsetUs = opts.offsetUs ?? 0;
  const offsetFrames = opts.offsetFrames ?? 0;
  const fpsNum = opts.fpsNum ?? 30;
  const fpsDen = opts.fpsDen ?? 1;
  if (offsetUs < 0 || offsetFrames < 0) throw new DomainError('INVALID_TIME_SPAN', '铺入偏移不能为负', { category: 'time', source: 'stage3_draft' });
  const trackId = opts.trackId ?? `track_preset_${preset.action_id.slice(-4)}`;
  const created: EvalTimelineEvent[] = [];
  let maxEnd: Rat = { n: BigInt(draft.duration_us), d: 1n };
  for (const ev of preset.events) {
    const span: TimeSpan = ev.span.mode === 'microsecond'
      ? { mode: 'microsecond', start_us: ev.span.start_us + offsetUs, duration_us: ev.span.duration_us }
      : { mode: 'frame', start_frame: ev.span.start_frame + offsetFrames, duration_frames: ev.span.duration_frames };
    const endRat = spanEndUsExact(span, fpsNum, fpsDen);
    if (endRat.n * maxEnd.d > maxEnd.n * endRat.d) maxEnd = endRat;
    const base = {
      id: makeId('evt'),
      target_instance_id: ev.kind === 'camera' ? CAMERA_TARGET_ID : targetNodeId,
      track_id: trackId,
      channel: ev.channel as string,
      span,
      anchor: { anchor_mode: 'absolute' as const, audio_clip_instance_id: null, offset_us: 0 },
      priority: ev.priority,
      allow_overlap: ev.allow_overlap,
      easing: ev.easing,
    };
    if (ev.kind === 'motion') created.push({ ...base, event_kind: 'motion', params: structuredClone(ev.params) });
    else if (ev.kind === 'expression') created.push({ ...base, event_kind: 'expression', params: structuredClone(ev.params) });
    else created.push({ ...base, event_kind: 'camera', params: structuredClone(ev.params) });
  }
  const durUs = Number((maxEnd.n * 2n + maxEnd.d) / (2n * maxEnd.d));
  return {
    next: { duration_us: Math.max(draft.duration_us, durUs), events: [...draft.events, ...created] },
    createdEventIds: created.map((e) => e.id),
  };
}

/** 片段另存为模板（纯函数）：最早起点归零、事件时长不变、duration_us 向上取整覆盖最晚终点。 */
export function actionPresetDraftFromTimelineSelection(
  events: EvalTimelineEvent[],
  fpsNum: number,
  fpsDen: number,
  name: string,
  description = '',
): ActionPresetDraft {
  const allowed = events.filter((ev) => ev.event_kind === 'motion' || ev.event_kind === 'expression' || ev.event_kind === 'camera');
  if (allowed.length === 0) throw new DomainError('EMPTY_ACTION_PRESET_SELECTION', '未选择任何可保存为模板的事件', { category: 'validation', source: 'stage3_draft' });
  const bounds = allowed.map((ev) => ({ ev, s: spanStartUsExact(ev.span, fpsNum, fpsDen), e: spanEndUsExact(ev.span, fpsNum, fpsDen) }));
  let minStart = bounds[0].s;
  let maxEnd = bounds[0].e;
  for (const b of bounds) {
    if (b.s.n * minStart.d < minStart.n * b.s.d) minStart = b.s;
    if (b.e.n * maxEnd.d > maxEnd.n * b.e.d) maxEnd = b.e;
  }
  const relN = maxEnd.n * minStart.d - minStart.n * maxEnd.d;
  const relD = maxEnd.d * minStart.d;
  const durationUs = Math.max(1, Number(relN / relD) + (relN % relD !== 0n ? 1 : 0));
  const frameLenN = BigInt(fpsDen) * 1_000_000n;
  const frameLenD = BigInt(fpsNum);

  const outEvents: ActionPresetEvent[] = [];
  for (const b of bounds) {
    const relN = b.s.n * minStart.d - minStart.n * b.s.d;
    const relD = b.s.d * minStart.d;
    let span: TimeSpan;
    if (b.ev.span.mode === 'microsecond') {
      if (relN % relD !== 0n) throw new DomainError('TIME_PRECISION_OVERFLOW', '微秒事件起点差非整数微秒', { category: 'time', source: 'stage3_draft' });
      span = { mode: 'microsecond', start_us: Number(relN / relD), duration_us: b.ev.span.duration_us };
    } else {
      // rel_us / frame_len_us = (relN/relD) / (frameLenN/frameLenD)
      const fn = relN * frameLenD;
      const fd = relD * frameLenN;
      if (fn % fd !== 0n) throw new DomainError('UNALIGNED_FRAME_SPAN', '选中帧事件起点差不是整数帧，无法生成帧模式模板', { category: 'time', source: 'stage3_draft' });
      span = { mode: 'frame', start_frame: Number(fn / fd), duration_frames: b.ev.span.duration_frames };
    }
    if (b.ev.event_kind === 'motion') {
      outEvents.push({ kind: 'motion', channel: b.ev.channel as 'position' | 'rotation' | 'scale' | 'opacity', span, easing: b.ev.easing ?? 'linear', priority: b.ev.priority ?? 0, allow_overlap: Boolean(b.ev.allow_overlap), params: structuredClone(b.ev.params) as Extract<ActionPresetEvent, { kind: 'motion' }>['params'] });
    } else if (b.ev.event_kind === 'expression') {
      outEvents.push({ kind: 'expression', channel: 'expression', span, easing: b.ev.easing ?? 'linear', priority: b.ev.priority ?? 0, allow_overlap: Boolean(b.ev.allow_overlap), params: structuredClone(b.ev.params) as Extract<ActionPresetEvent, { kind: 'expression' }>['params'] });
    } else {
      outEvents.push({ kind: 'camera', channel: 'camera', span, easing: b.ev.easing ?? 'linear', priority: b.ev.priority ?? 0, allow_overlap: Boolean(b.ev.allow_overlap), params: structuredClone(b.ev.params) as Extract<ActionPresetEvent, { kind: 'camera' }>['params'] });
    }
  }
  return { name, description, duration_us: durationUs, events: outEvents };
}

// ==================== 表情映射草稿 ====================

export function upsertExpressionOverrideInDraft(draft: ExpressionMapDraft, expression: ExpressionName, componentId: string, patch: Partial<ExpressionPartOverride>): ExpressionMapDraft {
  const cleanPatch: Partial<ExpressionPartOverride> = {};
  for (const [k, v] of Object.entries(patch)) {
    if (v !== undefined) (cleanPatch as Record<string, unknown>)[k] = v;
  }
  const existingMap = draft.expressions.find((m) => m.expression === expression);
  if (!existingMap) {
    const row: ExpressionPartOverride = { component_id: componentId, ...cleanPatch };
    return { expressions: [...draft.expressions, { expression, overrides: [row] }] };
  }
  const rowExists = existingMap.overrides.some((o) => o.component_id === componentId);
  const nextMappings = draft.expressions.map((m) => {
    if (m.expression !== expression) return m;
    if (rowExists) {
      return { ...m, overrides: m.overrides.map((o) => (o.component_id === componentId ? { ...o, ...cleanPatch } : o)) };
    }
    return { ...m, overrides: [...m.overrides, { component_id: componentId, ...cleanPatch }] };
  });
  return { expressions: nextMappings };
}

/** 从某表情的某部件覆盖中移除指定字段；若该行已无任何覆盖内容则整行移除，若该表情已无覆盖则整条表情映射移除。 */
export function removeExpressionOverrideKeysInDraft(draft: ExpressionMapDraft, expression: ExpressionName, componentId: string, keys: Array<keyof ExpressionPartOverride>): ExpressionMapDraft {
  const nextMappings: ExpressionMapping[] = [];
  for (const m of draft.expressions) {
    if (m.expression !== expression) {
      nextMappings.push(m);
      continue;
    }
    const nextOverrides: ExpressionPartOverride[] = [];
    for (const o of m.overrides) {
      if (o.component_id !== componentId) {
        nextOverrides.push(o);
        continue;
      }
      const copy: Record<string, unknown> = { ...o };
      for (const k of keys) copy[k] = null;
      const hasContent = ['asset_id', 'override_x', 'override_y', 'override_scale_x', 'override_scale_y', 'override_rotation', 'override_opacity', 'override_visible'].some((f) => copy[f] !== null && copy[f] !== undefined);
      if (hasContent) nextOverrides.push(copy as unknown as ExpressionPartOverride);
    }
    if (nextOverrides.length > 0) nextMappings.push({ ...m, overrides: nextOverrides });
  }
  return { expressions: nextMappings };
}

export function removeExpressionFromDraft(draft: ExpressionMapDraft, expression: ExpressionName): ExpressionMapDraft {
  return { expressions: draft.expressions.filter((m) => m.expression !== expression) };
}

/** 客户端预校验表情映射草稿，返回错误列表（空数组表示可提交保存）。 */
export function validateExpressionMapDraft(draft: ExpressionMapDraft, validComponentIds: Set<string>, assetExists: (assetId: string, rev: number) => boolean): string[] {
  const issues: string[] = [];
  const seenExpr = new Set<string>();
  for (const m of draft.expressions) {
    if (seenExpr.has(m.expression)) issues.push(`表情 ${m.expression} 重复`);
    seenExpr.add(m.expression);
    const seenComp = new Set<string>();
    for (const o of m.overrides) {
      if (!validComponentIds.has(o.component_id)) issues.push(`表情 ${m.expression} 覆盖了不属于该角色的部件 ${o.component_id}`);
      if (seenComp.has(o.component_id)) issues.push(`表情 ${m.expression} 内部件 ${o.component_id} 重复`);
      seenComp.add(o.component_id);
      const hasAsset = o.asset_id != null || o.asset_revision != null;
      if (hasAsset && (o.asset_id == null || o.asset_revision == null)) issues.push(`表情 ${m.expression} 换图 asset_id 与 asset_revision 必须成对提供`);
      if (o.asset_id != null && o.asset_revision != null && !assetExists(o.asset_id, o.asset_revision)) issues.push(`表情 ${m.expression} 引用的素材版本不存在：${o.asset_id}@v${o.asset_revision}`);
      const anyOverride = o.asset_id != null || o.override_x != null || o.override_y != null || o.override_scale_x != null || o.override_scale_y != null || o.override_rotation != null || o.override_opacity != null || o.override_visible != null;
      if (!anyOverride) issues.push(`表情 ${m.expression} 部件 ${o.component_id} 覆盖行为空`);
      if (o.override_opacity != null && (o.override_opacity < 0 || o.override_opacity > 1)) issues.push(`表情 ${m.expression} override_opacity 必须在 0..1`);
    }
  }
  return issues;
}

/** 规范化排序（与后端 canonical 顺序一致：按 expression 与 component_id 排序）。 */
export function canonicalExpressionMappings(list: ExpressionMapping[]): ExpressionMapping[] {
  return [...list]
    .map((m) => ({ expression: m.expression, overrides: [...m.overrides].sort((a, b) => (a.component_id < b.component_id ? -1 : a.component_id > b.component_id ? 1 : 0)) }))
    .sort((a, b) => (a.expression < b.expression ? -1 : a.expression > b.expression ? 1 : 0));
}
