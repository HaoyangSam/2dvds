/**
 * 阶段 3 前端时间轴求值与场景 IR 纯内核（与后端 core/timeline_eval.py、renderers/scene_ir.py 严格同源）。
 * 不依赖 DOM/React/数据库；内部使用 BigInt 精确有理数比较，SHAKE 使用纯 TS SHA-256 与 Python hashlib 输出一致。
 */
import type { CameraState, CharacterComponentData, CharacterDefinition, ExpressionMapping, ExpressionName, ExpressionPartOverride, ProjectMediaSettings, SceneDefinition, SceneNode } from '../../api/types.ts';
import type { TimeSpan, Transform2D } from '../../types/core.ts';
import { spanEndUsExact, spanStartUsExact, type Rat } from '../../core/timebase.ts';
import { compose, evaluateHierarchy, layeredDepthFirstOrder, localMatrix, multiply, rotationDeg, scale, translation, type Matrix6 } from '../../core/transform.ts';
import { DomainError } from '../../core/errors.ts';

export const CAMERA_TARGET_ID = 'scene_camera';
export const SHAKE_AMPLITUDE_PX = 12.0;
export const SHAKE_BUCKET_US = 33333n;

export interface EvalTimelineEvent {
  id: string;
  target_instance_id: string;
  track_id: string;
  channel: string;
  span: TimeSpan;
  priority?: number;
  allow_overlap?: boolean;
  easing?: string;
  event_kind: string;
  anchor?: { anchor_mode?: string; audio_clip_instance_id?: string | null; offset_us?: number };
  params: {
    kind?: string;
    target_x?: number | null;
    target_y?: number | null;
    target_scale_x?: number | null;
    target_scale_y?: number | null;
    target_rotation?: number | null;
    target_opacity?: number | null;
    expression?: ExpressionName;
    target_zoom?: number | null;
    seed?: number | null;
    start_chars?: number | null;
    end_chars?: number | null;
    from_char?: number;
    to_char?: number;
    color?: import('../../api/types.ts').ColorValueData;
    viseme?: string;
  };
}

export interface EvaluatedMotionState {
  node_id: string;
  x: number;
  y: number;
  scale_x: number;
  scale_y: number;
  rotation: number;
  opacity: number;
}

export interface EvaluatedExpressionState {
  node_id: string;
  expression: ExpressionName;
}

export interface EvaluatedVisemeState {
  node_id: string;
  viseme: string;
}

export interface TimelineEvaluationResult {
  time_us: number;
  t_numerator: number;
  t_denominator: number;
  motions: EvaluatedMotionState[];
  expressions: EvaluatedExpressionState[];
  camera: CameraState;
  visemes: EvaluatedVisemeState[];
}

function makeRat(n: bigint, d: bigint): Rat {
  const sign = d < 0n ? -1n : 1n;
  const nn = n * sign;
  const dd = d * sign;
  const g = gcd2(nn, dd);
  return { n: nn / g, d: dd / g };
}

function addRat(a: Rat, b: Rat): Rat {
  return makeRat(a.n * b.d + b.n * a.d, a.d * b.d);
}

function subRat(a: Rat, b: Rat): Rat {
  return makeRat(a.n * b.d - b.n * a.d, a.d * b.d);
}

export function resolveEventBoundsRat(
  ev: EvalTimelineEvent,
  fpsNum: number,
  fpsDen: number,
  audioAnchorStartsUs?: Record<string, number>,
): { s: Rat; e: Rat } {
  const mode = ev.anchor?.anchor_mode ?? 'absolute';
  if (mode === 'audio_relative') {
    const clipId = ev.anchor?.audio_clip_instance_id ?? '';
    const mapping = audioAnchorStartsUs ?? {};
    if (!clipId || !Object.prototype.hasOwnProperty.call(mapping, clipId)) {
      throw new DomainError('AUDIO_ANCHOR_UNRESOLVED', `时间轴事件 ${ev.id} 的音频锚点 ${clipId || '(空)'} 未提供当前绝对起点`, { category: 'conflict', source: 'scene_eval' });
    }
    const anchorUs = BigInt(Math.trunc(mapping[clipId])) + BigInt(Math.trunc(ev.anchor?.offset_us ?? 0));
    const sBase = spanStartUsExact(ev.span, fpsNum, fpsDen);
    const eBase = spanEndUsExact(ev.span, fpsNum, fpsDen);
    const dur = subRat(eBase, sBase);
    const s: Rat = makeRat(anchorUs, 1n);
    const e = addRat(s, dur);
    if (cmpRat(s, { n: 0n, d: 1n }) < 0) {
      throw new DomainError('AUDIO_ANCHOR_UNRESOLVED', `时间轴事件 ${ev.id} 音频锚点解析后起点为负`, { category: 'conflict', source: 'scene_eval' });
    }
    if (cmpRat(e, s) <= 0) {
      throw new DomainError('INVALID_TIME_SPAN', `时间轴事件 ${ev.id} 音频锚点解析后时长非正`, { category: 'time', source: 'scene_eval' });
    }
    return { s, e };
  }
  return { s: spanStartUsExact(ev.span, fpsNum, fpsDen), e: spanEndUsExact(ev.span, fpsNum, fpsDen) };
}

function cmpRat(a: Rat, b: Rat): number {
  const l = a.n * b.d;
  const r = b.n * a.d;
  return l < r ? -1 : l > r ? 1 : 0;
}

function cmpStr(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function fractionHalfUpInt(r: Rat): number {
  return Number((r.n * 2n + r.d) / (2n * r.d));
}

export function exactTimeRat(timeUs: number, fpsNum: number, fpsDen: number, frameIndex?: number | null): Rat {
  if (timeUs < 0) throw new DomainError('INVALID_TIME_SPAN', `time_us 不能为负：${timeUs}`, { category: 'time', source: 'scene_eval' });
  if (frameIndex !== undefined && frameIndex !== null) {
    if (frameIndex < 0) throw new DomainError('INVALID_TIME_SPAN', `frame_index 不能为负：${frameIndex}`, { category: 'time', source: 'scene_eval' });
    const num = BigInt(frameIndex) * BigInt(fpsDen) * 1_000_000n;
    const den = BigInt(fpsNum);
    return { n: num / gcd2(num, den), d: den / gcd2(num, den) };
  }
  return { n: BigInt(Math.trunc(timeUs)), d: 1n };
}

function gcd2(a: bigint, b: bigint): bigint {
  let x = a < 0n ? -a : a;
  let y = b < 0n ? -b : b;
  while (y !== 0n) {
    const r = x % y;
    x = y;
    y = r;
  }
  return x === 0n ? 1n : x;
}

export function easingFactor(easing: string, uIn: number): number {
  const u = uIn < 0 ? 0 : uIn > 1 ? 1 : uIn;
  if (easing === 'linear') return u;
  if (easing === 'ease_in_out') return 3.0 * u * u - 2.0 * u * u * u;
  if (easing === 'ease_out') {
    const inv = 1.0 - u;
    return 1.0 - inv * inv;
  }
  throw new DomainError('UNSUPPORTED_EASING', `不支持的缓动类型：${easing}`, { category: 'time', source: 'scene_eval' });
}

// ---- 纯 TypeScript SHA-256（与 hashlib.sha256 字节输出完全一致，浏览器与 Node 通用） ----

const SHA256_K: number[] = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

function rotr32(x: number, n: number): number {
  return ((x >>> n) | (x << (32 - n))) >>> 0;
}

export function sha256Bytes(input: string): Uint8Array {
  const msg = new TextEncoder().encode(input);
  const bitLen = msg.length * 8;
  const totalLen = (((msg.length + 9 + 63) >> 6) << 6);
  const padded = new Uint8Array(totalLen);
  padded.set(msg, 0);
  padded[msg.length] = 0x80;
  const dv = new DataView(padded.buffer);
  dv.setUint32(totalLen - 8, Math.floor(bitLen / 4294967296), false);
  dv.setUint32(totalLen - 4, bitLen >>> 0, false);

  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);

  for (let off = 0; off < totalLen; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr32(w[i - 15], 7) ^ rotr32(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr32(w[i - 2], 17) ^ rotr32(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  const out = new Uint8Array(32);
  const odv = new DataView(out.buffer);
  [h0, h1, h2, h3, h4, h5, h6, h7].forEach((val, idx) => odv.setUint32(idx * 4, val, false));
  return out;
}

type Prepared = { ev: EvalTimelineEvent; s: Rat; e: Rat };

function isMinEventWinner(cand: Prepared, cur: Prepared): boolean {
  // 最小化键：(-priority, -start, id)
  const pc = -(cand.ev.priority ?? 0);
  const pp = -(cur.ev.priority ?? 0);
  if (pc !== pp) return pc < pp;
  const cs = -cand.s.n * cur.s.d;
  const ps = -cur.s.n * cand.s.d;
  if (cs !== ps) return cs < ps;
  return cmpStr(cand.ev.id, cur.ev.id) < 0;
}

function minBy(items: Prepared[], better: (cand: Prepared, cur: Prepared) => boolean): Prepared {
  let best = items[0];
  for (let i = 1; i < items.length; i++) if (better(items[i], best)) best = items[i];
  return best;
}

const endedBetter = (cand: Prepared, cur: Prepared): boolean => {
  // 最小化 (-end, -priority, id)
  const ec = -cand.e.n * cur.e.d;
  const es = -cur.e.n * cand.e.d;
  if (ec !== es) return ec < es;
  const pc = -(cand.ev.priority ?? 0);
  const pp = -(cur.ev.priority ?? 0);
  if (pc !== pp) return pc < pp;
  return cmpStr(cand.ev.id, cur.ev.id) < 0;
};

function evalParamField(prepared: Prepared[], pick: (ev: EvalTimelineEvent) => number | null | undefined, baseVal: number, t: Rat): number {
  const specifying = prepared.filter((it) => cmpRat(it.e, it.s) > 0 && pick(it.ev) !== null && pick(it.ev) !== undefined);
  const active = specifying.filter((it) => cmpRat(it.s, t) <= 0 && cmpRat(t, it.e) < 0);
  if (active.length > 0) {
    const winner = minBy(active, isMinEventWinner);
    const priorEnded = specifying.filter((it) => cmpRat(it.e, winner.s) <= 0);
    let startVal = baseVal;
    if (priorEnded.length > 0) startVal = Number(pick(minBy(priorEnded, endedBetter).ev)!);
    const targetVal = Number(pick(winner.ev)!);
    // 精确分数 u = (t - win_s) / (win_e - win_s)
    const diffN = t.n * winner.s.d - winner.s.n * t.d;
    const diffD = t.d * winner.s.d;
    const spanN = winner.e.n * winner.s.d - winner.s.n * winner.e.d;
    const spanD = winner.e.d * winner.s.d;
    const uRatN = diffN * spanD;
    const uRatD = diffD * spanN;
    const u = Math.max(0, Math.min(1, Number(uRatN) / Number(uRatD)));
    const k = easingFactor(winner.ev.easing ?? 'linear', u);
    return startVal + (targetVal - startVal) * k;
  }
  const ended = specifying.filter((it) => cmpRat(it.e, t) <= 0);
  if (ended.length > 0) return Number(pick(minBy(ended, endedBetter).ev)!);
  return baseVal;
}

function shakeOffset(activeShake: Prepared[], t: Rat, seed: number): [number, number] {
  if (activeShake.length === 0) return [0, 0];
  const winner = minBy(activeShake, isMinEventWinner);
  const bucket = t.n / (SHAKE_BUCKET_US * t.d);
  const spanN = winner.e.n * winner.s.d - winner.s.n * winner.e.d;
  const spanD = winner.e.d * winner.s.d;
  const uRatN = (t.n * winner.s.d - winner.s.n * t.d) * spanD;
  const uRatD = t.d * winner.s.d * spanN;
  const u = Number(uRatN) / Number(uRatD);
  const envelope = Math.max(0, 1.0 - u);
  const evSeed = winner.ev.params.seed ?? 0;
  const digest = sha256Bytes(`${seed}:${evSeed}:${bucket.toString()}:${winner.ev.id}`);
  const dv = new DataView(digest.buffer, digest.byteOffset, digest.byteLength);
  const dxUnit = dv.getUint32(0, false) / 2147483648.0 - 1.0;
  const dyUnit = dv.getUint32(4, false) / 2147483648.0 - 1.0;
  return [dxUnit * SHAKE_AMPLITUDE_PX * envelope, dyUnit * SHAKE_AMPLITUDE_PX * envelope];
}

export function evaluateTimelineAt(
  timelineEvents: EvalTimelineEvent[],
  sceneNodes: SceneNode[],
  cameraBase: CameraState,
  opts: { timeUs?: number; fpsNum: number; fpsDen: number; frameIndex?: number | null; seed?: number; audioAnchorStartsUs?: Record<string, number> },
): TimelineEvaluationResult {
  const { fpsNum, fpsDen } = opts;
  const t = exactTimeRat(opts.timeUs ?? 0, fpsNum, fpsDen, opts.frameIndex ?? null);
  const tInt = fractionHalfUpInt(t);
  const seed = opts.seed ?? 0;

  const motionByTarget = new Map<string, Prepared[]>();
  const exprByTarget = new Map<string, Prepared[]>();
  const panPrepared: Prepared[] = [];
  const zoomPrepared: Prepared[] = [];
  const shakeActive: Prepared[] = [];
  const visemeByTarget = new Map<string, Prepared[]>();

  for (const ev of timelineEvents) {
    const { s, e } = resolveEventBoundsRat(ev, fpsNum, fpsDen, opts.audioAnchorStartsUs);
    const item: Prepared = { ev, s, e };
    if (ev.event_kind === 'motion') {
      const arr = motionByTarget.get(ev.target_instance_id) ?? [];
      arr.push(item);
      motionByTarget.set(ev.target_instance_id, arr);
    } else if (ev.event_kind === 'expression') {
      const arr = exprByTarget.get(ev.target_instance_id) ?? [];
      arr.push(item);
      exprByTarget.set(ev.target_instance_id, arr);
    } else if (ev.event_kind === 'camera' && ev.target_instance_id === CAMERA_TARGET_ID) {
      if (ev.params.kind === 'camera_pan') panPrepared.push(item);
      else if (ev.params.kind === 'camera_zoom') zoomPrepared.push(item);
      else if (ev.params.kind === 'camera_shake' && cmpRat(s, t) <= 0 && cmpRat(t, e) < 0) shakeActive.push(item);
    } else if (ev.event_kind === 'lip_sync') {
      const arr = visemeByTarget.get(ev.target_instance_id) ?? [];
      arr.push(item);
      visemeByTarget.set(ev.target_instance_id, arr);
    }
  }

  const motions: EvaluatedMotionState[] = [];
  const expressions: EvaluatedExpressionState[] = [];
  for (const node of sceneNodes) {
    const mt = motionByTarget.get(node.node_id) ?? [];
    motions.push({
      node_id: node.node_id,
      x: evalParamField(mt, (e) => e.params.target_x, node.transform.x, t),
      y: evalParamField(mt, (e) => e.params.target_y, node.transform.y, t),
      scale_x: evalParamField(mt, (e) => e.params.target_scale_x, node.transform.scale_x, t),
      scale_y: evalParamField(mt, (e) => e.params.target_scale_y, node.transform.scale_y, t),
      rotation: evalParamField(mt, (e) => e.params.target_rotation, node.transform.rotation, t),
      opacity: evalParamField(mt, (e) => e.params.target_opacity, node.opacity, t),
    });
    const activeExpr = (exprByTarget.get(node.node_id) ?? []).filter((it) => cmpRat(it.s, t) <= 0 && cmpRat(t, it.e) < 0);
    const exprVal: ExpressionName = activeExpr.length > 0 && node.node_kind === 'character_instance'
      ? minBy(activeExpr, isMinEventWinner).ev.params.expression ?? node.base_expression
      : node.base_expression;
    expressions.push({ node_id: node.node_id, expression: exprVal });
  }

  const camX = evalParamField(panPrepared, (e) => e.params.target_x, cameraBase.x, t);
  const camY = evalParamField(panPrepared, (e) => e.params.target_y, cameraBase.y, t);
  const camZoom = evalParamField(zoomPrepared, (e) => e.params.target_zoom, cameraBase.zoom, t);
  const [shakeDx, shakeDy] = shakeOffset(shakeActive, t, seed);

  const visemes: EvaluatedVisemeState[] = [];
  for (const node of sceneNodes) {
    if (node.node_kind !== 'character_instance') continue;
    const vItems = visemeByTarget.get(node.node_id);
    if (!vItems || vItems.length === 0) continue;
    const vActive = vItems.filter((it) => cmpRat(it.s, t) <= 0 && cmpRat(t, it.e) < 0);
    const vVal = vActive.length > 0 ? (minBy(vActive, isMinEventWinner).ev.params.viseme ?? 'REST') : 'REST';
    visemes.push({ node_id: node.node_id, viseme: vVal });
  }

  return {
    time_us: tInt,
    t_numerator: Number(t.n),
    t_denominator: Number(t.d),
    motions,
    expressions,
    visemes,
    camera: { x: camX + shakeDx, y: camY + shakeDy, zoom: camZoom, rotation_deg: cameraBase.rotation_deg },
  };
}

export function applyExpressionOverrides(
  components: CharacterComponentData[],
  overrides: ExpressionPartOverride[],
): CharacterComponentData[] {
  const byComp = new Map<string, ExpressionPartOverride>(overrides.map((o) => [o.component_id, o]));
  return components.map((c) => {
    const clone: CharacterComponentData = {
      ...structuredClone(c),
    };
    const ov = byComp.get(c.component_id);
    if (ov) {
      if (ov.asset_id != null && ov.asset_revision != null) {
        clone.asset_id = ov.asset_id;
        clone.asset_revision = ov.asset_revision;
      }
      const t: Transform2D = clone.transform;
      if (ov.override_x != null) t.x = ov.override_x;
      if (ov.override_y != null) t.y = ov.override_y;
      if (ov.override_scale_x != null) t.scale_x = ov.override_scale_x;
      if (ov.override_scale_y != null) t.scale_y = ov.override_scale_y;
      if (ov.override_rotation != null) t.rotation = ov.override_rotation;
      if (ov.override_opacity != null) clone.opacity = ov.override_opacity;
      if (ov.override_visible != null) clone.layer.visible = ov.override_visible;
    }
    return clone;
  });
}

export function applyVisemeOverrides(components: CharacterComponentData[], viseme: string | null | undefined): CharacterComponentData[] {
  if (viseme == null) return components.map((c) => structuredClone(c));
  const tagged = components.filter((c) => c.viseme != null);
  if (tagged.length === 0) return components.map((c) => structuredClone(c));
  const targetTag = String(viseme);
  const hasMatch = tagged.some((c) => String(c.viseme) === targetTag);
  const hasRest = tagged.some((c) => String(c.viseme) === 'REST');
  return components.map((c) => {
    const clone = structuredClone(c);
    if (clone.viseme != null) {
      const tag = String(clone.viseme);
      if (hasMatch) clone.layer.visible = tag === targetTag;
      else if (hasRest) clone.layer.visible = tag === 'REST';
    }
    return clone;
  });
}

export function findOverridesForExpression(mappings: ExpressionMapping[], expression: string): ExpressionPartOverride[] {
  for (const m of mappings) if (m.expression === expression) return m.overrides;
  return [];
}

export function validateSceneTree(nodes: SceneNode[]): void {
  evaluateHierarchy(sceneHierarchyNodes(nodes));
}

export function sceneHierarchyNodes(nodes: SceneNode[], overrideTransforms?: Map<string, Transform2D>) {
  return nodes.map((n) => ({
    id: n.node_id,
    parent_id: n.parent_node_id,
    transform: overrideTransforms?.get(n.node_id) ?? n.transform,
    geometry: n.geometry,
    layer_order: n.layer.layer_order,
  }));
}

export interface TimelineClientValidationResult {
  ok: boolean;
  code: string | null;
  message: string | null;
  conflictEventIds: string[];
  warningConflictIds: string[];
}

export function validateSceneTimelineClient(nodes: SceneNode[], events: EvalTimelineEvent[], fpsNum: number, fpsDen: number, audioAnchorStartsUs?: Record<string, number>): TimelineClientValidationResult {
  const kindById = new Map(nodes.map((n) => [n.node_id, n.node_kind]));
  for (const ev of events) {
    if (ev.event_kind !== 'motion' && ev.event_kind !== 'expression' && ev.event_kind !== 'camera' && ev.event_kind !== 'text' && ev.event_kind !== 'lip_sync') {
      return { ok: false, code: 'TIMELINE_EVENT_KIND_UNSUPPORTED', message: `时间轴不支持 ${ev.event_kind} 事件`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.anchor?.anchor_mode && ev.anchor.anchor_mode !== 'absolute' && ev.anchor.anchor_mode !== 'audio_relative') {
      return { ok: false, code: 'TIMELINE_EVENT_KIND_UNSUPPORTED', message: `时间轴不支持锚点 ${ev.anchor.anchor_mode}`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.event_kind === 'lip_sync' && ev.channel !== 'lip_sync') {
      return { ok: false, code: 'TIMELINE_EVENT_KIND_UNSUPPORTED', message: `lip_sync 事件通道必须为 lip_sync：${ev.channel}`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.event_kind === 'motion' && !kindById.has(ev.target_instance_id)) {
      return { ok: false, code: 'TIMELINE_TARGET_NOT_FOUND', message: `motion 目标节点不存在：${ev.target_instance_id}`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.event_kind === 'expression' && (!kindById.has(ev.target_instance_id) || kindById.get(ev.target_instance_id) !== 'character_instance')) {
      return { ok: false, code: 'TIMELINE_TARGET_TYPE_MISMATCH', message: `expression 目标必须是已存在的角色实例：${ev.target_instance_id}`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.event_kind === 'lip_sync' && (!kindById.has(ev.target_instance_id) || kindById.get(ev.target_instance_id) !== 'character_instance')) {
      return { ok: false, code: 'TIMELINE_TARGET_TYPE_MISMATCH', message: `lip_sync 目标必须是已存在的角色实例：${ev.target_instance_id}`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.event_kind === 'camera' && ev.target_instance_id !== CAMERA_TARGET_ID) {
      return { ok: false, code: 'TIMELINE_TARGET_TYPE_MISMATCH', message: `camera 目标必须为 ${CAMERA_TARGET_ID}`, conflictEventIds: [ev.id], warningConflictIds: [] };
    }
    if (ev.event_kind === 'text') {
      if (!kindById.has(ev.target_instance_id) || kindById.get(ev.target_instance_id) !== 'text') {
        return { ok: false, code: 'TIMELINE_TARGET_TYPE_MISMATCH', message: `text 目标必须是已存在的文字节点：${ev.target_instance_id}`, conflictEventIds: [ev.id], warningConflictIds: [] };
      }
      if (ev.channel !== 'typewriter' && ev.channel !== 'highlight') {
        return { ok: false, code: 'TIMELINE_TARGET_TYPE_MISMATCH', message: `text 事件通道必须为 typewriter 或 highlight：${ev.channel}`, conflictEventIds: [ev.id], warningConflictIds: [] };
      }
    }
  }
  const okItems: Array<{ ev: EvalTimelineEvent; s: Rat; e: Rat }> = [];
  for (const ev of events) {
    try {
      const { s, e } = resolveEventBoundsRat(ev, fpsNum, fpsDen, audioAnchorStartsUs);
      okItems.push({ ev, s, e });
    } catch (err) {
      if (err instanceof DomainError) {
        return { ok: false, code: err.code, message: err.message, conflictEventIds: [err.code === 'AUDIO_ANCHOR_UNRESOLVED' ? 'anchor' : 'span'], warningConflictIds: [] };
      }
      throw err;
    }
  }
  type TickItem = { id: string; target: string; channel: string; sTick: bigint; eTick: bigint; allow: boolean };
  const groups = new Map<string, TickItem[]>();
  for (const it of okItems) {
    const sNum = it.s.n * BigInt(fpsNum);
    const eNum = it.e.n * BigInt(fpsNum);
    const sTick = sNum / it.s.d;
    const eTick = eNum / it.e.d;
    const key = `${it.ev.target_instance_id}\u0000${it.ev.channel}`;
    const arr = groups.get(key) ?? [];
    arr.push({ id: it.ev.id, target: it.ev.target_instance_id, channel: it.ev.channel, sTick, eTick, allow: Boolean(it.ev.allow_overlap) });
    groups.set(key, arr);
  }
  const conflicts: Array<{ event_a_id: string; event_b_id: string; warning_only: boolean }> = [];
  for (const key of Array.from(groups.keys()).sort()) {
    const g = groups.get(key)!.slice().sort((a, b) => cmpStr(a.id, b.id));
    for (let i = 0; i < g.length; i++) {
      for (let j = i + 1; j < g.length; j++) {
        const sMax = g[i].sTick >= g[j].sTick ? g[i].sTick : g[j].sTick;
        const eMin = g[i].eTick <= g[j].eTick ? g[i].eTick : g[j].eTick;
        if (sMax < eMin) conflicts.push({ event_a_id: g[i].id, event_b_id: g[j].id, warning_only: g[i].allow && g[j].allow });
      }
    }
  }
  const hard = conflicts.filter((c) => !c.warning_only);
  const soft = conflicts.filter((c) => c.warning_only);
  if (hard.length > 0) {
    return {
      ok: false,
      code: 'TIMELINE_OVERLAP_CONFLICT',
      message: `时间轴存在 ${hard.length} 组同目标同通道硬重叠`,
      conflictEventIds: Array.from(new Set(hard.flatMap((c) => [c.event_a_id, c.event_b_id]))).sort(),
      warningConflictIds: Array.from(new Set(soft.flatMap((c) => [c.event_a_id, c.event_b_id]))).sort(),
    };
  }
  return { ok: true, code: null, message: null, conflictEventIds: [], warningConflictIds: Array.from(new Set(soft.flatMap((c) => [c.event_a_id, c.event_b_id]))).sort() };
}

export interface SceneIrNodeTs {
  id: string;
  kind: 'background' | 'image' | 'character_part';
  local_matrix: Matrix6;
  world_matrix: Matrix6;
  opacity: number;
  layer_path: number[];
  visible: boolean;
  asset_id: string | null;
  asset_revision: number | null;
}

export interface SceneIrResultTs {
  scene_id: string;
  time_us: number;
  frame_index: number | null;
  seed: number;
  nodes: SceneIrNodeTs[];
}

function siblingIndexPaths(entries: Array<{ id: string; parentId: string | null; layerOrder: number }>): Map<string, number[]> {
  const childrenMap = new Map<string | null, string[]>();
  const sorted = [...entries].sort((a, b) => (a.layerOrder !== b.layerOrder ? a.layerOrder - b.layerOrder : cmpStr(a.id, b.id)));
  for (const e of sorted) {
    const arr = childrenMap.get(e.parentId) ?? [];
    arr.push(e.id);
    childrenMap.set(e.parentId, arr);
  }
  const paths = new Map<string, number[]>();
  const walk = (pid: string | null, prefix: number[]) => {
    (childrenMap.get(pid) ?? []).forEach((cid, idx) => {
      const p = [...prefix, idx];
      paths.set(cid, p);
      walk(cid, p);
    });
  };
  walk(null, []);
  return paths;
}

export function compileSceneIr(
  scene: SceneDefinition,
  charactersById: Map<string, CharacterDefinition> | Record<string, CharacterDefinition>,
  timelineEvents: EvalTimelineEvent[],
  expressionMapsByChar: Map<string, ExpressionMapping[]> | Record<string, ExpressionMapping[]>,
  media: ProjectMediaSettings,
  opts: { timeUs?: number; frameIndex?: number | null; seed?: number; audioAnchorStartsUs?: Record<string, number> } = {},
): SceneIrResultTs {
  validateSceneTree(scene.nodes);
  const timeUs = opts.timeUs ?? 0;
  const frameIndex = opts.frameIndex ?? null;
  const seed = opts.seed ?? 0;
  const evaluated = evaluateTimelineAt(timelineEvents, scene.nodes, scene.camera, {
    timeUs, fpsNum: media.fps_num, fpsDen: media.fps_den, frameIndex, seed, audioAnchorStartsUs: opts.audioAnchorStartsUs,
  });
  const motionMap = new Map(evaluated.motions.map((m) => [m.node_id, m]));
  const opacityMap = new Map(evaluated.motions.map((m) => [m.node_id, m.opacity]));
  const exprMap = new Map(evaluated.expressions.map((e) => [e.node_id, e.expression]));
  const visemeMap = new Map((evaluated.visemes ?? []).map((v) => [v.node_id, v.viseme]));

  const effTransforms = new Map<string, Transform2D>();
  for (const n of scene.nodes) {
    const m = motionMap.get(n.node_id);
    const t: Transform2D = { ...n.transform };
    if (m) {
      t.x = m.x; t.y = m.y; t.scale_x = m.scale_x; t.scale_y = m.scale_y; t.rotation = m.rotation;
    }
    effTransforms.set(n.node_id, t);
  }
  const hierNodes = sceneHierarchyNodes(scene.nodes, effTransforms);
  const worlds = evaluateHierarchy(hierNodes);
  const drawOrder = layeredDepthFirstOrder(hierNodes);
  const byId = new Map(scene.nodes.map((n) => [n.node_id, n]));

  const childrenMap = new Map<string | null, SceneNode[]>();
  for (const n of scene.nodes) {
    const arr = childrenMap.get(n.parent_node_id) ?? [];
    arr.push(n);
    childrenMap.set(n.parent_node_id, arr);
  }
  for (const arr of childrenMap.values()) {
    arr.sort((a, b) => (a.layer.layer_order !== b.layer.layer_order ? a.layer.layer_order - b.layer.layer_order : cmpStr(a.node_id, b.node_id)));
  }
  const siblingPos = new Map<string, number>();
  for (const arr of childrenMap.values()) arr.forEach((s, idx) => siblingPos.set(s.node_id, idx));

  const cam = evaluated.camera;
  const mView = compose(
    translation(scene.width / 2.0, scene.height / 2.0),
    scale(cam.zoom, cam.zoom),
    rotationDeg(-cam.rotation_deg),
    translation(-cam.x, -cam.y),
  );

  const renderNodes: SceneIrNodeTs[] = [
    { id: `${scene.id}:bg_color`, kind: 'background', local_matrix: [1, 0, 0, 1, 0, 0], world_matrix: [1, 0, 0, 1, 0, 0], opacity: 1, layer_path: [], visible: true, asset_id: null, asset_revision: null },
  ];

  const effVisCache = new Map<string, boolean>();
  const effOpaCache = new Map<string, number>();
  const pathCache = new Map<string, number[]>();

  const nodeContext = (node: SceneNode): [boolean, number, number[]] => {
    if (effVisCache.has(node.node_id)) return [effVisCache.get(node.node_id)!, effOpaCache.get(node.node_id)!, pathCache.get(node.node_id)!];
    let vis = true;
    let opa = 1.0;
    if (node.parent_node_id && byId.has(node.parent_node_id)) {
      const [pv, po] = nodeContext(byId.get(node.parent_node_id)!);
      vis = pv; opa = po;
    }
    const nodeVis = vis && Boolean(node.layer.visible);
    const nodeOpa = opa * (opacityMap.get(node.node_id) ?? node.opacity);
    const basePath = node.parent_node_id ? pathCache.get(node.parent_node_id) ?? [] : [];
    const npath = [...basePath, siblingPos.get(node.node_id) ?? 0];
    effVisCache.set(node.node_id, nodeVis);
    effOpaCache.set(node.node_id, nodeOpa);
    pathCache.set(node.node_id, npath);
    return [nodeVis, nodeOpa, npath];
  };

  const getChar = (id: string): CharacterDefinition | undefined => charactersById instanceof Map ? charactersById.get(id) : charactersById[id];
  const getMaps = (cid: string): ExpressionMapping[] => (expressionMapsByChar instanceof Map ? expressionMapsByChar.get(cid) : expressionMapsByChar[cid]) ?? [];

  for (const nid of drawOrder) {
    const node = byId.get(nid)!;
    const [nvis, nopa, npath] = nodeContext(node);
    const wm = multiply(mView, worlds.get(nid)!);
    const effT = effTransforms.get(nid)!;

    if (node.node_kind === 'background_image' || node.node_kind === 'prop_image') {
      renderNodes.push({
        id: node.node_id,
        kind: node.node_kind === 'background_image' ? 'background' : 'image',
        local_matrix: localMatrix(effT, node.geometry),
        world_matrix: wm,
        opacity: nopa,
        layer_path: npath,
        visible: nvis,
        asset_id: node.asset_id,
        asset_revision: node.asset_revision,
      });
    } else if (node.node_kind === 'character_instance') {
      const character = getChar(node.character_id ?? '');
      if (!character) throw new DomainError('CHARACTER_NOT_FOUND', `角色 ${node.character_id} 不存在`, { category: 'validation', source: 'scene_ir' });
      const currentExpr = exprMap.get(node.node_id) ?? node.base_expression;
      const overrides = findOverridesForExpression(getMaps(character.id), currentExpr);
      let overridden = applyExpressionOverrides(character.components, overrides);
      if (visemeMap.has(node.node_id)) overridden = applyVisemeOverrides(overridden, visemeMap.get(node.node_id));
      const compWorlds = evaluateHierarchy(overridden.map((c) => ({
        id: c.component_id, parent_id: c.parent_component_id, transform: c.transform, geometry: c.geometry, layer_order: c.layer.layer_order,
      })));
      let cx = 0, cy = 0;
      if (character.components.length > 0) {
        const xs = character.components.map((c) => c.transform.x);
        const ys = character.components.map((c) => c.transform.y);
        cx = (Math.min(...xs) + Math.max(...xs)) / 2.0;
        cy = (Math.min(...ys) + Math.max(...ys)) / 2.0;
      }
      const instInner = compose(mView, worlds.get(nid)!, translation(-cx, -cy));
      const compById = new Map(overridden.map((c) => [c.component_id, c]));
      const compEffVis = new Map<string, boolean>();
      const compPaths = siblingIndexPaths(overridden.map((c) => ({ id: c.component_id, parentId: c.parent_component_id, layerOrder: c.layer.layer_order })));
      const compOrder = layeredDepthFirstOrder(overridden.map((c) => ({
        id: c.component_id, parent_id: c.parent_component_id, transform: c.transform, geometry: c.geometry, layer_order: c.layer.layer_order,
      })));
      for (const cid of compOrder) {
        const c = compById.get(cid)!;
        const parentVis = c.parent_component_id ? compEffVis.get(c.parent_component_id) ?? true : true;
        compEffVis.set(cid, parentVis && Boolean(c.layer.visible));
        const pScreen = multiply(instInner, compWorlds.get(cid)!);
        renderNodes.push({
          id: `${node.node_id}:${c.component_id}`,
          kind: 'character_part',
          local_matrix: localMatrix(c.transform, c.geometry),
          world_matrix: pScreen,
          opacity: nopa * c.opacity,
          layer_path: [...npath, ...(compPaths.get(cid) ?? [0])],
          visible: nvis && compEffVis.get(cid)!,
          asset_id: c.asset_id,
          asset_revision: c.asset_revision,
        });
      }
    }
  }

  return {
    scene_id: scene.id,
    time_us: evaluated.time_us,
    frame_index: frameIndex,
    seed,
    nodes: renderNodes,
  };
}

/**
 * 时间轴只读预览的安全求值包装：当 audio_relative 锚点尚未绑定/缺失（编辑中瞬时状态）
 * 时绝不向上抛出导致 React 渲染树崩溃，回退到无时间轴覆盖的基础场景状态并给出 errorCode。
 */
export function evaluateTimelinePreviewSafe(
  timelineEvents: EvalTimelineEvent[],
  sceneNodes: SceneNode[],
  cameraBase: CameraState,
  opts: { timeUs?: number; fpsNum: number; fpsDen: number; audioAnchorStartsUs?: Record<string, number> },
): { ok: true; result: TimelineEvaluationResult; errorCode: null } | { ok: false; result: TimelineEvaluationResult; errorCode: string } {
  try {
    return { ok: true, result: evaluateTimelineAt(timelineEvents, sceneNodes, cameraBase, opts), errorCode: null };
  } catch (err) {
    const fallback = evaluateTimelineAt([], sceneNodes, cameraBase, opts);
    const code = err instanceof DomainError ? err.code : 'TIMELINE_PREVIEW_EVAL_FAILED';
    return { ok: false, result: fallback, errorCode: code };
  }
}
