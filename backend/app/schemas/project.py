"""项目聚合与媒体规格 Schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .base import BaseSchema, EntityMeta, ID_PATTERN


class VideoColorSettings(BaseSchema):
    """分离工作色彩空间、输出原色、传递特性、矩阵与像素格式。

    默认组合（sRGB 工作空间 + BT.709 原色 + iec61966-2-1(sRGB) 传递 + BT.709 YUV 矩阵）
    物理自洽：sRGB 与 BT.709 色域原色相同，传递曲线一致，导出仅需做 RGB→BT.709 YUV 矩阵转换。
    """

    working_color_space: Literal["srgb"] = "srgb"
    output_primaries: Literal["bt709"] = "bt709"
    output_transfer: Literal["iec61966-2-1", "bt709"] = "iec61966-2-1"
    output_matrix: Literal["bt709"] = "bt709"
    pixel_format: Literal["yuv420p"] = "yuv420p"


class ProjectMediaSettings(BaseSchema):
    """集中管理的画面与媒体规格，分辨率/帧率等不硬编码在业务逻辑中。"""

    width: int = Field(default=1920, gt=0)
    height: int = Field(default=1080, gt=0)
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)
    par_num: int = Field(default=1, gt=0)
    par_den: int = Field(default=1, gt=0)
    color: VideoColorSettings = Field(default_factory=VideoColorSettings)
    container: Literal["mp4"] = "mp4"
    video_codec: Literal["h264"] = "h264"
    audio_sample_rate: Literal[44100, 48000] = 48000
    audio_channels: Literal[1, 2] = 2
    audio_codec: Literal["aac"] = "aac"

    @model_validator(mode="after")
    def validate_dimensions_even(self) -> ProjectMediaSettings:
        if self.width % 2 != 0 or self.height % 2 != 0:
            raise ValueError("H.264 yuv420p 输出要求分辨率的宽和高均为偶数")
        return self


class ProjectProvenance(BaseSchema):
    origin_project_id: str | None = Field(default=None, pattern=ID_PATTERN)
    origin_revision: int | None = Field(default=None, ge=1)


class ProjectEntity(EntityMeta):
    type: Literal["project"] = "project"
    description: str = Field(default="", max_length=2000)
    settings: ProjectMediaSettings = Field(default_factory=ProjectMediaSettings)
    provenance: ProjectProvenance | None = None

    @property
    def project_id(self) -> str:
        return self.id
