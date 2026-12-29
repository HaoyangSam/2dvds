import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import { computeDisplaySize, scalesForDisplaySize } from '../transform.ts';
import type { GeometrySize, Transform2D } from '../../types/core.ts';

const vectorPath = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'display_size_vectors.json');
const doc = JSON.parse(fs.readFileSync(vectorPath, 'utf8')) as {
  tolerance: number;
  cases: Array<{
    name: string;
    geometry: { base_width: number; base_height: number };
    transform: { scale_x: number; scale_y: number; lock_aspect_ratio: boolean };
    input: { new_display_width?: number; new_display_height?: number };
    expected: { scale_x: number; scale_y: number; display_width: number; display_height: number; base_width: number; base_height: number };
  }>;
};

test('显示尺寸换算共享向量（Python/TS 同源）：镜像符号保留、锁比例联动、base 几何不变，误差 <1e-6', () => {
  assert.equal(doc.cases.length, 5);
  for (const c of doc.cases) {
    const g: GeometrySize = { ...c.geometry };
    const t: Transform2D = {
      x: 0, y: 0, rotation: 0, anchor_x: 0.5, anchor_y: 0.5,
      scale_x: c.transform.scale_x, scale_y: c.transform.scale_y, lock_aspect_ratio: c.transform.lock_aspect_ratio,
    };
    const [sx, sy] = scalesForDisplaySize(g, t, {
      newDisplayWidth: c.input.new_display_width,
      newDisplayHeight: c.input.new_display_height,
    });
    assert.ok(Math.abs(sx - c.expected.scale_x) < doc.tolerance, `${c.name} scale_x ${sx} vs ${c.expected.scale_x}`);
    assert.ok(Math.abs(sy - c.expected.scale_y) < doc.tolerance, `${c.name} scale_y ${sy} vs ${c.expected.scale_y}`);
    const disp = computeDisplaySize(g, { ...t, scale_x: sx, scale_y: sy });
    assert.ok(Math.abs(disp.display_width - c.expected.display_width) < doc.tolerance, `${c.name} display_width`);
    assert.ok(Math.abs(disp.display_height - c.expected.display_height) < doc.tolerance, `${c.name} display_height`);
    assert.equal(g.base_width, c.expected.base_width);
    assert.equal(g.base_height, c.expected.base_height);
  }
});
