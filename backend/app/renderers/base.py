"""统一渲染后端抽象接口（仅接口契约，1A 不实现具体渲染器）。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.renderers.ir import RenderSceneSnapshot


@dataclass(frozen=True)
class RendererCapabilities:
    backend_name: str
    supports_svg: bool
    supports_text: bool
    max_parallel_workers: int


@dataclass(frozen=True)
class RenderFrameResult:
    frame_index: int
    width: int
    height: int
    pixel_format: str
    frame_payload_sha256: str
    renderer_name: str


class RendererBackend(ABC):
    """渲染器纯函数契约：不得修改传入 snapshot 或写项目数据库。"""

    @property
    @abstractmethod
    def name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def capabilities(self) -> RendererCapabilities:
        raise NotImplementedError

    @abstractmethod
    def render_frame(self, snapshot: RenderSceneSnapshot, frame_index: int) -> RenderFrameResult:
        raise NotImplementedError
