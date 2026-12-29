import test from 'node:test';
import assert from 'node:assert/strict';
import { compileSceneIr, evaluateTimelinePreviewSafe, type EvalTimelineEvent } from '../sceneEvalModel.ts';
import type { CameraState, SceneNode } from '../../../api/types.ts';

const cam = { x: 0, y: 0, zoom: 1, rotation: 0 } as unknown as CameraState;
const propNode = {
  node_id: 'node_prop',
  node_kind: 'prop_image',
  name: '道具',
  transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
} as unknown as SceneNode;

function arMotionEvent(): EvalTimelineEvent {
  return {
    id: 'evt_ar1',
    target_instance_id: 'node_prop',
    track_id: 'trk_rotation',
    channel: 'rotation',
    span: { mode: 'microsecond', start_us: 8_000_000, duration_us: 800_000 },
    anchor: { anchor_mode: 'audio_relative', audio_clip_instance_id: 'acl_test1', offset_us: 300_000 },
    event_kind: 'motion',
    params: { kind: 'transform', target_rotation: 45 },
  } as EvalTimelineEvent;
}

test('音频锚点安全预览求值：已绑定 audio_relative 在 anchorStart+offset 激活且不叠加 span.start_us', () => {
  const anchorMap = { acl_test1: 1_000_000 };
  const active = evaluateTimelinePreviewSafe([arMotionEvent()], [propNode], cam, { timeUs: 1_500_000, fpsNum: 30, fpsDen: 1, audioAnchorStartsUs: anchorMap });
  assert.equal(active.ok, true);
  assert.equal(active.result.motions.find((m) => m.node_id === 'node_prop')?.rotation, 11.25);

  // 区间开始前（0.5s）应保持基础旋转 0
  const beforeStart = evaluateTimelinePreviewSafe([arMotionEvent()], [propNode], cam, { timeUs: 500_000, fpsNum: 30, fpsDen: 1, audioAnchorStartsUs: anchorMap });
  assert.equal(beforeStart.result.motions.find((m) => m.node_id === 'node_prop')?.rotation, 0);

  // 求值语义在区间结束后保持末态 rotation=45；若错误叠加 span.start_us=8s，
  // 8.4s 会落入错误窗口 [8.3s, 9.1s) 内线性插值到 5.625°，故 8.4s 保持 45° 即证明未叠加 span.start_us
  const afterEndHold = evaluateTimelinePreviewSafe([arMotionEvent()], [propNode], cam, { timeUs: 8_400_000, fpsNum: 30, fpsDen: 1, audioAnchorStartsUs: anchorMap });
  assert.equal(afterEndHold.ok, true);
  assert.equal(afterEndHold.result.motions.find((m) => m.node_id === 'node_prop')?.rotation, 45);
});

test('音频锚点安全预览求值：未绑定或缺失锚点映射时绝不抛异常，回退基础态并返回 AUDIO_ANCHOR_UNRESOLVED', () => {
  const missing = evaluateTimelinePreviewSafe([arMotionEvent()], [propNode], cam, { timeUs: 1_500_000, fpsNum: 30, fpsDen: 1, audioAnchorStartsUs: {} });
  assert.equal(missing.ok, false);
  assert.equal(missing.errorCode, 'AUDIO_ANCHOR_UNRESOLVED');
  assert.equal(missing.result.motions.find((m) => m.node_id === 'node_prop')?.rotation, 0);

  const nullClip = arMotionEvent();
  nullClip.anchor = { anchor_mode: 'audio_relative', audio_clip_instance_id: null, offset_us: 0 };
  const res = evaluateTimelinePreviewSafe([nullClip], [propNode], cam, { timeUs: 1_500_000, fpsNum: 30, fpsDen: 1 });
  assert.equal(res.ok, false);
  assert.equal(res.errorCode, 'AUDIO_ANCHOR_UNRESOLVED');
});

test('compileSceneIr 在场景含 text 字幕节点与角色实例时按 character_instance 精确分支，不误抛角色不存在', () => {
  const mouthA = 'cmp_' + 'a'.repeat(32);
  const mouthRest = 'cmp_' + 'b'.repeat(32);
  const body = 'cmp_' + 'c'.repeat(32);
  const cid = 'chr_' + '1'.repeat(32);
  const nid = 'node_' + 'a'.repeat(32);
  const textNode = {
    node_id: 'node_' + 'e'.repeat(32), parent_node_id: null, node_kind: 'text', name: '字幕', text: { content: '你好' },
    geometry: { base_width: 100, base_height: 100 }, transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 0, visible: true }, opacity: 1,
  } as unknown as SceneNode;
  const charNode = {
    node_id: nid, parent_node_id: null, node_kind: 'character_instance', character_id: cid, name: '角色', base_expression: 'normal',
    geometry: { base_width: 100, base_height: 100 }, transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 1, visible: true }, opacity: 1,
  } as unknown as SceneNode;
  const mkC = (id: string, pt: string, vis: string | undefined, visOn: boolean) => ({
    component_id: id, part_type: pt, name: pt, parent_component_id: pt === 'body' ? null : body, asset_id: 'asset_' + '1'.repeat(32), asset_revision: 1,
    geometry: { base_width: 40, base_height: 20 }, transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 0, visible: visOn, locked: false }, opacity: 1, ...(vis ? { viseme: vis } : {}),
  });
  const ch = { id: cid, character_id: cid, components: [mkC(body, 'body', undefined, true), mkC(mouthA, 'mouth', 'A', false), mkC(mouthRest, 'mouth', 'REST', true)] };
  const scene = { id: 'scn_' + '1'.repeat(32), width: 1280, height: 720, background_color: '#000000', camera: cam, nodes: [charNode, textNode] };
  const ev = {
    id: 'e_lip', target_instance_id: nid, track_id: 'trk_lip_sync', channel: 'lip_sync',
    span: { mode: 'microsecond', start_us: 1_200_000, duration_us: 800_000 }, event_kind: 'lip_sync', params: { kind: 'lip_sync', viseme: 'A' },
  } as EvalTimelineEvent;
  const ir = compileSceneIr(scene as never, { [cid]: ch } as never, [ev], {}, { fps_num: 30, fps_den: 1 } as never, { timeUs: 1_500_000 });
  const visibleMouths = ir.nodes.filter((n) => n.kind === 'character_part' && n.visible && (n.id.endsWith(`:${mouthA}`) || n.id.endsWith(`:${mouthRest}`))).map((n) => n.id.split(':')[1]);
  assert.deepEqual(visibleMouths, [mouthA]);
});
