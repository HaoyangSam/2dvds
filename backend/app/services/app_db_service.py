"""应用级数据库 DVDS_HOME/app.db 访问服务（项目注册表、全局设置、系统字体缓存）。

纪律：
- 绝不在 import 或 __init__ 时创建目录或数据库文件；仅在首次业务请求调用时初始化；
- 数据库文件位置完全跟随 AppConfig.dvds_home（测试改 DVDS_HOME 到临时目录即可完全隔离）；
- 迁移前先通过 SQLite 官方在线备份 API 生成 DELETE 单文件备份。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, immediate_transaction, online_backup_sqlite_file, open_connection
from app.db.migrator import (
    APP_MIGRATIONS_DIR,
    LATEST_APP_DB_VERSION,
    apply_migrations,
    current_db_version,
)
from app.schemas.management import (
    AppRuntimeSettings,
    AppRuntimeSettingsPatch,
    RecentProjectItem,
    RecentProjectListResponse,
)
from app.schemas.system import HardwareAccelerationSettings

_RUNTIME_SETTINGS_KEY = "runtime_settings"
_HARDWARE_SETTINGS_KEY = "hardware_acceleration"
_FFMPEG_MACHINE_CONFIG_KEY = "machine_ffmpeg_config"
_MODEL_ADAPTER_PROFILES_KEY = "model_adapter_profiles"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AppDbService:
    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._lock = threading.RLock()
        self._ready = False

    @property
    def db_path(self) -> Path:
        return self._config.home_path.resolve() / "app.db"

    def ensure_ready(self) -> int:
        with self._lock:
            if self._ready and self.db_path.is_file():
                return LATEST_APP_DB_VERSION
            self._config.ensure_runtime_dirs()
            with closing(open_connection(self.db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                version = current_db_version(conn, APP_MIGRATIONS_DIR)
                if 0 < version < LATEST_APP_DB_VERSION:
                    backups_dir = self._config.home_path.resolve() / "backups"
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                    backup_path = backups_dir / f"app_db_pre_migrate_v{version}_{stamp}_{uuid.uuid4().hex[:6]}.sqlite3"
                    online_backup_sqlite_file(self.db_path, backup_path)
                version = apply_migrations(conn, APP_MIGRATIONS_DIR)
            self._ready = True
            return version

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.ensure_ready()
        with closing(open_connection(self.db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
            yield conn

    # ---- 全局强类型设置 ----

    def get_runtime_settings(self) -> AppRuntimeSettings:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key=?", (_RUNTIME_SETTINGS_KEY,)).fetchone()
        if row is None:
            return AppRuntimeSettings()
        return AppRuntimeSettings.model_validate_json(row["value_json"])

    def update_runtime_settings(self, patch: AppRuntimeSettingsPatch) -> AppRuntimeSettings:
        with self._lock, self.connect() as conn:
            current = self.get_runtime_settings()
            data = current.model_dump()
            for key in patch.model_fields_set:
                val = getattr(patch, key)
                if val is not None:
                    data[key] = val
            updated = AppRuntimeSettings.model_validate(data)
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (_RUNTIME_SETTINGS_KEY, updated.model_dump_json(), _now_iso()),
                )
            return updated

    def get_hardware_settings(self) -> HardwareAccelerationSettings:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key=?", (_HARDWARE_SETTINGS_KEY,)).fetchone()
        if row is None:
            return HardwareAccelerationSettings()
        return HardwareAccelerationSettings.model_validate_json(row["value_json"])

    def save_hardware_settings(self, settings: HardwareAccelerationSettings) -> HardwareAccelerationSettings:
        validated = HardwareAccelerationSettings.model_validate(settings.model_dump())
        with self._lock, self.connect() as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (_HARDWARE_SETTINGS_KEY, validated.model_dump_json(), _now_iso()),
                )
        return validated

    # ---- 阶段 7 机器级 FFmpeg 路径配置（仅记录路径字符串，绝不复制二进制） ----

    def get_ffmpeg_machine_config(self) -> "FfmpegMachineConfig":
        from app.schemas.video_export import FfmpegMachineConfig

        self.ensure_ready()
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key=?", (_FFMPEG_MACHINE_CONFIG_KEY,)).fetchone()
        if row is None:
            return FfmpegMachineConfig(ffmpeg_path=None)
        return FfmpegMachineConfig.model_validate_json(row["value_json"])

    def save_ffmpeg_machine_config(self, cfg: "FfmpegMachineConfig") -> "FfmpegMachineConfig":
        from app.schemas.video_export import FfmpegMachineConfig

        validated = FfmpegMachineConfig.model_validate(cfg.model_dump())
        self.ensure_ready()
        with self._lock, self.connect() as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (_FFMPEG_MACHINE_CONFIG_KEY, validated.model_dump_json(), _now_iso()),
                )
        return validated

    # ---- 阶段 6 机器级模型适配器非密钥配置（复用 app_settings KV，密钥绝不写入此表） ----

    def get_model_adapter_profiles(self) -> dict[str, dict]:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key=?", (_MODEL_ADAPTER_PROFILES_KEY,)).fetchone()
        if row is None:
            return {}
        data = json.loads(row["value_json"])
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            return {}
        return {str(k): v for k, v in data["profiles"].items() if isinstance(v, dict)}

    def save_model_adapter_profiles(self, profiles: dict[str, dict]) -> None:
        payload = json.dumps({"profiles": profiles}, ensure_ascii=False, sort_keys=True)
        with self._lock, self.connect() as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (_MODEL_ADAPTER_PROFILES_KEY, payload, _now_iso()),
                )

    # ---- 项目最近打开登记（仅存本机路径，不存业务内容） ----

    def register_project_opened(self, project_id: str, name: str, root_path: Path) -> None:
        root_str = str(root_path.resolve())
        now = _now_iso()
        with self._lock, self.connect() as conn:
            with immediate_transaction(conn) as tx:
                existing = tx.execute("SELECT created_at FROM project_registry WHERE project_id=?", (project_id,)).fetchone()
                created_at = existing["created_at"] if existing else now
                # 若同一路径被不同 project_id 记录占用（例如另存为后替换），先清理冲突的旧登记行
                tx.execute("DELETE FROM project_registry WHERE root_path=? AND project_id<>?", (root_str, project_id))
                tx.execute(
                    "INSERT INTO project_registry (project_id, name, root_path, created_at, last_opened_at, last_saved_at, last_known_valid) "
                    "VALUES (?, ?, ?, ?, ?, ?, 1) "
                    "ON CONFLICT(project_id) DO UPDATE SET name=excluded.name, root_path=excluded.root_path, "
                    "last_opened_at=excluded.last_opened_at, last_known_valid=1",
                    (project_id, name, root_str, created_at, now, now),
                )

    def touch_project_saved(self, project_id: str) -> None:
        with self.connect() as conn:
            with immediate_transaction(conn) as tx:
                tx.execute("UPDATE project_registry SET last_saved_at=? WHERE project_id=?", (_now_iso(), project_id))

    def list_recent_projects(self, limit: int = 20) -> RecentProjectListResponse:
        safe_limit = max(1, min(int(limit), 200))
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM project_registry ORDER BY COALESCE(last_opened_at, created_at) DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        items: list[RecentProjectItem] = []
        for r in rows:
            p = Path(r["root_path"])
            valid = p.is_dir() and (p / DB_FILENAME).is_file()
            if valid != bool(r["last_known_valid"]):
                with self.connect() as conn:
                    with immediate_transaction(conn) as tx:
                        tx.execute("UPDATE project_registry SET last_known_valid=? WHERE project_id=?", (1 if valid else 0, r["project_id"]))
            items.append(
                RecentProjectItem(
                    project_id=r["project_id"],
                    name=r["name"],
                    root_path=r["root_path"],
                    last_opened_at=r["last_opened_at"],
                    last_known_valid=valid,
                )
            )
        return RecentProjectListResponse(items=items)
