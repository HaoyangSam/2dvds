import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import type { CameraState, CharacterDefinition, ExpressionMapping, ProjectMediaSettings, SceneDefinition, SceneNode } from '../../../api/types.ts';
import { applyExpressionOverrides, compileSceneIr, evaluateTimelineAt, sha256Bytes, type EvalTimelineEvent } from '../sceneEvalModel.ts';

interface TimelineVector {
  name: string;
  fps_num: number;
  fps_den: number;
  time_us: number;
  frame_index?: number | null;
  seed?: number;
  nodes: SceneNode[];
  camera: CameraState;
  events: EvalTimelineEvent[];
  expected: {
    time_us: number;
    t_numerator: number;
    t_denominator: number;
    motions: Array<{ node_id: string; x: number; y: number; scale_x: number; scale_y: number; rotation: number; opacity: number }>;
    expressions: Array<{ node_id: string; expression: string }>;
    camera: CameraState;
  };
}

interface SceneVector {
  name: string;
  scene: SceneDefinition;
  characters: CharacterDefinition[];
  expression_maps: Array<{ character_id: string; mappings: ExpressionMapping[] }>;
  timeline_events: EvalTimelineEvent[];
  media: ProjectMediaSettings;
  time_us: number;
  frame_index: number | null;
  seed: number;
  expected: {
    time_us: number;
    nodes: Array<{
      id: string; kind: string; world_matrix: number[]; opacity: number;
      layer_path: number[]; visible: boolean; asset_id: string | null; asset_revision: number | null;
    }>;
  };
}

function closeTo(actual: number, expected: number, msg: string) {
  assert.ok(Math.abs(actual - expected) < 1e-6, `${msg}: actual=${actual}, expected=${expected}`);
}

test('共享向量 timeline_eval_vectors.json（Python/TS 双端同源，≥8 向量全过，容差 <1e-6）', () => {
  const p = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'timeline_eval_vectors.json');
  const doc = JSON.parse(fs.readFileSync(p, 'utf8')) as { vectors: TimelineVector[] };
  assert.ok(doc.vectors.length >= 8);
  for (const v of doc.vectors) {
    const nodesCopy = structuredClone(v.nodes);
    const evCopy = JSON.stringify(v.events);
    const r1 = evaluateTimelineAt(v.events, v.nodes, v.camera, { timeUs: v.time_us, fpsNum: v.fps_num, fpsDen: v.fps_den, frameIndex: v.frame_index ?? null, seed: v.seed ?? 0 });
    const r2 = evaluateTimelineAt(v.events, v.nodes, v.camera, { timeUs: v.time_us, fpsNum: v.fps_num, fpsDen: v.fps_den, frameIndex: v.frame_index ?? null, seed: v.seed ?? 0 });
    assert.deepEqual(r1, r2, `${v.name}: 两次输出完全一致`);
    assert.deepEqual(v.nodes, nodesCopy, `${v.name}: 不修改传入节点`);
    assert.equal(JSON.stringify(v.events), evCopy, `${v.name}: 不修改传入事件`);

    assert.equal(r1.time_us, v.expected.time_us, v.name);
    assert.equal(r1.t_numerator, v.expected.t_numerator, `${v.name}: t_numerator 精确分数分子一致`);
    assert.equal(r1.t_denominator, v.expected.t_denominator, `${v.name}: t_denominator 精确分数分母一致`);
    assert.equal(r1.motions.length, v.expected.motions.length, v.name);
    for (let i = 0; i < r1.motions.length; i++) {
      const a = r1.motions[i];
      const b = v.expected.motions[i];
      assert.equal(a.node_id, b.node_id, v.name);
      closeTo(a.x, b.x, `${v.name}.x`); closeTo(a.y, b.y, `${v.name}.y`);
      closeTo(a.scale_x, b.scale_x, `${v.name}.scale_x`); closeTo(a.scale_y, b.scale_y, `${v.name}.scale_y`);
      closeTo(a.rotation, b.rotation, `${v.name}.rotation`); closeTo(a.opacity, b.opacity, `${v.name}.opacity`);
    }
    assert.deepEqual(r1.expressions.map((e) => ({ node_id: e.node_id, expression: e.expression })), v.expected.expressions.map((e) => ({ node_id: e.node_id, expression: e.expression })), v.name);
    closeTo(r1.camera.x, v.expected.camera.x, `${v.name}.camera.x`);
    closeTo(r1.camera.y, v.expected.camera.y, `${v.name}.camera.y`);
    closeTo(r1.camera.zoom, v.expected.camera.zoom, `${v.name}.camera.zoom`);
    closeTo(r1.camera.rotation_deg, v.expected.camera.rotation_deg, `${v.name}.camera.rotation_deg`);
  }
});

test('共享向量 scene_eval_vectors.json（场景 IR 编译与 Python 输出逐节点对齐）', () => {
  const p = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'scene_eval_vectors.json');
  const doc = JSON.parse(fs.readFileSync(p, 'utf8')) as { vectors: SceneVector[] };
  assert.ok(doc.vectors.length >= 3);
  for (const v of doc.vectors) {
    const chars: Record<string, CharacterDefinition> = {};
    for (const c of v.characters) chars[c.id] = c;
    const maps: Record<string, ExpressionMapping[]> = {};
    for (const m of v.expression_maps) maps[m.character_id] = m.mappings;
    const sceneCopy = JSON.stringify(v.scene);
    const ir = compileSceneIr(v.scene, chars, v.timeline_events, maps, v.media, { timeUs: v.time_us, frameIndex: v.frame_index, seed: v.seed });
    assert.equal(JSON.stringify(v.scene), sceneCopy, `${v.name}: compileSceneIr 不修改 scene`);
    assert.equal(ir.time_us, v.expected.time_us, v.name);
    assert.equal(ir.nodes.length, v.expected.nodes.length, v.name);
    for (let i = 0; i < ir.nodes.length; i++) {
      const a = ir.nodes[i];
      const b = v.expected.nodes[i];
      assert.equal(a.id, b.id, v.name);
      assert.equal(a.kind, b.kind, v.name);
      assert.equal(a.visible, b.visible, v.name);
      assert.equal(a.asset_id, b.asset_id, v.name);
      assert.equal(a.asset_revision, b.asset_revision, v.name);
      assert.deepEqual(a.layer_path, b.layer_path, v.name);
      closeTo(a.opacity, b.opacity, `${v.name}.opacity[${i}]`);
      for (let k = 0; k < 6; k++) closeTo(a.world_matrix[k], b.world_matrix[k], `${v.name}.world_matrix[${i}][${k}]`);
    }
  }
});

test('纯 TS SHA-256 与确定性 shake、表情覆盖不可变合并、种子区分', () => {
  assert.equal(Buffer.from(sha256Bytes('abc')).toString('hex'), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  const cam = { x: 0, y: 0, zoom: 1, rotation_deg: 0 };
  const shakeEv: EvalTimelineEvent = {
    id: 'evt_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', target_instance_id: 'scene_camera', track_id: 't', channel: 'camera',
    span: { mode: 'microsecond', start_us: 0, duration_us: 1_000_000 }, anchor: { anchor_mode: 'absolute' }, priority: 0, allow_overlap: false, easing: 'linear',
    event_kind: 'camera', params: { kind: 'camera_shake', seed: 7 },
  };
  const r1 = evaluateTimelineAt([shakeEv], [], cam, { timeUs: 123_456, fpsNum: 30, fpsDen: 1, seed: 99 });
  const r2 = evaluateTimelineAt([shakeEv], [], cam, { timeUs: 123_456, fpsNum: 30, fpsDen: 1, seed: 99 });
  const r3 = evaluateTimelineAt([shakeEv], [], cam, { timeUs: 123_456, fpsNum: 30, fpsDen: 1, seed: 100 });
  assert.deepEqual(r1.camera, r2.camera, '同 seed 相机 shake 完全一致');
  assert.ok(r1.camera.x !== r3.camera.x || r1.camera.y !== r3.camera.y, '不同 seed shake 偏移不同');

  const comp = [{
    component_id: 'cmp_1', part_type: 'eye', name: '眼', parent_component_id: null, asset_id: 'ast_1', asset_revision: 1,
    geometry: { base_width: 20, base_height: 10 }, transform: { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: 0, visible: true, locked: false }, opacity: 1,
  }];
  const snapshot = JSON.stringify(comp);
  const out = applyExpressionOverrides(comp, [{ component_id: 'cmp_1', asset_id: 'ast_2', asset_revision: 3, override_rotation: 30 }]);
  assert.equal(JSON.stringify(comp), snapshot);
  assert.equal(out[0].asset_id, 'ast_2');
  assert.equal(out[0].asset_revision, 3);
  assert.equal(out[0].transform.rotation, 30);
});
