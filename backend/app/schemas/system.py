"""硬件加速偏好、机器硬件画像与插件元信息 Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .base import BaseSchema


class HardwareAccelerationSettings(BaseSchema):
    video_encoder_mode: Literal["auto", "cpu", "hardware"] = "auto"
    preferred_encoder: Literal["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_amf"] = "auto"
    browser_render_mode: Literal["auto", "gpu", "cpu"] = "auto"
    max_parallel_frame_workers: int = Field(default=4, ge=1, le=32)
    frame_buffer_count: int = Field(default=8, ge=1, le=64)


class GpuDeviceInfo(BaseSchema):
    name: str
    adapter_vendor: str = ""
    driver_version: str | None = None
    dedicated_memory_mb: int | None = Field(default=None, ge=0)
    is_virtual_adapter: bool = False


class HardwareProfile(BaseSchema):
    cpu_logical_cores: int = Field(ge=1)
    total_memory_mb: int = Field(ge=1)
    gpus: list[GpuDeviceInfo] = Field(default_factory=list)
    ffmpeg_path_configured: str | None = None
    probed_at: datetime
    notes: list[str] = Field(default_factory=list)


class PluginInfo(BaseSchema):
    category: str
    name: str
    plugin_version: str
    api_version: str
