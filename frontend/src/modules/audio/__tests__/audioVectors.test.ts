/** 阶段 5 5-T1 前端同源向量与纯音频/视素模型测试（Node 内置 test，不引 Vitest）。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

import { DomainError } from '../../../core/errors.ts';
import {
  applyVisemeOverrides,
  compileSceneIr,
  evaluateTimelineAt,
  resolveEventBoundsRat,
  validateSceneTimelineClient,
  type EvalTimelineEvent,
} from '../../motion/sceneEvalModel.ts';
import type { CameraState, CharacterComponentData, SceneNode } from '../../../api/types.ts';
import { VISEME_VALUES, computePeakBuckets, sampleCountDurationUsExact } from '../audioModel.ts';

const doc = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'stage5_audio_vectors.json'), 'utf8'));

test('共享向量：采样帧数→精确微秒时长（BigInt 半向上与最简分数）', () => {
  assert.deepEqual(VISEME_VALUES, ['A', 'E', 'I', 'O', 'U', 'MBP', 'FV', 'REST']);
  for (const row of doc.sample_durations) {
    const r = sampleCountDurationUsExact(row.sample_count, row.sample_rate);
    assert.equal(r.durationUs, row.expected_duration_us);
    assert.equal(r.num, row.expected_num);
    assert.equal(r.den, row.expected_den);
  }
});

test('共享向量：audio_relative 公式（不叠加 span.start_us）、NTSC 帧跨度与未解析/负起点错误码', () => {
  for (const item of doc.resolve_bounds) {
    if (item.error_code) {
      assert.throws(() => resolveEventBoundsRat(item.ev, item.fps_num, item.fps_den, item.map), (err: unknown) => {
        assert.ok(err instanceof DomainError);
        assert.equal((err as DomainError).code, item.error_code);
        return true;
      });
    } else {
      const { s, e } = resolveEventBoundsRat(item.ev, item.fps_num, item.fps_den, item.map);
      assert.equal(s.n, BigInt(item.expected.s_num), item.name);
      assert.equal(s.d, BigInt(item.expected.s_den), item.name);
      assert.equal(e.n, BigInt(item.expected.e_num), item.name);
      assert.equal(e.d, BigInt(item.expected.e_den), item.name);
    }
  }
});

test('共享向量：8 视素与 lip_sync 求值（绝对/音频锚点、区间结束回落 REST）', () => {
  const lse = doc.lip_sync_eval;
  const nodes = lse.nodes as SceneNode[];
  const cam = lse.camera as CameraState;
  const evs = lse.events as EvalTimelineEvent[];
  for (const c of lse.cases) {
    const r = evaluateTimelineAt(evs, nodes, cam, { timeUs: c.time_us, fpsNum: lse.fps_num, fpsDen: lse.fps_den, audioAnchorStartsUs: c.map });
    const found = r.visemes.find((v) => v.node_id === nodes[0].node_id);
    assert.ok(found, `t=${c.time_us} 应输出角色视素状态`);
    assert.equal(found!.viseme, c.expected_char_viseme);
  }
  assert.throws(() => evaluateTimelineAt(evs, nodes, cam, { timeUs: 100000, fpsNum: 30, fpsDen: 1 }), /AUDIO_ANCHOR_UNRESOLVED|音频锚点/);
});

test('共享向量：applyVisemeOverrides 匹配/回落 REST/无 REST/未标记分支与输入零修改', () => {
  const vo = doc.viseme_overrides;
  const comps = vo.components as CharacterComponentData[];
  const snapshot = JSON.stringify(comps);
  for (const c of vo.cases) {
    const out = applyVisemeOverrides(comps, c.viseme);
    for (const [cid, vis] of Object.entries(c.expected_visible_by_id)) {
      assert.equal(out.find((x) => x.component_id === cid)!.layer.visible, vis);
    }
  }
  const outNr = applyVisemeOverrides(vo.no_rest_case.components, vo.no_rest_case.viseme);
  for (const [cid, vis] of Object.entries(vo.no_rest_case.expected_visible_by_id)) {
    assert.equal(outNr.find((x) => x.component_id === cid)!.layer.visible, vis);
  }
  assert.equal(JSON.stringify(comps), snapshot, '不修改传入部件列表');
});

test('客户端时间轴校验开放 lip_sync/audio_relative 且拒绝未解析锚点与硬重叠，compileSceneIr 部件显隐一致', () => {
  const lse = doc.lip_sync_eval;
  const nodes = lse.nodes as SceneNode[];
  const evA = { ...lse.events[0], anchor: { anchor_mode: 'absolute', offset_us: 0 } } as EvalTimelineEvent;
  assert.equal(validateSceneTimelineClient(nodes, [evA], 30, 1).ok, true);
  assert.equal(validateSceneTimelineClient(nodes, [evA], 30, 1, {}).ok, true);

  // lip_sync 指向道具节点拒绝
  const evProp = { ...evA, target_instance_id: nodes[1].node_id };
  assert.equal(validateSceneTimelineClient(nodes, [evProp], 30, 1).code, 'TIMELINE_TARGET_TYPE_MISMATCH');

  // audio_relative 有映射通过、无映射拒绝 AUDIO_ANCHOR_UNRESOLVED
  const evRel = lse.events[2] as EvalTimelineEvent;
  assert.equal(validateSceneTimelineClient(nodes, [evRel], 30, 1, { acl_voice: 2_000_000 }).ok, true);
  assert.equal(validateSceneTimelineClient(nodes, [evRel], 30, 1, {}).code, 'AUDIO_ANCHOR_UNRESOLVED');

  // 同通道硬重叠 409 码、软重叠 warning
  const evA2 = { ...evA, id: 'evt_' + '9'.repeat(32), span: { mode: 'microsecond', start_us: 150_000, duration_us: 100_000 } } as EvalTimelineEvent;
  assert.equal(validateSceneTimelineClient(nodes, [evA, evA2], 30, 1).code, 'TIMELINE_OVERLAP_CONFLICT');
  assert.equal(validateSceneTimelineClient(nodes, [{ ...evA, allow_overlap: true }, { ...evA2, allow_overlap: true }], 30, 1).ok, true);

  // computePeakBuckets 纯函数：多声道取各声道绝对值最大后再分桶取最大
  const ch0 = new Float32Array([0.0, 0.5, -0.8, 0.1]);
  const ch1 = new Float32Array([0.0, -0.9, 0.4, 0.2]);
  const pks = computePeakBuckets([ch0, ch1], 2);
  assert.ok(Math.abs(pks[0] - 0.9) < 1e-6 && Math.abs(pks[1] - 0.8) < 1e-6);
  assert.deepEqual(computePeakBuckets([new Float32Array([0.25, 0.25])], 1), [0.25]);

  // compileSceneIr 不修改输入角色部件并输出正确部件 visible
  const vo = doc.viseme_overrides;
  const chDef = {
    id: nodes[0].character_id ?? 'chr_' + '1'.repeat(32), name: 'c', schema_version: 1, revision: 1, created_at: '2026-12-29T00:00:00+00:00', updated_at: '2026-12-29T00:00:00+00:00',
    type: 'character', family_id: 'fam_' + '1'.repeat(32), lod_label: 'default', description: '', view_key: 'front', components: vo.components,
  };
  const scene = {
    id: 'scn_' + '7'.repeat(32), type: 'scene', name: 's', schema_version: 1, revision: 1, created_at: '2026-12-29T00:00:00+00:00', updated_at: '2026-12-29T00:00:00+00:00',
    description: '', width: 1920, height: 1080, background_color: { r: 0, g: 0, b: 0, a: 1 }, camera: lse.camera, nodes: [nodes[0]],
  } as never;
  const media = { width: 1920, height: 1080, fps_num: 30, fps_den: 1, par_num: 1, par_den: 1, container: 'mp4', video_codec: 'h264', audio_sample_rate: 48000, audio_channels: 2, audio_codec: 'aac' } as never;
  const ir = compileSceneIr(scene, new Map([[chDef.id, chDef as never]]), [evA], {}, media, { timeUs: 150_000 });
  const aCompId = vo.components[1].component_id;
  const restCompId = vo.components[0].component_id;
  assert.equal(ir.nodes.find((n) => n.id.endsWith(aCompId))!.visible, true);
  assert.equal(ir.nodes.find((n) => n.id.endsWith(restCompId))!.visible, false);
});
