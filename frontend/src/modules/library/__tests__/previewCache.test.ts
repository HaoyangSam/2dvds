import assert from 'node:assert/strict';
import test from 'node:test';

import { PreviewBlobLruCache } from '../previewCache.ts';

test('LRU 预览缓存严格不超字节预算和条目上限，淘汰最久未使用项并触发释放回调', () => {
  const disposed: string[] = [];
  const cache = new PreviewBlobLruCache({
    max_bytes: 1024,
    max_entries: 100,
    onEvict: (k) => disposed.push(k),
  });

  cache.set('a', 'A', 400);
  cache.set('b', 'B', 400);
  // 触碰 a 使其成为 MRU
  assert.equal(cache.get('a'), 'A');
  // 再插 400 → 总 1200 > 1024，应淘汰最旧的 b 而非刚访问的 a
  cache.set('c', 'C', 400);
  assert.equal(cache.has('a'), true);
  assert.equal(cache.has('b'), false);
  assert.equal(cache.has('c'), true);
  assert.ok(cache.totalBytes <= 1024);
  assert.deepEqual(disposed, ['b']);

  // 连续插入 500 个 10 字节条目，验证 max_entries=50 上限
  const c2 = new PreviewBlobLruCache({ max_bytes: 10_000_000, max_entries: 50, onEvict: (k) => disposed.push(k) });
  for (let i = 0; i < 500; i += 1) c2.set(`k${i}`, i, 10);
  assert.equal(c2.size, 50);
  assert.equal(c2.totalBytes, 500);
  assert.equal(c2.has('k0'), false);
  assert.equal(c2.has('k499'), true);
});

test('覆盖同 key 更新字节计数；单项超预算直接拒绝缓存；clear 释放全部', () => {
  const disposed: string[] = [];
  const cache = new PreviewBlobLruCache({ max_bytes: 1000, max_entries: 10, onEvict: (k) => disposed.push(k) });
  cache.set('x', 1, 600);
  cache.set('x', 2, 300);
  assert.equal(cache.totalBytes, 300);
  assert.equal(cache.size, 1);
  assert.equal(cache.get('x'), 2);

  cache.set('too-big', 99, 2000);
  assert.equal(cache.has('too-big'), false);
  assert.equal(cache.totalBytes, 300);

  cache.clear();
  assert.equal(cache.size, 0);
  assert.equal(cache.totalBytes, 0);
  assert.deepEqual(disposed, ['x', 'x']);
});
