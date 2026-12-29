/**
 * 阶段 5 前端 computePeakBuckets 与 AudioBufferLruCache 性能基准（Node + esbuild，纯 CPU）。
 * 用法：node scripts/benchmark_stage5_peaks.mjs  （stdout 输出 JSON 行）
 */
import { build } from '../frontend/node_modules/esbuild/lib/main.js';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { performance } from 'node:perf_hooks';

const here = dirname(fileURLToPath(import.meta.url));
const frontendDir = resolve(here, '..', 'frontend');
const tmpDir = mkdtempSync(join(tmpdir(), 'dvds_s5_peak_bench_'));
const outFile = join(tmpDir, 'audioModel.bundle.mjs');

try {
  await build({
    entryPoints: [resolve(frontendDir, 'src/modules/audio/audioModel.ts')],
    bundle: true,
    format: 'esm',
    platform: 'node',
    outfile: outFile,
    logLevel: 'silent',
  });
  const mod = await import(pathToFileURL(outFile).href);
  const { computePeakBuckets, AudioBufferLruCache } = mod;

  const measurePeaks = (framesPerChannel, bucketCount, iterations, warmup) => {
    const left = new Float32Array(framesPerChannel);
    const right = new Float32Array(framesPerChannel);
    for (let i = 0; i < framesPerChannel; i++) {
      left[i] = Math.sin(i * 0.013) * 0.85;
      right[i] = Math.cos(i * 0.017) * 0.9;
    }
    for (let i = 0; i < warmup; i++) computePeakBuckets([left, right], bucketCount);
    const times = [];
    for (let i = 0; i < iterations; i++) {
      const t0 = performance.now();
      const p = computePeakBuckets([left, right], bucketCount);
      times.push(performance.now() - t0);
      if (i === 0 && (p.length !== bucketCount || Math.max(...p) < 0.5)) {
        throw new Error('peak buckets sanity failed');
      }
    }
    const sorted = [...times].sort((a, b) => a - b);
    const meanMs = times.reduce((a, b) => a + b, 0) / times.length;
    const totalFloats = framesPerChannel * 2;
    return {
      frames_per_channel: framesPerChannel,
      total_interleaved_samples: totalFloats,
      bucket_count: bucketCount,
      iterations,
      warmup_iterations: warmup,
      mean_ms: Number(meanMs.toFixed(4)),
      p95_ms: Number(sorted[Math.ceil(0.95 * sorted.length) - 1].toFixed(4)),
      max_ms: Number(Math.max(...times).toFixed(4)),
      min_ms: Number(Math.min(...times).toFixed(4)),
      target_mean_lt_50ms: meanMs < 50,
      algorithm: 'O(N) 单次按桶连续扫描各声道一次（computePeakBuckets）',
    };
  };

  // 严格物理口径：60s × 48000Hz = 2,880,000 帧/声道（立体声 5,760,000 个采样值）
  const stereo60s48k = measurePeaks(2_880_000, 128, 50, 5);
  // 同时覆盖 J.3 括号字面口径 5,760,000 帧/声道 × 2 声道（11,520,000 个采样值）
  const literal5m76Frames = measurePeaks(5_760_000, 128, 30, 3);

  // LRU 缓存容量上限 ≤8 淘汰正确性实测
  const lru = new AudioBufferLruCache(8);
  for (let i = 0; i < 40; i++) lru.set(`buf_${i}`, { length: i });
  const lruResult = { capacity: lru.capacity, finalSize: lru.size, hasOldest0: lru.has('buf_0'), hasNewest39: lru.has('buf_39') };

  process.stdout.write(JSON.stringify({ ok: true, stereo_60s_48k_2880000_frames: stereo60s48k, literal_5760000_frames_x2: literal5m76Frames, lru_capacity_check: lruResult }) + '\n');
} finally {
  rmSync(tmpDir, { recursive: true, force: true });
}
