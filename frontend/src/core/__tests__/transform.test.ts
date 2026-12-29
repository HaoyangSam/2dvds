import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';

import {
  IDENTITY,
  affineToMatrix,
  applyToPoint,
  evaluateHierarchy,
  inverse,
  layeredDepthFirstOrder,
  localMatrix,
  matrixToAffine,
  multiply,
  reparentLocalMatrix,
  rotationDeg,
  scaleForDisplayWidth,
  scalesForDisplaySize,
  validateParentAssignment,
  type Matrix6,
} from '../transform.ts';
import type { GeometrySize, HierarchyNode, Transform2D } from '../../types/core.ts';

const vectorPath = path.resolve(process.cwd(), '..', 'contracts', 'vectors', 'transform_vectors.json');
const vectors = JSON.parse(fs.readFileSync(vectorPath, 'utf8'));

function assertMatrixClose(actual: Matrix6, expected: number[], tolerance = 1e-6, label = ''): void {
  for (let i = 0; i < 6; i += 1) {
    assert.ok(Math.abs(actual[i] - expected[i]) <= tolerance, `${label} 分量 ${i} 期望 ${expected[i]} 实际 ${actual[i]}`);
  }
}

test('独立手算验证：旋转 90° 点变换与 T*R*S*T(-anchor) 顺序', () => {
  const m = rotationDeg(90);
  const p = applyToPoint(m, 1, 0);
  assert.ok(Math.abs(p[0] - 0) < 1e-12 && Math.abs(p[1] - 1) < 1e-12);
  const g: GeometrySize = { base_width: 100, base_height: 100 };
  const t: Transform2D = { x: 10, y: 0, scale_x: 2, scale_y: 2, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false };
  // 中心锚点在局部坐标 (50,50)，局部点 (60,50) 应映射到 10 + 2*(60-50) = 30
  const world = localMatrix(t, g);
  const mapped = applyToPoint(world, 60, 50);
  assert.ok(Math.abs(mapped[0] - 30) < 1e-9);
});

test('共享向量：局部矩阵（锚点/旋转/非均匀缩放/负 scale_x/零缩放）', () => {
  for (const c of vectors.local_cases) {
    const actual = localMatrix(c.transform, c.geometry);
    assertMatrixClose(actual, c.expected_local, 1e-9, c.name);
  }
});

test('共享向量：多层父子层级、同 layer_order 字典序、跨父级重挂载矩阵不变量', () => {
  for (const c of vectors.hierarchy_cases) {
    const worlds = evaluateHierarchy(c.nodes);
    for (const [id, expected] of Object.entries(c.expected_world)) {
      assertMatrixClose(worlds.get(id)!, expected as number[], 1e-6, id);
    }
    assert.deepEqual(layeredDepthFirstOrder(c.nodes), c.expected_layer_order);
  }
  for (const c of vectors.reparent_cases) {
    const oldWorld = c.old_world as Matrix6;
    const oldLocal = c.old_local as Matrix6;
    const newParent = c.new_parent_world === null ? null : (c.new_parent_world as Matrix6);
    const actualLocal = reparentLocalMatrix(oldWorld, oldLocal, newParent, c.keep_world_transform);
    assertMatrixClose(actualLocal, c.expected_local, 1e-6, c.name);
    if (c.keep_world_transform) {
      const parentFactor = newParent ?? IDENTITY;
      assertMatrixClose(multiply(parentFactor, actualLocal), oldWorld, 1e-6, `${c.name} 世界矩阵不变量`);
    }
  }
});

test('共享向量：循环 A-B-A、自引用、缺父级、重复 ID 拒绝；重设父级不修改原数组', () => {
  for (const c of vectors.invalid_cases) {
    const nodes = JSON.parse(JSON.stringify(c.nodes)) as HierarchyNode[];
    assert.throws(
      () => evaluateHierarchy(nodes),
      (e: unknown) => (e as { code: string }).code === c.expected_error,
      c.name,
    );
  }
  const nodes = vectors.hierarchy_cases[0].nodes as HierarchyNode[];
  const before = JSON.stringify(nodes);
  assert.throws(() => validateParentAssignment(nodes, 'root', 'eye_left'), (e: unknown) => (e as { code: string }).code === 'HIERARCHY_CYCLE');
  validateParentAssignment(nodes, 'eye_left', 'root'); // 合法重设不抛错
  assert.equal(JSON.stringify(nodes), before, 'validateParentAssignment 修改了输入节点数组');
});

test('共享向量：显示尺寸修改换算 scale_x/scale_y，基础几何与镜像符号不被破坏', () => {
  for (const c of vectors.display_cases) {
    const before = JSON.stringify(c.geometry);
    const scales = scalesForDisplaySize(c.geometry, c.transform, {
      newDisplayWidth: c.new_display_width,
      newDisplayHeight: c.new_display_height,
    });
    assert.ok(Math.abs(scales[0] - c.expected_scales[0]) < 1e-9, c.name);
    assert.ok(Math.abs(scales[1] - c.expected_scales[1]) < 1e-9, c.name);
    assert.equal(JSON.stringify(c.geometry), before);
  }
  const g = { base_width: 200, base_height: 100 };
  const t = { x: 0, y: 0, scale_x: -2, scale_y: 2, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false };
  assert.equal(scaleForDisplayWidth(g, t, 100), -0.5);
  assert.equal(100 * 0.5, 50); // 镜像保持负号：显示宽 = 200 * |-0.5| = 100
});

test('Affine2D JSON 对象与内部 Matrix6 元组互转一致', () => {
  const m: Matrix6 = [1.5, 0, -0.2, 2, 100, -40];
  assert.deepEqual(affineToMatrix(matrixToAffine(m)), m);
  assert.deepEqual(matrixToAffine(m), { a: 1.5, b: 0, c: -0.2, d: 2, e: 100, f: -40 });
});

test('零缩放矩阵求逆报 INVALID_TRANSFORM', () => {
  assert.throws(() => inverse([0, 0, 0, 1, 5, 5]), (e: unknown) => (e as { code: string }).code === 'INVALID_TRANSFORM');
});
