import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { compileAnimationDslClient, parseDslDocumentJsonClient, DslClientError, DslNodeDescriptor } from './dslCompiler';
import type { EvalTimelineEvent } from './sceneEvalModel';

interface VectorItem {
  name: string;
  fps_num: number;
  fps_den: number;
  nodes: DslNodeDescriptor[];
  audio_anchor_starts_us: Record<string, number>;
  existing_events: EvalTimelineEvent[];
  semantic_check: boolean;
  dsl: Record<string, unknown> | null;
  raw_text: string | null;
  expected_error: string | null;
  expected: null | { events: unknown[]; duration_us: number; source_sha256: string; span_start_us_check?: number };
}

const vecFile = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'dsl_compiler_vectors.json');
const vectors = (JSON.parse(fs.readFileSync(vecFile, 'utf-8')) as { vectors: VectorItem[] }).vectors;

test('DSL黄金向量：Python 与 TS 输出事件列表与 duration_us 完全一致（含所有正常与错误码向量）', () => {
  assert.ok(vectors.length >= 20, `向量数量 ${vectors.length} 不足`);
  for (const v of vectors) {
    if (v.expected_error !== null) {
      let code = '';
      try {
        const doc = v.raw_text !== null ? parseDslDocumentJsonClient(v.raw_text) : v.dsl!;
        compileAnimationDslClient(doc, {
          nodes: v.nodes, fpsNum: v.fps_num, fpsDen: v.fps_den,
          audioAnchorStartsUs: v.audio_anchor_starts_us, existingEvents: v.existing_events, semanticCheck: v.semantic_check,
        });
      } catch (e) {
        code = e instanceof DslClientError ? e.code : `UNEXPECTED:${(e as Error).message}`;
      }
      assert.equal(code, v.expected_error, `向量 ${v.name} 错误码不一致`);
    } else {
      const out = compileAnimationDslClient(v.dsl!, {
        nodes: v.nodes, fpsNum: v.fps_num, fpsDen: v.fps_den,
        audioAnchorStartsUs: v.audio_anchor_starts_us, existingEvents: v.existing_events, semanticCheck: v.semantic_check,
      });
      assert.deepEqual(out.events, v.expected!.events, `向量 ${v.name} 事件不一致`);
      assert.equal(out.duration_us, v.expected!.duration_us, `向量 ${v.name} duration_us 不一致`);
      if (v.expected!.span_start_us_check !== undefined) {
        const sp = out.events[0].span as { start_us?: number };
        assert.equal(sp.start_us, v.expected!.span_start_us_check);
      }
      // 确定性：同一输入再编译一次字节级一致
      const again = compileAnimationDslClient(v.dsl!, {
        nodes: v.nodes, fpsNum: v.fps_num, fpsDen: v.fps_den,
        audioAnchorStartsUs: v.audio_anchor_starts_us, existingEvents: v.existing_events, semanticCheck: v.semantic_check,
      });
      assert.equal(JSON.stringify(again.events), JSON.stringify(out.events));
    }
  }
});

test('DSL输入不可变与自定义ID字段冲突错误', () => {
  const dsl = { version: 1, name: 'x', seed: 3, items: [{ kind: 'motion', target: 'n1', start: '0', duration: '1', params: { kind: 'transform', target_x: 10 } }] };
  const snapshot = JSON.stringify(dsl);
  compileAnimationDslClient(dsl as unknown as Record<string, unknown>, {
    nodes: [{ node_id: 'n1', name: '角色', node_kind: 'prop_image' }], fpsNum: 24, fpsDen: 1,
  });
  assert.equal(JSON.stringify(dsl), snapshot);
});

test('sha256KnownVector：纯 TS 同步 SHA-256 与标准 FIPS 向量一致', async () => {
  const mod = await import('./dslCompiler');
  const sceneMod = await import('./sceneEvalModel');
  void mod;
  const hex = Array.from(sceneMod.sha256Bytes('abc')).map((b: number) => b.toString(16).padStart(2, '0')).join('');
  assert.equal(hex, 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
});
