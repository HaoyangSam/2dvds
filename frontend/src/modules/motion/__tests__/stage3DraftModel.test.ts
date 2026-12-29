import assert from 'node:assert/strict';
import test from 'node:test';

import type { ActionPreset, ExpressionMapping } from '../../../api/types.ts';
import { HistoryScopeManager, PROJECT_SETTINGS_SCOPE, characterAssemblyScope, sceneAssemblyScope, sceneTimelineScope, actionPresetScope, expressionMapScope } from '../../../editor/scopeHistory.ts';
import {
  actionPresetDraftEquals, actionPresetDraftFromTimelineSelection, addSceneNodeToDraft, addTimelineEventToDraft,
  canonicalExpressionMappings, draftFromExpressionMapView, instantiatePresetIntoTimelineDraft,
  patchSceneNodeInDraft, removeExpressionOverrideKeysInDraft, removeSceneNodesFromDraft, removeTimelineEventFromDraft,
  reparentSceneNodeInDraft, sceneDraftEquals, selectableParentOptions, setSceneNodeDisplayWidthInDraft,
  upgradeSceneAssetVersionInDraft, upsertExpressionOverrideInDraft, validateExpressionMapDraft,
  type SceneAssemblyDraft, type SceneTimelineDraft,
} from '../stage3DraftModel.ts';

function baseSceneDraft(): SceneAssemblyDraft {
  return {
    name: '测试场景', description: '', width: 1280, height: 720,
    background_color: { r: 0.1, g: 0.1, b: 0.1, a: 1 }, camera: { x: 0, y: 0, zoom: 1, rotation_deg: 0 }, nodes: [],
  };
}

test('四个新作用域 key 前缀独立，与项目设置栈、角色装配栈互不串栈，关闭清空全部栈', () => {
  assert.equal(sceneAssemblyScope('s1'), 'scene_assembly:s1');
  assert.equal(sceneTimelineScope('s1'), 'scene_timeline:s1');
  assert.equal(actionPresetScope('a1'), 'action_preset:a1');
  assert.equal(expressionMapScope('c1'), 'expression_map:c1');
  const keys = [sceneAssemblyScope('x'), sceneTimelineScope('x'), actionPresetScope('x'), expressionMapScope('x'), `${PROJECT_SETTINGS_SCOPE}:p1`, characterAssemblyScope('x')];
  assert.equal(new Set(keys).size, 6);

  type Box = { v: number };
  const mgr = new HistoryScopeManager<Box>();
  const sKey = sceneAssemblyScope('s1');
  const tKey = sceneTimelineScope('s1');
  mgr.record(sKey, { v: 0 }, { v: 1 }, { label: '场景改位置' });
  mgr.record(tKey, { v: 10 }, { v: 11 }, { label: '时间轴加事件' });
  assert.equal(mgr.undo(tKey, { v: 11 }).state.v, 10, '撤销时间轴不影响场景栈');
  assert.equal(mgr.undo(sKey, { v: 1 }).state.v, 0, '场景栈仍可独立撤销');
  assert.equal(mgr.canUndo(sKey), false);
  assert.equal(mgr.canRedo(sKey), true);
  // 另两个新作用域（动作模板草稿、表情映射草稿）与项目设置、角色装配栈同样独立可逆、互不串栈
  const pKey = actionPresetScope('p1');
  const eKey = expressionMapScope('c1');
  const prjKey = `${PROJECT_SETTINGS_SCOPE}:x`;
  const chrKey = characterAssemblyScope('x');
  mgr.record(pKey, { v: 100 }, { v: 101 }, { label: '模板改时长' });
  mgr.record(eKey, { v: 200 }, { v: 201 }, { label: '表情覆盖改角度' });
  mgr.record(prjKey, { v: 1 }, { v: 2 }, { label: '项目设置改名称' });
  mgr.record(chrKey, { v: 300 }, { v: 301 }, { label: '角色部件移位' });
  assert.equal(mgr.undo(eKey, { v: 201 }).state.v, 200);
  assert.equal(mgr.undo(pKey, { v: 101 }).state.v, 100);
  assert.equal(mgr.canRedo(pKey), true);
  assert.equal(mgr.canUndo(pKey), false);
  assert.equal(mgr.undo(prjKey, { v: 2 }).state.v, 1);
  assert.equal(mgr.undo(chrKey, { v: 301 }).state.v, 300);
  assert.equal(mgr.canRedo(eKey), true);
  assert.equal(mgr.redo(eKey, { v: 200 }).state.v, 201);

  mgr.clearAll();
  assert.equal(mgr.canRedo(sKey), false, 'clearAll 后所有栈清空');
  assert.equal(mgr.canUndo(pKey), false);
  assert.equal(mgr.canRedo(pKey), false);
  assert.equal(mgr.canRedo(eKey), false);
  assert.equal(mgr.canRedo(chrKey), false);
});

test('场景草稿：默认尺寸、添加/删除父子提升、防环重设父级、显示宽换算不改 base 与镜像符号、显式升级素材版本', () => {
  const d0 = baseSceneDraft();
  const a1 = addSceneNodeToDraft(d0, { kind: 'background_image', assetId: 'ast_bg', assetRevision: 1, baseWidth: 1280, baseHeight: 720 });
  assert.equal(a1.next.nodes[0].asset_revision, 1);
  const ch = addSceneNodeToDraft(a1.next, { kind: 'character_instance', characterId: 'chr_1', baseWidth: 100, baseHeight: 100 });
  const parentId = ch.nodeId;
  const sub = addSceneNodeToDraft(ch.next, { kind: 'prop_image', assetId: 'ast_p', assetRevision: 1, baseWidth: 40, baseHeight: 40 });
  const withChild = reparentSceneNodeInDraft(sub.next, sub.nodeId, parentId);

  // 镜像负 scale_x + lock_aspect_ratio
  const mirrored = patchSceneNodeInDraft(withChild, parentId, (n) => ({ ...n, transform: { ...n.transform, scale_x: -2, scale_y: 2, lock_aspect_ratio: true } }));
  const resized = setSceneNodeDisplayWidthInDraft(mirrored, parentId, 300);
  const rn = resized.nodes.find((n) => n.node_id === parentId)!;
  assert.ok(rn.transform.scale_x < 0, '镜像符号保留为负');
  assert.ok(Math.abs(rn.geometry.base_width - 100) < 1e-9 && Math.abs(rn.geometry.base_height - 100) < 1e-9, 'base 几何不变');
  assert.ok(rn.transform.scale_y > 0, '锁比例联动保持 scale_y 原正号');

  // 删除父节点 → 子道具提升为根，选项列表不含自身与后代
  assert.ok(!selectableParentOptions(withChild, parentId).some((n) => n.node_id === sub.nodeId));
  assert.throws(() => reparentSceneNodeInDraft(withChild, parentId, sub.nodeId), /循环|HIERARCHY/);
  const { next: afterRemove, removedIds } = removeSceneNodesFromDraft(withChild, [parentId]);
  assert.deepEqual(removedIds, [parentId]);
  assert.equal(afterRemove.nodes.find((n) => n.node_id === sub.nodeId)!.parent_node_id, null);

  // 显式升级素材版本：草稿不自动变，调用后才升级
  assert.equal(sub.next.nodes.find((n) => n.node_id === sub.nodeId)!.asset_revision, 1);
  const up = upgradeSceneAssetVersionInDraft(sub.next, 'ast_p', 2);
  assert.equal(up.next.nodes.find((n) => n.node_id === sub.nodeId)!.asset_revision, 2);
  assert.equal(sceneDraftEquals(draftClone(a1.next), a1.next), true);
  assert.equal(sceneDraftEquals(draftClone(a1.next), up.next), false);
});

function draftClone<T>(v: T): T {
  return JSON.parse(JSON.stringify(v)) as T;
}

test('时间轴草稿与模板铺入、片段另存模板、事件删除不串场景草稿', () => {
  const tl0: SceneTimelineDraft = { duration_us: 2_000_000, events: [] };
  const preset: ActionPreset = {
    action_id: 'act_0000000000000000000000000000c001', builtin: false, name: '组合', description: '', duration_us: 1_000_000, schema_version: 1, revision: 1, created_at: null, updated_at: null,
    events: [
      { kind: 'motion', channel: 'position', span: { mode: 'microsecond', start_us: 0, duration_us: 500_000 }, easing: 'linear', priority: 0, allow_overlap: false, params: { kind: 'transform', target_x: 100 } },
      { kind: 'camera', channel: 'camera', span: { mode: 'frame', start_frame: 0, duration_frames: 15 }, easing: 'linear', priority: 0, allow_overlap: false, params: { kind: 'camera_zoom', target_zoom: 1.2 } },
    ],
  };
  const inst = instantiatePresetIntoTimelineDraft(tl0, preset, 'sno_target_1', { offsetUs: 100_000, offsetFrames: 6, fpsNum: 30, fpsDen: 1 });
  assert.equal(tl0.events.length, 0, '原草稿不被铺入修改');
  assert.equal(inst.createdEventIds.length, 2);
  assert.equal(new Set(inst.createdEventIds).size, 2);
  assert.equal(inst.next.events[0].target_instance_id, 'sno_target_1');
  assert.equal(inst.next.events[1].target_instance_id, 'scene_camera');
  assert.equal(inst.next.events[1].span.mode === 'frame' ? inst.next.events[1].span.start_frame : -1, 6);

  // 片段另存模板：最早起点归零，duration_us 覆盖最晚终点
  const draftSel = actionPresetDraftFromTimelineSelection(inst.next.events, 30, 1, '片段模板');
  assert.equal(Math.min(...draftSel.events.map((e) => (e.span.mode === 'microsecond' ? e.span.start_us : e.span.start_frame))), 0);
  assert.ok(draftSel.duration_us > 0);
  assert.equal(actionPresetDraftEquals(draftSel, draftClone(draftSel)), true);

  // 时间轴撤销栈只回滚事件，不动场景栈
  const mgr = new HistoryScopeManager<SceneTimelineDraft>();
  const tScope = sceneTimelineScope('scn_1');
  const withEv = addTimelineEventToDraft(tl0, inst.next.events[0]);
  mgr.record(tScope, tl0, withEv.next, { label: '加事件' });
  assert.equal(mgr.undo(tScope, withEv.next).state.events.length, 0);
  assert.equal(removeTimelineEventFromDraft(withEv.next, withEv.eventId).events.length, 0);
});

test('表情映射草稿：覆盖合并、字段清除自动收起空行、预校验拦截空覆盖与不成对换图', () => {
  const view = { character_id: 'chr_1', exists: false, revision: 0, expressions: [] as ExpressionMapping[], updated_at: null, idempotent_replay: false };
  const d0 = draftFromExpressionMapView(view);
  let d1 = upsertExpressionOverrideInDraft(d0, 'happy', 'cmp_1', { override_rotation: 20 });
  d1 = upsertExpressionOverrideInDraft(d1, 'happy', 'cmp_2', { asset_id: 'ast_9', asset_revision: 2 });
  const d2 = removeExpressionOverrideKeysInDraft(d1, 'happy', 'cmp_1', ['override_rotation']);
  assert.equal(d2.expressions[0].overrides.length, 1, '空覆盖行被收起，另一部件覆盖保留');
  assert.equal(canonicalExpressionMappings(d1.expressions).length, 1);
  assert.ok(validateExpressionMapDraft({ expressions: [{ expression: 'happy', overrides: [{ component_id: 'cmp_1', asset_id: 'ast_x', asset_revision: null }] }] }, new Set(['cmp_1']), () => true).length > 0);
  assert.ok(validateExpressionMapDraft(d2, new Set(['cmp_1']), () => true).some((s) => s.includes('不属于该角色')));
});
