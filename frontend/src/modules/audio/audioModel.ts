/**
 * 阶段 5 音频与嘴型纯函数模型（无 DOM/React/数据库副作用，与后端 core/audio_inspect.py、audio_timeline.py 数值口径一致）。
 */

export const VISEME_VALUES = ['A', 'E', 'I', 'O', 'U', 'MBP', 'FV', 'REST'] as const;
export type VisemeValue = (typeof VISEME_VALUES)[number];

function gcdBig(a: bigint, b: bigint): bigint {
  let x = a < 0n ? -a : a;
  let y = b < 0n ? -b : b;
  while (y !== 0n) {
    const r = x % y;
    x = y;
    y = r;
  }
  return x === 0n ? 1n : x;
}

/** 由整数采样帧数与采样率精确派生微秒时长：BigInt 半向上取整 + 最简分数分子分母。 */
export function sampleCountDurationUsExact(sampleCount: number, sampleRate: number): { durationUs: number; num: number; den: number } {
  if (!Number.isInteger(sampleCount) || sampleCount <= 0 || !Number.isInteger(sampleRate) || sampleRate <= 0) {
    throw new Error(`sample_count 与 sample_rate 必须为正整数（当前 ${sampleCount}, ${sampleRate}）`);
  }
  const n = BigInt(sampleCount) * 1_000_000n;
  const d = BigInt(sampleRate);
  const g = gcdBig(n, d);
  const rn = n / g;
  const rd = d / g;
  const us = (rn * 2n + rd) / (2n * rd);
  return { durationUs: Number(us), num: Number(rn), den: Number(rd) };
}

/**
 * 从 Web Audio 解码后的各声道 Float32 PCM 计算分桶峰值：
 * 每帧先取各声道绝对值最大值，再在每个桶区间内取最大值并夹取到 [0, 1]；
 * 桶数不超过有效帧数时长度等于 bucketCount（单声道/多声道均适用）。
 */
export function computePeakBuckets(channels: Float32Array[], bucketCount: number): number[] {
  if (!Number.isInteger(bucketCount) || bucketCount <= 0) throw new Error('bucketCount 必须为正整数');
  if (channels.length === 0) return [];
  const frames = channels[0].length;
  for (const ch of channels) {
    if (ch.length !== frames) throw new Error('各声道长度不一致，无法计算统一分桶峰值');
  }
  if (frames === 0) return [];
  const nb = Math.min(bucketCount, frames);
  const peaks = new Array<number>(nb);
  for (let b = 0; b < nb; b++) {
    const f0 = Math.floor((b * frames) / nb);
    const f1 = Math.floor(((b + 1) * frames) / nb);
    let mx = 0;
    for (let f = f0; f < f1; f++) {
      for (let c = 0; c < channels.length; c++) {
        const v = Math.abs(channels[c][f]);
        if (v > mx) mx = v;
      }
    }
    peaks[b] = Math.min(1, mx);
  }
  return peaks;
}