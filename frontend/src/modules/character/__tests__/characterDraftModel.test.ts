import assert from 'node:assert/strict';
import test from 'node:test';

import {
  addComponentToDraft,
  draftEquals,
  draftFromDefinition,
  orderedComponentIdsForRender,
  patchComponentInDraft,
  removeComponentFromDraft,
  reparentComponentInDraft,
  setDisplayWidthInDraft,
  shiftLayerOrderInDraft,
  type CharacterAssemblyDraft,
} from '../characterDraftModel.ts';
import type { CharacterComponentData, CharacterDefinition } from '../../../api/types.ts';

function makeComp(id: string, layerOrder: number, parent: string | null = null): CharacterComponentData {
  return {
    component_id: id,
    part_type: 'part',
    name: `部件${id.slice(-2)}`,
    parent_component_id: parent,
    asset_id: 'asset_' + 'a'.repeat(32),
    asset_revision: 1,
    geometry: { base_width: 200, base_height: 100 },
    transform: { x: 100, y: 50, scale_x: -1.5, scale_y: 2, rotation: 15, anchor_x: 0.3, anchor_y: 0.7, lock_aspect_ratio: false },
    layer: { layer_order: layerOrder, visible: true, locked: false },
    opacity: 1,
  };
}

const defn: CharacterDefinition = {
  id: 'chr_' + '1'.repeat(32),
  type: 'character',
  name: '示例角色',
  family_id: 'fam_' + '1'.repeat(32),
  lod_label: 'default',
  description: '说明',
  view_key: 'front',
  schema_version: 1,
  revision: 3,
  created_at: 't',
  updated_at: 't',
  components: [makeComp('c_b', 2), makeComp('c_a', 1)],
};

test('draftFromDefinition 深拷贝不共享引用，draftEquals 精确判定脏标记', () => {
  const d = draftFromDefinition(defn);
  assert.equal(draftEquals(d, draftFromDefinition(defn)), true);
  d.components[0].transform.x = 999;
  assert.equal(draftEquals(d, draftFromDefinition(defn)), false);
  assert.equal(defn.components[0].transform.x, 100, '原 definition 不被修改');
});

test('显示宽度换算只改 scale_x/scale_y：镜像符号保留、锁比例联动、base 几何不变', () => {
  const d0 = draftFromDefinition(defn);
  const unlocked = setDisplayWidthInDraft(d0, 'c_a', 300);
  const uComp = unlocked.components.find((c) => c.component_id === 'c_a')!;
  assert.equal(uComp.transform.scale_x, -1.5);
  // c_a 原 scale_x 为 -1.5，所以符号为负
  assert.equal(uComp.transform.scale_x < 0, true);
  assert.equal(uComp.transform.scale_y, 2, '未锁定宽高比时 scale_y 不变');
  assert.equal(uComp.geometry.base_width, 200);
  assert.equal(uComp.geometry.base_height, 100);

  const locked0 = patchComponentInDraft(d0, 'c_a', (c) => ({ ...c, transform: { ...c.transform, scale_x: -1.5, lock_aspect_ratio: true } }));
  const locked = setDisplayWidthInDraft(locked0, 'c_a', 400);
  const lComp = locked.components.find((c) => c.component_id === 'c_a')!;
  assert.equal(lComp.transform.scale_x, -2);
  assert.equal(lComp.transform.scale_y, 2); // baseRatio=0.5 → h=200 → scale_y 保持符号? 原 scale_y=2 正号 → +2*200/100=4? 按内核公式校验
  // 直接由内核公式独立验证：baseRatio=100/200=0.5，w=400→h=200，sySign=+1 → sy=2
  assert.equal(lComp.geometry.base_width, 200);
});

test('添加部件、删除父部件提升子部件到祖父级、重设父级拒绝成环、同级层级顺序调整', () => {
  let d: CharacterAssemblyDraft = { name: 'x', description: '', view_key: 'front', components: [] };
  d = addComponentToDraft(d, { asset_id: 'asset_' + '1'.repeat(32), asset_revision: 2, name: '躯干', base_width: 100, base_height: 100, component_id: 'root' }).next;
  d = addComponentToDraft(d, { asset_id: 'asset_' + '1'.repeat(32), asset_revision: 1, name: '头', base_width: 50, base_height: 50, component_id: 'head' }).next;
  d = addComponentToDraft(d, { asset_id: 'asset_' + '1'.repeat(32), asset_revision: 1, name: '眼', base_width: 10, base_height: 10, component_id: 'eye' }).next;
  d = reparentComponentInDraft(d, 'head', 'root');
  d = reparentComponentInDraft(d, 'eye', 'head');
  assert.throws(() => reparentComponentInDraft(d, 'root', 'eye'), /HIERARCHY_CYCLE|父子/);
  assert.throws(() => reparentComponentInDraft(d, 'root', 'root'), /HIERARCHY_CYCLE|自身/);

  // 绘制顺序父先子后
  assert.deepEqual(orderedComponentIdsForRender(d.components), ['root', 'head', 'eye']);

  // 删除 head → eye 提升到 root 下，不出现悬空 parent_component_id
  const removed = removeComponentFromDraft(d, 'head');
  assert.equal(removed.components.some((c) => c.component_id === 'head'), false);
  assert.equal(removed.components.find((c) => c.component_id === 'eye')!.parent_component_id, 'root');
  assert.equal(removed.components.find((c) => c.component_id === 'eye')!.asset_revision, 1, '删除父部件不改变子部件素材钉住版本');

  // 同级 layer_order 调整只影响同级：eye 挂在 root 下，调整根级 tail 与 root 交换，不影响子级 eye
  d = addComponentToDraft(d, { asset_id: 'asset_' + '1'.repeat(32), asset_revision: 1, name: '尾', base_width: 20, base_height: 20, component_id: 'tail' }).next;
  const eyeBeforeOrder = d.components.find((c) => c.component_id === 'eye')!.layer.layer_order;
  const shifted = shiftLayerOrderInDraft(d, 'root', 1);
  const r = shifted.components.find((c) => c.component_id === 'root')!;
  const tail = shifted.components.find((c) => c.component_id === 'tail')!;
  assert.equal(r.layer.layer_order > tail.layer.layer_order, true);
  assert.equal(shifted.components.find((c) => c.component_id === 'eye')!.layer.layer_order, eyeBeforeOrder);
});
