"""场景渲染 IR 编译纯函数：复用 1A RenderSceneSnapshot/RenderNode 与相机视图矩阵。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.core import transform as tf
from app.core.errors import DomainError
from app.core.subtitle_eval import evaluate_subtitles_at
from app.core.text_graphemes import grapheme_clusters, slice_graphemes
from app.core.timeline_eval import (
    apply_expression_overrides,
    apply_viseme_overrides,
    evaluate_text_events_at,
    evaluate_timeline_at,
    exact_time_us,
    find_overrides_for_expression,
    validate_scene_timeline_events,
    validate_scene_tree,
)
from app.renderers.character_ir import component_draw_order, component_hierarchy_nodes
from app.renderers.ir import RenderNode, RenderSceneSnapshot, TextRenderPayload
from app.schemas.asset import ResourceRef
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.geometry import Affine2D, HierarchyNode, Transform2D
from app.schemas.motion import ExpressionMapping
from app.schemas.project import ProjectMediaSettings
from app.schemas.scene import SceneDefinition, SceneNode
from app.schemas.subtitle import SubtitleCue
from app.schemas.timeline import TimelineEventEntity


def character_content_offset(components: Sequence[CharacterComponent]) -> tuple[float, float]:
    """角色部件群内容中心（所有部件局部锚点位置包围盒中心），用于实例局部原点对齐。

    基于角色原始部件列表计算（不受表情位移覆盖影响，避免切表情时锚点跳动）。
    """
    if not components:
        return (0.0, 0.0)
    xs = [c.transform.x for c in components]
    ys = [c.transform.y for c in components]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def _sibling_paths(items: list[tuple[str, str | None, int]]) -> dict[str, list[int]]:
    children_map: dict[str | None, list[str]] = {}
    for nid, pid, lorder in sorted(items, key=lambda x: (x[2], x[0])):
        children_map.setdefault(pid, []).append(nid)
    paths: dict[str, list[int]] = {}

    def walk(pid: str | None, prefix: list[int]) -> None:
        for idx, cid in enumerate(children_map.get(pid, [])):
            p = [*prefix, idx]
            paths[cid] = p
            walk(cid, p)

    walk(None, [])
    return paths


def _effective_node_transform(node: SceneNode, motion_map: dict[str, object]) -> Transform2D:
    t = node.transform.model_copy(deep=True)
    m = motion_map.get(node.node_id)
    if m is not None:
        t.x = m.x  # type: ignore[attr-defined]
        t.y = m.y  # type: ignore[attr-defined]
        t.scale_x = m.scale_x  # type: ignore[attr-defined]
        t.scale_y = m.scale_y  # type: ignore[attr-defined]
        t.rotation = m.rotation  # type: ignore[attr-defined]
    return t


def compile_scene_ir(
    scene: SceneDefinition,
    characters_by_id: Mapping[str, CharacterDefinition],
    timeline_events: Sequence[TimelineEventEntity],
    expression_maps_by_char: Mapping[str, Sequence[ExpressionMapping]],
    media: ProjectMediaSettings,
    *,
    time_us: int = 0,
    frame_index: int | None = None,
    seed: int = 0,
    subtitle_cues: Sequence[SubtitleCue] | None = None,
    audio_anchor_starts_us: Mapping[str, int] | None = None,
) -> RenderSceneSnapshot:
    """把场景定义 + 时间轴在指定时刻编译为纯只读 RenderSceneSnapshot（相机矩阵作用于 world_matrix）。

    - 不访问数据库、不修改传入对象；
    - 首节点为纯色背景节点（layer_path=[]），其余节点 layer_path 以同级序号路径记录；
    - 角色实例内部部件先平移 (-cx, -cy) 使部件群围绕实例原点，再应用实例（及父链）变换与相机矩阵。
    """
    validate_scene_tree(scene.nodes)
    validate_scene_timeline_events(
        scene, scene.nodes, timeline_events, media.fps_num, media.fps_den, audio_anchor_starts_us=audio_anchor_starts_us
    )

    evaluated = evaluate_timeline_at(
        timeline_events,
        scene.nodes,
        scene.camera,
        time_us=time_us,
        fps_num=media.fps_num,
        fps_den=media.fps_den,
        frame_index=frame_index,
        seed=seed,
        audio_anchor_starts_us=audio_anchor_starts_us,
    )
    motion_map = {m.node_id: m for m in evaluated.motions}
    opacity_map = {m.node_id: m.opacity for m in evaluated.motions}
    expr_map = {e.node_id: e.expression for e in evaluated.expressions}
    viseme_map = {v.node_id: v.viseme for v in evaluated.visemes}

    sub_cues = list(subtitle_cues) if subtitle_cues is not None else None
    active_sub_by_node: dict[str, str] = {}
    sub_managed_nodes: set[int] = set()
    if sub_cues is not None:
        enabled_counts: dict[str, int] = {}
        for c in sub_cues:
            if c.enabled:
                enabled_counts[c.text_node_id] = enabled_counts.get(c.text_node_id, 0) + 1
        sub_managed_nodes = {nid for nid, cnt in enabled_counts.items() if cnt > 0}
        sub_eval = evaluate_subtitles_at(
            sub_cues,
            time_us=time_us,
            fps_num=media.fps_num,
            fps_den=media.fps_den,
            frame_index=frame_index,
            audio_anchor_starts_us=dict(audio_anchor_starts_us or {}),
        )
        for item in sub_eval.active_items:
            active_sub_by_node[item.text_node_id] = item.content

    # 场景内（未含相机）的层级世界矩阵（使用求值后的局部变换）
    eff_transforms: dict[str, Transform2D] = {}
    hier_nodes: list[HierarchyNode] = []
    for n in scene.nodes:
        et = _effective_node_transform(n, motion_map)
        eff_transforms[n.node_id] = et
        hier_nodes.append(
            HierarchyNode(
                id=n.node_id,
                parent_id=n.parent_node_id,
                transform=et,
                geometry=n.geometry,
                layer_order=n.layer.layer_order,
            )
        )
    worlds = tf.evaluate_hierarchy(hier_nodes)
    draw_order = tf.layered_depth_first_order(hier_nodes)
    by_id: dict[str, SceneNode] = {n.node_id: n for n in scene.nodes}

    children_map: dict[str | None, list[SceneNode]] = {}
    for n in scene.nodes:
        children_map.setdefault(n.parent_node_id, []).append(n)
    for children in children_map.values():
        children.sort(key=lambda x: (x.layer.layer_order, x.node_id))
    sibling_pos: dict[str, int] = {}
    for siblings in children_map.values():
        for idx, sib in enumerate(siblings):
            sibling_pos[sib.node_id] = idx

    # 相机视图矩阵：M_view = T(W/2,H/2) * S(zoom) * R(-rot) * T(-cam_x,-cam_y)
    cam = evaluated.camera
    m_view = tf.compose(
        tf.translation(scene.width / 2.0, scene.height / 2.0),
        tf.scale(cam.zoom, cam.zoom),
        tf.rotation_deg(-cam.rotation_deg),
        tf.translation(-cam.x, -cam.y),
    )

    render_nodes: list[RenderNode] = [
        RenderNode(
            id=f"{scene.id}:bg_color",
            kind="background",
            local_matrix=Affine2D(a=1.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0),
            world_matrix=Affine2D(a=1.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0),
            opacity=1.0,
            layer_path=[],
            visible=True,
            color=scene.background_color,
        )
    ]

    eff_vis_cache: dict[str, bool] = {}
    eff_opa_cache: dict[str, float] = {}
    path_cache: dict[str, list[int]] = {}

    def node_context(node: SceneNode) -> tuple[bool, float, list[int]]:
        if node.node_id in eff_vis_cache:
            return eff_vis_cache[node.node_id], eff_opa_cache[node.node_id], path_cache[node.node_id]
        vis, opa = True, 1.0
        if node.parent_node_id is not None and node.parent_node_id in by_id:
            p_vis, p_opa, _ = node_context(by_id[node.parent_node_id])
            vis = p_vis
            opa = p_opa
        node_vis = vis and bool(node.layer.visible)
        node_opa = opa * float(opacity_map.get(node.node_id, node.opacity))
        base_path = path_cache.get(node.parent_node_id, []) if node.parent_node_id is not None else []
        npath = [*base_path, sibling_pos[node.node_id]]
        eff_vis_cache[node.node_id] = node_vis
        eff_opa_cache[node.node_id] = node_opa
        path_cache[node.node_id] = npath
        return node_vis, node_opa, npath

    for nid in draw_order:
        node = by_id[nid]
        nvis, nopa, npath = node_context(node)
        screen_world = tf.multiply(m_view, worlds[nid])

        if node.node_kind == "background_image":
            render_nodes.append(
                RenderNode(
                    id=node.node_id,
                    kind="background",
                    local_matrix=tf.to_affine_schema(tf.local_matrix(eff_transforms[nid], node.geometry)),
                    world_matrix=tf.to_affine_schema(screen_world),
                    opacity=nopa,
                    layer_path=npath,
                    visible=nvis,
                    asset_ref=ResourceRef(kind="project_asset", asset_id=node.asset_id, asset_revision=node.asset_revision),
                )
            )
        elif node.node_kind == "prop_image":
            render_nodes.append(
                RenderNode(
                    id=node.node_id,
                    kind="image",
                    local_matrix=tf.to_affine_schema(tf.local_matrix(eff_transforms[nid], node.geometry)),
                    world_matrix=tf.to_affine_schema(screen_world),
                    opacity=nopa,
                    layer_path=npath,
                    visible=nvis,
                    asset_ref=ResourceRef(kind="project_asset", asset_id=node.asset_id, asset_revision=node.asset_revision),
                )
            )
        elif node.node_kind == "text" and node.text is not None:
            is_sub_managed = node.node_id in sub_managed_nodes
            if is_sub_managed:
                sub_active = node.node_id in active_sub_by_node
                full_text = active_sub_by_node.get(node.node_id, node.text.content)
            else:
                sub_active = True
                full_text = node.text.content
            total_g = len(grapheme_clusters(full_text))
            text_anim = evaluate_text_events_at(
                timeline_events,
                node.node_id,
                total_g,
                time_us=time_us,
                fps_num=media.fps_num,
                fps_den=media.fps_den,
                frame_index=frame_index,
                audio_anchor_starts_us=audio_anchor_starts_us,
            )
            vis_count = text_anim.visible_grapheme_count
            rendered_text = slice_graphemes(full_text, vis_count) if vis_count is not None else full_text
            # 高亮索引按可见 grapheme 截断（避免高亮超出当前已揭示文本）
            hl_payload = None
            if text_anim.highlight is not None and vis_count is not None:
                from app.schemas.text import TextHighlightSpan
                hf = min(text_anim.highlight.from_char, vis_count)
                ht = min(text_anim.highlight.to_char, vis_count)
                if ht > hf:
                    hl_payload = TextHighlightSpan(from_char=hf, to_char=ht, color=text_anim.highlight.color)
            elif text_anim.highlight is not None:
                hl_payload = text_anim.highlight

            render_nodes.append(
                RenderNode(
                    id=node.node_id,
                    kind="text",
                    local_matrix=tf.to_affine_schema(tf.local_matrix(eff_transforms[nid], node.geometry)),
                    world_matrix=tf.to_affine_schema(screen_world),
                    opacity=nopa,
                    layer_path=npath,
                    visible=nvis,
                    asset_ref=None,
                    text=TextRenderPayload(
                        content=rendered_text,
                        style=node.text.style,
                        geometry=node.geometry,
                        text_kind=node.text.text_kind,
                        box_mode=node.text.box_mode,
                        visible_grapheme_count=vis_count,
                        highlight=hl_payload,
                        subtitle_active=sub_active,
                    ),
                )
            )
        elif node.node_kind == "character_instance":
            character = characters_by_id.get(node.character_id or "")
            if character is None:
                raise DomainError(
                    "CHARACTER_NOT_FOUND",
                    f"场景角色实例 {node.node_id} 引用的角色 {node.character_id} 不存在",
                    category="validation",
                    source="scene_ir",
                )
            current_expr = expr_map.get(node.node_id, node.base_expression)
            mappings = expression_maps_by_char.get(character.id, [])
            overrides = find_overrides_for_expression(mappings, current_expr)
            overridden = apply_expression_overrides(character.components, overrides)
            if node.node_id in viseme_map:
                overridden = apply_viseme_overrides(overridden, viseme_map[node.node_id])
            comp_worlds = tf.evaluate_hierarchy(component_hierarchy_nodes(overridden))
            cx, cy = character_content_offset(character.components)
            inst_inner = tf.compose(m_view, worlds[nid], tf.translation(-cx, -cy))

            # 部件链有效可见性（父先子后顺序保证父先于子写入）
            comp_by_id = {c.component_id: c for c in overridden}
            comp_eff_vis: dict[str, bool] = {}
            comp_paths = _sibling_paths([(c.component_id, c.parent_component_id, c.layer.layer_order) for c in overridden])
            for cid in component_draw_order(overridden):
                c = comp_by_id[cid]
                parent_vis = comp_eff_vis.get(c.parent_component_id, True) if c.parent_component_id else True
                comp_eff_vis[cid] = parent_vis and bool(c.layer.visible)
                lm = tf.local_matrix(c.transform, c.geometry)
                p_screen = tf.multiply(inst_inner, comp_worlds[cid])
                render_nodes.append(
                    RenderNode(
                        id=f"{node.node_id}:{c.component_id}",
                        kind="character_part",
                        local_matrix=tf.to_affine_schema(lm),
                        world_matrix=tf.to_affine_schema(p_screen),
                        opacity=nopa * c.opacity,
                        layer_path=[*npath, *comp_paths.get(cid, [0])],
                        visible=nvis and comp_eff_vis[cid],
                        asset_ref=ResourceRef(kind="project_asset", asset_id=c.asset_id, asset_revision=c.asset_revision),
                    )
                )

    return RenderSceneSnapshot(
        scene_id=scene.id,
        time_us=evaluated.time_us,
        frame_index=frame_index,
        media=media,
        seed=seed,
        nodes=render_nodes,
    )
