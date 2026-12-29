import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { graphemeClusters, layoutTextLines, sliceGraphemes, type TextLayoutInput } from '../textModel.ts';

interface GraphemeVector {
  name: string;
  input: string;
  expected_clusters: string[];
  expected_count: number;
}

interface LayoutVector {
  name: string;
  input: string;
  params: TextLayoutInput;
  expected: Record<string, unknown> & {
    lines: Array<Record<string, unknown> & { text: string; segments: Array<{ text: string }> }>;
    total_grapheme_count: number;
    truncated_graphemes: number;
    rendered_grapheme_count: number;
  };
}

const numKeys = [
  'layout_width', 'layout_height', 'content_width_px', 'content_height_px', 'line_height_px',
  'overflow_px_x', 'overflow_px_y',
];
const boolIntKeys = [
  'line_count', 'total_grapheme_count', 'rendered_grapheme_count',
  'overflow_x', 'overflow_y', 'overflowed', 'truncated', 'truncated_graphemes',
];

test('共享向量 grapheme_vectors.json：Python/TS 同源 grapheme 切分（≥14 向量，拼接不变量与逐字保护）', () => {
  const p = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'grapheme_vectors.json');
  const doc = JSON.parse(fs.readFileSync(p, 'utf8')) as { vectors: GraphemeVector[] };
  assert.ok(doc.vectors.length >= 14);
  for (const v of doc.vectors) {
    const got = graphemeClusters(v.input);
    assert.deepEqual(got, v.expected_clusters, `grapheme mismatch: ${v.name}`);
    assert.equal(got.length, v.expected_count, `count mismatch: ${v.name}`);
    assert.equal(got.join(''), v.input, `join invariant failed: ${v.name}`);
  }
  // 逐字切片不劈开 ZWJ 家庭或组合附加符
  const s = 'A👨‍👩‍👧‍👦e\u0301❤️🇨🇳';
  for (let n = 0; n <= 5; n++) {
    const part = sliceGraphemes(s, n);
    assert.equal(graphemeClusters(part).length, n);
  }
});

test('共享向量 text_layout_vectors.json：Python/TS 纯排版规则逐字段一致（≥12 向量）', () => {
  const p = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'text_layout_vectors.json');
  const doc = JSON.parse(fs.readFileSync(p, 'utf8')) as {
    default_width: number;
    width_map: Record<string, number>;
    vectors: LayoutVector[];
  };
  assert.ok(doc.vectors.length >= 12);
  const measure = (s: string): number => doc.width_map[s] ?? doc.default_width;

  for (const v of doc.vectors) {
    const got = layoutTextLines(v.input, v.params, measure);
    for (const k of numKeys) {
      assert.ok(Math.abs((got as unknown as Record<string, number>)[k] - (v.expected as Record<string, number>)[k]) < 1e-6, `${v.name} numeric mismatch ${k}`);
    }
    for (const k of boolIntKeys) {
      assert.equal((got as unknown as Record<string, unknown>)[k], v.expected[k], `${v.name} flag/int mismatch ${k}`);
    }
    assert.equal(got.lines.length, v.expected.lines.length, `${v.name} line count`);
    for (let i = 0; i < got.lines.length; i++) {
      const gl = got.lines[i];
      const el = v.expected.lines[i];
      assert.equal(gl.text, el.text, `${v.name} line[${i}] text`);
      assert.equal(gl.line_index, el.line_index);
      assert.equal(gl.source_start_char, el.source_start_char);
      assert.equal(gl.source_end_char, el.source_end_char);
      assert.equal(gl.is_truncated, el.is_truncated);
      assert.ok(Math.abs(gl.x_offset - (el.x_offset as number)) < 1e-6, `${v.name} line[${i}] x_offset`);
      assert.ok(Math.abs(gl.y_offset - (el.y_offset as number)) < 1e-6, `${v.name} line[${i}] y_offset`);
      assert.ok(Math.abs(gl.width_px - (el.width_px as number)) < 1e-6, `${v.name} line[${i}] width_px`);
      assert.equal(gl.segments.map((s) => s.text).join(''), gl.text, `${v.name} segment concat invariant`);
      assert.equal(gl.segments.length, el.segments.length);
    }
  }
});
