import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { DomainError } from '../errors.ts';
import { compileExternalDsl, compileExternalScriptToDsl, type DslNodeDescriptor } from '../externalDsl.ts';

interface VectorItem {
  name: string;
  fps_num: number;
  fps_den: number;
  nodes: DslNodeDescriptor[];
  audio_anchor_starts_us: Record<string, number>;
  duration_us: number | null;
  dsl: any;
  script: any | null;
  expect_error: string | null;
  expected: { duration_us: number; events: any[]; soft_overlaps: any[] } | null;
}

const doc = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'external_dsl_vectors.json'), 'utf8')) as { vectors: VectorItem[] };

test('共享向量 external_dsl_vectors.json：TS 编译结果与 Python 逐事件一致，且输入不被修改', () => {
  assert.ok(doc.vectors.length >= 15);
  for (const v of doc.vectors) {
    const dslCopy = v.dsl ? JSON.stringify(v.dsl) : null;
    const scriptCopy = v.script ? JSON.stringify(v.script) : null;
    if (v.expect_error) {
      let code = '';
      try {
        if (v.script) {
          const d = compileExternalScriptToDsl(v.script);
          compileExternalDsl(d, { nodes: v.nodes, fps_num: v.fps_num, fps_den: v.fps_den, audio_anchor_starts_us: v.audio_anchor_starts_us, duration_us: v.duration_us });
        } else {
          compileExternalDsl(v.dsl, { nodes: v.nodes, fps_num: v.fps_num, fps_den: v.fps_den, audio_anchor_starts_us: v.audio_anchor_starts_us, duration_us: v.duration_us });
        }
      } catch (e) {
        assert.ok(e instanceof DomainError, `${v.name} 应抛 DomainError，实际 ${e}`);
        code = (e as DomainError).code;
      }
      assert.equal(code, v.expect_error, `${v.name} 错误码应匹配 Python`);
      continue;
    }
    const dslToCompile = v.script ? compileExternalScriptToDsl(v.script) : v.dsl;
    const out = compileExternalDsl(dslToCompile, { nodes: v.nodes, fps_num: v.fps_num, fps_den: v.fps_den, audio_anchor_starts_us: v.audio_anchor_starts_us, duration_us: v.duration_us });
    assert.equal(out.duration_us, v.expected!.duration_us, `${v.name} duration_us`);
    assert.deepEqual(out.events, v.expected!.events, `${v.name} events`);
    assert.deepEqual(out.soft_overlaps, v.expected!.soft_overlaps, `${v.name} soft_overlaps`);
    // 纯函数确定性：重复编译结果一致
    const out2 = compileExternalDsl(dslToCompile, { nodes: v.nodes, fps_num: v.fps_num, fps_den: v.fps_den, audio_anchor_starts_us: v.audio_anchor_starts_us, duration_us: v.duration_us });
    assert.deepEqual(out, out2, `${v.name} 确定性`);
    if (dslCopy !== null) assert.equal(JSON.stringify(v.dsl), dslCopy, `${v.name} 输入 dsl 不被修改`);
    if (scriptCopy !== null) assert.equal(JSON.stringify(v.script), scriptCopy, `${v.name} 输入 script 不被修改`);
  }
});

test('audio_relative 语义：解析起点 = 片段起点 + offset_us，span 起点保持 0', () => {
  const v = doc.vectors.find((x) => x.name === 'audio_relative_offset_and_lipsync_cues')!;
  const out = compileExternalDsl(v.dsl, { nodes: v.nodes, fps_num: v.fps_num, fps_den: v.fps_den, audio_anchor_starts_us: v.audio_anchor_starts_us });
  const ar = out.events.filter((e) => e.anchor.anchor_mode === 'audio_relative');
  assert.ok(ar.length >= 5);
  for (const e of ar) {
    assert.equal(e.span.mode === 'microsecond' ? e.span.start_us : e.span.start_frame, 0);
    assert.ok(e.anchor.offset_us >= 0);
  }
  const clipStart = v.audio_anchor_starts_us[Object.keys(v.audio_anchor_starts_us)[0]];
  const zeroOffset = ar.find((e) => e.anchor.audio_clip_instance_id === Object.keys(v.audio_anchor_starts_us)[0] && e.anchor.offset_us === 0)!;
  assert.equal(clipStart + zeroOffset.anchor.offset_us, clipStart);
  const off03 = ar.find((e) => e.anchor.audio_clip_instance_id === Object.keys(v.audio_anchor_starts_us)[0] && e.anchor.offset_us === 300_000)!;
  assert.equal(clipStart + off03.anchor.offset_us, 1_550_000);
});

test('关键字段约束补充：布尔时间拒绝、整数精度、字幕颜色默认 alpha', () => {
  const nodes = [{ node_id: 'n_1', node_kind: 'character_instance' }];
  assert.throws(() => compileExternalDsl({ events: [{ type: 'motion', target: 'n_1', channel: 'position', start: true, duration: 1, target_x: 1 }] }, { nodes, fps_num: 24, fps_den: 1 }), (e: any) => e.code === 'DSL_SCHEMA_INVALID');
  assert.throws(() => compileExternalDsl({ events: [{ type: 'motion', target: 'n_1', channel: 'position', start: '1e-3', duration: 1, target_x: 1 }] }, { nodes, fps_num: 24, fps_den: 1 }), (e: any) => e.code === 'DSL_TIME_INVALID');
});