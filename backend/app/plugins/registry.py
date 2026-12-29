"""轻量插件注册内核：接口版本检查、强类型参数模型绑定、无核心 switch 扩展。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel

from app.core.errors import DomainError
from app.schemas.base import BaseSchema
from app.schemas.system import PluginInfo

CORE_PLUGIN_API_VERSION = "1.0.0"
DEFAULT_PLUGIN_CATEGORIES: tuple[str, ...] = (
    "action_template",
    "effect",
    "camera_effect",
    "asset_processor",
    "ai_adapter",
    "tts_adapter",
    "alignment_adapter",
    "render_backend",
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class PluginRegistration:
    category: str
    name: str
    plugin_version: str
    api_version: str
    params_model: type[BaseSchema]
    factory: Callable[..., Any]


class PluginRegistry:
    """按类别隔离的注册表。业务核心按名称查询插件，不写死插件枚举分支。"""

    def __init__(self, categories: tuple[str, ...] = DEFAULT_PLUGIN_CATEGORIES, *, api_version: str = CORE_PLUGIN_API_VERSION) -> None:
        self._categories = frozenset(categories)
        self._api_version = api_version
        self._plugins: dict[tuple[str, str], PluginRegistration] = {}

    @property
    def api_version(self) -> str:
        return self._api_version

    def _major(self, version: str) -> int:
        if not _SEMVER_RE.fullmatch(version):
            raise DomainError("PLUGIN_VERSION_INVALID", f"插件版本号必须符合 x.y.z 格式：{version}", source="plugin_registry")
        return int(version.split(".", 1)[0])

    def register(self, registration: PluginRegistration) -> None:
        if registration.category not in self._categories:
            raise DomainError(
                "PLUGIN_CATEGORY_UNKNOWN",
                f"未知插件类别：{registration.category}",
                source="plugin_registry",
                suggestion=f"允许的类别：{sorted(self._categories)}",
            )
        if not _NAME_RE.fullmatch(registration.name):
            raise DomainError("PLUGIN_NAME_INVALID", f"插件名称不合法：{registration.name}", source="plugin_registry")
        self._major(registration.plugin_version)
        plugin_major = self._major(registration.api_version)
        core_major = self._major(self._api_version)
        if plugin_major != core_major:
            raise DomainError(
                "PLUGIN_API_VERSION_MISMATCH",
                f"插件 {registration.name} 声明接口版本 {registration.api_version}，与核心接口版本 {self._api_version} 主版本不兼容",
                source="plugin_registry",
                suggestion="请使用匹配主版本接口的插件，或为新主版本接口新增独立插件模块",
            )
        if not (isinstance(registration.params_model, type) and issubclass(registration.params_model, BaseSchema)):
            raise DomainError("PLUGIN_PARAMS_MODEL_INVALID", "插件 params_model 必须继承 BaseSchema（强类型）", source="plugin_registry")
        if not callable(registration.factory):
            raise DomainError("PLUGIN_FACTORY_INVALID", "插件 factory 必须可调用", source="plugin_registry")

        key = (registration.category, registration.name)
        if key in self._plugins:
            raise DomainError("PLUGIN_DUPLICATE", f"插件重复注册：{registration.category}/{registration.name}", source="plugin_registry")

        # 禁止携带未声明字段的万能字典参数模型绕过强类型约束
        extra_setting = getattr(registration.params_model.model_config, "get", lambda k, d=None: d)("extra")
        if extra_setting != "forbid":
            raise DomainError("PLUGIN_PARAMS_NOT_STRICT", "插件 params_model 必须设置 extra='forbid'", source="plugin_registry")

        self._plugins[key] = registration

    def get(self, category: str, name: str) -> PluginRegistration:
        key = (category, name)
        if key not in self._plugins:
            raise DomainError("PLUGIN_NOT_FOUND", f"未注册的插件：{category}/{name}", source="plugin_registry")
        return self._plugins[key]

    def validate_params(self, category: str, name: str, raw: Any) -> BaseModel:
        registration = self.get(category, name)
        return registration.params_model.model_validate(raw)

    def create(self, category: str, name: str, raw_params: Any) -> Any:
        registration = self.get(category, name)
        typed_params = registration.params_model.model_validate(raw_params)
        return registration.factory(typed_params)

    def unregister(self, category: str, name: str) -> None:
        key = (category, name)
        if key not in self._plugins:
            raise DomainError("PLUGIN_NOT_FOUND", f"未注册的插件：{category}/{name}", source="plugin_registry")
        del self._plugins[key]

    def list_plugins(self, category: str | None = None) -> list[PluginInfo]:
        items = [
            PluginInfo(
                category=reg.category,
                name=reg.name,
                plugin_version=reg.plugin_version,
                api_version=reg.api_version,
            )
            for (cat, _), reg in self._plugins.items()
            if category is None or cat == category
        ]
        return sorted(items, key=lambda info: (info.category, info.name))
