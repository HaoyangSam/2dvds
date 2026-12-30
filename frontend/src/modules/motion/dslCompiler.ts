/**
 * 外部剧本 Animation DSL 客户端编译内核（与 backend/app/core/dsl_compiler.py 同构）。
 * 纯函数、零网络/文件副作用：十进制秒用 BigInt 精确有理数转换，帧模式不预转微秒。
 */
import { CAMERA_TARGET_ID, sha256Bytes, validateSceneTimelineClient } from './sceneEvalModel';
import type { EvalTimelineEvent } from './sceneEvalModel';
import type { SceneNode } from '../../api/types';

export class DslClientError extends Error {
  code: string;
  details?: Record<string, unknown>;
  constructor(code: string, message: string, details?: Record<string, unknown>) {
    super(message);
    this.name = 'DslClientError';
    this.code = code;
    this.details = details;
  }
}

export interface DslNodeDescriptor {
  node_id: string;
  name?: string | null;
  node_kind: string;
}

export interface DslCompileClientOptions {
  nodes: DslNodeDescriptor[];
  fpsNum: number;
  fpsDen: number;
  audioAnchorStartsUs?: Record<string, number>;
  existingEvents?: EvalTimelineEvent[];
  mergeWithExisting?: boolean;
  semanticCheck?: boolean;
}

export interface DslResolvedItemClient {
  index: number;
  event_id: string;
  target_input: string;
  resolved_target_instance_id: string;
  time_mode_resolved: 'microsecond' | 'frame';
  start_us_rational: { numerator: number; denominator: number };
  end_us_rational: { numerator: number; denominator: number };
  anchor_resolved_start_us_rational: { numerator: number; denominator: number } | null;
}

export interface HardConflictClient {
  code: string;
  message: string;
  target_instance_id: string;
  channel: string;
  event_ids: string[];
}

export interface DslCompileClientResult {
  events: EvalTimelineEvent[];
  duration_us: number;
  items: DslResolvedItemClient[];
  warnings: string[];
  fps_num: number;
  fps_den: number;
}

interface Frac { n: bigint; d: bigint }

const PLAIN_DEC_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/;
const MOTION_CHANNELS = new Set(['position', 'rotation', 'scale', 'opacity']);
const DEFAULT_TRACK: Record<string, string> = {
  motion: 'track_motion', expression: 'track_expression', camera: 'track_camera', lip_sync: 'track_lip_sync', text: 'track_text',
};

function gcdBig(a: bigint, b: bigint): bigint {
  let x = a < 0n ? -a : a;
  let y = b < 0n ? -b : b;
  while (y !== 0n) { const t = x % y; x = y; y = t; }
  return x === 0n ? 1n : x;
}

function reduceFr(n: bigint, d: bigint): Frac {
  if (d === 0n) throw new DslClientError('INVALID_TIME_SPAN', '分母不能为 0');
  const g = gcdBig(n, d);
  let nn = n / g, dd = d / g;
  if (dd < 0n) { nn = -nn; dd = -dd; }
  return { n: nn, d: dd };
}

function parseDecimalFr(raw: string): Frac {
  const s = raw.trim();
  if (!PLAIN_DEC_RE.test(s)) {
    throw new DslClientError('TIME_INVALID_DECIMAL', `时间值必须是普通十进制字符串（不支持科学计数法或特殊值）：${raw}`);
  }
  const sign = s.startsWith('-') ? -1n : 1n;
  const body = s.replace(/^[+-]/, '');
  const parts = body.split('.');
  const intPart = parts[0] || '0';
  const fracPart = parts.length > 1 ? parts[1] : '';
  const n = sign * BigInt(intPart + fracPart);
  const d = 10n ** BigInt(fracPart.length);
  return reduceFr(n, d);
}

function floorDiv(a: bigint, b: bigint): bigint {
  let q = a / b;
  const r = a % b;
  if (r !== 0n && r < 0n) q -= 1n;
  return q;
}

/** 与 timebase.seconds_to_us 的 Decimal 舍入语义一致（floor 向 -∞，ceil 向 +∞，half_up 远离 0，half_even 银行家）。 */
function roundFr(fr: Frac, mode: string): bigint {
  const sign = fr.n < 0n ? -1n : 1n;
  const absN = fr.n < 0n ? -fr.n : fr.n;
  const d = fr.d;
  if (mode === 'floor') return floorDiv(fr.n, d);
  if (mode === 'ceil') return -floorDiv(-fr.n, d);
  const q = absN / d;
  const r = absN % d;
  const twice = 2n * r;
  let rounded: bigint;
  if (mode === 'half_up') {
    rounded = twice < d ? q : q + 1n;
  } else if (mode === 'half_even') {
    if (twice < d) rounded = q;
    else if (twice > d) rounded = q + 1n;
    else rounded = q % 2n === 0n ? q : q + 1n;
  } else {
    throw new DslClientError('TIME_ROUND_MODE_INVALID', `未知舍入模式：${mode}`);
  }
  return sign * rounded;
}

function secondsToUsBig(raw: string, rounding: string | null | undefined, allowNegative = false): bigint {
  const fr = parseDecimalFr(raw);
  const us = reduceFr(fr.n * 1_000_000n, fr.d);
  if (!allowNegative && us.n < 0n) throw new DslClientError('TIME_NEGATIVE', `时间位置不能为负数：${raw}`);
  if (us.n % us.d === 0n) return us.n / us.d;
  if (!rounding) {
    throw new DslClientError('TIME_PRECISION_OVERFLOW', `时间 ${raw} 秒换算超出整数微秒精度（最多 6 位小数秒）`, { value: raw });
  }
  return roundFr(us, rounding);
}

function alignSecondsToFrameBig(raw: string, fpsNum: number, fpsDen: number, mode: string): number {
  const fr = parseDecimalFr(raw);
  const frameFr = reduceFr(fr.n * BigInt(fpsNum), fr.d * BigInt(fpsDen));
  return Number(roundFr(frameFr, mode));
}

function numOrNull(v: unknown): number | null {
  return v === null || v === undefined ? null : Number(v);
}

function normParams(p: Record<string, unknown>): { kind: string; json: Record<string, unknown> } {
  const kind = String(p.kind);
  if (kind === 'transform') {
    return {
      kind,
      json: {
        kind: 'transform', target_x: numOrNull(p.target_x), target_y: numOrNull(p.target_y),
        target_scale_x: numOrNull(p.target_scale_x), target_scale_y: numOrNull(p.target_scale_y),
        target_rotation: numOrNull(p.target_rotation), target_opacity: numOrNull(p.target_opacity),
      },
    };
  }
  if (kind === 'expression') return { kind, json: { kind: 'expression', expression: p.expression } };
  if (kind === 'camera_pan' || kind === 'camera_zoom' || kind === 'camera_shake') {
    return {
      kind,
      json: { kind, target_x: numOrNull(p.target_x), target_y: numOrNull(p.target_y), target_zoom: numOrNull(p.target_zoom), seed: numOrNull(p.seed) },
    };
  }
  if (kind === 'lip_sync') return { kind, json: { kind: 'lip_sync', viseme: p.viseme } };
  if (kind === 'typewriter') return { kind, json: { kind: 'typewriter', start_chars: Number(p.start_chars ?? 0), end_chars: numOrNull(p.end_chars) } };
  if (kind === 'subtitle_highlight') {
    const c = (p.color ?? {}) as Record<string, unknown>;
    return {
      kind,
      json: {
        kind: 'subtitle_highlight', from_char: Number(p.from_char ?? 0), to_char: Number(p.to_char ?? 0),
        color: { r: Number(c.r), g: Number(c.g), b: Number(c.b), a: c.a === undefined || c.a === null ? 1 : Number(c.a) },
      },
    };
  }
  throw new DslClientError('DSL_DOCUMENT_INVALID', `未知 params.kind：${kind}`);
}

function hasField(obj: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function sha256Hex(text: string): string {
  const bytes = sha256Bytes(text);
  let out = '';
  for (const b of bytes) out += b.toString(16).padStart(2, '0');
  return out;
}

function spanBoundsFr(span: Record<string, unknown>, fpsNum: number, fpsDen: number): { s: Frac; e: Frac } {
  if (span.mode === 'microsecond') {
    const su = BigInt(span.start_us as number);
    const du = BigInt(span.duration_us as number);
    return { s: { n: su, d: 1n }, e: { n: su + du, d: 1n } };
  }
  const sf = BigInt(span.start_frame as number);
  const df = BigInt(span.duration_frames as number);
  const mult = BigInt(fpsDen) * 1_000_000n;
  const den = BigInt(fpsNum);
  return { s: reduceFr(sf * mult, den), e: reduceFr((sf + df) * mult, den) };
}

function resolveBoundsClient(ev: Record<string, unknown>, fpsNum: number, fpsDen: number, audioMap: Record<string, number>): { s: Frac; e: Frac } {
  const anchor = (ev.anchor ?? {}) as Record<string, unknown>;
  const span = ev.span as Record<string, unknown>;
  const sb = spanBoundsFr(span, fpsNum, fpsDen);
  if (anchor.anchor_mode === 'audio_relative') {
    const cid = String(anchor.audio_clip_instance_id ?? '');
    if (!cid || !(cid in audioMap)) throw new DslClientError('AUDIO_ANCHOR_UNRESOLVED', `事件 ${String(ev.id)} 的音频锚点 ${cid} 未提供当前起点`);
    const start = reduceFr(BigInt(audioMap[cid]) + BigInt(Number(anchor.offset_us ?? 0)), 1n);
    const dur = reduceFr(sb.e.n * sb.s.d - sb.s.n * sb.e.d, sb.e.d * sb.s.d);
    const end = reduceFr(start.n * dur.d + dur.n * start.d, start.d * dur.d);
    if (start.n < 0n) throw new DslClientError('AUDIO_ANCHOR_UNRESOLVED', `事件 ${String(ev.id)} 音频锚点解析后绝对起点为负`);
    if (end.n * start.d <= start.n * end.d) throw new DslClientError('INVALID_TIME_SPAN', `事件 ${String(ev.id)} 音频锚点解析区间非法`);
    return { s: start, e: end };
  }
  return sb;
}

function ratVal(fr: Frac): { numerator: number; denominator: number } {
  const r = reduceFr(fr.n, fr.d);
  return { numerator: Number(r.n), denominator: Number(r.d) };
}

function makeEventId(seed: number, index: number, target: string, trackId: string, channel: string, span: Record<string, unknown>, anchor: Record<string, unknown>, item: Record<string, unknown>): string {
  const s0 = span.mode === 'microsecond' ? span.start_us : span.start_frame;
  const d0 = span.mode === 'microsecond' ? span.duration_us : span.duration_frames;
  const arr: string[] = [
    String(seed), String(index), target, trackId, channel, String(span.mode), String(s0), String(d0),
    String(anchor.anchor_mode), String(anchor.audio_clip_instance_id ?? ''), String(anchor.offset_us ?? 0), String(Number(item.priority ?? 0)),
    item.allow_overlap ? '1' : '0', String(item.easing ?? 'linear'), String(item.kind),
  ];
  return 'evt_' + sha256Hex(JSON.stringify(arr)).slice(0, 32);
}

function resolveTarget(item: Record<string, unknown>, nodes: DslNodeDescriptor[], semanticCheck: boolean): string {
  const kind = String(item.kind);
  const target = String(item.target);
  if (kind === 'camera') {
    if (target === CAMERA_TARGET_ID || target === 'camera') return CAMERA_TARGET_ID;
    const exact = nodes.filter((n) => n.node_id === target);
    if (exact.length === 1) return exact[0].node_id;
    if (semanticCheck) throw new DslClientError('TIMELINE_TARGET_TYPE_MISMATCH', `camera 事件目标必须为 ${CAMERA_TARGET_ID}：${target}`);
    return target;
  }
  const byId = nodes.filter((n) => n.node_id === target);
  if (byId.length === 1) return byId[0].node_id;
  const byName = nodes.filter((n) => (n.name ?? null) !== null && n.name === target);
  if (byName.length === 1) return byName[0].node_id;
  if (byName.length > 1) {
    if (semanticCheck) throw new DslClientError('DSL_TARGET_AMBIGUOUS', `目标名称「${target}」匹配到 ${byName.length} 个同名节点，请改用 node_id`, { target, matched_count: byName.length });
    return byName[0].node_id;
  }
  if (semanticCheck) throw new DslClientError('TIMELINE_TARGET_NOT_FOUND', `DSL 目标「${target}」在场景中未找到`, { target });
  return target;
}

export function compileAnimationDslClient(docRaw: Record<string, unknown>, opts: DslCompileClientOptions): DslCompileClientResult {
  const fpsNum = opts.fpsNum, fpsDen = opts.fpsDen;
  const semanticCheck = opts.semanticCheck ?? true;
  const audioMap = opts.audioAnchorStartsUs ?? {};
  if (Number(docRaw.version ?? 1) !== 1) throw new DslClientError('DSL_DOCUMENT_INVALID', '仅支持 DSL version=1');
  const docSeed = Number(docRaw.seed ?? 42);
  const items = (docRaw.items as Array<Record<string, unknown>> | undefined) ?? [];
  if (items.length < 1 || items.length > 2000) throw new DslClientError('DSL_DOCUMENT_INVALID', 'DSL items 数量须在 1..2000 之间');

  const events: EvalTimelineEvent[] = [];
  const infos: DslResolvedItemClient[] = [];
  const seenIds = new Set<string>();
  let maxEndN = 0n, maxEndD = 1n;
  const cmpFr = (a: Frac, b: Frac): bigint => a.n * b.d - b.n * a.d;

  for (let index = 0; index < items.length; index++) {
    const item = items[index];
    const kind = String(item.kind);
    const timeMode = String(item.time_mode ?? 'seconds');
    const anchorIn = ((item.anchor ?? {}) as Record<string, unknown>) || {};
    const anchorMode = String(anchorIn.mode ?? 'absolute');
    const clipId = anchorMode === 'audio_relative' ? String(anchorIn.audio_clip_instance_id ?? '') : null;
    const channelIn = item.channel === undefined || item.channel === null ? null : String(item.channel);
    const alignTo = String(item.align_to ?? 'microsecond');
    const rounding = ((item.rounding as string | null | undefined) ?? (docRaw.rounding as string | null | undefined) ?? null);
    const frameRounding = String(item.frame_rounding ?? 'floor');

    let span: Record<string, unknown>;
    let timeModeResolved: 'microsecond' | 'frame';
    if (timeMode === 'frames') {
      if (hasField(item, 'start') || hasField(item, 'duration') || item.start_frame === undefined || item.start_frame === null || item.duration_frames === undefined || item.duration_frames === null) {
        throw new DslClientError('DSL_FIELD_CONFLICT', "time_mode='frames' 必须使用 start_frame/duration_frames，不能与 start/duration 混用");
      }
      span = { mode: 'frame', start_frame: Number(item.start_frame), duration_frames: Number(item.duration_frames) };
      timeModeResolved = 'frame';
    } else {
      if ((item.start_frame !== undefined && item.start_frame !== null) || (item.duration_frames !== undefined && item.duration_frames !== null)) {
        throw new DslClientError('DSL_FIELD_CONFLICT', "time_mode='seconds' 不能与非空 start_frame/duration_frames 混用");
      }
      if (alignTo === 'microsecond') {
        const durUs = secondsToUsBig(String(item.duration ?? '0'), rounding, false);
        if (anchorMode === 'audio_relative') span = { mode: 'microsecond', start_us: 0, duration_us: Number(durUs) };
        else span = { mode: 'microsecond', start_us: Number(secondsToUsBig(String(item.start ?? '0'), rounding, false)), duration_us: Number(durUs) };
        timeModeResolved = 'microsecond';
      } else {
        const durF = alignSecondsToFrameBig(String(item.duration ?? '0'), fpsNum, fpsDen, frameRounding);
        const startF = anchorMode === 'audio_relative' ? 0 : alignSecondsToFrameBig(String(item.start ?? '0'), fpsNum, fpsDen, frameRounding);
        span = { mode: 'frame', start_frame: startF, duration_frames: durF };
        timeModeResolved = 'frame';
      }
    }

    if (anchorIn.offset !== undefined && anchorIn.offset !== null && anchorIn.offset_us !== undefined && anchorIn.offset_us !== null) {
      throw new DslClientError('DSL_FIELD_CONFLICT', 'anchor.offset 与 anchor.offset_us 不能同时指定');
    }
    let offsetUs = 0;
    if (anchorIn.offset_us !== undefined && anchorIn.offset_us !== null) offsetUs = Number(anchorIn.offset_us);
    else if (anchorIn.offset !== undefined && anchorIn.offset !== null) offsetUs = Number(secondsToUsBig(String(anchorIn.offset), rounding, true));
    if (anchorMode === 'audio_relative' && !clipId) throw new DslClientError('DSL_DOCUMENT_INVALID', 'audio_relative 必须指定 audio_clip_instance_id');

    const anchor: Record<string, unknown> = {
      anchor_mode: anchorMode, audio_clip_instance_id: clipId, offset_us: offsetUs,
    };

    const p = item.params as Record<string, unknown>;
    if (!p) throw new DslClientError('DSL_DOCUMENT_INVALID', 'item.params 不能为空');
    const np = normParams(p);
    let channel = '';
    let eventKind = kind;
    let paramsJson: Record<string, unknown> = np.json;

    if (kind === 'motion') {
      if (np.kind !== 'transform') throw new DslClientError('DSL_DOCUMENT_INVALID', 'motion 需要 params.kind=transform');
      const groups: string[] = [];
      if (np.json.target_x !== null || np.json.target_y !== null) groups.push('position');
      if (np.json.target_rotation !== null) groups.push('rotation');
      if (np.json.target_scale_x !== null || np.json.target_scale_y !== null) groups.push('scale');
      if (np.json.target_opacity !== null) groups.push('opacity');
      if (channelIn !== null) {
        if (!MOTION_CHANNELS.has(channelIn)) throw new DslClientError('DSL_FIELD_CONFLICT', `motion channel 不允许为 ${channelIn}`);
        channel = channelIn;
      } else if (groups.length === 1) channel = groups[0];
      else throw new DslClientError('DSL_FIELD_CONFLICT', `motion 同时指定多组变换字段（${groups.join(', ')}）时必须显式指定 channel`);
    } else if (kind === 'expression') {
      if (np.kind !== 'expression') throw new DslClientError('DSL_DOCUMENT_INVALID', 'expression 需要 params.kind=expression');
      channel = 'expression';
    } else if (kind === 'camera') {
      if (np.kind !== 'camera_pan' && np.kind !== 'camera_zoom' && np.kind !== 'camera_shake') throw new DslClientError('DSL_DOCUMENT_INVALID', 'camera params.kind 非法');
      if (np.json.seed === null || np.json.seed === undefined) np.json.seed = docSeed;
      channel = 'camera';
    } else if (kind === 'lip_sync') {
      if (np.kind !== 'lip_sync') throw new DslClientError('DSL_DOCUMENT_INVALID', 'lip_sync 需要 params.kind=lip_sync');
      channel = 'lip_sync';
    } else if (kind === 'text') {
      const expected = np.kind === 'typewriter' ? 'typewriter' : np.kind === 'subtitle_highlight' ? 'highlight' : '';
      if (!expected) throw new DslClientError('DSL_DOCUMENT_INVALID', 'text params.kind 必须是 typewriter 或 subtitle_highlight');
      if (channelIn !== null && channelIn !== expected) throw new DslClientError('DSL_FIELD_CONFLICT', `text 事件 channel 应为 ${expected}`);
      channel = expected;
    } else {
      throw new DslClientError('DSL_DOCUMENT_INVALID', `不支持的 DSL item.kind：${kind}`);
    }
    if (kind !== 'motion' && channelIn !== null && channelIn !== channel) {
      throw new DslClientError('DSL_FIELD_CONFLICT', `kind=${kind} 的 channel 必须为 ${channel}，当前为 ${channelIn}`);
    }
    paramsJson = { ...np.json };
    const trackId = (item.track_id === undefined || item.track_id === null) ? DEFAULT_TRACK[kind] : String(item.track_id);
    const resolvedTarget = resolveTarget(item, opts.nodes, semanticCheck);
    const eid = (item.id as string | undefined) ?? makeEventId(docSeed, index, resolvedTarget, trackId, channel, span, anchor, item);
    if (seenIds.has(eid)) throw new DslClientError('DSL_DUPLICATE_EVENT_ID', `DSL 事件 id 重复：${eid}`, { event_id: eid });
    seenIds.add(eid);

    const ev = {
      event_kind: eventKind, id: eid, target_instance_id: resolvedTarget, track_id: trackId, channel,
      span, anchor, priority: Number(item.priority ?? 0), allow_overlap: Boolean(item.allow_overlap ?? false),
      easing: String(item.easing ?? 'linear'), params: paramsJson,
    } as unknown as EvalTimelineEvent;
    events.push(ev);

    let sb: { s: Frac; e: Frac };
    try {
      sb = resolveBoundsClient(ev as unknown as Record<string, unknown>, fpsNum, fpsDen, audioMap);
    } catch (err) {
      if (semanticCheck || !(err instanceof DslClientError)) throw err;
      sb = spanBoundsFr(span, fpsNum, fpsDen);
    }
    if (cmpFr(sb.e, { n: maxEndN, d: maxEndD }) > 0) { maxEndN = sb.e.n; maxEndD = sb.e.d; }

    const anchorRat = anchorMode === 'audio_relative' && clipId !== null && Object.prototype.hasOwnProperty.call(audioMap, clipId)
      ? ratVal({ n: BigInt(audioMap[clipId]), d: 1n }) : null;
    infos.push({
      index, event_id: eid, target_input: String(item.target), resolved_target_instance_id: resolvedTarget,
      time_mode_resolved: timeModeResolved, start_us_rational: ratVal(sb.s), end_us_rational: ratVal(sb.e),
      anchor_resolved_start_us_rational: anchorRat,
    });
  }

  if (docRaw.duration !== undefined && docRaw.duration !== null) {
    const dUs = secondsToUsBig(String(docRaw.duration), (docRaw.rounding as string | null | undefined) ?? null, false);
    if (cmpFr({ n: dUs, d: 1n }, { n: maxEndN, d: maxEndD }) > 0) { maxEndN = dUs; maxEndD = 1n; }
  }

  if (semanticCheck) {
    const combined = (opts.existingEvents ?? []).concat(events);
    const check = validateSceneTimelineClient(opts.nodes as unknown as SceneNode[], combined, fpsNum, fpsDen, audioMap);
    if (!check.ok) {
      throw new DslClientError(check.code ?? 'TIMELINE_OVERLAP_CONFLICT', check.message ?? '时间轴语义预检失败');
    }
  }

  const ceilUs = (maxEndN + maxEndD - 1n) / maxEndD;
  return {
    events, duration_us: Number(ceilUs), items: infos, warnings: [], fps_num: fpsNum, fps_den: fpsDen,
  };
}

export function collectHardConflictsClient(
  nodes: DslNodeDescriptor[],
  events: EvalTimelineEvent[],
  existingEvents: EvalTimelineEvent[],
  mergeWithExisting: boolean,
  fpsNum: number,
  fpsDen: number,
  audioMap: Record<string, number> = {},
): HardConflictClient[] {
  const combined = (mergeWithExisting ? existingEvents : []).concat(events);
  const hards: HardConflictClient[] = [];
  const seen = new Set<string>();
  const pushErr = (code: string, message: string) => {
    const k = `${code}|${message}`;
    if (seen.has(k)) return;
    seen.add(k);
    hards.push({ code, message, target_instance_id: '', channel: '', event_ids: [] });
  };
  const whole = validateSceneTimelineClient(nodes as unknown as SceneNode[], combined, fpsNum, fpsDen, audioMap);
  if (!whole.ok) {
    pushErr(whole.code ?? 'TIMELINE_OVERLAP_CONFLICT', whole.message ?? '预检冲突');
    for (const ev of combined) {
      const one = validateSceneTimelineClient(nodes as unknown as SceneNode[], [ev], fpsNum, fpsDen, audioMap);
      if (!one.ok && one.code !== 'TIMELINE_OVERLAP_CONFLICT') pushErr(one.code ?? 'TIMELINE_TARGET_NOT_FOUND', one.message ?? '目标校验失败');
    }
  }
  return hards;
}
export function parseDslDocumentJsonClient(text: string): Record<string, unknown> {
  if (!text || !text.trim()) throw new DslClientError('DSL_DOCUMENT_INVALID', 'DSL JSON 文本不能为空');
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new DslClientError('DSL_DOCUMENT_INVALID', 'DSL JSON 解析失败：非法 JSON');
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new DslClientError('DSL_DOCUMENT_INVALID', 'DSL 文档根节点必须是 JSON 对象');
  }
  const obj = data as Record<string, unknown>;
  if ((obj.version ?? 1) !== 1) throw new DslClientError('DSL_DOCUMENT_INVALID', 'DSL version 必须为 1');
  if (!Array.isArray(obj.items) || obj.items.length < 1 || obj.items.length > 2000) {
    throw new DslClientError('DSL_DOCUMENT_INVALID', 'DSL items 必须是非空数组（最多 2000 项）');
  }
  return obj;
}
