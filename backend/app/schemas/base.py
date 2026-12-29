"""统一 Schema 基类与实体元数据。"""
from __future__ import annotations

import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ID_PATTERN = r"^[a-z][a-z0-9_]{1,20}_[0-9a-f]{32}$"
_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]{0,20}$")


class BaseSchema(BaseModel):
    """所有核心 Pydantic 模型的严格基类：拒绝未知字段、拒绝 NaN/Infinity。"""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        allow_inf_nan=False,
        str_strip_whitespace=False,
    )


class EntityMeta(BaseSchema):
    """可持久化实体的公共元数据。值对象不继承本类。"""

    id: str = Field(pattern=ID_PATTERN)
    name: str = Field(min_length=1, max_length=200)
    schema_version: int = Field(ge=1)
    revision: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("时间戳必须带时区（UTC 或本地时区偏移）")
        return value

    @model_validator(mode="after")
    def check_time_order(self) -> EntityMeta:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at 不能早于 created_at")
        return self


def new_id(prefix: str) -> str:
    """生成符合 ID_PATTERN 的唯一 ID。"""
    if not _PREFIX_RE.fullmatch(prefix):
        raise ValueError(f"非法 ID 前缀: {prefix!r}")
    return f"{prefix}_{uuid.uuid4().hex}"


def utc_now() -> datetime:
    from datetime import timezone

    return datetime.now(timezone.utc)
