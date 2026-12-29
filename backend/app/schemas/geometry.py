"""几何、变换、锚点与图层值对象。"""
from __future__ import annotations

from pydantic import Field

from .base import BaseSchema


class GeometrySize(BaseSchema):
    """基础几何尺寸（属于对象自身数据，不因显示尺寸修改而改变）。"""

    base_width: float = Field(gt=0)
    base_height: float = Field(gt=0)


class Transform2D(BaseSchema):
    """与 Konva offset 语义对齐的二维变换参数。"""

    x: float = 0.0
    y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation: float = 0.0
    anchor_x: float = Field(default=0.5, ge=0.0, le=1.0)
    anchor_y: float = Field(default=0.5, ge=0.0, le=1.0)
    lock_aspect_ratio: bool = False


class LayerState(BaseSchema):
    layer_order: int = 0
    visible: bool = True
    locked: bool = False


class DisplaySize(BaseSchema):
    """派生显示尺寸，只读计算结果，不作为独立权威字段存储。"""

    display_width: float = Field(ge=0.0)
    display_height: float = Field(ge=0.0)


class Affine2D(BaseSchema):
    """标准 2D 仿射矩阵 matrix(a,b,c,d,e,f)：x'=a*x+c*y+e, y'=b*x+d*y+f。"""

    a: float
    b: float
    c: float
    d: float
    e: float
    f: float


class HierarchyNode(BaseSchema):
    """层级求值输入节点。id 在树内唯一，parent_id 引用同一树内节点。"""

    id: str = Field(min_length=1, max_length=200)
    parent_id: str | None = None
    transform: Transform2D = Field(default_factory=Transform2D)
    geometry: GeometrySize
    layer_order: int = 0
