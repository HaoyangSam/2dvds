import assert from 'node:assert/strict';
import test from 'node:test';

import { DomainError } from '../../core/errors.ts';
import { applyChanges, applyPatch, createPatch } from '../patch.ts';

test('createPatch / applyChanges：正逆变换不修改原对象并精确恢复新增与删除的键', () => {
  const before = Object.freeze({ name: '初始', count: 1, keep: true, removeMe: '待删', nested: { x: 1 } });
  const snapshotJson = JSON.stringify(before);
  const after = Object.freeze({ name: '修改后', count: 2, keep: true, addedLater: '新键', nested: { x: 99 } });

  const patch = createPatch(before, after);
  assert.equal(patch.length, 5);
  const fields = patch.map((c) => c.field).sort();
  assert.deepEqual(fields, ['addedLater', 'count', 'name', 'nested', 'removeMe']);

  const forward = applyChanges(before, patch, 'forward');
  assert.deepEqual(forward, { name: '修改后', count: 2, keep: true, nested: { x: 99 }, addedLater: '新键' });
  assert.equal(Object.prototype.hasOwnProperty.call(forward, 'removeMe'), false);

  const back = applyChanges(forward, patch, 'inverse');
  assert.deepEqual(back, JSON.parse(snapshotJson));
  assert.equal(Object.prototype.hasOwnProperty.call(back, 'addedLater'), false);

  // 原对象完全未被修改
  assert.equal(JSON.stringify(before), snapshotJson);
  assert.deepEqual(after.nested, { x: 99 });

  // 修改 patch 或外部值不会反向污染原 state（深拷贝隔离）
  const nestedChange = patch.find((c) => c.field === 'nested');
  assert.ok(nestedChange);
  (nestedChange.after as { x: number }).x = 12345;
  assert.deepEqual(forward.nested, { x: 99 });
});

test('createPatch：无差异时返回空数组', () => {
  const s = { a: 1, b: [1, 2, { k: 'v' }] };
  assert.deepEqual(createPatch(s, { ...s, b: [1, 2, { k: 'v' }] }), []);
});

test('applyPatch：非变异局部合并与不可变键保护', () => {
  const base = Object.freeze({ a: 1, b: 2 });
  const next = applyPatch(base, { b: 30 });
  assert.deepEqual(next, { a: 1, b: 30 });
  assert.deepEqual(base, { a: 1, b: 2 });

  const malicious = JSON.parse('{"__proto__": {"polluted": true}, "constructor": {"x": 1}}') as Record<string, unknown>;
  assert.throws(
    () => applyPatch(base, malicious),
    (err: unknown) => err instanceof DomainError && err.code === 'PATCH_FORBIDDEN_KEY',
  );
  assert.equal(({} as Record<string, unknown>).polluted, undefined);
});
