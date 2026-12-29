"""变换内核测试：Konva offset 锚点语义、父子矩阵、跨父级矩阵级重挂载与循环检测。"""
from __future__ import annotations

import pytest

from app.core.errors import DomainError
from app.core.transform import (
    IDENTITY,
    apply_to_point,
    compute_display_size,
    evaluate_hierarchy,
    inverse,
    layered_depth_first_order,
    local_matrix,
    multiply,
    reparent_local_matrix,
    rotation_deg,
    scale_for_display_width,
    scales_for_display_size,
    validate_parent_assignment,
)
from app.schemas.geometry import GeometrySize, HierarchyNode, Transform2D


def assert_mat_close(actual, expected, tol: float = 1e-6) -> None:
    for a, e in zip(actual, expected, strict=True):
        assert abs(a - e) <= tol, f"矩阵分量不符: {actual} vs {expected}"


def test_hand_verified_anchor_and_compose_order() -> None:
    m = rotation_deg(90)
    px, py = apply_to_point(m, 1, 0)
    assert abs(px) < 1e-12 and abs(py - 1) < 1e-12

    # T(10,0) * S(2,2) * T(-50,-50) 作用于局部点 (60,50) 得 (30, 0)
    g = GeometrySize(base_width=100, base_height=100)
    t = Transform2D(x=10, scale_x=2, scale_y=2, anchor_x=0.5, anchor_y=0.5)
    assert apply_to_point(local_matrix(t, g), 60, 50)[0] == pytest.approx(30.0, abs=1e-9)

    # 左上角原点下，锚点 (0,0) 的对象 x=100 即左上角位于 100；锚点 (0.5,0.5) 的对象 x=100 即中心在 100
    g2 = GeometrySize(base_width=200, base_height=100)
    tl = local_matrix(Transform2D(x=100, y=100, anchor_x=0, anchor_y=0), g2)
    c = local_matrix(Transform2D(x=100, y=100, anchor_x=0.5, anchor_y=0.5), g2)
    assert apply_to_point(tl, 0, 0) == (100.0, 100.0)
    assert apply_to_point(c, 0, 0) == (0.0, 50.0)


def test_local_vectors(transform_vectors: dict) -> None:
    for c in transform_vectors["local_cases"]:
        t = Transform2D.model_validate(c["transform"])
        g = GeometrySize.model_validate(c["geometry"])
        assert_mat_close(local_matrix(t, g), c["expected_local"], tol=1e-9)


def test_hierarchy_and_reparent_vectors(transform_vectors: dict) -> None:
    for c in transform_vectors["hierarchy_cases"]:
        nodes = [HierarchyNode.model_validate(n) for n in c["nodes"]]
        worlds = evaluate_hierarchy(nodes)
        for key, expected in c["expected_world"].items():
            assert_mat_close(worlds[key], expected)
        assert layered_depth_first_order(nodes) == c["expected_layer_order"]

    for c in transform_vectors["reparent_cases"]:
        old_w = tuple(c["old_world"])
        old_l = tuple(c["old_local"])
        new_p = tuple(c["new_parent_world"]) if c["new_parent_world"] is not None else None
        actual = reparent_local_matrix(old_w, old_l, new_p, keep_world_transform=c["keep_world_transform"])
        assert_mat_close(actual, c["expected_local"])
        if c["keep_world_transform"]:
            factor = new_p if new_p is not None else IDENTITY
            assert_mat_close(multiply(factor, actual), old_w)


def test_reparent_matrix_level_keeps_shear_without_decomposition_loss() -> None:
    # 父级非均匀缩放且子级旋转，重挂载到带旋转新父级会引入切变；矩阵级接口必须无损保留世界矩阵
    p_old = local_matrix(Transform2D(x=100, y=20, rotation=13, scale_x=2.3, scale_y=0.4), GeometrySize(base_width=100, base_height=100))
    child_local = local_matrix(Transform2D(x=5, y=9, rotation=41, scale_x=1.1, scale_y=0.9), GeometrySize(base_width=30, base_height=40))
    old_world = multiply(p_old, child_local)
    p_new = local_matrix(Transform2D(x=-70, y=88, rotation=-63, scale_x=0.5, scale_y=1.7), GeometrySize(base_width=80, base_height=90))
    new_local = reparent_local_matrix(old_world, child_local, p_new, keep_world_transform=True)
    assert_mat_close(multiply(p_new, new_local), old_world, tol=1e-9)


def test_invalid_hierarchy_vectors_and_input_immutability(transform_vectors: dict) -> None:
    for c in transform_vectors["invalid_cases"]:
        nodes = [HierarchyNode.model_validate(n) for n in c["nodes"]]
        with pytest.raises(DomainError) as exc:
            evaluate_hierarchy(nodes)
        assert exc.value.code == c["expected_error"]

    good = [HierarchyNode(id="a", geometry=GeometrySize(base_width=10, base_height=10)), HierarchyNode(id="b", parent_id="a", geometry=GeometrySize(base_width=10, base_height=10))]
    snapshot = [n.model_dump() for n in good]
    with pytest.raises(DomainError) as exc:
        validate_parent_assignment(good, "a", "b")
    assert exc.value.code == "HIERARCHY_CYCLE"
    assert [n.model_dump() for n in good] == snapshot

    with pytest.raises(DomainError) as e2:
        inverse((0, 0, 0, 1, 0, 0))
    assert e2.value.code == "INVALID_TRANSFORM"
    with pytest.raises(DomainError) as e3:
        reparent_local_matrix(IDENTITY, IDENTITY, (0, 0, 0, 1, 0, 0), keep_world_transform=True)
    assert e3.value.code == "INVALID_TRANSFORM"


def test_display_size_scale_conversion(transform_vectors: dict) -> None:
    for c in transform_vectors["display_cases"]:
        g = GeometrySize.model_validate(c["geometry"])
        t = Transform2D.model_validate(c["transform"])
        before = g.model_dump()
        sx, sy = scales_for_display_size(g, t, new_display_width=c.get("new_display_width"), new_display_height=c.get("new_display_height"))
        assert (sx, sy) == pytest.approx(tuple(c["expected_scales"]), abs=1e-9)
        assert g.model_dump() == before
        updated = t.model_copy(update={"scale_x": sx, "scale_y": sy})
        display = compute_display_size(g, updated)
        if c.get("new_display_width") is not None:
            assert display.display_width == pytest.approx(c["new_display_width"])

    # 未显式锁定宽高比时，只改宽度绝不隐式改变高度缩放
    g = GeometrySize(base_width=100, base_height=100)
    t = Transform2D(scale_x=1, scale_y=2, lock_aspect_ratio=False)
    assert scale_for_display_width(g, t, 300) == pytest.approx(3.0)
    sx, sy = scales_for_display_size(g, t, new_display_width=300)
    assert (sx, sy) == (3.0, 2.0)
