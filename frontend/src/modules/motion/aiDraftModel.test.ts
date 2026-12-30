import test from 'node:test';
import assert from 'node:assert/strict';
import { buildAiGenerationOrigin, mergeProposalIntoTimelineDraft, sha256HexBrowser } from './aiDraftModel.ts';
import type { SceneTimelineDraft } from './stage3DraftModel.ts';
import type { EvalTimelineEvent } from './sceneEvalModel.ts';
import type { SceneNode } from '../../api/types.ts';

function motionEv(id: string, target: string, channel: string, startUs: number, durUs = 500000, allowOverlap = false): EvalTimelineEvent {
  return {
    id, target_instance_id: target, track_id: 'trk', channel,
    span: { mode: 'microsecond', start_us: startUs, duration_us: durUs },
    priority: 0, allow_overlap: allowOverlap, easing: 'linear', event_kind: 'motion',
    anchor: { anchor_mode: 'absolute', audio_clip_instance_id: null, offset_us: 0 },
    params: { kind: 'transform', target_x: 10 },
  } as EvalTimelineEvent;
}

const nodes: SceneNode[] = [
  { node_id: 'nd_a', name: '主角', node_kind: 'character_instance' },
] as unknown as SceneNode[];

test('合并提案保持原草稿不可变并更新 duration_us', () => {
  const draft: SceneTimelineDraft = { duration_us: 1000000, events: [motionEv('evt_a', 'nd_a', 'position', 0, 500000)] };
  const before = structuredClone(draft);
  const res = mergeProposalIntoTimelineDraft(draft, [motionEv('evt_b', 'nd_a', 'position', 800000, 900000)], 24, 1, {}, draft.events, nodes);
  assert.equal(res.ok, true);
  assert.equal(res.nextDraft.events.length, 2);
  assert.equal(res.nextDraft.duration_us, 1700000);
  assert.deepEqual(draft, before);
  assert.deepEqual(res.addedEventIds, ['evt_b']);
});

test('合并拒绝与现有草稿重复的事件 ID', () => {
  const draft: SceneTimelineDraft = { duration_us: 1000000, events: [motionEv('evt_dup', 'nd_a', 'position', 0, 100000)] };
  const res = mergeProposalIntoTimelineDraft(draft, [motionEv('evt_dup', 'nd_a', 'position', 2000000, 100000)], 24, 1, {}, draft.events, nodes);
  assert.equal(res.ok, false);
  assert.equal(res.code, 'TIMELINE_EVENT_ID_DUPLICATE');
  assert.deepEqual(res.conflictEventIds, ['evt_dup']);
  assert.equal(res.nextDraft.events.length, 1);
});

test('合并拒绝提案内部重复的事件 ID', () => {
  const draft: SceneTimelineDraft = { duration_us: 1000000, events: [] };
  const res = mergeProposalIntoTimelineDraft(
    draft, [motionEv('evt_x', 'nd_a', 'position', 0), motionEv('evt_x', 'nd_a', 'position', 1000000)],
    24, 1, {}, draft.events, nodes,
  );
  assert.equal(res.ok, false);
  assert.equal(res.code, 'TIMELINE_EVENT_ID_DUPLICATE');
});

test('合并拦截同目标同通道硬重叠', () => {
  const draft: SceneTimelineDraft = { duration_us: 1000000, events: [motionEv('evt_1', 'nd_a', 'position', 0, 800000)] };
  const res = mergeProposalIntoTimelineDraft(draft, [motionEv('evt_2', 'nd_a', 'position', 200000, 500000)], 24, 1, {}, draft.events, nodes);
  assert.equal(res.ok, false);
  assert.equal(res.code, 'TIMELINE_OVERLAP_CONFLICT');
});

test('构建 AI 来源对象：prompt sha256 正确且候选 ID 去重拷贝', () => {
  const doc = { version: 1 as const, name: '测试', seed: 42, duration: null, rounding: null, items: [] };
  const ids = ['evt_1', 'evt_1', 'evt_2'];
  const origin = buildAiGenerationOrigin({
    originKind: 'ai_prompt_dsl', profileKey: 'text.mock_dsl', pluginName: 'mock_text', provider: 'mock',
    modelName: 'mock-dsl', mock: true, seed: 42, promptText: 'abc', dslDocument: doc,
    proposalSha256: 'deadbeef', candidateEventIds: ids,
  });
  assert.equal(origin.prompt_sha256, 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  assert.equal(sha256HexBrowser(''), 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  assert.equal(origin.proposal_sha256, 'deadbeef');
  assert.deepEqual(origin.candidate_event_ids, ['evt_1', 'evt_2']);
  ids.push('evt_3');
  assert.deepEqual(origin.candidate_event_ids, ['evt_1', 'evt_2']);
  assert.equal(origin.context_summary, null);
});
