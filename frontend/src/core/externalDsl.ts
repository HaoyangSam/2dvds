/**
 * 前端外部剧本 Animation DSL 编译内核（与后端 app/core/external_dsl.py 严格同源）。
 * - 对外时间单位秒（数字/十进制字符串/{seconds}），或显式帧 {frames} / align_to='frame'；
 * - 内部整数微秒 MicrosecondSpan 或 FrameSpan；audio_relative 起点映射到 anchor.offset_us（span 起点为 0）；
 * - 纯函数，不修改输入、不访问 DOM/存储/网络；事件 ID 为规范种子串的 SHA-256 前 32 位十六进制。
 */
import { DomainError } from './errors.ts';
import { secondsToUs, spanEndUsExact, spanStartUsExact, type Rat, rat, ratFloor } from './timebase.ts';
import { CAMERA_TARGET_ID, sha256Bytes } from '../modules/motion/sceneEvalModel.ts';
import type { TimeSpan } from '../types/core.ts';

const MAX_EXPANDED_EVENTS = 5000;
const CAMERA_TARGET = CAMERA_TARGET_ID;

const TRACK_BY_CHANNEL: Record<string, string> = {
  position: 'track_motion',
  rotation: 'track_motion',
  scale: 'track_motion',
  opacity: 'track_motion',
  expression: 'track_expression',
  camera: 'track_camera',
  lip_sync: 'track_lip_sync',
  typewriter: 'track_text_typewriter',
  highlight: 'track_text_highlight',
};

const EXPRESSIONS = new Set(['normal', 'happy', 'sad', 'angry', 'surprised', 'hesitant', 'afraid', 'embarrassed']);
const EASINGS = new Set(['linear', 'ease_in_out', 'ease_out']);
const VISEMES = new Set(['A', 'E', 'I', 'O', 'U', 'MBP', 'FV', 'REST']);
const CHANNELS = new Set(['position', 'rotation', 'scale', 'opacity']);

const COMMON_KEYS = ['start', 'duration', 'align_to', 'easing', 'anchor', 'priority', 'allow_overlap'];
const ALLOWED_KEYS: Record<string, string[]> = {
  motion: ['type', 'target', 'channel', ...COMMON_KEYS, 'target_x', 'target_y', 'target_scale_x', 'target_scale_y', 'target_rotation', 'target_opacity'],
  expression: ['type', 'target', 'expression', 'start', 'duration', 'align_to', 'easing', 'anchor', 'priority', 'allow_overlap'],
  camera: ['type', 'kind', 'target_x', 'target_y', 'target_zoom', 'seed', ...COMMON_KEYS],
  lip_sync: ['type', 'target', 'viseme', 'start', 'duration', 'cues', 'align_to', 'anchor', 'priority', 'allow_overlap'],
  subtitle: ['type', 'target', 'text', ...COMMON_KEYS, 'start_chars', 'end_chars', 'highlight'],
};

export interface DslNodeDescriptor {
  node_id: string;
  node_kind: string;
}

export interface DslCompileOutput {
  events: any[];
  duration_us: number;
  soft_overlaps: Array<Record<string, any>>;
}

function dslSchemaErr(msg: string): never {
  throw new DomainError('DSL_SCHEMA_INVALID', msg, { category: 'validation', source: 'external_dsl' });
}

function isPlainObj(v: any): v is Record<string, any> {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

function isFramePoint(v: any): boolean {
  return isPlainObj(v) && 'frames' in v;
}

function checkTimeValue(v: any, label: string): void {
  if (v === null || v === undefined || typeof v === 'boolean') dslSchemaErr(`${label} 不能为布尔或空值`);
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) dslSchemaErr(`${label} 必须为有限数值`);
    return;
  }
  if (typeof v === 'string') {
    if (v.trim().length === 0) dslSchemaErr(`${label} 时间字符串不能为空`);
    return;
  }
  if (isPlainObj(v)) {
    const keys = Object.keys(v);
    if (keys.length === 1 && keys[0] === 'seconds' && typeof v.seconds === 'string' && v.seconds.length > 0 && v.seconds.length <= 32) return;
    if (keys.length === 1 && keys[0] === 'frames' && Number.isInteger(v.frames) && v.frames >= 0) return;
  }
  dslSchemaErr(`${label} 非法时间值（应为秒数字/十进制字符串/{seconds}/{frames}）`);
}

function checkCommon(ev: any, label: string, hasEasing = true): void {
  for (const k of Object.keys(ev)) {
    if (!(ALLOWED_KEYS[ev.type] ?? []).includes(k)) dslSchemaErr(`${label} 含未知字段：${k}`);
  }
  if (ev.align_to !== undefined && ev.align_to !== 'microsecond' && ev.align_to !== 'frame') dslSchemaErr(`${label}.align_to 仅支持 microsecond 或 frame`);
  if (hasEasing && ev.easing !== undefined && !EASINGS.has(ev.easing)) dslSchemaErr(`${label}.easing 非法：${ev.easing}`);
  if (ev.priority !== undefined && !Number.isInteger(ev.priority)) dslSchemaErr(`${label}.priority 必须为整数`);
  if (ev.allow_overlap !== undefined && typeof ev.allow_overlap !== 'boolean') dslSchemaErr(`${label}.allow_overlap 必须为布尔值`);
  if (ev.anchor !== undefined) {
    const a = ev.anchor;
    if (!isPlainObj(a)) dslSchemaErr(`${label}.anchor 必须为对象`);
    for (const k of Object.keys(a)) if (k !== 'mode' && k !== 'clip_id') dslSchemaErr(`${label}.anchor 含未知字段 ${k}`);
    if (a.mode !== 'absolute' && a.mode !== 'audio_relative') dslSchemaErr(`${label}.anchor.mode 非法`);
    if (a.mode === 'audio_relative' && (typeof a.clip_id !== 'string' || a.clip_id.length === 0 || a.clip_id.length > 128)) dslSchemaErr(`${label}.anchor 音频相对模式必须指定非空 clip_id`);
    if (a.mode === 'absolute' && a.clip_id !== undefined && a.clip_id !== null) dslSchemaErr(`${label}.anchor absolute 模式不应指定 clip_id`);
  }
}

function checkTarget(v: any, label: string): void {
  if (typeof v !== 'string' || v.length === 0 || v.length > 128) dslSchemaErr(`${label} 目标 target 必须为非空字符串`);
}

function checkNumField(v: any, label: string): void {
  if (v === undefined || v === null) return;
  if (typeof v !== 'number' || !Number.isFinite(v)) dslSchemaErr(`${label} 必须为有限数值`);
}

function checkColor(c: any): { r: number; g: number; b: number; a: number } {
  if (!isPlainObj(c)) dslSchemaErr('highlight.color 必须为对象');
  for (const k of Object.keys(c)) if (!['r', 'g', 'b', 'a'].includes(k)) dslSchemaErr(`highlight.color 未知字段 ${k}`);
  const out = { r: Number(c.r), g: Number(c.g), b: Number(c.b), a: c.a === undefined ? 1 : Number(c.a) };
  for (const [k, val] of Object.entries(out)) if (!Number.isFinite(val) || val < 0 || val > 1) dslSchemaErr(`highlight.color.${k} 必须在 0..1 之间`);
  return out;
}

function validateDoc(rawDsl: any): { meta: { title: string; source: string }; events: any[] } {
  if (!isPlainObj(rawDsl)) dslSchemaErr('DSL 根节点必须为对象');
  for (const k of Object.keys(rawDsl)) if (!['schema_version', 'meta', 'events'].includes(k)) dslSchemaErr(`DSL 根节点含未知字段：${k}`);
  if (rawDsl.schema_version !== undefined && rawDsl.schema_version !== '1.0') dslSchemaErr('DSL schema_version 仅支持 "1.0"');
  const metaIn = rawDsl.meta === undefined ? {} : rawDsl.meta;
  if (!isPlainObj(metaIn)) dslSchemaErr('DSL meta 必须为对象');
  for (const k of Object.keys(metaIn)) if (k !== 'title' && k !== 'source') dslSchemaErr(`DSL meta 未知字段：${k}`);
  if (metaIn.title !== undefined && typeof metaIn.title !== 'string') dslSchemaErr('DSL meta.title 必须为字符串');
  if (metaIn.source !== undefined && typeof metaIn.source !== 'string') dslSchemaErr('DSL meta.source 必须为字符串');
  const meta = {
    title: String(metaIn.title ?? ''),
    source: String(metaIn.source ?? 'external_script'),
  };
  if (!Array.isArray(rawDsl.events) || rawDsl.events.length < 1 || rawDsl.events.length > 2000) dslSchemaErr('DSL events 必须为 1..2000 长度的数组');

  const normalized: any[] = [];
  for (let i = 0; i < rawDsl.events.length; i++) {
    const ev = rawDsl.events[i];
    const label = `events[${i}]`;
    if (!isPlainObj(ev) || typeof ev.type !== 'string') dslSchemaErr(`${label} 缺少合法 type`);
    const t = ev.type;
    if (!['motion', 'expression', 'camera', 'lip_sync', 'subtitle'].includes(t)) dslSchemaErr(`${label} 不支持的 type=${t}`);
    checkCommon(ev, label, t !== 'lip_sync');
    const out: any = {
      type: t,
      align_to: ev.align_to ?? 'microsecond',
      priority: ev.priority ?? 0,
      allow_overlap: ev.allow_overlap ?? false,
      anchor: {
        mode: ev.anchor?.mode ?? 'absolute',
        clip_id: ev.anchor?.clip_id ?? null,
      },
    };
    if (t !== 'lip_sync') out.easing = ev.easing ?? 'linear';

    if (t === 'motion') {
      checkTarget(ev.target, label);
      if (!CHANNELS.has(ev.channel)) dslSchemaErr(`${label}.channel 非法`);
      checkTimeValue(ev.start, `${label}.start`);
      checkTimeValue(ev.duration, `${label}.duration`);
      for (const k of ['target_x', 'target_y', 'target_scale_x', 'target_scale_y', 'target_rotation', 'target_opacity']) checkNumField(ev[k], `${label}.${k}`);
      if (ev.target_opacity !== undefined && ev.target_opacity !== null && (ev.target_opacity < 0 || ev.target_opacity > 1)) dslSchemaErr(`${label}.target_opacity 必须在 0..1`);
      if (['target_x', 'target_y', 'target_scale_x', 'target_scale_y', 'target_rotation', 'target_opacity'].every((k) => ev[k] === undefined || ev[k] === null)) dslSchemaErr(`${label} 至少指定一个 target_* 参数`);
      Object.assign(out, {
        target: ev.target, channel: ev.channel, start: ev.start, duration: ev.duration,
        target_x: ev.target_x ?? null, target_y: ev.target_y ?? null,
        target_scale_x: ev.target_scale_x ?? null, target_scale_y: ev.target_scale_y ?? null,
        target_rotation: ev.target_rotation ?? null, target_opacity: ev.target_opacity ?? null,
      });
    } else if (t === 'expression') {
      checkTarget(ev.target, label);
      if (!EXPRESSIONS.has(ev.expression)) dslSchemaErr(`${label}.expression 非法：${ev.expression}`);
      checkTimeValue(ev.start, `${label}.start`);
      checkTimeValue(ev.duration ?? '0.5', `${label}.duration`);
      Object.assign(out, { target: ev.target, expression: ev.expression, start: ev.start, duration: ev.duration ?? '0.5' });
    } else if (t === 'camera') {
      if (!['camera_pan', 'camera_zoom', 'camera_shake'].includes(ev.kind)) dslSchemaErr(`${label}.kind 非法`);
      checkTimeValue(ev.start, `${label}.start`);
      checkTimeValue(ev.duration, `${label}.duration`);
      checkNumField(ev.target_x, `${label}.target_x`);
      checkNumField(ev.target_y, `${label}.target_y`);
      checkNumField(ev.target_zoom, `${label}.target_zoom`);
      if (ev.target_zoom !== undefined && ev.target_zoom !== null && ev.target_zoom <= 0) dslSchemaErr(`${label}.target_zoom 必须大于 0`);
      if (ev.seed !== undefined && ev.seed !== null && !Number.isInteger(ev.seed)) dslSchemaErr(`${label}.seed 必须为整数`);
      if (ev.kind === 'camera_pan' && (ev.target_x ?? null) === null && (ev.target_y ?? null) === null) dslSchemaErr(`${label} camera_pan 必须指定 target_x 或 target_y`);
      if (ev.kind === 'camera_zoom' && (ev.target_zoom ?? null) === null) dslSchemaErr(`${label} camera_zoom 必须指定 target_zoom`);
      if (ev.kind === 'camera_shake' && (ev.seed ?? null) === null) dslSchemaErr(`${label} camera_shake 必须提供 seed`);
      Object.assign(out, {
        kind: ev.kind, start: ev.start, duration: ev.duration,
        target_x: ev.target_x ?? null, target_y: ev.target_y ?? null, target_zoom: ev.target_zoom ?? null, seed: ev.seed ?? null,
      });
    } else if (t === 'lip_sync') {
      checkTarget(ev.target, label);
      out.target = ev.target;
      if (ev.cues !== undefined && ev.cues !== null) {
        if (ev.viseme !== undefined && ev.viseme !== null) dslSchemaErr(`${label} lip_sync 不能同时指定 viseme 与 cues`);
        if (!Array.isArray(ev.cues) || ev.cues.length < 1 || ev.cues.length > 1000) dslSchemaErr(`${label}.cues 必须为 1..1000 项数组`);
        out.cues = ev.cues.map((c: any, ci: number) => {
          if (!isPlainObj(c)) dslSchemaErr(`${label}.cues[${ci}] 必须为对象`);
          for (const k of Object.keys(c)) if (!['at', 'viseme', 'duration', 'align_to'].includes(k)) dslSchemaErr(`${label}.cues[${ci}] 未知字段 ${k}`);
          checkTimeValue(c.at, `${label}.cues[${ci}].at`);
          if (!VISEMES.has(c.viseme)) dslSchemaErr(`${label}.cues[${ci}].viseme 非法`);
          if (c.duration !== undefined && c.duration !== null) checkTimeValue(c.duration, `${label}.cues[${ci}].duration`);
          if (c.align_to !== undefined && c.align_to !== null && c.align_to !== 'microsecond' && c.align_to !== 'frame') dslSchemaErr(`${label}.cues[${ci}].align_to 非法`);
          return { at: c.at, viseme: c.viseme, duration: c.duration ?? null, align_to: c.align_to ?? null };
        });
        out.duration = ev.duration ?? '0.12';
      } else {
        if (!VISEMES.has(ev.viseme) || ev.start === undefined || ev.start === null) dslSchemaErr(`${label} lip_sync 必须提供 viseme + start，或 cues 列表`);
        checkTimeValue(ev.start, `${label}.start`);
        checkTimeValue(ev.duration ?? '0.12', `${label}.duration`);
        Object.assign(out, { viseme: ev.viseme, start: ev.start, duration: ev.duration ?? '0.12', cues: null });
      }
    } else if (t === 'subtitle') {
      checkTarget(ev.target, label);
      if (typeof ev.text !== 'string' || ev.text.length < 1 || ev.text.length > 10000) dslSchemaErr(`${label}.text 必须为 1..10000 字符`);
      checkTimeValue(ev.start, `${label}.start`);
      checkTimeValue(ev.duration, `${label}.duration`);
      const sc = ev.start_chars ?? 0;
      if (!Number.isInteger(sc) || sc < 0) dslSchemaErr(`${label}.start_chars 必须为非负整数`);
      const ec = ev.end_chars ?? null;
      if (ec !== null && (!Number.isInteger(ec) || ec < 0 || ec < sc)) dslSchemaErr(`${label}.end_chars 非法`);
      let hl = null;
      if (ev.highlight !== undefined && ev.highlight !== null) {
        const h = ev.highlight;
        if (!isPlainObj(h)) dslSchemaErr(`${label}.highlight 必须为对象`);
        for (const k of Object.keys(h)) if (!['from_char', 'to_char', 'color'].includes(k)) dslSchemaErr(`${label}.highlight 未知字段 ${k}`);
        const fc = h.from_char ?? 0;
        if (!Number.isInteger(fc) || fc < 0 || !Number.isInteger(h.to_char) || h.to_char <= 0 || h.to_char <= fc) dslSchemaErr(`${label}.highlight 区间非法（要求 to_char > from_char >= 0）`);
        hl = { from_char: fc, to_char: h.to_char, color: checkColor(h.color) };
      }
      Object.assign(out, { target: ev.target, text: ev.text, start: ev.start, duration: ev.duration, start_chars: sc, end_chars: ec, highlight: hl });
    }
    normalized.push(out);
  }
  return { meta, events: normalized };
}

function decimalStringOf(v: any, label: string): string {
  if (isPlainObj(v) && typeof v.seconds === 'string') return v.seconds.trim();
  if (typeof v === 'string') return v.trim();
  if (typeof v === 'number' && Number.isFinite(v)) return String(v);
  throw new DomainError('DSL_TIME_INVALID', `非法 DSL 时间值（${label}）：${JSON.stringify(v)}`, { source: 'external_dsl' });
}

function toSecondsUs(v: any, fieldLabel: string): number {
  const s = decimalStringOf(v, fieldLabel);
  try {
    return secondsToUs(s, { allowRound: false });
  } catch (e) {
    if (e instanceof DomainError && e.code === 'TIME_INVALID_DECIMAL') {
      throw new DomainError('DSL_TIME_INVALID', `DSL 字段 ${fieldLabel} 秒值无法解析：${s}`, { category: 'validation', source: 'external_dsl' });
    }
    throw e;
  }
}

function parseDecimalRat(sIn: string): Rat {
  const s = sIn.trim();
  const m = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(s) ?? /^([+-]?)\.(\d+)$/.exec(s);
  if (!m) throw new DomainError('DSL_TIME_INVALID', `非法十进制时间字符串：${sIn}`, { source: 'external_dsl' });
  const sign = m[1] === '-' ? -1n : 1n;
  if (m[3] !== undefined) {
    const digits = BigInt((m[2] || '0') + m[3]);
    const scale = 10n ** BigInt(m[3].length);
    return rat(digits * sign, scale);
  }
  return rat(BigInt((m[2] || '0')) * sign, 1n);
}

function alignSecondsToFrameFloor(s: string, fpsNum: number, fpsDen: number): number {
  const r = parseDecimalRat(s);
  const frames = rat(r.n * BigInt(fpsNum), r.d * BigInt(fpsDen));
  const n = ratFloor(frames);
  const num = Number(n);
  if (!Number.isSafeInteger(num)) throw new DomainError('TIME_INTEGER_OVERFLOW', '帧号超出安全整数范围', { category: 'time', source: 'external_dsl' });
  return num;
}

function toFrameIndex(v: any, fpsNum: number, fpsDen: number, fieldLabel: string): number {
  if (isFramePoint(v)) return Number(v.frames);
  const s = decimalStringOf(v, fieldLabel);
  try {
    secondsToUs(s, { allowRound: false });
  } catch (e) {
    if (e instanceof DomainError && e.code === 'TIME_PRECISION_OVERFLOW') {
      throw new DomainError('DSL_TIME_INVALID', `DSL 字段 ${fieldLabel} 秒值 ${s} 精度超过 6 位小数`, { source: 'external_dsl' });
    }
    throw e;
  }
  return alignSecondsToFrameFloor(s, fpsNum, fpsDen);
}

interface BuiltSpanAnchor {
  span: TimeSpan;
  anchor: { anchor_mode: 'absolute' | 'audio_relative'; audio_clip_instance_id: string | null; offset_us: number };
}

function buildSpanAndAnchor(start: any, duration: any, alignTo: string, anchorSpec: { mode: string; clip_id: string | null }, fpsNum: number, fpsDen: number, label: string): BuiltSpanAnchor {
  const useFrame = alignTo === 'frame' || isFramePoint(start) || isFramePoint(duration);
  if (anchorSpec.mode === 'audio_relative') {
    const clipId = String(anchorSpec.clip_id);
    let offsetUs: number;
    if (isFramePoint(start)) {
      // start_frame * fps_den * 1_000_000 / fps_num 必须整除
      const num = BigInt(start.frames) * BigInt(fpsDen) * 1_000_000n;
      const den = BigInt(fpsNum);
      if (num % den !== 0n) {
        throw new DomainError('TIME_PRECISION_OVERFLOW', `${label} 音频相对锚点帧偏移在 ${fpsNum}/${fpsDen} fps 下非整微秒`, { category: 'time', source: 'external_dsl' });
      }
      offsetUs = Number(num / den);
    } else {
      offsetUs = toSecondsUs(start, `${label}.start(audio_relative offset)`);
    }
    if (useFrame) {
      const durFrames = isFramePoint(duration) ? Number(duration.frames) : alignSecondsToFrameFloor(decimalStringOf(duration, `${label}.duration`), fpsNum, fpsDen);
      if (durFrames <= 0) throw new DomainError('INVALID_TIME_SPAN', `${label} 时长必须大于 0`, { source: 'external_dsl' });
      return {
        span: { mode: 'frame', start_frame: 0, duration_frames: durFrames },
        anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: clipId, offset_us: offsetUs },
      };
    }
    const durUs = toSecondsUs(duration, `${label}.duration`);
    if (durUs <= 0) throw new DomainError('INVALID_TIME_SPAN', `${label} 时长必须大于 0`, { source: 'external_dsl' });
    return {
      span: { mode: 'microsecond', start_us: 0, duration_us: durUs },
      anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: clipId, offset_us: offsetUs },
    };
  }

  if (useFrame) {
    const stF = toFrameIndex(start, fpsNum, fpsDen, `${label}.start`);
    const duF = isFramePoint(duration) ? Number(duration.frames) : alignSecondsToFrameFloor(decimalStringOf(duration, `${label}.duration`), fpsNum, fpsDen);
    if (duF <= 0) throw new DomainError('INVALID_TIME_SPAN', `${label} 时长必须大于 0（帧）`, { source: 'external_dsl' });
    return {
      span: { mode: 'frame', start_frame: stF, duration_frames: duF },
      anchor: { anchor_mode: 'absolute', audio_clip_instance_id: null, offset_us: 0 },
    };
  }
  const stUs = toSecondsUs(start, `${label}.start`);
  const duUs = toSecondsUs(duration, `${label}.duration`);
  if (duUs <= 0) throw new DomainError('INVALID_TIME_SPAN', `${label} 时长必须大于 0`, { source: 'external_dsl' });
  return {
    span: { mode: 'microsecond', start_us: stUs, duration_us: duUs },
    anchor: { anchor_mode: 'absolute', audio_clip_instance_id: null, offset_us: 0 },
  };
}

function fmtNum(v: number | null | undefined): string {
  if (v === null || v === undefined) return 'null';
  if (Number.isInteger(v)) return String(v);
  return String(v);
}

function fmtColor(c: { r: number; g: number; b: number; a: number }): string {
  return [c.r, c.g, c.b, c.a].map((x) => x.toFixed(4)).join(',');
}

function paramSeedStr(params: any, kind: string): string {
  if (kind === 'transform') {
    return ['target_x', 'target_y', 'target_scale_x', 'target_scale_y', 'target_rotation', 'target_opacity']
      .map((k) => `${k}=${fmtNum(params[k])}`).join(';');
  }
  if (kind === 'expression') return `expression=${params.expression}`;
  if (kind === 'camera_pan' || kind === 'camera_zoom' || kind === 'camera_shake') {
    return [
      `kind=${kind}`,
      `target_x=${fmtNum(params.target_x)}`,
      `target_y=${fmtNum(params.target_y)}`,
      `target_zoom=${fmtNum(params.target_zoom)}`,
      `seed=${params.seed === null || params.seed === undefined ? 'null' : String(params.seed)}`,
    ].join(';');
  }
  if (kind === 'lip_sync') return `viseme=${params.viseme}`;
  if (kind === 'typewriter') return `start_chars=${params.start_chars};end_chars=${params.end_chars === null ? 'null' : String(params.end_chars)}`;
  if (kind === 'subtitle_highlight') return `from_char=${params.from_char};to_char=${params.to_char};color=${fmtColor(params.color)}`;
  throw new DomainError('DSL_SCHEMA_INVALID', `未知参数类型：${kind}`, { source: 'external_dsl' });
}

function sha256HexStr(input: string): string {
  const bytes = sha256Bytes(input);
  let out = '';
  for (let i = 0; i < bytes.length; i++) out += bytes[i].toString(16).padStart(2, '0');
  return out;
}

function makeEvent(index: number, eventKind: string, target: string, channel: string, span: TimeSpan, anchor: BuiltSpanAnchor['anchor'], priority: number, allowOverlap: boolean, easing: string, params: any, paramKind: string): any {
  const trackId = TRACK_BY_CHANNEL[channel];
  const s0 = span.mode === 'microsecond' ? span.start_us! : span.start_frame!;
  const d0 = span.mode === 'microsecond' ? span.duration_us! : span.duration_frames!;
  const seedParts = [
    String(index), eventKind, target, trackId, channel,
    span.mode, String(s0), String(d0),
    anchor.anchor_mode, anchor.audio_clip_instance_id ?? '', String(anchor.offset_us),
    String(priority), allowOverlap ? '1' : '0', easing,
    paramSeedStr(params, paramKind),
  ];
  const id = 'evt_' + sha256HexStr(seedParts.join('|')).slice(0, 32);
  return {
    id, event_kind: eventKind, target_instance_id: target, track_id: trackId, channel,
    span: { ...span }, anchor: { ...anchor }, priority, allow_overlap: allowOverlap, easing, params,
  };
}

function spanStartRat(span: TimeSpan, fpsNum: number, fpsDen: number): Rat {
  return spanStartUsExact(span, fpsNum, fpsDen);
}

function spanEndRat(span: TimeSpan, fpsNum: number, fpsDen: number): Rat {
  return spanEndUsExact(span, fpsNum, fpsDen);
}

function resolveBoundsRat(ev: any, fpsNum: number, fpsDen: number, audioMap: Record<string, number>): { s: Rat; e: Rat } {
  if (ev.anchor.anchor_mode === 'audio_relative') {
    const clip = ev.anchor.audio_clip_instance_id ?? '';
    if (!(clip in audioMap)) {
      throw new DomainError('AUDIO_ANCHOR_UNRESOLVED', `音频锚点 ${clip || '(空)'} 未提供当前绝对起点`, { category: 'conflict', source: 'external_dsl' });
    }
    const startInt = Number(audioMap[clip]) + Number(ev.anchor.offset_us);
    if (startInt < 0) throw new DomainError('AUDIO_ANCHOR_UNRESOLVED', '音频锚点解析后绝对起点为负', { category: 'conflict', source: 'external_dsl' });
    const dur = rat(spanEndRat(ev.span, fpsNum, fpsDen).n * spanStartRat(ev.span, fpsNum, fpsDen).d - spanStartRat(ev.span, fpsNum, fpsDen).n * spanEndRat(ev.span, fpsNum, fpsDen).d, spanStartRat(ev.span, fpsNum, fpsDen).d * spanEndRat(ev.span, fpsNum, fpsDen).d);
    const s = rat(BigInt(startInt), 1n);
    const e = rat(s.n * dur.d + dur.n * s.d, s.d * dur.d);
    if (dur.n <= 0n || e.n <= s.n * e.d) throw new DomainError('INVALID_TIME_SPAN', '音频锚点解析后时长非正', { source: 'external_dsl' });
    return { s, e };
  }
  return { s: spanStartRat(ev.span, fpsNum, fpsDen), e: spanEndRat(ev.span, fpsNum, fpsDen) };
}

export function validateCompiledDslEvents(nodes: DslNodeDescriptor[], events: any[], fpsNum: number, fpsDen: number, audioMap: Record<string, number> = {}): { soft_overlaps: Array<Record<string, any>> } {
  const kindById = new Map(nodes.map((n) => [n.node_id, n.node_kind]));
  for (const ev of events) {
    const tid = ev.target_instance_id;
    if (ev.event_kind === 'motion' && !kindById.has(tid)) {
      throw new DomainError('TIMELINE_TARGET_NOT_FOUND', `motion 事件目标节点不存在：${tid}`, { source: 'external_dsl' });
    }
    if ((ev.event_kind === 'expression' || ev.event_kind === 'lip_sync') && !kindById.has(tid)) {
      throw new DomainError('TIMELINE_TARGET_NOT_FOUND', `事件目标角色实例不存在：${tid}`, { source: 'external_dsl' });
    }
    if ((ev.event_kind === 'expression' || ev.event_kind === 'lip_sync') && kindById.get(tid) !== 'character_instance') {
      throw new DomainError('TIMELINE_TARGET_TYPE_MISMATCH', `目标必须是角色实例：${tid}`, { source: 'external_dsl' });
    }
    if (ev.event_kind === 'text' && !kindById.has(tid)) {
      throw new DomainError('TIMELINE_TARGET_NOT_FOUND', `文字事件目标节点不存在：${tid}`, { source: 'external_dsl' });
    }
    if (ev.event_kind === 'text' && kindById.get(tid) !== 'text') {
      throw new DomainError('TIMELINE_TARGET_TYPE_MISMATCH', `text 事件目标必须是文字节点：${tid}`, { source: 'external_dsl' });
    }
    if (ev.event_kind === 'camera' && tid !== CAMERA_TARGET) {
      throw new DomainError('TIMELINE_TARGET_TYPE_MISMATCH', `camera 目标必须为 ${CAMERA_TARGET}`, { source: 'external_dsl' });
    }
  }

  const prepared = events.map((ev) => {
    const { s, e } = resolveBoundsRat(ev, fpsNum, fpsDen, audioMap);
    const sTickRat = rat(s.n * BigInt(fpsNum), s.d);
    const eTickRat = rat(e.n * BigInt(fpsNum), e.d);
    return { ev, s, e, sTick: sTickRat.n / sTickRat.d, eTick: eTickRat.n / eTickRat.d };
  });
  const groups = new Map<string, typeof prepared>();
  for (const it of prepared) {
    const key = `${it.ev.target_instance_id}\u0000${it.ev.channel}`;
    const arr = groups.get(key) ?? [];
    arr.push(it);
    groups.set(key, arr);
  }
  const overlaps: Array<Record<string, any>> = [];
  for (const group of groups.values()) {
    const sorted = [...group].sort((a, b) => (a.ev.id < b.ev.id ? -1 : a.ev.id > b.ev.id ? 1 : 0));
    for (let i = 0; i < sorted.length; i++) {
      for (let j = i + 1; j < sorted.length; j++) {
        const a = sorted[i];
        const b = sorted[j];
        const st = a.sTick >= b.sTick ? a.sTick : b.sTick;
        const en = a.eTick <= b.eTick ? a.eTick : b.eTick;
        if (st >= en) continue;
        overlaps.push({
          target_instance_id: a.ev.target_instance_id,
          channel: a.ev.channel,
          event_a_id: a.ev.id,
          event_b_id: b.ev.id,
          overlap_start_us: { numerator: Number(st), denominator: fpsNum },
          overlap_end_us: { numerator: Number(en), denominator: fpsNum },
          warning_only: Boolean(a.ev.allow_overlap && b.ev.allow_overlap),
        });
      }
    }
  }
  overlaps.sort((a, b) => {
    const ka = [a.target_instance_id, a.channel, a.event_a_id, a.event_b_id].join('\u0000');
    const kb = [b.target_instance_id, b.channel, b.event_a_id, b.event_b_id].join('\u0000');
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  const hard = overlaps.filter((o) => !o.warning_only);
  if (hard.length > 0) {
    throw new DomainError('TIMELINE_OVERLAP_CONFLICT', `时间轴存在 ${hard.length} 组同目标同通道硬重叠冲突`, { category: 'conflict', source: 'external_dsl' });
  }
  // RationalValue 需最简分数
  function reduceFrac(num: number, den: number): { numerator: number; denominator: number } {
    let a = Math.abs(num);
    let b = den;
    while (b !== 0) { const t = a % b; a = b; b = t; }
    const g = a === 0 ? 1 : a;
    return { numerator: num / g, denominator: den / g };
  }
  for (const o of overlaps) {
    o.overlap_start_us = reduceFrac(o.overlap_start_us.numerator, o.overlap_start_us.denominator);
    o.overlap_end_us = reduceFrac(o.overlap_end_us.numerator, o.overlap_end_us.denominator);
  }
  return { soft_overlaps: overlaps.filter((o) => o.warning_only) };
}

export function compileExternalDsl(
  rawDsl: any,
  opts: { nodes: DslNodeDescriptor[]; fps_num: number; fps_den: number; audio_anchor_starts_us?: Record<string, number>; duration_us?: number | null },
): DslCompileOutput {
  const doc = validateDoc(rawDsl);
  const fpsNum = opts.fps_num;
  const fpsDen = opts.fps_den;
  const audioMap = opts.audio_anchor_starts_us ?? {};
  let counter = 0;
  const events: any[] = [];
  const pushEvent = (ev: any) => {
    if (counter + 1 > MAX_EXPANDED_EVENTS) throw new DomainError('DSL_LIMIT_EXCEEDED', `DSL 展开后事件数超过上限 ${MAX_EXPANDED_EVENTS}`, { source: 'external_dsl' });
    events.push(ev);
    counter += 1;
  };

  for (const ev of doc.events) {
    if (ev.type === 'lip_sync') {
      if (ev.cues !== null) {
        for (const cue of ev.cues) {
          const { span, anchor } = buildSpanAndAnchor(cue.at, cue.duration ?? '0.12', cue.align_to ?? ev.align_to, ev.anchor, fpsNum, fpsDen, `lip_sync.cue`);
          const built = makeEvent(counter, 'lip_sync', ev.target, 'lip_sync', span, anchor, ev.priority, ev.allow_overlap, 'linear', { kind: 'lip_sync', viseme: cue.viseme }, 'lip_sync');
          pushEvent(built);
        }
      } else {
        const { span, anchor } = buildSpanAndAnchor(ev.start, ev.duration, ev.align_to, ev.anchor, fpsNum, fpsDen, 'lip_sync');
        pushEvent(makeEvent(counter, 'lip_sync', ev.target, 'lip_sync', span, anchor, ev.priority, ev.allow_overlap, 'linear', { kind: 'lip_sync', viseme: ev.viseme }, 'lip_sync'));
      }
      continue;
    }

    const { span, anchor } = buildSpanAndAnchor(ev.start, ev.duration, ev.align_to, ev.anchor, fpsNum, fpsDen, ev.type);
    if (ev.type === 'motion') {
      const params = {
        kind: 'transform', target_x: ev.target_x, target_y: ev.target_y,
        target_scale_x: ev.target_scale_x, target_scale_y: ev.target_scale_y,
        target_rotation: ev.target_rotation, target_opacity: ev.target_opacity,
      };
      pushEvent(makeEvent(counter, 'motion', ev.target, ev.channel, span, anchor, ev.priority, ev.allow_overlap, ev.easing, params, 'transform'));
    } else if (ev.type === 'expression') {
      pushEvent(makeEvent(counter, 'expression', ev.target, 'expression', span, anchor, ev.priority, ev.allow_overlap, ev.easing, { kind: 'expression', expression: ev.expression }, 'expression'));
    } else if (ev.type === 'camera') {
      const params = { kind: ev.kind, target_x: ev.target_x, target_y: ev.target_y, target_zoom: ev.target_zoom, seed: ev.seed };
      pushEvent(makeEvent(counter, 'camera', CAMERA_TARGET, 'camera', span, anchor, ev.priority, ev.allow_overlap, ev.easing, params, ev.kind));
    } else if (ev.type === 'subtitle') {
      pushEvent(makeEvent(counter, 'text', ev.target, 'typewriter', span, anchor, ev.priority, ev.allow_overlap, ev.easing, { kind: 'typewriter', start_chars: ev.start_chars, end_chars: ev.end_chars }, 'typewriter'));
      if (ev.highlight !== null) {
        pushEvent(makeEvent(counter, 'text', ev.target, 'highlight', span, anchor, ev.priority, ev.allow_overlap, ev.easing, { kind: 'subtitle_highlight', from_char: ev.highlight.from_char, to_char: ev.highlight.to_char, color: ev.highlight.color }, 'subtitle_highlight'));
      }
    }
  }

  const { soft_overlaps } = validateCompiledDslEvents(opts.nodes, events, fpsNum, fpsDen, audioMap);
  let maxEndNum = 0n;
  let maxEndDen = 1n;
  for (const e of events) {
    const { e: endR } = resolveBoundsRat(e, fpsNum, fpsDen, audioMap);
    if (endR.n * maxEndDen > maxEndNum * endR.d) { maxEndNum = endR.n; maxEndDen = endR.d; }
  }
  const autoDurUs = Number((maxEndNum + maxEndDen - 1n) / maxEndDen);
  const durationUs = opts.duration_us === undefined || opts.duration_us === null ? autoDurUs : Math.max(opts.duration_us, autoDurUs);
  const canon = [...events].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  return { events: canon, duration_us: durationUs, soft_overlaps };
}

export function compileExternalScriptToDsl(rawScript: any): { schema_version: '1.0'; meta: { title: string; source: string }; events: any[] } {
  if (!isPlainObj(rawScript)) dslSchemaErr('外部剧本根节点必须为对象');
  for (const k of Object.keys(rawScript)) if (!['schema_version', 'title', 'default_shot_duration', 'default_character_target', 'default_subtitle_target', 'shots'].includes(k)) dslSchemaErr(`外部剧本未知字段 ${k}`);
  if (!Array.isArray(rawScript.shots) || rawScript.shots.length < 1 || rawScript.shots.length > 500) dslSchemaErr('shots 必须为 1..500 长度数组');
  const defaultDur = rawScript.default_shot_duration ?? '2';
  const charDef = rawScript.default_character_target ?? null;
  const subDef = rawScript.default_subtitle_target ?? null;
  const title = String(rawScript.title ?? '');
  let cursorUs = 0n;
  const fpsNum = 24;
  const fpsDen = 1;
  const dslEvents: any[] = [];

  for (let i = 0; i < rawScript.shots.length; i++) {
    const shot = rawScript.shots[i];
    if (!isPlainObj(shot)) dslSchemaErr(`shots[${i}] 必须为对象`);
    for (const k of Object.keys(shot)) {
      if (!['shot_id', 'dialogue', 'start', 'duration', 'expression', 'character_target', 'subtitle_target', 'motion', 'camera', 'audio_clip_id'].includes(k)) dslSchemaErr(`shots[${i}] 未知字段 ${k}`);
    }
    if (shot.start !== undefined && shot.start !== null) {
      if (isFramePoint(shot.start)) {
        // 24fps 单帧非整微秒：保持精确分数游标不可直接以整数微秒表达
        throw new DomainError('TIME_PRECISION_OVERFLOW', `shots[${i}].start 使用 24fps 非整微秒帧游标，请显式用秒 start`, { category: 'time', source: 'external_dsl' });
      }
      cursorUs = BigInt(toSecondsUs(shot.start, `shots[${i}].start`));
    }
    const rawDur = shot.duration !== undefined && shot.duration !== null ? shot.duration : defaultDur;
    let shotLenUs: bigint;
    let durationDsl: any;
    if (isFramePoint(rawDur)) {
      const lenNum = BigInt(rawDur.frames) * BigInt(fpsDen) * 1_000_000n;
      if (lenNum % BigInt(fpsNum) !== 0n) {
        throw new DomainError('TIME_PRECISION_OVERFLOW', `shots[${i}] 帧时长在顺序游标累加中非整微秒，请改用秒 duration 或显式 start`, { category: 'time', source: 'external_dsl' });
      }
      shotLenUs = lenNum / BigInt(fpsNum);
      durationDsl = { frames: rawDur.frames };
    } else {
      shotLenUs = BigInt(toSecondsUs(rawDur, `shots[${i}].duration`));
      durationDsl = isPlainObj(rawDur) ? { ...rawDur } : rawDur;
    }
    const cleanStart = (() => {
      const us = cursorUs;
      const whole = us / 1_000_000n;
      const rem = (us % 1_000_000n).toString().padStart(6, '0').replace(/0+$/, '');
      return { seconds: rem.length ? `${whole}.${rem}` : `${whole}` };
    })();

    const anchor = shot.audio_clip_id ? { mode: 'audio_relative', clip_id: shot.audio_clip_id } : { mode: 'absolute' };
    const evStart = shot.audio_clip_id ? { seconds: '0' } : cleanStart;
    const charTarget = shot.character_target || charDef;
    const subTarget = shot.subtitle_target || subDef;
    const dialogue = shot.dialogue ?? '';
    if (dialogue && subTarget) dslEvents.push({ type: 'subtitle', target: subTarget, text: dialogue, start: evStart, duration: durationDsl, anchor });
    if (shot.expression && charTarget) dslEvents.push({ type: 'expression', target: charTarget, expression: shot.expression, start: evStart, duration: durationDsl, anchor });
    if (shot.motion && charTarget) {
      const m = shot.motion;
      dslEvents.push({
        type: 'motion', target: charTarget, channel: m.channel,
        target_x: m.target_x ?? null, target_y: m.target_y ?? null, target_scale_x: m.target_scale_x ?? null,
        target_scale_y: m.target_scale_y ?? null, target_rotation: m.target_rotation ?? null, target_opacity: m.target_opacity ?? null,
        start: evStart, duration: durationDsl, anchor,
      });
    }
    if (shot.camera) {
      const c = shot.camera;
      dslEvents.push({
        type: 'camera', kind: c.kind, target_x: c.target_x ?? null, target_y: c.target_y ?? null, target_zoom: c.target_zoom ?? null,
        seed: c.seed ?? null, start: evStart, duration: durationDsl, anchor, allow_overlap: true,
      });
    }
    if (shot.start === undefined || shot.start === null) cursorUs += shotLenUs;
  }
  return { schema_version: '1.0', meta: { title, source: 'external_script_importer' }, events: dslEvents };
}
