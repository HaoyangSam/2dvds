/** 角色部件树与装配草稿纯函数模型（不依赖 DOM/React，Node 可直接测试；变换语义严格对齐 core/transform.ts）。 */
import { scalesForDisplaySize, validateParentAssignment } from '../../core/transform.ts';
import type { HierarchyNode } from '../../types/core.ts';
import type { CharacterComponentData, CharacterDefinition } from '../../api/types.ts';

export interface CharacterAssemblyDraft {
  name: string;
  description: string;
  view_key: string;
  components: CharacterComponentData[];
}

export function makeId(prefix: string): string {
  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${prefix}_${hex}`;
}

export function cloneComponents(list: CharacterComponentData[]): CharacterComponentData[] {
  return list.map((c) => ({
    ...c,
    geometry: { ...c.geometry },
    transform: { ...c.transform },
    layer: { ...c.layer },
  }));
}

export function draftFromDefinition(defn: CharacterDefinition): CharacterAssemblyDraft {
  return {
    name: defn.name,
    description: defn.description,
    view_key: defn.view_key,
    components: cloneComponents(defn.components),
  };
}

export function draftEquals(a: CharacterAssemblyDraft, b: CharacterAssemblyDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function toHierarchyNodes(list: CharacterComponentData[]): HierarchyNode[] {
  return list.map((c) => ({
    id: c.component_id,
    parent_id: c.parent_component_id,
    transform: c.transform,
    geometry: c.geometry,
    layer_order: c.layer.layer_order,
  }));
}

export function addComponentToDraft(
  draft: CharacterAssemblyDraft,
  input: { asset_id: string; asset_revision: number; name: string; base_width: number; base_height: number; part_type?: string; component_id?: string },
): { next: CharacterAssemblyDraft; component_id: string } {
  const componentId = input.component_id ?? makeId('cmp');
  const rootLayers = draft.components.filter((c) => c.parent_component_id === null).map((c) => c.layer.layer_order);
  const nextLayerOrder = rootLayers.length > 0 ? Math.max(...rootLayers) + 1 : 0;
  const comp: CharacterComponentData = {
    component_id: componentId,
    part_type: input.part_type ?? 'part',
    name: input.name,
    parent_component_id: null,
    asset_id: input.asset_id,
    asset_revision: input.asset_revision,
    geometry: { base_width: input.base_width, base_height: input.base_height },
    transform: { x: 480, y: 360, scale_x: 1, scale_y: 1, rotation: 0, anchor_x: 0.5, anchor_y: 0.5, lock_aspect_ratio: false },
    layer: { layer_order: nextLayerOrder, visible: true, locked: false },
    opacity: 1,
  };
  return { next: { ...draft, components: [...draft.components, comp] }, component_id: componentId };
}

export function patchComponentInDraft(
  draft: CharacterAssemblyDraft,
  componentId: string,
  updater: (c: CharacterComponentData) => CharacterComponentData,
): CharacterAssemblyDraft {
  return {
    ...draft,
    components: draft.components.map((c) => (c.component_id === componentId ? updater({ ...c, transform: { ...c.transform }, layer: { ...c.layer }, geometry: { ...c.geometry } }) : c)),
  };
}

/** 修改显示宽度只换算 scale_x/scale_y（锁宽高比时联动），绝不修改 geometry.base_width/base_height。 */
export function setDisplayWidthInDraft(
  draft: CharacterAssemblyDraft,
  componentId: string,
  newDisplayWidth: number,
): CharacterAssemblyDraft {
  return patchComponentInDraft(draft, componentId, (c) => {
    const [sx, sy] = scalesForDisplaySize(c.geometry, c.transform, { newDisplayWidth });
    return { ...c, transform: { ...c.transform, scale_x: sx, scale_y: sy } };
  });
}

export function removeComponentFromDraft(draft: CharacterAssemblyDraft, componentId: string): CharacterAssemblyDraft {
  const target = draft.components.find((c) => c.component_id === componentId);
  if (!target) return draft;
  const newParent = target.parent_component_id;
  return {
    ...draft,
    components: draft.components
      .filter((c) => c.component_id !== componentId)
      .map((c) => (c.parent_component_id === componentId ? { ...c, parent_component_id: newParent } : c)),
  };
}

export function reparentComponentInDraft(
  draft: CharacterAssemblyDraft,
  componentId: string,
  newParentId: string | null,
): CharacterAssemblyDraft {
  validateParentAssignment(toHierarchyNodes(draft.components), componentId, newParentId);
  return patchComponentInDraft(draft, componentId, (c) => ({ ...c, parent_component_id: newParentId }));
}

/** 调整同级部件层级顺序：与相邻同级交换 layer_order（若原值并列先规范为 0,1,2... 再交换）。 */
export function shiftLayerOrderInDraft(
  draft: CharacterAssemblyDraft,
  componentId: string,
  direction: 1 | -1,
): CharacterAssemblyDraft {
  const target = draft.components.find((c) => c.component_id === componentId);
  if (!target) return draft;
  const siblings = draft.components
    .filter((c) => c.parent_component_id === target.parent_component_id)
    .sort((a, b) => (a.layer.layer_order !== b.layer.layer_order ? a.layer.layer_order - b.layer.layer_order : a.component_id.localeCompare(b.component_id)));
  const idx = siblings.findIndex((c) => c.component_id === componentId);
  const swapIdx = idx + direction;
  if (idx < 0 || swapIdx < 0 || swapIdx >= siblings.length) return draft;

  const orderMap = new Map<string, number>();
  siblings.forEach((s, i) => orderMap.set(s.component_id, i));
  orderMap.set(siblings[idx].component_id, swapIdx);
  orderMap.set(siblings[swapIdx].component_id, idx);

  return {
    ...draft,
    components: draft.components.map((c) =>
      orderMap.has(c.component_id) ? { ...c, layer: { ...c.layer, layer_order: orderMap.get(c.component_id)! } } : c,
    ),
  };
}

/** 计算画布/导出用确定性绘制顺序（父先子后、同级按 layer_order 再 component_id，与后端 character_ir 一致）。 */
export function orderedComponentIdsForRender(list: CharacterComponentData[]): string[] {
  const byParent = new Map<string | null, CharacterComponentData[]>();
  for (const c of list) {
    const arr = byParent.get(c.parent_component_id) ?? [];
    arr.push(c);
    byParent.set(c.parent_component_id, arr);
  }
  for (const arr of byParent.values()) {
    arr.sort((a, b) => (a.layer.layer_order !== b.layer.layer_order ? a.layer.layer_order - b.layer.layer_order : a.component_id.localeCompare(b.component_id)));
  }
  const out: string[] = [];
  const visit = (c: CharacterComponentData) => {
    out.push(c.component_id);
    for (const ch of byParent.get(c.component_id) ?? []) visit(ch);
  };
  for (const r of byParent.get(null) ?? []) visit(r);
  return out;
}
