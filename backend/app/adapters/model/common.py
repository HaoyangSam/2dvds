"""阶段 6 模型适配器插件公共规格与强类型参数模型。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, field_validator

from app.schemas.base import BaseSchema


@dataclass(frozen=True)
class ModelPluginSpec:
    name: str
    capability: Literal["text_model", "image_generation"]
    runtime_kind: Literal["mock", "disabled_stub"]
    provider: str
    default_model: str
    requires_api_key: bool = False
    description: str = ""


class MockTextParams(BaseSchema):
    purpose: Literal["generic", "dsl"] = "generic"
    seed: int = Field(default=42, ge=0, le=2147483647)


class MockImageParams(BaseSchema):
    width: int = Field(default=256, ge=64, le=1024)
    height: int = Field(default=256, ge=64, le=1024)
    seed: int = Field(default=42, ge=0, le=2147483647)

    @field_validator("width", "height")
    @classmethod
    def check_dim(cls, v: int) -> int:
        if v % 64 != 0:
            raise ValueError("MockImageParams 宽高必须为 64 的倍数")
        return v


class DisabledModelParams(BaseSchema):
    provider: str = "external"
