import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import {
  detectChannelOverlaps,
  frameIndexFromUsExplicit,
  frameTimeUsExact,
  overlapIntervalUsExact,
  rat,
  ratToRationalValue,
  sampleIndexFromExactUsFraction,
  sampleIndexFromUsExplicit,
  sampleTimeUsExact,
  secondsToUs,
  spanEndUsExact,
  spanStartUsExact,
  spansOverlap,
} from '../timebase.ts';
import type { TimeSpan } from '../../types/core.ts';

const vectorPath = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'time_vectors.json');
const vectors = JSON.parse(fs.readFileSync(vectorPath, 'utf8'));

test('共享向量：秒字符串转整数微秒及显式舍入规则', () => {
  for (const c of vectors.seconds_to_us_cases) {
    if (c.expect_error) {
      assert.throws(
        () => secondsToUs(c.seconds, { allowRound: c.allow_round, roundingMode: c.rounding_mode }),
        (err: unknown) => {
          assert.equal((err as { code?: string }).code, c.expect_error, `${c.name} 错误码不符`);
          return true;
        },
        c.name,
      );
    } else {
      assert.equal(
        secondsToUs(c.seconds, { allowRound: c.allow_round, roundingMode: c.rounding_mode }),
        c.expected,
        c.name,
      );
    }
  }
});

test('共享向量：非整微秒默认拒绝，不静默截断', () => {
  assert.throws(() => secondsToUs('0.333333333333333333'), (e: unknown) => (e as { code: string }).code === 'TIME_PRECISION_OVERFLOW');
});

test('共享向量：帧精确时间（30000/1001 首帧 100100/3 µs）', () => {
  for (const c of vectors.frame_time_cases) {
    const actual = ratToRationalValue(frameTimeUsExact(c.frame_index, c.fps_num, c.fps_den));
    assert.deepEqual(actual, c.expected_us, `fps=${c.fps_num}/${c.fps_den} frame=${c.frame_index}`);
  }
});

test('共享向量：采样精确时间、显式反算取整与无损往返', () => {
  for (const c of vectors.sample_time_cases) {
    assert.deepEqual(ratToRationalValue(sampleTimeUsExact(c.sample_index, c.sample_rate)), c.expected_us);
  }
  for (const c of vectors.explicit_sample_round_cases) {
    assert.equal(sampleIndexFromUsExplicit(c.t_us, c.sample_rate, c.mode), c.expected);
  }
  for (const c of vectors.explicit_frame_round_cases) {
    assert.equal(frameIndexFromUsExplicit(c.t_us, c.fps_num, c.fps_den, c.mode), c.expected);
  }
  for (const c of vectors.sample_roundtrip_cases) {
    const exactUs = sampleTimeUsExact(c.sample_index, c.sample_rate);
    const back = sampleIndexFromExactUsFraction(exactUs, c.sample_rate);
    assert.equal(back.d, 1n);
    assert.equal(Number(back.n), c.sample_index, `sample_rate=${c.sample_rate} sample=${c.sample_index} 往返不精确`);
  }
});

test('共享向量：混合 frame/microsecond 区间半开重叠且不修改原 span', () => {
  for (const c of vectors.span_overlap_cases) {
    const spanA = JSON.parse(JSON.stringify(c.span_a)) as TimeSpan;
    const spanB = JSON.parse(JSON.stringify(c.span_b)) as TimeSpan;
    const snapshotA = JSON.stringify(spanA);
    const snapshotB = JSON.stringify(spanB);
    assert.equal(spansOverlap(spanA, spanB, c.fps_num, c.fps_den), c.expected_overlap, c.name);
    const interval = overlapIntervalUsExact(spanA, spanB, c.fps_num, c.fps_den);
    if (c.expected_interval === null) {
      assert.equal(interval, null, c.name);
    } else {
      assert.ok(interval);
      assert.deepEqual(ratToRationalValue(interval.start), c.expected_interval.start_us);
      assert.deepEqual(ratToRationalValue(interval.end), c.expected_interval.end_us);
    }
    assert.equal(JSON.stringify(spanA), snapshotA, 'span_a 被就地修改');
    assert.equal(JSON.stringify(spanB), snapshotB, 'span_b 被就地修改');
  }
});

test('共享向量：通道重叠冲突按 target/channel 判定并确定性排序', () => {
  for (const g of vectors.overlap_group_cases) {
    const actual = detectChannelOverlaps(g.items, g.fps_num, g.fps_den);
    assert.deepEqual(actual, g.expected_conflicts, g.name);
  }
});

test('补充精确分数函数验证：NTSC 第 1 帧首尾精确为 100100/3 与 200200/3 µs', () => {
  const span: TimeSpan = { mode: 'frame', start_frame: 1, duration_frames: 1 };
  const start = spanStartUsExact(span, 30000, 1001);
  const end = spanEndUsExact(span, 30000, 1001);
  assert.deepEqual(ratToRationalValue(start), { numerator: 100100, denominator: 3 });
  assert.deepEqual(ratToRationalValue(end), { numerator: 200200, denominator: 3 });
  assert.equal(rat(1n, 3n).d, 3n);
});
