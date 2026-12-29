"""纯二维坐标与父子层级变换内核，不依赖 Konva、数据库或网络。"""
from __future__ import annotations

import math
from collections.abc import Iterable

from app.core.errors import DomainError
from app.schemas.geometry import Affine2D, DisplaySize, GeometrySize, HierarchyNode, Transform2D

Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_EPSILON = 1e-12


def _clean_zero(value: float) -> float:
    # 与 TS 版本保持同一数值清理规则（避免 cos(90°) 产生 6.12e-17 残差差异）
    return 0.0 if abs(value) < 1e-15 else value


def translation(tx: float, ty: float) -> Matrix:
    return (1.0, 0.0, 0.0, 1.0, float(tx), float(ty))


def scale(sx: float, sy: float) -> Matrix:
    return (float(sx), 0.0, 0.0, float(sy), 0.0, 0.0)


def rotation_deg(degrees: float) -> Matrix:
    rad = math.radians(degrees)
    c, s = _clean_zero(math.cos(rad)), _clean_zero(math.sin(rad))
    return (c, s, -s, c, 0.0, 0.0)


def multiply(left: Matrix, right: Matrix) -> Matrix:
    """矩阵乘积 left × right（先作用 right，再作用 left）。"""
    a1, b1, c1, d1, e1, f1 = left
    a2, b2, c2, d2, e2, f2 = right
    return (
        _clean_zero(a1 * a2 + c1 * b2),
        _clean_zero(b1 * a2 + d1 * b2),
        _clean_zero(a1 * c2 + c1 * d2),
        _clean_zero(b1 * c2 + d1 * d2),
        _clean_zero(a1 * e2 + c1 * f2 + e1),
        _clean_zero(b1 * e2 + d1 * f2 + f1),
    )


def compose(*matrices: Matrix) -> Matrix:
    result: Matrix = IDENTITY
    for m in matrices:
        result = multiply(result, m)
    return result


def determinant(m: Matrix) -> float:
    return m[0] * m[3] - m[2] * m[1]


def inverse(m: Matrix) -> Matrix:
    det = determinant(m)
    if abs(det) < _EPSILON:
        raise DomainError(
            "INVALID_TRANSFORM",
            "变换矩阵不可逆（可能是缩放值为 0），无法计算保持世界位置的局部矩阵",
            category="transform",
            source="transform",
            suggestion="请确认 scale_x 和 scale_y 非零后再执行保持世界位置的重挂载",
            details={"determinant": det},
        )
    a, b, c, d, e, f = m
    return (
        _clean_zero(d / det),
        _clean_zero(-b / det),
        _clean_zero(-c / det),
        _clean_zero(a / det),
        _clean_zero((c * f - d * e) / det),
        _clean_zero((b * e - a * f) / det),
    )


def apply_to_point(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (_clean_zero(a * x + c * y + e), _clean_zero(b * x + d * y + f))


def local_matrix(transform: Transform2D | dict, geometry: GeometrySize | dict) -> Matrix:
    """M_local = T(x,y) · R(rotation) · S(sx,sy) · T(-pivot)。"""
    t = transform if isinstance(transform, Transform2D) else Transform2D.model_validate(transform)
    g = geometry if isinstance(geometry, GeometrySize) else GeometrySize.model_validate(geometry)
    pivot_x = t.anchor_x * g.base_width
    pivot_y = t.anchor_y * g.base_height
    return compose(
        translation(t.x, t.y),
        rotation_deg(t.rotation),
        scale(t.scale_x, t.scale_y),
        translation(-pivot_x, -pivot_y),
    )


def compute_display_size(geometry: GeometrySize, transform: Transform2D) -> DisplaySize:
    return DisplaySize(
        display_width=geometry.base_width * abs(transform.scale_x),
        display_height=geometry.base_height * abs(transform.scale_y),
    )


def scale_for_display_width(geometry: GeometrySize, transform: Transform2D, new_display_width: float) -> float:
    """用户修改显示宽度时换算 scale_x，保留镜像正负号，不破坏 base_width。"""
    return scales_for_display_size(geometry, transform, new_display_width=new_display_width)[0]


def scales_for_display_size(
    geometry: GeometrySize,
    transform: Transform2D,
    *,
    new_display_width: float | None = None,
    new_display_height: float | None = None,
) -> tuple[float, float]:
    """统一由显示尺寸输入计算 (scale_x, scale_y)，是否保持宽高比由 lock_aspect_ratio 控制。"""
    if new_display_width is None and new_display_height is None:
        raise DomainError("INVALID_DISPLAY_SIZE", "至少提供 new_display_width 或 new_display_height 之一", source="transform")
    for val in (new_display_width, new_display_height):
        if val is not None and val < 0:
            raise DomainError("INVALID_DISPLAY_SIZE", "显示尺寸不能为负数", source="transform")

    sx_sign = -1.0 if transform.scale_x < 0 else 1.0
    sy_sign = -1.0 if transform.scale_y < 0 else 1.0

    if transform.lock_aspect_ratio:
        # 基准比例固定为基础几何宽高比，非均匀初始缩放不隐式改变 lock 语义
        base_ratio = geometry.base_height / geometry.base_width
        if new_display_width is not None:
            w = new_display_width
            h = w * base_ratio
        else:
            h = float(new_display_height)
            w = h / base_ratio
        return (sx_sign * (w / geometry.base_width), sy_sign * (h / geometry.base_height))

    sx = sx_sign * (new_display_width / geometry.base_width) if new_display_width is not None else transform.scale_x
    sy = sy_sign * (new_display_height / geometry.base_height) if new_display_height is not None else transform.scale_y
    return (sx, sy)


def to_affine_schema(m: Matrix) -> Affine2D:
    return Affine2D(a=m[0], b=m[1], c=m[2], d=m[3], e=m[4], f=m[5])


def reparent_local_matrix(
    old_world: Matrix,
    old_local: Matrix,
    new_parent_world: Matrix | None = None,
    *,
    keep_world_transform: bool = True,
) -> Matrix:
    """返回重挂载后的局部仿射矩阵（矩阵级精确，包含必要的切变分量）。

    说明：非均匀缩放父级 + 旋转子级组合可能产生切变，强行分解回无 skew 的 TRS
    会引入误差，因此矩阵级内核直接返回精确局部矩阵。
    """
    if not keep_world_transform:
        return old_local
    parent_inv = inverse(new_parent_world) if new_parent_world is not None else IDENTITY
    return multiply(parent_inv, old_world)


def _build_index(nodes: Iterable[HierarchyNode]) -> dict[str, HierarchyNode]:
    index: dict[str, HierarchyNode] = {}
    for node in nodes:
        if node.id in index:
            raise DomainError("HIERARCHY_DUPLICATE_ID", f"层级中存在重复节点 ID：{node.id}", source="transform")
        index[node.id] = node
    for node in index.values():
        if node.parent_id is not None and node.parent_id not in index:
            raise DomainError(
                "HIERARCHY_PARENT_NOT_FOUND",
                f"节点 {node.id} 的父节点 {node.parent_id} 不存在",
                source="transform",
            )
        if node.parent_id == node.id:
            raise DomainError("HIERARCHY_CYCLE", f"节点 {node.id} 不能将自身设为父级", source="transform")
    return index


def evaluate_hierarchy(nodes: Iterable[HierarchyNode]) -> dict[str, Matrix]:
    """计算所有节点的世界矩阵；自动检测缺失父级与任意环（A→B→A 等）。"""
    index = _build_index(nodes)
    memo: dict[str, Matrix] = {}
    visiting: set[str] = set()

    def visit(node_id: str) -> Matrix:
        if node_id in memo:
            return memo[node_id]
        if node_id in visiting:
            raise DomainError(
                "HIERARCHY_CYCLE",
                f"检测到父子循环引用（涉及节点 {node_id}）",
                source="transform",
                suggestion="请解除循环链中的某一个 parent_id 关系",
                details={"node_id": node_id},
            )
        visiting.add(node_id)
        node = index[node_id]
        lm = local_matrix(node.transform, node.geometry)
        if node.parent_id is None:
            wm = lm
        else:
            wm = multiply(visit(node.parent_id), lm)
        visiting.remove(node_id)
        memo[node_id] = wm
        return wm

    for node_id in sorted(index.keys()):
        visit(node_id)
    return memo


def validate_parent_assignment(nodes: list[HierarchyNode], child_id: str, new_parent_id: str | None) -> None:
    """验证拟修改的父子关系合法性，不修改传入列表。"""
    index = _build_index(nodes)
    if child_id not in index:
        raise DomainError("HIERARCHY_NODE_NOT_FOUND", f"子节点 {child_id} 不存在", source="transform")
    copies = [
        n.model_copy(update={"parent_id": new_parent_id}) if n.id == child_id else n
        for n in nodes
    ]
    evaluate_hierarchy(copies)


def layered_depth_first_order(nodes: Iterable[HierarchyNode]) -> list[str]:
    """确定性图层顺序：同级按 (layer_order, id)，跨层级按父先子后深度优先。"""
    node_list = list(nodes)
    index = _build_index(node_list)
    # 借助世界矩阵求值同时完成环检测
    evaluate_hierarchy(node_list)
    children_map: dict[str | None, list[HierarchyNode]] = {}
    for node in index.values():
        children_map.setdefault(node.parent_id, []).append(node)
    for key in children_map:
        children_map[key].sort(key=lambda n: (n.layer_order, n.id))

    result: list[str] = []

    def walk(node: HierarchyNode) -> None:
        result.append(node.id)
        for child in children_map.get(node.id, []):
            walk(child)

    for root in children_map.get(None, []):
        walk(root)
    return result
