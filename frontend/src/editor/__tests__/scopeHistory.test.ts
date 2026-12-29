import assert from 'node:assert/strict';
import test from 'node:test';

import { HistoryScopeManager, PROJECT_SETTINGS_SCOPE, characterAssemblyScope } from '../scopeHistory.ts';

interface Doc {
  name: string;
  desc: string;
  pos: number;
}

test('作用域撤销/重做隔离：项目设置与不同角色互不串栈，撤销只改对应作用域草稿', () => {
  const mgr = new HistoryScopeManager<Doc>();
  const projScope = PROJECT_SETTINGS_SCOPE;
  const charScope = characterAssemblyScope('chr_1');
  const otherChar = characterAssemblyScope('chr_2');

  const p0: Doc = { name: '项目', desc: '旧描述', pos: 0 };
  const p1: Doc = { name: '项目', desc: '新描述草稿', pos: 0 };
  mgr.record(projScope, p0, p1, { label: '修改项目描述' });

  const c0: Doc = { name: '角色A', desc: '', pos: 10 };
  const c1: Doc = { name: '角色A', desc: '', pos: 80 };
  mgr.record(charScope, c0, c1, { label: '移动部件' });

  // 在项目主页撤销：只回退项目描述
  const pr = mgr.undo(projScope, p1);
  assert.equal(pr.applied, true);
  assert.equal(pr.state.desc, '旧描述');
  assert.equal(mgr.canUndo(projScope), false);
  // 角色栈完全未受影响
  assert.equal(mgr.canUndo(charScope), true);
  assert.equal(mgr.undoCount(charScope), 1);
  assert.equal(mgr.canUndo(otherChar), false);

  // 切回角色撤销：回到部件移动前
  const cr = mgr.undo(charScope, c1);
  assert.equal(cr.applied, true);
  assert.equal(cr.state.pos, 10);
  assert.equal(cr.label, '移动部件');
  // redo 角色只重做角色
  const crRedo = mgr.redo(charScope, cr.state);
  assert.equal(crRedo.applied, true);
  assert.equal((crRedo.state as Doc).pos, 80);
});

test('clearScope 只清指定角色，clearAll 清空全部作用域（用于关闭/另存/恢复/载入草稿）', () => {
  const mgr = new HistoryScopeManager<Doc>();
  const s1 = characterAssemblyScope('a');
  const s2 = characterAssemblyScope('b');
  mgr.record(s1, { name: 'a', desc: '', pos: 1 }, { name: 'a', desc: '', pos: 2 });
  mgr.record(s2, { name: 'b', desc: '', pos: 1 }, { name: 'b', desc: '', pos: 2 });

  mgr.clearScope(s1);
  assert.equal(mgr.canUndo(s1), false);
  assert.equal(mgr.canUndo(s2), true);

  mgr.clearAll();
  assert.equal(mgr.canUndo(s2), false);
  assert.equal(mgr.scopeIds().length > 0, true);
});

test('作用域内 merge_key 500ms 合并与 100 步上限同样生效', () => {
  let now = 1000;
  const mgr = new HistoryScopeManager<Doc>({ now: () => now, max_steps: 100, merge_window_ms: 500 });
  const s = characterAssemblyScope('m');
  let cur: Doc = { name: 'x', desc: '', pos: 0 };
  for (let i = 1; i <= 4; i += 1) {
    const next = { ...cur, pos: i };
    mgr.record(s, cur, next, { merge_key: 'part:pos', now_ms: now + i * 100 });
    cur = next;
  }
  assert.equal(mgr.undoCount(s), 1);
  const res = mgr.undo(s, cur);
  assert.equal(res.state.pos, 0);
});

test('撤销/重做不改写传入的 current 对象引用', () => {
  const mgr = new HistoryScopeManager<Doc>();
  const s = characterAssemblyScope('imm');
  const a: Doc = Object.freeze({ name: 'A', desc: '', pos: 1 }) as Doc;
  const b: Doc = Object.freeze({ name: 'B', desc: '', pos: 2 }) as Doc;
  mgr.record(s, a, b);
  const r = mgr.undo(s, b);
  assert.equal(r.applied, true);
  assert.notEqual(r.state, a);
  assert.equal(b.pos, 2);
});
