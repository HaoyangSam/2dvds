"""统一 API 错误与警告 Schema（强类型，不含任意字典）。"""
from __future__ import annotations

from pydantic import Field

from .base import BaseSchema


class ErrorDetailItem(BaseSchema):
    key: str
    value: str


class ApiErrorPayload(BaseSchema):
    code: str
    category: str
    message: str
    source: str
    suggestion: str = ""
    request_id: str | None = None
    details: list[ErrorDetailItem] = Field(default_factory=list)


class ErrorResponse(BaseSchema):
    error: ApiErrorPayload


class ApiWarning(BaseSchema):
    code: str
    message: str
    suggestion: str = ""


class AdapterSwitchConfig(BaseSchema):
    """外部模型/工具统一开关配置：默认关闭。密钥字段不写入日志。"""

    enabled: bool = False
    provider: str = ""
    api_key: str = Field(default="", json_schema_extra={"writeOnly": True})
    base_url: str = ""
    model: str = ""
