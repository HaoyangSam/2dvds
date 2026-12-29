"""项目服务（1A-2）：SQLite 唯一事实源 + 乐观锁 + 幂等 + JSON 快照同步与修复。"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from app.core.atomic_io import content_sha256_hex
from app.core.config import CORE_SCHEMA_VERSION, AppConfig
from app.core.errors import DomainError
from app.core.logging import request_id_var, setup_logging
from app.core.paths import ensure_new_project_directory, validate_windows_segment
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, apply_migrations, current_db_version
from app.schemas.api import ApiWarning
from app.schemas.base import new_id, utc_now
from app.schemas.management import ProjectInspectResult
from app.schemas.persistence import (
    CloseProjectResponse,
    CreateProjectRequest,
    CurrentProjectResponse,
    OpenProjectResult,
    SaveProjectRequest,
    SaveProjectResult,
)
from app.schemas.project import ProjectEntity, ProjectMediaSettings, ProjectProvenance
from app.services.app_db_service import AppDbService
from app.services.snapshot_service import (
    OBJECT_TYPE_PROJECT,
    PROJECT_SNAPSHOT_FILENAME,
    expected_project_content_sha,
    export_project_snapshot,
    is_snapshot_file_consistent,
)

SnapshotWriter = Callable[[Path, ProjectEntity], str]


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _settings_to_columns(settings: ProjectMediaSettings) -> dict:
    return {
        "width": settings.width,
        "height": settings.height,
        "fps_num": settings.fps_num,
        "fps_den": settings.fps_den,
        "par_num": settings.par_num,
        "par_den": settings.par_den,
        "working_color_space": settings.color.working_color_space,
        "output_primaries": settings.color.output_primaries,
        "output_transfer": settings.color.output_transfer,
        "output_matrix": settings.color.output_matrix,
        "pixel_format": settings.color.pixel_format,
        "container": settings.container,
        "video_codec": settings.video_codec,
        "audio_sample_rate": settings.audio_sample_rate,
        "audio_channels": settings.audio_channels,
        "audio_codec": settings.audio_codec,
    }


def _settings_from_row(row: sqlite3.Row) -> ProjectMediaSettings:
    return ProjectMediaSettings(
        width=row["width"],
        height=row["height"],
        fps_num=row["fps_num"],
        fps_den=row["fps_den"],
        par_num=row["par_num"],
        par_den=row["par_den"],
        color={
            "working_color_space": row["working_color_space"],
            "output_primaries": row["output_primaries"],
            "output_transfer": row["output_transfer"],
            "output_matrix": row["output_matrix"],
            "pixel_format": row["pixel_format"],
        },
        container=row["container"],
        video_codec=row["video_codec"],
        audio_sample_rate=row["audio_sample_rate"],
        audio_channels=row["audio_channels"],
        audio_codec=row["audio_codec"],
    )


def _upsert_settings_row(conn: sqlite3.Connection, settings: ProjectMediaSettings, default_font_id: str | None) -> None:
    cols = _settings_to_columns(settings)
    cols["id"] = 1
    cols["default_font_id"] = default_font_id
    names = list(cols.keys())
    placeholders = ", ".join("?" for _ in names)
    updates = ", ".join(f"{k}=excluded.{k}" for k in names if k != "id")
    conn.execute(
        f"INSERT INTO project_settings ({', '.join(names)}) VALUES ({placeholders}) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}",
        tuple(cols[k] for k in names),
    )


class ProjectService:
    """管理单个进程内当前打开的项目。数据库读写均使用独立短连接。"""

    def __init__(self, config: AppConfig, *, snapshot_writer: SnapshotWriter | None = None) -> None:
        self._config = config
        # 构造服务时绝不主动创建任何目录（包括模块级 app = create_app() 被 import 时）；
        # 仅当运行目录已由 lifespan/CLI 初始化后才挂载文件日志句柄。
        logs_dir = config.home_path / "logs"
        log_dir_arg = logs_dir if (config.enable_file_logging and logs_dir.is_dir()) else None
        self._logger = setup_logging(log_dir_arg, level=config.log_level)
        self._snapshot_writer: SnapshotWriter = snapshot_writer or export_project_snapshot
        self._lock = threading.RLock()
        self._root: Path | None = None
        self._session_id: str | None = None
        self.app_db = AppDbService(config)

    def require_open_paths(self) -> tuple[Path, Path]:
        with self._lock:
            return self._require_open()

    @property
    def operation_lock(self) -> threading.RLock:
        return self._lock

    def current_session_id(self) -> str | None:
        return self._session_id

    def _rebind_session_after_restore(self, session_id: str) -> None:
        with self._lock:
            self._session_id = session_id

    @property
    def is_open(self) -> bool:
        return self._root is not None

    @property
    def open_root(self) -> Path | None:
        return self._root

    def _require_open(self) -> tuple[Path, Path]:
        if self._root is None:
            raise DomainError("PROJECT_NOT_OPEN", "当前没有打开的项目", source="project_service", category="state")
        return self._root, self._root / DB_FILENAME

    def _read_entity_locked(self, conn: sqlite3.Connection) -> tuple[ProjectEntity, str | None]:
        meta = conn.execute("SELECT * FROM project_meta WHERE id=1").fetchone()
        settings_row = conn.execute("SELECT * FROM project_settings WHERE id=1").fetchone()
        if meta is None or settings_row is None:
            raise DomainError("DB_PROJECT_META_MISSING", "数据库缺少项目主记录或设置记录", category="database", source="project_service")
        if int(meta["schema_version"]) > CORE_SCHEMA_VERSION:
            raise DomainError("UNSUPPORTED_PROJECT_SCHEMA", "项目实体 schema_version 高于当前支持版本", category="compatibility", source="project_service")
        provenance = None
        if meta["origin_project_id"] is not None:
            provenance = ProjectProvenance(origin_project_id=meta["origin_project_id"], origin_revision=meta["origin_revision"])
        entity = ProjectEntity(
            id=meta["project_id"],
            name=meta["name"],
            schema_version=meta["schema_version"],
            revision=meta["revision"],
            created_at=datetime.fromisoformat(meta["created_at"]),
            updated_at=datetime.fromisoformat(meta["updated_at"]),
            description=meta["description"],
            settings=_settings_from_row(settings_row),
            provenance=provenance,
        )
        return entity, settings_row["default_font_id"]

    def get_current(self) -> CurrentProjectResponse:
        with self._lock:
            root, db_path = self._require_open()
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                entity, font_id = self._read_entity_locked(conn)
                db_ver = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
            return CurrentProjectResponse(
                project=entity,
                open_directory=str(root),
                session_id=self._session_id,
                default_font_id=font_id,
                db_schema_version=db_ver,
            )

    def inspect_project(self, project_dir_arg: str | Path) -> ProjectInspectResult:
        """只读预检项目目录与数据库结构版本（不迁移、不建表、不修改 WAL 内容）。"""
        project_dir = Path(project_dir_arg).resolve()
        db_path = project_dir / DB_FILENAME
        if not project_dir.is_dir() or not db_path.is_file():
            raise DomainError("DB_NOT_FOUND", f"未找到项目数据库文件 {DB_FILENAME}：{project_dir}", category="not_found", source="project_service")
        raw = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        raw.row_factory = sqlite3.Row
        try:
            version = current_db_version(raw, PROJECT_MIGRATIONS_DIR)
            if version < 1:
                raise DomainError("DB_NOT_INITIALIZED", "项目数据库尚未初始化核心结构", category="database", source="project_service")
            meta = raw.execute("SELECT project_id, name, revision, schema_version FROM project_meta WHERE id=1").fetchone()
            if meta is None:
                raise DomainError("DB_PROJECT_META_MISSING", "项目数据库缺少 project_meta 记录", category="database", source="project_service")
            return ProjectInspectResult(
                directory=str(project_dir),
                project_id=meta["project_id"],
                name=meta["name"],
                revision=int(meta["revision"]),
                schema_version=int(meta["schema_version"]),
                db_schema_version=version,
                target_db_schema_version=LATEST_PROJECT_DB_VERSION,
                requires_migration=version < LATEST_PROJECT_DB_VERSION,
            )
        finally:
            raw.close()

    def create_project(self, req: CreateProjectRequest) -> OpenProjectResult:
        with self._lock:
            if self._root is not None:
                raise DomainError("PROJECT_ALREADY_OPEN", "已有项目处于打开状态，请先关闭当前项目", source="project_service")
            target_dir = Path(req.directory)
            validate_windows_segment(target_dir.name)
            project_dir = ensure_new_project_directory(target_dir)
            db_path = project_dir / DB_FILENAME
            project_id = new_id("proj")
            session_id = new_id("sess")
            now = utc_now()
            now_str = _iso(now)

            try:
                with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                    apply_migrations(conn, PROJECT_MIGRATIONS_DIR, atomic_batch=True)
                    with immediate_transaction(conn) as tx:
                        tx.execute(
                            "INSERT INTO project_meta (id, project_id, name, description, schema_version, revision, "
                            "origin_project_id, origin_revision, created_at, updated_at, last_opened_at, closed_cleanly) "
                            "VALUES (1, ?, ?, ?, 1, 1, NULL, NULL, ?, ?, ?, 0)",
                            (project_id, req.name, req.description, now_str, now_str, now_str),
                        )
                        _upsert_settings_row(tx, req.settings, None)
                        tx.execute(
                            "INSERT INTO project_sessions (session_id, client_kind, status, started_at, last_heartbeat_at) "
                            "VALUES (?, 'api', 'active', ?, ?)",
                            (session_id, now_str, now_str),
                        )
                        entity = self._read_entity_locked(tx)[0]
                        tx.execute(
                            "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, "
                            "content_sha256, status, updated_at) VALUES (?, ?, ?, ?, 1, ?, 'pending_export', ?)",
                            (OBJECT_TYPE_PROJECT, project_id, PROJECT_SNAPSHOT_FILENAME, entity.schema_version, expected_project_content_sha(entity), now_str),
                        )
            except Exception:
                # 新建过程若在建库阶段失败，目录内可能已有部分 DB 文件；保留现场并明确报错，不擅自删除用户目录
                raise

            self._root = project_dir
            self._session_id = session_id
            for rel in ("assets/fonts", "characters/parts", "characters", "assets/characters/parts", "cache/.incoming", "scenes"):
                (project_dir / rel).mkdir(parents=True, exist_ok=True)
            sync_warns = self._sync_snapshot(entity)
            try:
                self.app_db.register_project_opened(project_id, entity.name, project_dir)
            except Exception as reg_exc:  # 注册表为便利缓存，失败不影响主库事实数据
                self._logger.warning("写入 app.db 最近打开登记失败（不影响项目主库）：%s", reg_exc)
            self._logger.info("项目创建成功", extra={"project_id": project_id, "revision": entity.revision})
            return OpenProjectResult(
                project=entity,
                session_id=session_id,
                snapshots_repaired=False,
                warnings=sync_warns,
                default_font_id=None,
                db_schema_version=LATEST_PROJECT_DB_VERSION,
            )

    def open_project(self, project_dir_arg: str | Path, *, allow_migration: bool = True) -> OpenProjectResult:
        with self._lock:
            if self._root is not None:
                raise DomainError("PROJECT_ALREADY_OPEN", "已有项目处于打开状态，请先关闭当前项目", source="project_service")
            project_dir = Path(project_dir_arg).resolve()
            db_path = project_dir / DB_FILENAME
            if not project_dir.is_dir() or not db_path.is_file():
                raise DomainError(
                    "DB_NOT_FOUND",
                    f"指定目录不是有效的 2dvds 项目（未找到 {DB_FILENAME}）：{project_dir}",
                    category="not_found",
                    source="project_service",
                )

            migrated_from: int | None = None
            pre_backup_id: str | None = None
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                db_version = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
                if db_version < 1:
                    raise DomainError("DB_NOT_INITIALIZED", "项目数据库尚未初始化核心结构", source="project_service")
                if db_version < LATEST_PROJECT_DB_VERSION:
                    if not allow_migration:
                        raise DomainError(
                            "PROJECT_MIGRATION_REQUIRED",
                            f"该项目为旧版数据库结构（迁移版本 {db_version}），当前软件使用结构版本 {LATEST_PROJECT_DB_VERSION}，需确认后升级打开",
                            category="compatibility",
                            source="project_service",
                            suggestion="确认升级后软件会先自动创建可独立恢复的在线保护备份，再执行迁移；原数据 revision 与设置保持不变",
                            details={"current_db_version": db_version, "target_db_version": LATEST_PROJECT_DB_VERSION},
                        )
                    # 迁移前先做在线保护备份（DELETE 单文件 + integrity_check），备份失败则绝不执行迁移
                    from app.services.backup_service import _online_backup

                    pre_bkp = _online_backup(self, project_dir, db_path, "pre_migrate")
                    pre_backup_id = pre_bkp.backup_id
                    migrated_from = db_version
                    try:
                        db_version = apply_migrations(conn, PROJECT_MIGRATIONS_DIR, atomic_batch=True)
                    except Exception as mig_exc:
                        fk_check = conn.execute("PRAGMA integrity_check").fetchone()[0]
                        raise DomainError(
                            "MIGRATION_FAILED_ROLLED_BACK",
                            f"数据库结构升级失败并已回滚（完整性检查：{fk_check}）：{mig_exc}",
                            category="database",
                            source="project_service",
                            suggestion=f"迁移前保护备份已保存在 backups/（backup_id={pre_backup_id}），可用备份恢复功能还原",
                            details={"pre_migrate_backup_id": pre_backup_id, "db_version_after_rollback": current_db_version(conn, PROJECT_MIGRATIONS_DIR)},
                        ) from mig_exc
                if db_version < LATEST_PROJECT_DB_VERSION:
                    db_version = apply_migrations(conn, PROJECT_MIGRATIONS_DIR, atomic_batch=True)
                with immediate_transaction(conn) as tx:
                    now_dt = utc_now()
                    cutoff_iso = _iso(now_dt - timedelta(seconds=self._config.session_timeout_sec))
                    # 心跳超时的旧会话标记 expired；活跃未超时会话保留原状，可由显式 takeover 接口接管
                    tx.execute(
                        "UPDATE project_sessions SET status='expired', closed_at=? "
                        "WHERE status='active' AND last_heartbeat_at < ?",
                        (_iso(now_dt), cutoff_iso),
                    )
                    tx.execute("UPDATE project_meta SET last_opened_at=?, closed_cleanly=0 WHERE id=1", (_iso(now_dt),))
                    entity, default_font_id = self._read_entity_locked(tx)
                    session_id = new_id("sess")
                    now_str = _iso(now_dt)
                    tx.execute(
                        "INSERT INTO project_sessions (session_id, client_kind, status, started_at, last_heartbeat_at) "
                        "VALUES (?, 'api', 'active', ?, ?)",
                        (session_id, now_str, now_str),
                    )

            for rel_dir in ("assets/fonts", "characters", "assets/characters/parts"):
                (project_dir / rel_dir).mkdir(parents=True, exist_ok=True)
            self._root = project_dir
            self._session_id = session_id

            # 快照对账：以 SQLite 为事实源，校验 json_snapshots 状态与磁盘文件实际内容
            repaired = False
            warnings: list[ApiWarning] = []
            if migrated_from is not None:
                warnings.append(
                    ApiWarning(
                        code="DB_SCHEMA_MIGRATED",
                        message=f"项目数据库结构已从版本 {migrated_from} 安全升级至 {db_version}（业务 schema_version 保持 1），升级前保护备份已生成",
                        suggestion=f"如需回退到升级前状态，可在备份列表中找到 {pre_backup_id} 并确认恢复",
                    )
                )
            expected_sha = expected_project_content_sha(entity)
            consistent = is_snapshot_file_consistent(project_dir, entity.revision, expected_sha)
            row_state_ok = False
            with closing(open_connection(project_dir / DB_FILENAME, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                snap_row = conn.execute(
                    "SELECT status, revision, content_sha256 FROM json_snapshots WHERE object_type=? AND object_id=?",
                    (OBJECT_TYPE_PROJECT, entity.id),
                ).fetchone()
                row_state_ok = (
                    snap_row is not None
                    and snap_row["status"] == "synced"
                    and snap_row["revision"] == entity.revision
                    and snap_row["content_sha256"] == expected_sha
                )
                pending_file_count = int(conn.execute("SELECT COUNT(*) FROM file_operation_journal WHERE status='pending'").fetchone()[0])

            if not (consistent and row_state_ok):
                repair_warns = self._sync_snapshot(entity)
                warnings.extend(repair_warns)
                if not repair_warns:
                    repaired = True
                    warnings.append(
                        ApiWarning(
                            code="SNAPSHOT_REPAIRED_FROM_DB",
                            message="检测到 project.json 快照缺失、过期或与数据库不一致，已根据 SQLite 事实数据自动重建快照",
                            suggestion="JSON 快照仅为导出副本，请勿手工编辑 project.json 代替软件保存",
                        )
                    )
            # 阶段 2：角色 JSON 快照对账（DB 版本 >=3 时生效，缺失/损坏由 SQLite 自动重建，不改动 snapshots_repaired 原语义）
            from app.services.character_snapshot_service import reconcile_character_snapshots

            char_repaired, char_warns = reconcile_character_snapshots(
                project_dir, project_dir / DB_FILENAME, self._config.sqlite_busy_timeout_ms
            )
            warnings.extend(char_warns)
            # 阶段 3：场景与场景时间轴 JSON 快照对账（DB 版本 >=4 时生效，不改动 snapshots_repaired 原语义）
            from app.services.scene_snapshot_service import reconcile_scene_snapshots

            scene_repaired, scene_warns = reconcile_scene_snapshots(
                project_dir, project_dir / DB_FILENAME, self._config.sqlite_busy_timeout_ms
            )
            warnings.extend(scene_warns)
            if pending_file_count > 0:
                warnings.append(
                    ApiWarning(
                        code="PENDING_FILE_OPERATIONS_FOUND",
                        message=f"发现 {pending_file_count} 笔状态为 pending 的文件账本记录，请在文件对账接口查看并处理",
                        suggestion="软件不会自动删除或改名孤儿文件；可确认入库、移入隔离区或结束账本",
                    )
                )
            try:
                self.app_db.register_project_opened(entity.id, entity.name, project_dir)
            except Exception as reg_exc:
                self._logger.warning("写入 app.db 最近打开登记失败（不影响项目主库）：%s", reg_exc)
            self._logger.info("项目已打开", extra={"project_id": entity.id, "revision": entity.revision})
            return OpenProjectResult(
                project=entity,
                session_id=session_id,
                snapshots_repaired=repaired,
                warnings=warnings,
                default_font_id=default_font_id,
                db_schema_version=db_version,
                migrated_from_db_version=migrated_from,
                character_snapshots_repaired=char_repaired,
                scene_snapshots_repaired=scene_repaired,
            )

    def save_project(self, req: SaveProjectRequest) -> SaveProjectResult:
        with self._lock:
            root, db_path = self._require_open()
            fingerprint = content_sha256_hex(req.model_dump(mode="json"))

            replay_project: ProjectEntity | None = None
            replay_committed = False
            committed_entity: ProjectEntity | None = None
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    prior = tx.execute(
                        "SELECT request_fingerprint, result_json FROM operation_journal WHERE command_id=?",
                        (req.command_id,),
                    ).fetchone()
                    if prior is not None:
                        if prior["request_fingerprint"] != fingerprint:
                            raise DomainError(
                                "COMMAND_CONFLICT",
                                f"command_id={req.command_id} 已用于另一笔不同内容的请求，已拒绝执行",
                                category="idempotency",
                                source="project_service",
                            )
                        stored = SaveProjectResult.model_validate_json(prior["result_json"])
                        replay_project = stored.project
                        replay_committed = True
                        replay_idempotent = True
                        new_revision = stored.revision
                    else:
                        meta = tx.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()
                        current_revision = int(meta["revision"])
                        if req.base_revision != current_revision:
                            raise DomainError(
                                "REVISION_CONFLICT",
                                f"保存被拒绝：当前项目 revision 已变为 {current_revision}，而你的基础版本 base_revision={req.base_revision} 已过期",
                                category="conflict",
                                source="project_service",
                                suggestion="请先重新读取最新项目数据，确认合并后再保存",
                                details={"base_revision": req.base_revision, "current_revision": current_revision},
                            )

                        current_entity, current_font_id = self._read_entity_locked(tx)
                        next_revision = current_revision + 1
                        now_dt = utc_now()
                        now_str = _iso(now_dt)

                        merged = {
                            **current_entity.model_dump(),
                            "revision": next_revision,
                            "updated_at": now_dt,
                            "name": req.name if req.name is not None else current_entity.name,
                            "description": req.description if req.description is not None else current_entity.description,
                            "settings": req.settings.model_dump() if req.settings is not None else current_entity.settings.model_dump(),
                        }
                        next_entity = ProjectEntity.model_validate(merged)

                        tx.execute(
                            "UPDATE project_meta SET name=?, description=?, revision=?, updated_at=? WHERE id=1",
                            (next_entity.name, next_entity.description, next_revision, now_str),
                        )
                        next_font_id = req.default_font_id if "default_font_id" in req.model_fields_set else current_font_id
                        if current_db_version(tx, PROJECT_MIGRATIONS_DIR) >= 2:
                            if next_font_id != current_font_id:
                                # 同步 asset_references 中“项目默认字体”引用行（仅当 font_id 已登记且有导入资产时落 asset 外键）
                                tx.execute(
                                    "DELETE FROM asset_references WHERE source_type='project_font' AND source_id='project_settings'"
                                )
                                if next_font_id is not None:
                                    f_asset = tx.execute(
                                        "SELECT font_asset_id FROM project_fonts WHERE font_id=?", (next_font_id,)
                                    ).fetchone()
                                    if f_asset is not None and f_asset["font_asset_id"] is not None:
                                        arev_row = tx.execute(
                                            "SELECT current_revision FROM assets WHERE asset_id=?", (f_asset["font_asset_id"],)
                                        ).fetchone()
                                        arev = int(arev_row["current_revision"]) if arev_row else 1
                                        tx.execute(
                                            "INSERT INTO asset_references (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at) "
                                            "VALUES ('project_font', 'project_settings', ?, ?, 'font_file', ?)",
                                            (f_asset["font_asset_id"], arev, now_str),
                                        )
                        _upsert_settings_row(tx, next_entity.settings, next_font_id)

                        expected_sha = expected_project_content_sha(next_entity)
                        tx.execute(
                            "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, "
                            "content_sha256, status, updated_at, last_error) VALUES (?, ?, ?, ?, ?, ?, 'pending_export', ?, NULL) "
                            "ON CONFLICT(object_type, object_id) DO UPDATE SET schema_version=excluded.schema_version, "
                            "revision=excluded.revision, content_sha256=excluded.content_sha256, status='pending_export', "
                            "updated_at=excluded.updated_at, last_error=NULL",
                            (OBJECT_TYPE_PROJECT, next_entity.id, PROJECT_SNAPSHOT_FILENAME, next_entity.schema_version, next_revision, expected_sha, now_str),
                        )
                        # 手动保存生效时，同事务将未处理的 active 草稿标记为 superseded_by_save
                        tx.execute(
                            "UPDATE recovery_snapshots SET status='superseded_by_save', resolved_at=? WHERE status='active'",
                            (now_str,),
                        )

                        result = SaveProjectResult(
                            committed=True,
                            snapshot_synced=False,
                            idempotent_replay=False,
                            revision=next_revision,
                            project=next_entity,
                            warnings=[],
                        )
                        tx.execute(
                            "INSERT INTO operation_journal (command_id, operation_type, request_fingerprint, result_json, revision_after, created_at) "
                            "VALUES (?, 'save_project', ?, ?, ?, ?)",
                            (req.command_id, fingerprint, result.model_dump_json(), next_revision, now_str),
                        )
                        new_revision = next_revision
                        committed_entity = next_entity

            if replay_committed and replay_project is not None:
                warns = self._sync_snapshot(replay_project)
                synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in warns)
                return SaveProjectResult(
                    committed=True,
                    snapshot_synced=synced,
                    idempotent_replay=True,
                    revision=new_revision,
                    project=replay_project,
                    warnings=warns,
                )

            assert committed_entity is not None
            # 导出本次事务提交的确切 revision 实体（避免并发下误读更高 revision 与快照表记录不一致）
            warns = self._sync_snapshot(committed_entity)
            synced = not any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in warns)
            result_out = SaveProjectResult(
                committed=True,
                snapshot_synced=synced,
                idempotent_replay=False,
                revision=new_revision,
                project=committed_entity,
                warnings=warns,
            )
            try:
                self.app_db.touch_project_saved(committed_entity.id)
            except Exception:
                pass
            self._logger.info(
                "项目保存事务已提交",
                extra={"revision": result_out.revision, "snapshot_synced": result_out.snapshot_synced, "request_id": request_id_var.get()},
            )
            return result_out

    def close_project(self) -> CloseProjectResponse:
        with self._lock:
            if self._root is None:
                return CloseProjectResponse(closed=False)
            root, db_path = self._require_open()
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    now_str = _iso(utc_now())
                    if self._session_id:
                        tx.execute(
                            "UPDATE project_sessions SET status='closed', closed_at=?, last_heartbeat_at=? "
                            "WHERE session_id=? AND status='active'",
                            (now_str, now_str, self._session_id),
                        )
                    # 正常关闭只更新会话状态标记，不改动用户数据内容 revision；
                    # 未保存的恢复草稿按 5.3 规则标为 discarded（保留历史数据行但不作为崩溃恢复提示）
                    tx.execute(
                        "UPDATE recovery_snapshots SET status='discarded', resolved_at=? WHERE status='active'",
                        (now_str,),
                    )
                    # 正常关闭只更新会话状态标记，不改动用户数据内容 revision
                    tx.execute("UPDATE project_meta SET closed_cleanly=1 WHERE id=1")
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass
            self._root = None
            self._session_id = None
            self._logger.info("项目正常关闭", extra={"project_root": str(root)})
            return CloseProjectResponse(closed=True)

    def read_default_font_id(self) -> str | None:
        with self._lock:
            _, db_path = self._require_open()
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                _, font_id = self._read_entity_locked(conn)
                return font_id

    def sync_snapshot_now(self) -> list[ApiWarning]:
        with self._lock:
            _, db_path = self._require_open()
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                entity, _ = self._read_entity_locked(conn)
            return self._sync_snapshot(entity)

    def _sync_snapshot(self, entity: ProjectEntity) -> list[ApiWarning]:
        root, db_path = self._require_open()
        now_str = _iso(utc_now())
        try:
            # 若其他实例已提交更高 revision，则本次导出已过期，跳过以免旧快照覆盖新快照
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                latest_rev_row = conn.execute("SELECT revision FROM project_meta WHERE id=1").fetchone()
                latest_rev = int(latest_rev_row["revision"]) if latest_rev_row else entity.revision
            if latest_rev > entity.revision:
                return [
                    ApiWarning(
                        code="SNAPSHOT_NEWER_REVISION_PRESENT",
                        message=f"已有更新的保存提交（当前数据库 revision={latest_rev}），已跳过本次旧版本快照覆盖",
                        suggestion="请重新打开或读取项目以同步最新快照状态",
                    )
                ]

            sha = self._snapshot_writer(root, entity)
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='synced', content_sha256=?, last_error=NULL, updated_at=? "
                        "WHERE object_type=? AND object_id=? AND revision <= ?",
                        (sha, now_str, OBJECT_TYPE_PROJECT, entity.id, entity.revision),
                    )
            return []
        except Exception as exc:
            err_text = f"{type(exc).__name__}: {exc}"
            with closing(open_connection(db_path, busy_timeout_ms=self._config.sqlite_busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='export_failed', last_error=?, updated_at=? "
                        "WHERE object_type=? AND object_id=?",
                        (err_text[:2000], now_str, OBJECT_TYPE_PROJECT, entity.id),
                    )
            self._logger.error("project.json 快照导出失败（数据库已提交）", extra={"error": err_text})
            return [
                ApiWarning(
                    code="SNAPSHOT_EXPORT_FAILED",
                    message=f"project.json 快照写出失败，但数据库已成功保存（revision={entity.revision}）：{err_text}",
                    suggestion="无需重新提交数据以免重复递增版本；下次重新打开项目时软件会自动从数据库重建快照",
                )
            ]
