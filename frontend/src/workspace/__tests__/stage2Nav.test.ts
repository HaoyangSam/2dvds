import assert from 'node:assert/strict';
import test from 'node:test';

import { WORKSPACE_NAV_ITEMS } from '../navConfig.ts';

test('阶段 3 工作区导航：严格 6 项，五项已实现，仅视频制作带计划阶段 5 标注', () => {
  assert.deepEqual(
    WORKSPACE_NAV_ITEMS.map((i) => i.label),
    ['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库'],
  );
  const byKey = new Map(WORKSPACE_NAV_ITEMS.map((i) => [i.key, i]));
  for (const k of ['home', 'characters', 'scenes', 'motions', 'library']) {
    assert.equal(byKey.get(k)?.implemented, true, `${k} 应为真实功能页`);
    assert.equal(byKey.get(k)?.stageLabel, null);
  }
  assert.equal(byKey.get('video')?.implemented, false);
  assert.equal(byKey.get('video')?.stageLabel, '未实现 · 计划阶段 5');
});
