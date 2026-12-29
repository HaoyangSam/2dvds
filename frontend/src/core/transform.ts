/** 与 Python core/transform.py 对齐的纯二维变换内核。 */
import type { Affine2D, DisplaySize, GeometrySize, HierarchyNode, Transform2D } from '../types/core.ts';
import { DomainError } from './errors.ts';

export type Matrix6 = [number, number, number, number, number, number];
export const IDENTITY: Matrix6 = [1, 0, 0, 1, 0, 0];

export function matrixToAffine(m: Matrix6): Affine2D {
  return { a: m[0], b: m[1], c: m[2], d: m[3], e: m[4], f: m[5] };
}

export function affineToMatrix(a: Affine2D): Matrix6 {
  return [a.a, a.b, a.c, a.d, a.e, a.f];
}
const EPSILON = 1e-12;

function cleanZero(v: number): number {
  return Math.abs(v) < 1e-15 ? 0 : v;
}

export function translation(tx: number, ty: number): Matrix6 {
  return [1, 0, 0, 1, tx, ty];
}

export function scale(sx: number, sy: number): Matrix6 {
  return [sx, 0, 0, sy, 0, 0];
}

export function rotationDeg(degrees: number): Matrix6 {
  const rad = degrees * (Math.PI / 180.0);
  const c = cleanZero(Math.cos(rad));
  const s = cleanZero(Math.sin(rad));
  return [c, s, -s, c, 0, 0];
}

export function multiply(left: Matrix6, right: Matrix6): Matrix6 {
  const [a1, b1, c1, d1, e1, f1] = left;
  const [a2, b2, c2, d2, e2, f2] = right;
  return [
    cleanZero(a1 * a2 + c1 * b2),
    cleanZero(b1 * a2 + d1 * b2),
    cleanZero(a1 * c2 + c1 * d2),
    cleanZero(b1 * c2 + d1 * d2),
    cleanZero(a1 * e2 + c1 * f2 + e1),
    cleanZero(b1 * e2 + d1 * f2 + f1),
  ];
}

export function compose(...matrices: Matrix6[]): Matrix6 {
  let result: Matrix6 = IDENTITY;
  for (const m of matrices) result = multiply(result, m);
  return result;
}

export function determinant(m: Matrix6): number {
  return m[0] * m[3] - m[2] * m[1];
}

export function inverse(m: Matrix6): Matrix6 {
  const det = determinant(m);
  if (Math.abs(det) < EPSILON) {
    throw new DomainError('INVALID_TRANSFORM', '变换矩阵不可逆（可能缩放值为 0），无法计算保持世界位置的局部矩阵', {
      category: 'transform',
      source: 'transform',
      details: { determinant: String(det) },
    });
  }
  const [a, b, c, d, e, f] = m;
  return [
    cleanZero(d / det),
    cleanZero(-b / det),
    cleanZero(-c / det),
    cleanZero(a / det),
    cleanZero((c * f - d * e) / det),
    cleanZero((b * e - a * f) / det),
  ];
}

export function applyToPoint(m: Matrix6, x: number, y: number): [number, number] {
  const [a, b, c, d, e, f] = m;
  return [cleanZero(a * x + c * y + e), cleanZero(b * x + d * y + f)];
}

export function localMatrix(t: Transform2D, g: GeometrySize): Matrix6 {
  const pivotX = t.anchor_x * g.base_width;
  const pivotY = t.anchor_y * g.base_height;
  return compose(
    translation(t.x, t.y),
    rotationDeg(t.rotation),
    scale(t.scale_x, t.scale_y),
    translation(-pivotX, -pivotY),
  );
}

export function computeDisplaySize(g: GeometrySize, t: Transform2D): DisplaySize {
  return {
    display_width: g.base_width * Math.abs(t.scale_x),
    display_height: g.base_height * Math.abs(t.scale_y),
  };
}

export function scalesForDisplaySize(
  g: GeometrySize,
  t: Transform2D,
  input: { newDisplayWidth?: number; newDisplayHeight?: number },
): [number, number] {
  const wIn = input.newDisplayWidth;
  const hIn = input.newDisplayHeight;
  if (wIn === undefined && hIn === undefined) {
    throw new DomainError('INVALID_DISPLAY_SIZE', '至少提供 newDisplayWidth 或 newDisplayHeight 之一', { source: 'transform' });
  }
  if ((wIn !== undefined && wIn < 0) || (hIn !== undefined && hIn < 0)) {
    throw new DomainError('INVALID_DISPLAY_SIZE', '显示尺寸不能为负数', { source: 'transform' });
  }
  const sxSign = t.scale_x < 0 ? -1 : 1;
  const sySign = t.scale_y < 0 ? -1 : 1;
  if (t.lock_aspect_ratio) {
    const baseRatio = g.base_height / g.base_width;
    let w: number;
    let h: number;
    if (wIn !== undefined) {
      w = wIn;
      h = w * baseRatio;
    } else {
      h = hIn as number;
      w = h / baseRatio;
    }
    return [sxSign * (w / g.base_width), sySign * (h / g.base_height)];
  }
  const sx = wIn !== undefined ? sxSign * (wIn / g.base_width) : t.scale_x;
  const sy = hIn !== undefined ? sySign * (hIn / g.base_height) : t.scale_y;
  return [sx, sy];
}

export function scaleForDisplayWidth(g: GeometrySize, t: Transform2D, newDisplayWidth: number): number {
  return scalesForDisplaySize(g, t, { newDisplayWidth })[0];
}

export function reparentLocalMatrix(
  oldWorld: Matrix6,
  oldLocal: Matrix6,
  newParentWorld: Matrix6 | null,
  keepWorldTransform: boolean = true,
): Matrix6 {
  if (!keepWorldTransform) return oldLocal;
  const parentInv = newParentWorld !== null ? inverse(newParentWorld) : IDENTITY;
  return multiply(parentInv, oldWorld);
}

function buildIndex(nodes: HierarchyNode[]): Map<string, HierarchyNode> {
  const index = new Map<string, HierarchyNode>();
  for (const node of nodes) {
    if (index.has(node.id)) {
      throw new DomainError('HIERARCHY_DUPLICATE_ID', `层级中存在重复节点 ID：${node.id}`, { source: 'transform' });
    }
    index.set(node.id, node);
  }
  for (const node of index.values()) {
    if (node.parent_id !== null && !index.has(node.parent_id)) {
      throw new DomainError('HIERARCHY_PARENT_NOT_FOUND', `节点 ${node.id} 的父节点 ${node.parent_id} 不存在`, { source: 'transform' });
    }
    if (node.parent_id === node.id) {
      throw new DomainError('HIERARCHY_CYCLE', `节点 ${node.id} 不能将自身设为父级`, { source: 'transform' });
    }
  }
  return index;
}

export function evaluateHierarchy(nodes: HierarchyNode[]): Map<string, Matrix6> {
  const index = buildIndex(nodes);
  const memo = new Map<string, Matrix6>();
  const visiting = new Set<string>();

  const visit = (nodeId: string): Matrix6 => {
    const cached = memo.get(nodeId);
    if (cached) return cached;
    if (visiting.has(nodeId)) {
      throw new DomainError('HIERARCHY_CYCLE', `检测到父子循环引用（涉及节点 ${nodeId}）`, { source: 'transform' });
    }
    visiting.add(nodeId);
    const node = index.get(nodeId)!;
    const lm = localMatrix(node.transform, node.geometry);
    const wm = node.parent_id === null ? lm : multiply(visit(node.parent_id), lm);
    visiting.delete(nodeId);
    memo.set(nodeId, wm);
    return wm;
  };

  for (const nodeId of Array.from(index.keys()).sort()) visit(nodeId);
  return memo;
}

export function validateParentAssignment(nodes: HierarchyNode[], childId: string, newParentId: string | null): void {
  const index = buildIndex(nodes);
  if (!index.has(childId)) {
    throw new DomainError('HIERARCHY_NODE_NOT_FOUND', `子节点 ${childId} 不存在`, { source: 'transform' });
  }
  const copies = nodes.map((n) => (n.id === childId ? { ...n, parent_id: newParentId } : { ...n }));
  evaluateHierarchy(copies);
}

function compareNodes(a: HierarchyNode, b: HierarchyNode): number {
  if (a.layer_order !== b.layer_order) return a.layer_order - b.layer_order;
  return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
}

export function layeredDepthFirstOrder(nodes: HierarchyNode[]): string[] {
  const index = buildIndex(nodes);
  evaluateHierarchy(nodes);
  const childrenMap = new Map<string | null, HierarchyNode[]>();
  for (const node of index.values()) {
    const key = node.parent_id;
    const list = childrenMap.get(key) ?? [];
    list.push(node);
    childrenMap.set(key, list);
  }
  for (const list of childrenMap.values()) list.sort(compareNodes);
  const result: string[] = [];
  const walk = (node: HierarchyNode): void => {
    result.push(node.id);
    for (const child of childrenMap.get(node.id) ?? []) walk(child);
  };
  for (const root of childrenMap.get(null) ?? []) walk(root);
  return result;
}
