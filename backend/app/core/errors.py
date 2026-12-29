"""领域错误定义：纯 Python，不依赖 FastAPI 或数据库。"""
from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """带有稳定错误码、来源、建议处理方式的领域异常。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: str = "validation",
        source: str = "core",
        suggestion: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.category = category
        self.source = source
        self.suggestion = suggestion
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": self.category,
            "message": self.message,
            "source": self.source,
            "suggestion": self.suggestion,
            "details": dict(self.details),
        }
