"""应用运行配置：支持 DVDS_HOME 覆盖，测试可完全注入临时目录而不污染真实用户目录。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

from pydantic import Field

from app.schemas.base import BaseSchema

APP_VERSION = "0.1.0"
CORE_SCHEMA_VERSION = 1


class AppConfig(BaseSchema):
    dvds_home: str = Field(min_length=1)
    log_level: str = "INFO"
    enable_file_logging: bool = True
    sqlite_busy_timeout_ms: int = Field(default=5000, gt=0)
    max_recovery_snapshots: int = Field(default=10, ge=1, le=100)
    session_heartbeat_interval_sec: float = Field(default=15.0, gt=0)
    session_timeout_sec: float = Field(default=30.0, gt=0)

    @property
    def home_path(self) -> Path:
        return Path(self.dvds_home)

    def ensure_runtime_dirs(self) -> Path:
        """仅当显式启动运行环境时创建运行目录；单元测试使用临时路径。"""
        root = self.home_path.resolve()
        for sub in (root, root / "logs", root / "backups", root / "tmp"):
            sub.mkdir(parents=True, exist_ok=True)
        return root


def default_dvds_home(env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    local_appdata = environ.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "2dvds"
    return Path.home() / "AppData" / "Local" / "2dvds"


def load_config_from_env(env: Mapping[str, str] | None = None) -> AppConfig:
    environ = os.environ if env is None else env
    override = environ.get("DVDS_HOME")
    home = Path(override) if override and override.strip() else default_dvds_home(environ)
    return AppConfig(
        dvds_home=str(home),
        log_level=environ.get("DVDS_LOG_LEVEL", "INFO"),
        enable_file_logging=environ.get("DVDS_ENABLE_FILE_LOG", "1") not in ("0", "false", "False"),
    )
