"""角色装配纯函数：树校验、部件排序与渲染 IR 编译（零 DB/网络副作用，不修改输入）。"""
from __future__ import annotations

from collections.abc import Iterable

from app.core import transform as tf
from app.core.errors import DomainError
from app.renderers.ir import RenderNode, RenderSceneSnapshot
from app.schemas.asset import ResourceRef
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.geometry import HierarchyNode
from app.schemas.project import ProjectMediaSettings


def component_hierarchy_nodes(components: Iterable[CharacterComponent]) -> list[HierarchyNode]:
    return [
        HierarchyNode(
            id=c.component_id,
            parent_id=c.parent_component_id,
            transform=c.transform,
            geometry=c.geometry,
            layer_order=c.layer.layer_order,
        )
        for c in components
    ]


def validate_component_tree(components: list[CharacterComponent]) -> None:
    """校验角色部件树：唯一 ID、父级存在、无环（复用 1A 变换内核 DomainError）。"""
    nodes = component_hierarchy_nodes(components)
    tf.evaluate_hierarchy(nodes)


def component_draw_order(components: list[CharacterComponent]) -> list[str]:
    """唯一确定性绘制顺序：父先子后深度优先，同级按 (layer_order, component_id) 升序。"""
    nodes = component_hierarchy_nodes(components)
    return tf.layered_depth_first_order(nodes)


def compile_character_ir(
    definition: CharacterDefinition,
    media: ProjectMediaSettings,
    *,
    time_us: int = 0,
    seed: int = 0,
) -> RenderSceneSnapshot:
    """把角色定义编译为只读 RenderSceneSnapshot IR（kind='character_part'）。

    - nodes 数组顺序即绘制顺序（与 component_draw_order 完全一致）；
    - RenderNode.visible 为继承父级有效可见性后的结果；
    - layer_path 记录从根到该节点的同级排序序号路径；
    - 不访问数据库、不修改 definition / media。
    """
    if time_us < 0:
        raise DomainError("INVALID_TIME_SPAN", f"time_us 不能为负：{time_us}", source="character_ir")
    comps = list(definition.components)
    validate_component_tree(comps)
    by_id: dict[str, CharacterComponent] = {c.component_id: c for c in comps}
    nodes_for_tree = component_hierarchy_nodes(comps)
    worlds = tf.evaluate_hierarchy(nodes_for_tree)
    draw_ids = component_draw_order(comps)

    # 计算父链路径序号（同级按 (layer_order, component_id) 排位的下标）
    children_map: dict[str | None, list[str]] = {}
    for n in sorted(nodes_for_tree, key=lambda x: (x.layer_order, x.id)):
        children_map.setdefault(n.parent_id, []).append(n.id)

    sibling_pos: dict[str, int] = {}
    for siblings in children_map.values():
        for idx, cid in enumerate(siblings):
            sibling_pos[cid] = idx

    effective_visible: dict[str, bool] = {}
    layer_paths: dict[str, list[int]] = {}

    def fill_context(cid: str, parent_visible: bool, path: list[int]) -> None:
        c = by_id[cid]
        eff_vis = bool(parent_visible and c.layer.visible)
        effective_visible[cid] = eff_vis
        layer_paths[cid] = list(path)
        for child_id in children_map.get(cid, []):
            fill_context(child_id, eff_vis, [*path, sibling_pos[child_id]])

    for root_id in children_map.get(None, []):
        fill_context(root_id, True, [sibling_pos[root_id]])

    render_nodes: list[RenderNode] = []
    for cid in draw_ids:
        c = by_id[cid]
        lm = tf.local_matrix(c.transform, c.geometry)
        render_nodes.append(
            RenderNode(
                id=c.component_id,
                kind="character_part",
                local_matrix=tf.to_affine_schema(lm),
                world_matrix=tf.to_affine_schema(worlds[cid]),
                opacity=c.opacity,
                layer_path=layer_paths[cid],
                visible=effective_visible[cid],
                asset_ref=ResourceRef(kind="project_asset", asset_id=c.asset_id, asset_revision=c.asset_revision),
            )
        )

    return RenderSceneSnapshot(
        scene_id=f"character_preview:{definition.id}",
        time_us=time_us,
        frame_index=None,
        media=media,
        seed=seed,
        nodes=render_nodes,
    )
