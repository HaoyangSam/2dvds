import assert from 'node:assert/strict';
import test from 'node:test';

import {
  computeEncoderProgressView,
  computeMasterFrameTimeUs,
  computeShotGlobalRanges,
  computeTotalFramesFps,
  formatDurationUs,
  locateGlobalTimeUs,
  summarizePreflightIssues,
} from '../videoExportModel.ts';

test('computeTotalFramesFps 与 BigInt 精确向上取整及 30000/1001 分数帧率', () => {
  assert.equal(computeTotalFramesFps(3_500_000, 30, 1), 105);
  assert.equal(computeTotalFramesFps(1_000_000, 30000, 1001), 30);
  assert.equal(computeTotalFramesFps(1_000_000, 24, 1), 24);
  assert.equal(computeTotalFramesFps(0, 30, 1), 0);
  assert.equal(computeTotalFramesFps(1, 30, 1), 1);
});

test('computeMasterFrameTimeUs half-up 精确取整无浮点漂移', () => {
  assert.equal(computeMasterFrameTimeUs(0, 30, 1), 0);
  assert.equal(computeMasterFrameTimeUs(30, 30, 1), 1_000_000);
  assert.equal(computeMasterFrameTimeUs(1, 30000, 1001), 33367);
  assert.equal(computeMasterFrameTimeUs(3, 30, 1), 100_000);
});

test('computeShotGlobalRanges 半开区间不重叠且帧数总和等于总帧数', () => {
  const res = computeShotGlobalRanges(
    [
      { shot_id: 'sh1', scene_id: 'sc_a', trim_start_us: 0, duration_us: 2_000_000 },
      { shot_id: 'sh2', scene_id: 'sc_b', trim_start_us: 100_000, duration_us: 1_500_000 },
    ],
    30,
    1,
  );
  assert.equal(res.totalDurationUs, 3_500_000);
  assert.equal(res.totalFrames, 105);
  assert.deepEqual(res.ranges.map((r) => [r.global_start_us, r.global_end_us]), [[0, 2_000_000], [2_000_000, 3_500_000]]);
  assert.equal(res.ranges.reduce((a, r) => a + r.frame_count, 0), 105);
  assert.equal(res.ranges[0].frame_count, 60);
});

test('locateGlobalTimeUs 把整片第 2 秒精确映射到第 2 镜头局部 0（含 trim 偏移）', () => {
  const res = computeShotGlobalRanges(
    [
      { shot_id: 'sh1', scene_id: 'sc_a', trim_start_us: 0, duration_us: 2_000_000 },
      { shot_id: 'sh2', scene_id: 'sc_b', trim_start_us: 200_000, duration_us: 1_500_000 },
    ],
    30,
    1,
  );
  const hit = locateGlobalTimeUs(2_000_000, res.ranges, 30, 1);
  assert.equal(hit.shotIndex, 1);
  assert.equal(hit.localTimeUs, 200_000);
  const endHit = locateGlobalTimeUs(3_500_000, res.ranges, 30, 1);
  assert.equal(endHit.shotIndex, 1);
  assert.equal(endHit.globalClampedUs, 3_499_999);
});

test('formatDurationUs 输出可读秒与精确微秒', () => {
  assert.equal(formatDurationUs(3_500_000), '3.5 秒 (3500000 μs)');
  assert.equal(formatDurationUs(1_000_000), '1 秒 (1000000 μs)');
});

test('computeEncoderProgressView 百分比、帧文本、终态与活动态判断', () => {
  const running = computeEncoderProgressView({ export_id: 'e1', status: 'running', encoded_frames: 30, total_frames: 120, selected_encoder: 'libx264', used_fallback: false });
  assert.equal(running.percent, 25);
  assert.equal(running.terminal, false);
  assert.equal(running.active, true);
  assert.ok(running.text.includes('已编码 30 / 120 帧'));

  const done = computeEncoderProgressView({ export_id: 'e2', status: 'succeeded', encoded_frames: 120, total_frames: 120, selected_encoder: 'libx264', used_fallback: false });
  assert.equal(done.percent, 100);
  assert.equal(done.terminal, true);
});

test('summarizePreflightIssues 汇总错误码与警告并保留 can_export 语义', () => {
  const s = summarizePreflightIssues({
    can_export: false,
    issues: [
      { code: 'EXPORT_DIR_FORBIDDEN', severity: 'error', message: '禁止目录' },
      { code: 'EXPORT_DIR_FORBIDDEN', severity: 'error', message: '重复目录' },
      { code: 'W_AUDIO_NONE', severity: 'warning', message: '无音频' },
    ],
  });
  assert.equal(s.canExport, false);
  assert.deepEqual(s.errorCodes, ['EXPORT_DIR_FORBIDDEN']);
  assert.deepEqual(s.warningCodes, ['W_AUDIO_NONE']);
  assert.ok(s.text.includes('EXPORT_DIR_FORBIDDEN'));
  const ok = summarizePreflightIssues({ can_export: true, issues: [] });
  assert.equal(ok.canExport, true);
});
