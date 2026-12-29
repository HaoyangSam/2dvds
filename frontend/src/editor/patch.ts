/** 不可变补丁计算与正反应用纯函数内核（1A-4）。 */
import { DomainError } from '../core/errors.ts';

const FORBIDDEN_KEYS = new Set(['__proto__', 'prototype', 'constructor']);

/** 单字段变更：显式记录变更前后 key 是否存在，保证新增/删除字段均可精确逆操作。 */
export interface FieldChange {
  field: string;
  existed_before: boolean;
  before: unknown;
  existed_after: boolean;
  after: unknown;
}

function assertSafeKey(key: string): void {
  if (FORBIDDEN_KEYS.has(key)) {
    throw new DomainError('PATCH_FORBIDDEN_KEY', `补丁字段名不允许使用保留属性键：${key}`, {
      category: 'security',
      source: 'editor_patch',
    });
  }
}

function setOwn(target: Record<string, unknown>, key: string, value: unknown): void {
  assertSafeKey(key);
  Object.defineProperty(target, key, {
    value,
    enumerable: true,
    writable: true,
    configurable: true,
  });
}

export function cloneValue<T>(value: T): T {
  return structuredClone(value);
}

function deepEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, i) => deepEqual(item, b[i]));
  }
  if (typeof a === 'object' && typeof b === 'object') {
    const ka = Object.keys(a as Record<string, unknown>);
    const kb = Object.keys(b as Record<string, unknown>);
    if (ka.length !== kb.length) return false;
    const rb = b as Record<string, unknown>;
    return ka.every((k) => Object.prototype.hasOwnProperty.call(rb, k) && deepEqual((a as Record<string, unknown>)[k], rb[k]));
  }
  return false;
}

/** 对比两个对象状态，生成覆盖全部变更字段的正向补丁（不改变输入对象）。 */
export function createPatch(before: object, after: object): FieldChange[] {
  if (before === null || after === null || typeof before !== 'object' || typeof after !== 'object') {
    throw new DomainError('PATCH_NON_OBJECT_TARGET', 'createPatch 仅支持普通对象状态', {
      source: 'editor_patch',
    });
  }
  const b = before as Record<string, unknown>;
  const a = after as Record<string, unknown>;
  const keys = Array.from(new Set([...Object.keys(b), ...Object.keys(a)])).sort();
  const out: FieldChange[] = [];
  for (const key of keys) {
    assertSafeKey(key);
    const existedBefore = Object.prototype.hasOwnProperty.call(b, key);
    const existedAfter = Object.prototype.hasOwnProperty.call(a, key);
    if (existedBefore !== existedAfter || !deepEqual(b[key], a[key])) {
      out.push({
        field: key,
        existed_before: existedBefore,
        before: existedBefore ? cloneValue(b[key]) : undefined,
        existed_after: existedAfter,
        after: existedAfter ? cloneValue(a[key]) : undefined,
      });
    }
  }
  return out;
}

/** 应用正向（forward）或逆向（inverse）字段变更序列，始终返回新对象且不修改原 state。 */
export function applyChanges<T extends object>(
  state: T,
  changes: readonly FieldChange[],
  direction: 'forward' | 'inverse',
): T {
  const next: Record<string, unknown> = { ...(state as Record<string, unknown>) };
  // 逆向回放必须倒序执行，否则同一字段连续修改时后一次旧值会覆盖前一次旧值
  const ordered = direction === 'forward' ? changes : [...changes].reverse();
  for (const ch of ordered) {
    assertSafeKey(ch.field);
    const existed = direction === 'forward' ? ch.existed_after : ch.existed_before;
    const val = direction === 'forward' ? ch.after : ch.before;
    if (existed) {
      setOwn(next, ch.field, cloneValue(val));
    } else {
      delete next[ch.field];
    }
  }
  return next as T;
}

/** 便利接口：按部分字段补丁生成新对象（非变异），字段值深拷贝防外部别名污染。 */
export function applyPatch<T extends object>(state: T, patch: Readonly<Record<string, unknown>>): T {
  const next: Record<string, unknown> = { ...(state as Record<string, unknown>) };
  for (const [key, value] of Object.entries(patch)) {
    assertSafeKey(key);
    setOwn(next, key, cloneValue(value));
  }
  return next as T;
}
