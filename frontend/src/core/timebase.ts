/**
 * 前端时间内核：使用 BigInt 分子/分母实现精确有理数运算，与后端 Fraction 严格对齐。
 * 帧对齐事件存整数帧号，普通事件存整数微秒，音频采样存整数 sample_index。
 */
import type {
  OverlapConflict,
  RationalValue,
  TimelineOverlapItem,
  TimeSpan,
} from '../types/core.ts';
import { DomainError } from './errors.ts';

export const US_PER_SECOND = 1_000_000n;
const PLAIN_DECIMAL_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/;

export interface Rat {
  readonly n: bigint;
  readonly d: bigint;
}

function gcdBigInt(a: bigint, b: bigint): bigint {
  let x = a < 0n ? -a : a;
  let y = b < 0n ? -b : b;
  while (y !== 0n) {
    const r = x % y;
    x = y;
    y = r;
  }
  return x === 0n ? 1n : x;
}

export function rat(n: bigint, d: bigint = 1n): Rat {
  if (d === 0n) throw new DomainError('TIME_DIVISION_BY_ZERO', '分数分母不能为 0', { category: 'time', source: 'timebase' });
  const sign = d < 0n ? -1n : 1n;
  const sn = n * sign;
  const sd = d < 0n ? -d : d;
  const g = gcdBigInt(sn, sd);
  return { n: sn / g, d: sd / g };
}

function ratCmp(a: Rat, b: Rat): number {
  const left = a.n * b.d;
  const right = b.n * a.d;
  return left < right ? -1 : left > right ? 1 : 0;
}

function floorDivBigInt(n: bigint, d: bigint): bigint {
  const q = n / d;
  const r = n % d;
  return r !== 0n && n < 0n ? q - 1n : q;
}

export function ratFloor(r: Rat): bigint {
  return floorDivBigInt(r.n, r.d);
}

export function ratCeil(r: Rat): bigint {
  return -floorDivBigInt(-r.n, r.d);
}

export function ratRoundHalfEven(r: Rat): bigint {
  const sign = r.n < 0n ? -1n : 1n;
  const absN = r.n < 0n ? -r.n : r.n;
  const q = absN / r.d;
  const rem = absN % r.d;
  const twice = 2n * rem;
  let rounded: bigint;
  if (twice < r.d) rounded = q;
  else if (twice > r.d) rounded = q + 1n;
  else rounded = q % 2n === 0n ? q : q + 1n;
  return sign * rounded;
}

export type RoundMode = 'floor' | 'ceil' | 'half_even';

export function ratRoundExplicit(r: Rat, mode: RoundMode): number {
  let result: bigint;
  if (mode === 'floor') result = ratFloor(r);
  else if (mode === 'ceil') result = ratCeil(r);
  else if (mode === 'half_even') result = ratRoundHalfEven(r);
  else throw new DomainError('TIME_ROUND_MODE_INVALID', `未知舍入模式：${String(mode)}`, { category: 'time', source: 'timebase' });
  const num = Number(result);
  if (!Number.isSafeInteger(num)) {
    throw new DomainError('TIME_INTEGER_OVERFLOW', '结果超出 JavaScript 安全整数范围', { category: 'time', source: 'timebase' });
  }
  return num;
}

export function ratToRationalValue(r: Rat): RationalValue {
  const num = Number(r.n);
  const den = Number(r.d);
  if (!Number.isSafeInteger(num) || !Number.isSafeInteger(den)) {
    throw new DomainError('TIME_INTEGER_OVERFLOW', '分数超出安全整数范围', { category: 'time', source: 'timebase' });
  }
  return { numerator: num, denominator: den };
}

function requireInt(value: number, label: string, minimum?: number): void {
  if (!Number.isInteger(value)) {
    throw new DomainError('TIME_TYPE_INVALID', `${label} 必须是整数`, { category: 'time', source: 'timebase' });
  }
  if (minimum !== undefined && value < minimum) {
    throw new DomainError('TIME_NEGATIVE', `${label} 不能小于 ${minimum}（当前 ${value}）`, { category: 'time', source: 'timebase' });
  }
}

function validateRate(num: number, den: number): void {
  requireInt(num, 'fps_num', 1);
  requireInt(den, 'fps_den', 1);
}

export function secondsToUs(
  seconds: string,
  options: { allowRound?: boolean; roundingMode?: 'half_even' | 'half_up' | 'floor' | 'ceil' } = {},
): number {
  if (typeof seconds !== 'string') {
    throw new DomainError('TIME_TYPE_INVALID', '秒数值必须以十进制字符串传入', { category: 'time', source: 'timebase' });
  }
  const text = seconds.trim();
  if (!PLAIN_DECIMAL_RE.test(text)) {
    throw new DomainError('TIME_INVALID_DECIMAL', `秒数值不是合法普通十进制字符串：${seconds}`, { category: 'time', source: 'timebase' });
  }
  const negative = text.startsWith('-');
  const unsigned = text.replace(/^[+-]/, '');
  const parts = unsigned.split('.');
  const intPart = parts[0] || '0';
  const fracPart = parts[1] ?? '';
  const fracScale = 10n ** BigInt(fracPart.length);
  const wholeDigits = BigInt(intPart + fracPart);
  const sign = negative ? -1n : 1n;
  const usNum = wholeDigits * US_PER_SECOND * sign;
  const exactUs = rat(usNum, fracScale);
  if (exactUs.n < 0n) {
    throw new DomainError('TIME_NEGATIVE', '时间位置不能为负数', { category: 'time', source: 'timebase' });
  }
  if (exactUs.n % exactUs.d === 0n) return Number(exactUs.n / exactUs.d);

  if (!(options.allowRound ?? false)) {
    throw new DomainError('TIME_PRECISION_OVERFLOW', `时间 ${seconds} 秒超出整数微秒精度（最多 6 位小数秒）`, { category: 'time', source: 'timebase' });
  }
  const mode = options.roundingMode ?? 'half_even';
  if (mode === 'half_up') {
    // 输入已保证非负：half_up 对非负数等价于 half_even 的非平分歧结果向上
    const q = exactUs.n / exactUs.d;
    const r = exactUs.n % exactUs.d;
    const rounded = 2n * r >= exactUs.d ? q + 1n : q;
    return Number(rounded);
  }
  return ratRoundExplicit(exactUs, mode as RoundMode);
}

export function usToSecondsString(tUs: number): string {
  requireInt(tUs, 't_us', 0);
  const whole = Math.trunc(tUs / 1_000_000);
  const frac = tUs % 1_000_000;
  if (frac === 0) return `${whole}`;
  const fracStr = String(frac).padStart(6, '0').replace(/0+$/, '');
  return `${whole}.${fracStr}`;
}

export function frameTimeUsExact(frameIndex: number, fpsNum: number, fpsDen: number): Rat {
  requireInt(frameIndex, 'frame_index', 0);
  validateRate(fpsNum, fpsDen);
  return rat(BigInt(frameIndex) * BigInt(fpsDen) * US_PER_SECOND, BigInt(fpsNum));
}

export function sampleTimeUsExact(sampleIndex: number, sampleRate: number): Rat {
  requireInt(sampleIndex, 'sample_index', 0);
  requireInt(sampleRate, 'sample_rate', 1);
  return rat(BigInt(sampleIndex) * US_PER_SECOND, BigInt(sampleRate));
}

export function usToSampleFractionExact(tUs: number, sampleRate: number): Rat {
  requireInt(tUs, 't_us', 0);
  requireInt(sampleRate, 'sample_rate', 1);
  return rat(BigInt(tUs) * BigInt(sampleRate), US_PER_SECOND);
}

export function sampleIndexFromExactUsFraction(tUsExact: Rat, sampleRate: number): Rat {
  requireInt(sampleRate, 'sample_rate', 1);
  return rat(tUsExact.n * BigInt(sampleRate), tUsExact.d * US_PER_SECOND);
}

export function sampleIndexFromUsExplicit(
  tUs: number,
  sampleRate: number,
  mode: RoundMode = 'floor',
): number {
  return ratRoundExplicit(usToSampleFractionExact(tUs, sampleRate), mode);
}

export function frameIndexFromUsExplicit(
  tUs: number,
  fpsNum: number,
  fpsDen: number,
  mode: RoundMode = 'floor',
): number {
  requireInt(tUs, 't_us', 0);
  validateRate(fpsNum, fpsDen);
  return ratRoundExplicit(rat(BigInt(tUs) * BigInt(fpsNum), US_PER_SECOND * BigInt(fpsDen)), mode);
}

export function frameIndexAtTimeUs(tUs: number, fpsNum: number, fpsDen: number): number {
  return frameIndexFromUsExplicit(tUs, fpsNum, fpsDen, 'floor');
}

export function spanStartUsExact(span: TimeSpan, fpsNum: number, fpsDen: number): Rat {
  validateRate(fpsNum, fpsDen);
  if (span.mode === 'microsecond') return rat(BigInt(span.start_us));
  return frameTimeUsExact(span.start_frame, fpsNum, fpsDen);
}

export function spanEndUsExact(span: TimeSpan, fpsNum: number, fpsDen: number): Rat {
  validateRate(fpsNum, fpsDen);
  if (span.mode === 'microsecond') return rat(BigInt(span.start_us + span.duration_us));
  return frameTimeUsExact(span.start_frame + span.duration_frames, fpsNum, fpsDen);
}

export function overlapIntervalUsExact(
  a: TimeSpan,
  b: TimeSpan,
  fpsNum: number,
  fpsDen: number,
): { start: Rat; end: Rat } | null {
  const aStart = spanStartUsExact(a, fpsNum, fpsDen);
  const aEnd = spanEndUsExact(a, fpsNum, fpsDen);
  const bStart = spanStartUsExact(b, fpsNum, fpsDen);
  const bEnd = spanEndUsExact(b, fpsNum, fpsDen);
  const start = ratCmp(aStart, bStart) >= 0 ? aStart : bStart;
  const end = ratCmp(aEnd, bEnd) <= 0 ? aEnd : bEnd;
  if (ratCmp(start, end) < 0) return { start, end };
  return null;
}

export function spansOverlap(a: TimeSpan, b: TimeSpan, fpsNum: number, fpsDen: number): boolean {
  return overlapIntervalUsExact(a, b, fpsNum, fpsDen) !== null;
}

function cmpStr(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

export function detectChannelOverlaps(
  items: TimelineOverlapItem[],
  fpsNum: number,
  fpsDen: number,
): OverlapConflict[] {
  validateRate(fpsNum, fpsDen);
  const groups = new Map<string, TimelineOverlapItem[]>();
  for (const item of items) {
    const key = `${item.target_instance_id}\u001f${item.channel}`;
    const list = groups.get(key) ?? [];
    list.push(item);
    groups.set(key, list);
  }
  // 与 Python 一致：使用 1/fpsNum 微秒的 BigInt 整数精确刻度做内层比较
  const frameTickFactor = BigInt(fpsDen) * US_PER_SECOND;
  const fpsNumBig = BigInt(fpsNum);
  const conflicts: OverlapConflict[] = [];
  for (const group of groups.values()) {
    const prepared = group.map((it) => {
      const sTick = it.span.mode === 'microsecond' ? BigInt(it.span.start_us) * fpsNumBig : BigInt(it.span.start_frame) * frameTickFactor;
      const eTick = it.span.mode === 'microsecond' ? BigInt(it.span.start_us + it.span.duration_us) * fpsNumBig : BigInt(it.span.start_frame + it.span.duration_frames) * frameTickFactor;
      return { item: it, sTick, eTick };
    });
    prepared.sort((a, b) => cmpStr(a.item.event_id, b.item.event_id));
    for (let i = 0; i < prepared.length; i += 1) {
      const first = prepared[i];
      for (let j = i + 1; j < prepared.length; j += 1) {
        const second = prepared[j];
        const startTick = first.sTick >= second.sTick ? first.sTick : second.sTick;
        const endTick = first.eTick <= second.eTick ? first.eTick : second.eTick;
        if (startTick >= endTick) continue;
        conflicts.push({
          target_instance_id: first.item.target_instance_id,
          channel: first.item.channel,
          event_a_id: first.item.event_id,
          event_b_id: second.item.event_id,
          overlap_start_us: ratToRationalValue(rat(startTick, fpsNumBig)),
          overlap_end_us: ratToRationalValue(rat(endTick, fpsNumBig)),
          warning_only: first.item.allow_overlap && second.item.allow_overlap,
        });
      }
    }
  }
  conflicts.sort((a, b) => {
    const t = cmpStr(a.target_instance_id, b.target_instance_id);
    if (t !== 0) return t;
    const c = cmpStr(a.channel, b.channel);
    if (c !== 0) return c;
    const ea = cmpStr(a.event_a_id, b.event_a_id);
    return ea !== 0 ? ea : cmpStr(a.event_b_id, b.event_b_id);
  });
  return conflicts;
}
