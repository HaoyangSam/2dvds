import test from 'node:test';
import assert from 'node:assert/strict';
import { HistoryScopeManager } from '../../../editor/scopeHistory.ts';
import { audioTrackScope, sceneTimelineScope, subtitleTrackScope, characterAssemblyScope } from '../../../editor/scopeHistory.ts';
import { AudioBufferLruCache, computePeakBuckets, sampleCountDurationUsExact } from '../audioModel.ts';
import {
  addAudioClipToDraft,
  audioTrackDraftEquals,
  draftFromAudioTrackView,
  findAudioClipOverlapsLocal,
  patchAudioClipInDraft,
  removeAudioClipFromDraft,
  validateAudioDraftClient,
  type AudioClipDraft,
} from '../audioTrackDraftModel.ts';

function clip(partial: Partial<AudioClipDraft> & { clip_instance_id: string }): AudioClipDraft {
  return {
    asset_id: 'asset_' + 'a'.repeat(32),
    asset_revision: 1,
    track_lane: 0,
    start_us: 0,
    source_offset_sample: 0,
    sample_rate: 48000,
    sample_count: 48000,
    volume: 1,
    muted: false,
    label: 'seg',
    ...partial,
  };
}

test('音频轨草稿增删改、序列化往返与 audio_track 作用域撤销重做只改本地状态', () => {
  const scope = audioTrackScope('scene_x');
  assert.equal(scope, 'audio_track:scene_x');
  const history = new HistoryScopeManager<ReturnType<typeof draftFromAudioTrackView>>();
  let committed = draftFromAudioTrackView({ clips: [] });
  let cur = committed;
  const c1 = clip({ clip_instance_id: 'acl_' + '1'.repeat(32), track_lane: 0, start_us: 0 });
  const c2 = clip({ clip_instance_id: 'acl_' + '2'.repeat(32), track_lane: 1, start_us: 0 });
  cur = addAudioClipToDraft(cur, c1);
  cur = addAudioClipToDraft(cur, c2);
  assert.equal(cur.clips.length, 2);

  const beforeAddC3 = cur;
  const c3 = clip({ clip_instance_id: 'acl_' + '3'.repeat(32), track_lane: 2, start_us: 2_000_000, sample_count: 24000 });
  const withC3 = addAudioClipToDraft(cur, c3);
  history.record(scope, beforeAddC3, withC3, { label: '添加片段 C' });
  assert.deepEqual(history.undo(scope, withC3), { applied: true, state: beforeAddC3, label: '添加片段 C' });
  assert.deepEqual(history.redo(scope, beforeAddC3), { applied: true, state: withC3, label: '添加片段 C' });

  const patched = patchAudioClipInDraft(withC3, c3.clip_instance_id, (c) => ({ ...c, label: '副轨' }));
  assert.equal(patched.clips.find((c) => c.clip_instance_id === c3.clip_instance_id)?.label, '副轨');
  const removed = removeAudioClipFromDraft(patched, c2.clip_instance_id);
  assert.equal(removed.clips.length, 2);
  assert.equal(audioTrackDraftEquals(removed, removed), true);
  assert.equal(audioTrackDraftEquals(removed, withC3), false);
  assert.deepEqual(sampleCountDurationUsExact(24000, 48000), { num: 500000, den: 1, durationUs: 500000 });
});

test('音频轨重叠只在同 track_lane 半开区间判定，跨 lane 允许且边界相接不算重叠', () => {
  const a = clip({ clip_instance_id: 'acl_' + 'a'.repeat(32), track_lane: 0, start_us: 0, sample_count: 48000 }); // [0, 1s)
  const b = clip({ clip_instance_id: 'acl_' + 'b'.repeat(32), track_lane: 1, start_us: 0, sample_count: 48000 }); // 不同 lane 同区间
  const touching = clip({ clip_instance_id: 'acl_' + 'c'.repeat(32), track_lane: 0, start_us: 1_000_000, sample_count: 48000 }); // 起点=1s 边界相接
  assert.equal(findAudioClipOverlapsLocal([a, b, touching]).length, 0);
  const overlapSameLane = clip({ clip_instance_id: 'acl_' + 'd'.repeat(32), track_lane: 0, start_us: 500_000, sample_count: 24000 });
  const pairs = findAudioClipOverlapsLocal([a, b, touching, overlapSameLane]);
  assert.equal(pairs.length, 1);
  assert.ok(pairs.every((p) => p.trackLane === 0));
  const v = validateAudioDraftClient([a, overlapSameLane]);
  assert.equal(v.ok, false);
  if (!v.ok) {
    assert.equal(v.code, 'AUDIO_CLIP_OVERLAP_CONFLICT');
    assert.ok(v.clipIds.includes(a.clip_instance_id) && v.clipIds.includes(overlapSameLane.clip_instance_id));
  }
});

test('音频轨本地范围校验：lane 0..15、源采样越界与采样率不一致', () => {
  const base = clip({ clip_instance_id: 'acl_' + 'e'.repeat(32) });
  assert.equal(validateAudioDraftClient([{ ...base, track_lane: 16 }]).ok, false);
  assert.equal(validateAudioDraftClient([{ ...base, track_lane: 15 }]).ok, true);
  const metaKey = `${base.asset_id}:${base.asset_revision}`;
  const meta = { [metaKey]: { total_samples: 100000, sample_rate: 48000 } };
  assert.equal(validateAudioDraftClient([base], meta).ok, true);
  const badRange = validateAudioDraftClient([{ ...base, source_offset_sample: 90000 }], meta);
  assert.equal(badRange.ok, false);
  if (!badRange.ok) assert.equal(badRange.code, 'AUDIO_CLIP_RANGE_INVALID');
  const badRate = validateAudioDraftClient([{ ...base, sample_rate: 44100 }], meta);
  assert.equal(badRate.ok, false);
});

test('AudioBufferLruCache 默认容量上限 ≤8，超出淘汰最久未使用项且命中会刷新热度', () => {
  const cache = new AudioBufferLruCache<number>();
  assert.equal(cache.capacity, 8);
  for (let i = 0; i < 10; i++) cache.set(`k${i}`, i);
  assert.equal(cache.size, 8);
  assert.equal(cache.has('k0'), false);
  assert.equal(cache.has('k1'), false);
  assert.equal(cache.has('k2'), true);
  assert.equal(cache.has('k3'), true);
  assert.equal(cache.get('k3'), 3); // touch k3，使 k2 成为最久未使用项
  cache.set('k10', 10);
  assert.equal(cache.has('k2'), false); // k2 最久未用被淘汰
  assert.equal(cache.has('k3'), true);
  assert.equal(cache.size, 8);
});

test('computePeakBuckets 60s 48kHz 立体声性能 <50ms、非静音峰值 >0.5、静音全 0', () => {
  const frames = 2_880_000; // 60s * 48kHz = 2,880,000 帧/声道（立体声共 5,760,000 个采样值）
  const left = new Float32Array(frames);
  const right = new Float32Array(frames);
  for (let i = 0; i < frames; i++) {
    left[i] = Math.sin(i * 0.01) * 0.85;
    right[i] = Math.cos(i * 0.01) * 0.85;
  }
  const t0 = performance.now();
  const peaks = computePeakBuckets([left, right], 200);
  const elapsedMs = performance.now() - t0;
  assert.equal(peaks.length, 200);
  assert.ok(elapsedMs < 50, `60s 立体声峰值分桶耗时 ${elapsedMs.toFixed(2)}ms 应 <50ms`);
  const nonZero = peaks.filter((v) => v > 0.5).length;
  assert.ok(nonZero > 0.5 * peaks.length, '非静音信号 >0.5 峰值桶比例应 >50%');

  const silent = computePeakBuckets([new Float32Array(96000), new Float32Array(96000)], 64);
  assert.ok(silent.every((v) => v === 0));
});


test('D.6 audio_track 独立作用域清理不影响时间轴/字幕/角色装配撤销栈', () => {
  const mgr = new HistoryScopeManager<{ v: number }>();
  mgr.record(audioTrackScope('s1'), { v: 1 }, { v: 2 }, { label: 'audio' });
  mgr.record(sceneTimelineScope('s1'), { v: 10 }, { v: 11 }, { label: 'tl' });
  mgr.record(subtitleTrackScope('s1'), { v: 20 }, { v: 21 }, { label: 'sub' });
  mgr.record(characterAssemblyScope('c1'), { v: 30 }, { v: 31 }, { label: 'ch' });
  mgr.clearScope(audioTrackScope('s1'));
  assert.equal(mgr.canUndo(audioTrackScope('s1')), false);
  assert.equal(mgr.undo(sceneTimelineScope('s1'), { v: 11 }).applied, true);
  assert.equal(mgr.undo(subtitleTrackScope('s1'), { v: 21 }).applied, true);
  assert.equal(mgr.undo(characterAssemblyScope('c1'), { v: 31 }).applied, true);
});
