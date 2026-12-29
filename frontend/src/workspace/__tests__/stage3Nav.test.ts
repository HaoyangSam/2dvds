import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { WORKSPACE_NAV_ITEMS, LEFT_NAV_ITEMS } from '../navConfig.ts';

describe('stage3 navigation A.3 / I.1', () => {
  it('opens exactly 5 real pages and leaves video placeholder as the only unimplemented page', () => {
    const keys = WORKSPACE_NAV_ITEMS.map((w) => w.key);
    assert.deepEqual(keys, ['home', 'characters', 'scenes', 'motions', 'video', 'library']);
    const implemented = WORKSPACE_NAV_ITEMS.filter((w) => w.implemented).map((w) => w.key);
    assert.deepEqual(implemented, ['home', 'characters', 'scenes', 'motions', 'library']);
    const unimplemented = WORKSPACE_NAV_ITEMS.filter((w) => !w.implemented);
    assert.equal(unimplemented.length, 1);
    assert.equal(unimplemented[0].key, 'video');
    assert.match(unimplemented[0].stageLabel ?? '', /5/);
  });

  it('keeps legacy LEFT_NAV_ITEMS untouched (legacy tests remain green)', () => {
    assert.equal(LEFT_NAV_ITEMS.length, 6);
    assert.deepEqual(LEFT_NAV_ITEMS.map((i) => i.key), ['home', 'characters', 'scenes', 'motions', 'video', 'library']);
  });
});
