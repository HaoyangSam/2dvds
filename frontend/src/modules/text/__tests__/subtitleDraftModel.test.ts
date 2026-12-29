import test from 'node:test';
import assert from 'node:assert/strict';
import { HistoryScopeManager } from '../../../editor/scopeHistory.ts';
import {
  PROJECT_SETTINGS_SCOPE,
  actionPresetScope,
  characterAssemblyScope,
  sceneAssemblyScope,
  sceneTimelineScope,
  subtitleTrackScope,
} from '../../../editor/scopeHistory.ts';
import {
  addCueToDraft, appendSrtItemsToDraft, buildNewCue, draftFromSubtitleView, evaluateSubtitlesAtLocal,
  findSubtitleOverlapsLocal, msToUsExact, patchCueInDraft, removeCueFromDraft, resolveSubtitleCueBounds,
  subtitleDraftEquals, type SubtitleTrackDraft,
} from '../subtitleDraftModel.ts';
import { evaluateTextAnimationAt, resolveNodeTextVisualAt } from '../textPreviewModel.ts';
import type { SubtitleCueData, SubtitleTrackView } from '../../../api/types.ts';

const SID = 'scn_00000000000000000000000000000001';
const NID = 'sno_00000000000000000000000000000002';

function makeView(cues: SubtitleCueData[], revision = 0): SubtitleTrackView {
  return { scene_id: SID, exists: revision > 0, revision, cues, updated_at: null, idempotent_replay: false };
}

test('字幕轨作用域键为 subtitle_track:<sceneId>', () => {
  assert.equal(subtitleTrackScope(SID), `subtitle_track:${SID}`);
});

test('七作用域撤销/重做隔离：字幕轨栈与场景、时间轴、角色、预设、表情、项目设置互不串栈，clearAll 清空', () => {
  const mgr = new HistoryScopeManager<{ items: string[] }>({ max_steps: 50, merge_window_ms: 0 });
  const subScope = subtitleTrackScope(SID);
  const scopes = [
    PROJECT_SETTINGS_SCOPE,
    characterAssemblyScope('ch_1'),
    sceneAssemblyScope(SID),
    sceneTimelineScope(SID),
    actionPresetScope('ap_1'),
    'expression_map:ch_1',
  ];
  const initial = { items: ['base'] };
  const subDraft: SubtitleTrackDraft = draftFromSubtitleView(makeView([]));
  mgr.record(subScope, { items: ['base'] }, { items: ['sub-added'] }, { label: '加字幕' });
  scopes.forEach((sc, i) => {
    mgr.record(sc, initial, { items: [`other-${i}`] }, { label: `改-${i}` });
  });
  assert.equal(mgr.canUndo(subScope), true);
  assert.equal(mgr.undoCount(subScope), 1);
  // 字幕 undo 不触碰其他栈
  const u1 = mgr.undo(subScope, { items: ['sub-added'] });
  assert.equal(u1.applied, true);
  assert.deepEqual(u1.state.items, ['base']);
  for (const [i, sc] of scopes.entries()) {
    assert.equal(mgr.undoCount(sc), 1, `scope ${sc} 撤销计数不应受字幕栈影响`);
    const ur = mgr.undo(sc, { items: [`other-${i}`] });
    assert.deepEqual(ur.state.items, ['base']);
    assert.equal(ur.label, `改-${i}`);
  }
  // redo 字幕栈也不串栈
  const r1 = mgr.redo(subScope, { items: ['base'] });
  assert.equal(r1.applied, true);
  assert.deepEqual(r1.state.items, ['sub-added']);
  for (const sc of scopes) {
    assert.equal(mgr.undoCount(sc), 0);
    assert.equal(mgr.canRedo(sc), true, `scope ${sc} 自身的 redo 栈不应被字幕 redo 清空`);
  }
  assert.equal(subtitleDraftEquals(subDraft, draftFromSubtitleView(makeView([]))), true);

  // clearAll（备份恢复/另存为/项目切换语义）清空字幕栈
  mgr.record(subScope, { items: ['a'] }, { items: ['b'] }, { label: '再改' });
  assert.equal(mgr.canUndo(subScope), true);
  mgr.clearAll();
  assert.equal(mgr.canUndo(subScope), false);
  assert.equal(mgr.undo(subScope, { items: ['b'] }).applied, false);
});

test('字幕草稿增删改与纯函数不变性', () => {
  const v0 = makeView([]);
  const d0 = draftFromSubtitleView(v0);
  const c1 = buildNewCue({ sceneId: SID, textNodeId: NID, content: '第一句', startUs: 0, durationUs: 1_000_000 });
  const r1 = addCueToDraft(d0, c1);
  assert.equal(r1.next.cues.length, 1);
  assert.equal(d0.cues.length, 0);
  assert.match(r1.cueId, /^[a-z][a-z0-9_]{1,20}_[0-9a-f]{32}$/);

  const d2 = patchCueInDraft(r1.next, r1.cueId, (c) => ({ ...c, content: '修改后' }));
  assert.equal(d2.cues[0].content, '修改后');
  assert.equal(r1.next.cues[0].content, '第一句');
  assert.equal(subtitleDraftEquals(r1.next, d2), false);

  const d3 = removeCueFromDraft(d2, r1.cueId);
  assert.equal(d3.cues.length, 0);
});

test('毫秒微秒精确换算与帧区间精确求值（30fps 无浮点累计误差）', () => {
  assert.equal(msToUsExact(1234), 1_234_000);
  assert.equal(msToUsExact(333), 333_000);
  const absCue = buildNewCue({ sceneId: SID, textNodeId: NID, content: 'a', startUs: 1_234_000, durationUs: 2_500_000 });
  const rb = resolveSubtitleCueBounds(absCue, 30, 1);
  assert.deepEqual(rb, { ok: true, startUs: 1_234_000, endUs: 3_734_000 });

  const frameCue: SubtitleCueData = {
    ...absCue,
    span: { mode: 'frame', start_frame: 30, duration_frames: 30 },
  };
  const rf = resolveSubtitleCueBounds(frameCue, 30, 1);
  assert.deepEqual(rf, { ok: true, startUs: 1_000_000, endUs: 2_000_000 });
});

test('audio_relative 音频锚点：缺映射不当 0、映射偏移生效、负起点拒绝', () => {
  const cue: SubtitleCueData = {
    ...buildNewCue({ sceneId: SID, textNodeId: NID, content: '锚点句', startUs: 0, durationUs: 1_000_000 }),
    anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: 'aclip_1', offset_us: 250_000 },
  };
  const noMap = resolveSubtitleCueBounds(cue, 30, 1, {});
  assert.deepEqual(noMap, { ok: false, code: 'AUDIO_ANCHOR_UNRESOLVED', reason: 'missing_anchor_mapping' });

  // 在 t=250000（若错当 0 会激活）必须未激活且列入 unresolved
  const evNoMap = evaluateSubtitlesAtLocal([cue], { timeUs: 250_000, fpsNum: 30, fpsDen: 1, anchorStartsUs: {} });
  assert.deepEqual(evNoMap.activeItems, []);
  assert.deepEqual(evNoMap.unresolvedCueIds, [cue.cue_id]);

  const mapped = resolveSubtitleCueBounds(cue, 30, 1, { aclip_1: 500_000 });
  assert.deepEqual(mapped, { ok: true, startUs: 750_000, endUs: 1_750_000 });
  assert.equal(evaluateSubtitlesAtLocal([cue], { timeUs: 749_999, fpsNum: 30, fpsDen: 1, anchorStartsUs: { aclip_1: 500_000 } }).activeItems.length, 0);
  const activeEv = evaluateSubtitlesAtLocal([cue], { timeUs: 750_000, fpsNum: 30, fpsDen: 1, anchorStartsUs: { aclip_1: 500_000 } });
  assert.equal(activeEv.activeItems.length, 1);
  assert.equal(activeEv.activeItems[0].content, '锚点句');

  const neg = resolveSubtitleCueBounds(cue, 30, 1, { aclip_1: -500_000 });
  assert.deepEqual(neg, { ok: false, code: 'AUDIO_ANCHOR_UNRESOLVED', reason: 'negative_resolved_start' });
});

test('字幕重叠判定：硬重叠、双 allow_overlap 软重叠、禁用句忽略、跨域未检查', () => {
  const a = buildNewCue({ sceneId: SID, textNodeId: NID, content: 'A', startUs: 0, durationUs: 1_000_000 });
  const b = buildNewCue({ sceneId: SID, textNodeId: NID, content: 'B', startUs: 500_000, durationUs: 1_000_000 });
  const hard = findSubtitleOverlapsLocal([a, b], 30, 1);
  assert.equal(hard.hard.length, 1);
  assert.deepEqual(hard.hardCueIds, [a.cue_id, b.cue_id].sort());

  const soft = findSubtitleOverlapsLocal([{ ...a, allow_overlap: true }, { ...b, allow_overlap: true }], 30, 1);
  assert.equal(soft.hard.length, 0);
  assert.equal(soft.soft.length, 1);

  const disabled = findSubtitleOverlapsLocal([{ ...a, enabled: false }, b], 30, 1);
  assert.equal(disabled.hard.length, 0);

  // 相对音频域内重叠（即便映射缺失仍可比较同 clip 相对区间）
  const ar1: SubtitleCueData = { ...a, anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: 'clipA', offset_us: 0 } };
  const ar2: SubtitleCueData = { ...b, anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: 'clipA', offset_us: 600_000 } };
  assert.equal(findSubtitleOverlapsLocal([ar1, ar2], 30, 1).hard.length, 1);

  // 跨域无法比较：不冒充硬重叠，进入 uncheckedCrossDomain
  const cross = findSubtitleOverlapsLocal([ar1, b], 30, 1, {});
  assert.equal(cross.hard.length, 0);
  assert.equal(cross.uncheckedCrossDomain.length, 1);
});

test('SRT 导入仅追加本地草稿：微秒与时间精度保留，不触碰原草稿引用', () => {
  const d0 = draftFromSubtitleView(makeView([]));
  const parsed = [
    { index_label: '1', content: '第一行中文\nEnglish line', start_us: 1_000_000, duration_us: 2_000_000 },
    { index_label: '2', content: '第二句', start_us: 3_500_000, duration_us: 1_250_000 },
  ];
  const res = appendSrtItemsToDraft(d0, parsed, SID, NID);
  assert.equal(res.addedCount, 2);
  assert.equal(d0.cues.length, 0);
  assert.equal(res.next.cues.length, 2);
  assert.equal(res.next.cues[0].span.mode, 'microsecond');
  assert.equal(res.next.cues[0].span.mode === 'microsecond' ? res.next.cues[0].span.start_us : 0, 1_000_000);
  assert.equal(res.next.cues[0].content, '第一行中文\nEnglish line');
  assert.notEqual(res.cueIds[0], res.cueIds[1]);
});

test('文字动画求值：typewriter 逐字显示单调递增、结束后延续全文，highlight 区间激活并夹取可见字数', () => {
  const nodeId = NID;
  const twEv = {
    id: 'evt_tw1', target_instance_id: nodeId, track_id: 'trk_text_typewriter', channel: 'typewriter',
    span: { mode: 'microsecond' as const, start_us: 1_000_000, duration_us: 1_000_000 },
    priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'text',
    params: { kind: 'typewriter', start_chars: 0, end_chars: null },
  };
  const hlEv = {
    id: 'evt_hl1', target_instance_id: nodeId, track_id: 'trk_text_highlight', channel: 'highlight',
    span: { mode: 'microsecond' as const, start_us: 1_200_000, duration_us: 1_000_000 },
    priority: 0, allow_overlap: false, easing: 'linear', event_kind: 'text',
    params: { kind: 'subtitle_highlight', from_char: 2, to_char: 6, color: { r: 1, g: 0.5, b: 0, a: 1 } },
  };
  const opts = { fpsNum: 30, fpsDen: 1 };
  assert.equal(evaluateTextAnimationAt([twEv], nodeId, 10, { ...opts, timeUs: 0 }).visibleCount, 0);
  const mid1 = evaluateTextAnimationAt([twEv, hlEv], nodeId, 10, { ...opts, timeUs: 1_200_000 });
  assert.equal(mid1.visibleCount, 2);
  assert.ok(mid1.highlight && mid1.highlight.from_char === 2 && mid1.highlight.to_char === 6, '纯文字事件求值返回未截断高亮区间，由上层按可见字数夹取');
  const mid2 = evaluateTextAnimationAt([twEv, hlEv], nodeId, 10, { ...opts, timeUs: 1_500_000 });
  assert.equal(mid2.visibleCount, 5);
  assert.ok(mid2.highlight && mid2.highlight.from_char === 2 && mid2.highlight.to_char === 6);
  assert.equal(evaluateTextAnimationAt([twEv, hlEv], nodeId, 10, { ...opts, timeUs: 2_200_000 }).highlight, null);
  assert.equal(evaluateTextAnimationAt([twEv], nodeId, 10, { ...opts, timeUs: 2_000_000 }).visibleCount, 10);
  assert.equal(evaluateTextAnimationAt([twEv], nodeId, 10, { ...opts, timeUs: 5_000_000 }).visibleCount, 10);
});

test('resolveNodeTextVisualAt：字幕管理节点按激活 cue 切显隐，未激活不显示静态文本冒充字幕', () => {
  const sceneNode = {
    node_id: NID, node_kind: 'text' as const, name: '字幕节点', parent_node_id: null, asset_id: null, asset_revision: null,
    character_id: null, base_expression: 'normal' as const, geometry: { base_width: 600, base_height: 120 },
    transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 0, visible: true, locked: false }, opacity: 1,
    text: {
      text_kind: 'subtitle' as const, content: '默认占位字幕', box_mode: 'fixed' as const,
      style: {
        font: { font_id: 'f1', source_type: 'project_imported' as const }, font_size_px: 40, font_weight: 400, italic: false,
        fill_color: { r: 1, g: 1, b: 1, a: 1 }, stroke: null, shadow: null, opacity: 1, letter_spacing_px: 0, line_height_ratio: 1.2,
        align_horizontal: 'center' as const, align_vertical: 'middle' as const, wrap: true, overflow_policy: 'warn' as const,
      },
    },
  };
  const cue = buildNewCue({ sceneId: SID, textNodeId: NID, content: '激活字幕文本', startUs: 1_000_000, durationUs: 1_000_000 });
  const baseOpts = { fpsNum: 30, fpsDen: 1, useTimelinePreview: true };
  const vOut = resolveNodeTextVisualAt(sceneNode, [], [cue], { ...baseOpts, timeUs: 500_000 });
  assert.ok(vOut);
  assert.equal(vOut!.subtitleManaged, true);
  assert.equal(vOut!.subtitleActive, false);

  const vIn = resolveNodeTextVisualAt(sceneNode, [], [cue], { ...baseOpts, timeUs: 1_200_000 });
  assert.ok(vIn);
  assert.equal(vIn!.subtitleActive, true);
  assert.equal(vIn!.renderedText, '激活字幕文本');
  assert.equal(vIn!.activeCueId, cue.cue_id);
});
