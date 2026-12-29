import assert from 'node:assert/strict';
import test from 'node:test';

import { WORKSPACE_NAV_ITEMS } from '../navConfig.ts';

test('阶段 2 工作区导航：严格 6 项，项目主页/角色资产/素材库已实现，其余三项带计划阶段标注', () => {
  assert.deepEqual(
    WORKSPACE_NAV_ITEMS.map((i) => i.label),
    ['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库'],
  );
  const byKey = new Map(WORKSPACE_NAV_ITEMS.map((i) => [i.key, i]));
  for (const k of ['home', 'characters', 'library']) {
    assert.equal(byKey.get(k)?.implemented, true, `${k} 应为真实功能页`);
    assert.equal(byKey.get(k)?.stageLabel, null);
  }
  assert.equal(byKey.get('scenes')?.implemented, false);
  assert.equal(byKey.get('scenes')?.stageLabel, '未实现 · 计划阶段 3');
  assert.equal(byKey.get('motions')?.implemented, false);
  assert.equal(byKey.get('motions')?.stageLabel, '未实现 · 计划阶段 3');
  assert.equal(byKey.get('video')?.implemented, false);
  assert.equal(byKey.get('video')?.stageLabel, '未实现 · 计划阶段 5');
});
