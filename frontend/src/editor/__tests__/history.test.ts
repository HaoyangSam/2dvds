import assert from 'node:assert/strict';
import test from 'node:test';

import { HistoryStack } from '../history.ts';

interface DocState extends Record<string, unknown> {
  value: number;
  label: string;
}

test('上限 100 步：压入 120 步后仅保留最近 100 步，全部撤销恰好回到第 20 步状态', () => {
  const stack = new HistoryStack();
  let cur: DocState = { value: 0, label: 'v0' };
  for (let i = 1; i <= 120; i++) {
    cur = stack.record(cur, { value: i, label: `v${i}` }, { label: `step_${i}` });
  }
  assert.equal(stack.undoCount, 100);
  assert.equal(stack.redoCount, 0);

  for (let i = 0; i < 100; i++) {
    cur = stack.undo(cur).state;
  }
  assert.equal(stack.undoCount, 0);
  assert.equal(cur.value, 20);
  assert.equal(cur.label, 'v20');

  // 第 101 次撤销为空操作，返回原对象引用
  const emptyRes = stack.undo(cur);
  assert.equal(emptyRes.applied, false);
  assert.equal(emptyRes.state, cur);
});

test('merge_key 500ms 合并窗口：窗口内合并为一步且一次撤销回初始值，边界与滑动窗口精确', () => {
  const stack = new HistoryStack({ now: () => 0 });
  let cur: DocState = { value: 0, label: 'start' };

  // 显式时间：0ms、200ms、700ms（距上次 500ms 恰好等于窗口 → 合并），合并后 timestamp 更新为 700ms
  cur = stack.record(cur, { value: 1, label: 'a' }, { merge_key: 'title', now_ms: 0, label: '首次输入' });
  cur = stack.record(cur, { value: 2, label: 'ab' }, { merge_key: 'title', now_ms: 200, label: '追加1' });
  cur = stack.record(cur, { value: 3, label: 'abc' }, { merge_key: 'title', now_ms: 700, label: '追加2' });
  assert.equal(stack.undoCount, 1);

  // 701ms 相对上次合并时间 700ms 仅差 1ms → 继续合并（验证滑动窗口）
  cur = stack.record(cur, { value: 4, label: 'abcd' }, { merge_key: 'title', now_ms: 701 });
  assert.equal(stack.undoCount, 1);

  // 1202ms 相对上次 701ms 差 501ms > 500ms → 新起一步
  cur = stack.record(cur, { value: 5, label: 'abcde' }, { merge_key: 'title', now_ms: 1202, label: '超时新步' });
  assert.equal(stack.undoCount, 2);

  // 一次撤销直接回到最早的 'start' 之前状态？注意 1202 是新起的一步，先撤销它回到 abcd，再一次撤销合并块回到 start
  let r = stack.undo(cur);
  assert.equal(r.applied, true);
  cur = r.state;
  assert.equal(cur.label, 'abcd');
  r = stack.undo(cur);
  cur = r.state;
  assert.equal(cur.label, 'start');
  assert.equal(cur.value, 0);
  assert.equal(stack.undoCount, 0);
  assert.equal(stack.redoCount, 2);

  // 重做两步按序恢复
  cur = stack.redo(cur).state;
  assert.equal(cur.label, 'abcd');
  cur = stack.redo(cur).state;
  assert.equal(cur.label, 'abcde');
  assert.equal(stack.canRedo, false);
});

test('merge_key 为空/null 或不同 key 或时间倒退时不合并', () => {
  const stack = new HistoryStack();
  let cur: DocState = { value: 0, label: '0' };
  cur = stack.record(cur, { value: 1, label: '1' }, { merge_key: null, now_ms: 100 });
  cur = stack.record(cur, { value: 2, label: '2' }, { merge_key: null, now_ms: 110 });
  assert.equal(stack.undoCount, 2);

  cur = stack.record(cur, { value: 3, label: '3' }, { merge_key: '', now_ms: 120 });
  cur = stack.record(cur, { value: 4, label: '4' }, { merge_key: '', now_ms: 130 });
  assert.equal(stack.undoCount, 4);

  cur = stack.record(cur, { value: 5, label: '5' }, { merge_key: 'a', now_ms: 200 });
  cur = stack.record(cur, { value: 6, label: '6' }, { merge_key: 'b', now_ms: 210 });
  assert.equal(stack.undoCount, 6);

  // 时间倒退（比栈顶 timestamp 小）不合并，避免乱序覆盖
  cur = stack.record(cur, { value: 7, label: '7' }, { merge_key: 'b', now_ms: 150 });
  assert.equal(stack.undoCount, 7);
});

test('合并窗口内连续修改同一字段折叠首尾值，且改回原值时净零变化不留下空撤销步骤', () => {
  const stack = new HistoryStack();
  let cur: DocState = { value: 0, label: '' };
  cur = stack.record(cur, { value: 0, label: 'h' }, { merge_key: 'typing', now_ms: 0 });
  cur = stack.record(cur, { value: 0, label: 'he' }, { merge_key: 'typing', now_ms: 100 });
  cur = stack.record(cur, { value: 0, label: 'hel' }, { merge_key: 'typing', now_ms: 200 });
  assert.equal(stack.undoCount, 1);
  const undone = stack.undo(cur);
  assert.equal(undone.state.label, '');
  assert.equal(undone.applied, true);

  // 输入后又删除回原值（净变化为零）→ 合并后不留下空步骤
  let cur2: DocState = { value: 0, label: 'fixed' };
  cur2 = stack.record(cur2, { value: 0, label: 'fixedX' }, { merge_key: 'typing2', now_ms: 1000 });
  cur2 = stack.record(cur2, { value: 0, label: 'fixed' }, { merge_key: 'typing2', now_ms: 1100 });
  assert.equal(stack.undoCount, 0);
});

test('新编辑清空 redo；空补丁入栈视为无操作不清空 redo', () => {
  const stack = new HistoryStack();
  let cur: DocState = { value: 0, label: '0' };
  cur = stack.record(cur, { value: 1, label: '1' }, { now_ms: 1 });
  cur = stack.record(cur, { value: 2, label: '2' }, { now_ms: 1000 });

  cur = stack.undo(cur).state;
  cur = stack.undo(cur).state;
  assert.equal(cur.value, 0);
  assert.equal(stack.undoCount, 0);
  assert.equal(stack.redoCount, 2);

  // 空补丁压栈不清除 redo
  stack.pushChanges([], { now_ms: 2000 });
  assert.equal(stack.redoCount, 2);

  // 新有效编辑清空 redo，形成新分支
  cur = stack.record(cur, { value: 99, label: 'branch' }, { now_ms: 3000 });
  assert.equal(stack.redoCount, 0);
  assert.equal(stack.undoCount, 1);
  assert.equal(stack.canRedo, false);

  cur = stack.undo(cur).state;
  assert.equal(cur.value, 0);
  cur = stack.redo(cur).state;
  assert.equal(cur.value, 99);
});

test('clear 语义：同时清空 undo 与 redo 且不修改外部当前状态', () => {
  const stack = new HistoryStack();
  let cur: DocState = { value: 10, label: 'ten' };
  cur = stack.record(cur, { value: 20, label: 'twenty' }, { now_ms: 1 });
  cur = stack.undo(cur).state;
  assert.equal(stack.undoCount, 0);
  assert.equal(stack.redoCount, 1);

  stack.clear();
  assert.equal(stack.canUndo, false);
  assert.equal(stack.canRedo, false);
  assert.equal(stack.undoCount, 0);
  assert.equal(stack.redoCount, 0);

  const undoRes = stack.undo(cur);
  assert.equal(undoRes.applied, false);
  assert.equal(undoRes.state, cur);
  const redoRes = stack.redo(cur);
  assert.equal(redoRes.applied, false);
  assert.equal(redoRes.state, cur);
  assert.deepEqual(cur, { value: 10, label: 'ten' });

  // clear 之后仍可正常开始新的历史记录
  cur = stack.record(cur, { value: 30, label: 'thirty' }, { now_ms: 5 });
  assert.equal(stack.undoCount, 1);
  assert.equal(stack.undo(cur).state.value, 10);
});
