"""角色 JSON 快照导出与打开对账服务（不依赖 ProjectService，避免循环导入）。

协议与 1A snapshot_service 完全一致：SQLite 为唯一事实源，_snapshot 信封记录 revision 与
content_sha256（对 data.model_dump(mode='json') 计算），json_snapshots 记录 synced/pending_export/export_failed。
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.core.atomic_io import content_sha256_hex, read_json_file, write_json_atomic
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.renderers.character_ir import validate_component_tree
from app.schemas.api import ApiWarning
from app.schemas.base import utc_now
from app.schemas.character import (
    CharacterComponent,
    CharacterDefinition,
    CharacterSnapshotFile,
    character_snapshot_relative_path,
)
from app.schemas.geometry import GeometrySize, LayerState, Transform2D
from app.schemas.persistence import ProjectSnapshotHeader

OBJECT_TYPE_CHARACTER = "character"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def expected_character_content_sha(defn: CharacterDefinition) -> str:
    return content_sha256_hex(defn.model_dump(mode="json"))


def build_character_envelope(defn: CharacterDefinition, content_sha: str) -> dict:
    return CharacterSnapshotFile(
        snapshot_info=ProjectSnapshotHeader(
            object_type=OBJECT_TYPE_CHARACTER,
            object_id=defn.id,
            schema_version=defn.schema_version,
            revision=defn.revision,
            content_sha256=content_sha,
        ),
        data=defn,
    ).model_dump(mode="json", by_alias=True)


def export_character_snapshot_file(project_dir: Path, defn: CharacterDefinition) -> str:
    sha = expected_character_content_sha(defn)
    envelope = build_character_envelope(defn, sha)
    target = project_dir / character_snapshot_relative_path(defn.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 运行时查模块全局 write_json_atomic，便于故障注入测试真实拦截磁盘写
    write_json_atomic(target, envelope)
    return sha


def is_character_snapshot_file_consistent(project_dir: Path, character_id: str, expected_revision: int, expected_sha: str) -> bool:
    path = project_dir / character_snapshot_relative_path(character_id)
    if not path.is_file():
        return False
    try:
        parsed = read_json_file(path)
        header = parsed.get("_snapshot", {})
        if header.get("object_type") != OBJECT_TYPE_CHARACTER or header.get("object_id") != character_id:
            return False
        if header.get("revision") != expected_revision or header.get("content_sha256") != expected_sha:
            return False
        validated = CharacterSnapshotFile.model_validate(parsed)
        return (
            validated.data.id == character_id
            and validated.snapshot_info.content_sha256 == expected_character_content_sha(validated.data)
        )
    except Exception:
        return False


def row_to_component(r: sqlite3.Row) -> CharacterComponent:
    return CharacterComponent(
        component_id=str(r["component_id"]),
        part_type=str(r["part_type"]),
        name=str(r["name"]),
        parent_component_id=r["parent_component_id"],
        asset_id=str(r["asset_id"]),
        asset_revision=int(r["asset_revision"]),
        geometry=GeometrySize(base_width=float(r["base_width"]), base_height=float(r["base_height"])),
        transform=Transform2D(
            x=float(r["pos_x"]), y=float(r["pos_y"]),
            scale_x=float(r["scale_x"]), scale_y=float(r["scale_y"]),
            rotation=float(r["rotation_deg"]),
            anchor_x=float(r["anchor_x"]), anchor_y=float(r["anchor_y"]),
            lock_aspect_ratio=bool(r["lock_aspect_ratio"]),
        ),
        layer=LayerState(
            layer_order=int(r["layer_order"]),
            visible=bool(r["visible"]),
            locked=bool(r["locked"]),
        ),
        opacity=float(r["opacity"]),
        viseme=(r["viseme"] if "viseme" in r.keys() else None),
    )


def canonical_components_sorted(components: list[CharacterComponent]) -> list[CharacterComponent]:
    """聚合 components 列表统一按 component_id 排序，保证相同内容序列化哈希与输入顺序无关。"""
    return sorted(components, key=lambda c: c.component_id)


def read_character_definition_conn(conn: sqlite3.Connection, character_id: str) -> CharacterDefinition:
    row = conn.execute("SELECT * FROM characters WHERE character_id=?", (character_id,)).fetchone()
    if row is None:
        raise KeyError(character_id)
    crows = conn.execute(
        "SELECT * FROM character_components WHERE character_id=? ORDER BY component_id ASC",
        (character_id,),
    ).fetchall()
    return CharacterDefinition(
        id=str(row["character_id"]),
        name=str(row["name"]),
        type="character",
        family_id=str(row["family_id"]),
        lod_label=str(row["lod_label"]),
        description=str(row["description"] or ""),
        view_key=str(row["view_key"] or "front"),
        schema_version=int(row["schema_version"]),
        revision=int(row["revision"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
        components=[row_to_component(r) for r in crows],
    )


def upsert_snapshot_row(
    conn: sqlite3.Connection,
    *,
    character_id: str,
    revision: int,
    content_sha: str,
    status: str,
    now_str: str,
    last_error: str | None = None,
) -> None:
    rel_path = character_snapshot_relative_path(character_id)
    conn.execute(
        "INSERT INTO json_snapshots (object_type, object_id, relative_path, schema_version, revision, content_sha256, status, updated_at, last_error) "
        "VALUES ('character', ?, ?, 1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_type, object_id) DO UPDATE SET relative_path=excluded.relative_path, schema_version=excluded.schema_version, "
        "revision=excluded.revision, content_sha256=excluded.content_sha256, status=excluded.status, updated_at=excluded.updated_at, last_error=excluded.last_error",
        (character_id, rel_path, revision, content_sha, status, now_str, last_error),
    )


def sync_character_snapshot(project_dir: Path, db_path: Path, defn: CharacterDefinition, busy_timeout_ms: int = 5000) -> list[ApiWarning]:
    """把已提交角色实体导出到 JSON 并更新 json_snapshots 状态；失败不抛 500，返回 SNAPSHOT_EXPORT_FAILED 警告。"""
    now_str = _now_iso()
    try:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            row = conn.execute("SELECT revision FROM characters WHERE character_id=?", (defn.id,)).fetchone()
            if row is None:
                return [
                    ApiWarning(
                        code="CHARACTER_SNAPSHOT_STALE_SKIPPED",
                        message=f"角色 {defn.id} 在导出快照前已被删除，已跳过旧快照写出",
                        suggestion="无需处理，可确认角色列表状态",
                    )
                ]
            latest_rev = int(row["revision"])
        if latest_rev > defn.revision:
            return [
                ApiWarning(
                    code="SNAPSHOT_NEWER_REVISION_PRESENT",
                    message=f"角色 {defn.id} 已有更高 revision={latest_rev} 的保存提交，已跳过本次旧版本（{defn.revision}）快照覆盖",
                    suggestion="请重新读取角色最新数据以同步快照状态",
                )
            ]

        sha = export_character_snapshot_file(project_dir, defn)
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE json_snapshots SET status='synced', content_sha256=?, last_error=NULL, updated_at=? "
                    "WHERE object_type='character' AND object_id=? AND revision <= ?",
                    (sha, now_str, defn.id, defn.revision),
                )
        return []
    except Exception as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        try:
            with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "UPDATE json_snapshots SET status='export_failed', last_error=?, updated_at=? WHERE object_type='character' AND object_id=?",
                        (err_text[:2000], now_str, defn.id),
                    )
        except Exception:
            pass
        return [
            ApiWarning(
                code="SNAPSHOT_EXPORT_FAILED",
                message=f"角色 JSON 快照写出失败，但数据库已成功保存（角色 {defn.id} revision={defn.revision}）：{err_text}",
                suggestion="无需重新提交角色以免重复递增版本；可点击快照重试按钮或在下次重新打开项目时自动重建",
            )
        ]


def move_file_to_quarantine(project_dir: Path, relative_path: str) -> str | None:
    """把软件自有 JSON 移入 backups/orphan_quarantine/（不物理销毁），返回隔离后项目相对路径。"""
    src = project_dir / relative_path
    if not src.is_file():
        return None
    qdir = project_dir / "backups" / "orphan_quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
    dest = qdir / f"{src.name}.{stamp}.quarantined.json"
    src.replace(dest)
    return dest.relative_to(project_dir).as_posix()


def reconcile_character_snapshots(project_dir: Path, db_path: Path, busy_timeout_ms: int = 5000) -> tuple[int, list[ApiWarning]]:
    """打开项目/恢复备份后对账：缺失/过期/损坏的角色 JSON 由 SQLite 重建；DB 中已不存在角色的软件快照移入隔离区。"""
    with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
        if current_db_version(conn, PROJECT_MIGRATIONS_DIR) < 3:
            return 0, []
        rows = conn.execute("SELECT character_id, revision FROM characters ORDER BY character_id ASC").fetchall()
        live_ids = {str(r["character_id"]) for r in rows}
        # 清理 json_snapshots 中已不属于现存活角色的孤儿记录
        tracked_rows = conn.execute("SELECT object_id, relative_path FROM json_snapshots WHERE object_type='character'").fetchall()
        stale_tracked = [(str(t["object_id"]), str(t["relative_path"])) for t in tracked_rows if str(t["object_id"]) not in live_ids]

    warnings: list[ApiWarning] = []
    repaired = 0
    if stale_tracked:
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                for cid, _rel in stale_tracked:
                    tx.execute("DELETE FROM json_snapshots WHERE object_type='character' AND object_id=?", (cid,))
        for _cid, rel in stale_tracked:
            move_file_to_quarantine(project_dir, rel)

    # 处理磁盘上残留的、不属于当前 DB 活角色的本软件角色快照（例如恢复旧备份后新生成的角色快照仍在目录里）
    char_dir = project_dir / "characters"
    if char_dir.is_dir():
        for p in sorted(char_dir.glob("*.json")):
            try:
                parsed = read_json_file(p)
                hdr = parsed.get("_snapshot", {}) if isinstance(parsed, dict) else {}
                obj_id = str(hdr.get("object_id") or "")
                if hdr.get("object_type") == OBJECT_TYPE_CHARACTER and obj_id and obj_id not in live_ids:
                    rel = p.relative_to(project_dir).as_posix()
                    move_file_to_quarantine(project_dir, rel)
            except Exception:
                # 非本软件格式或已损坏但不在活角色列表中的文件不擅自处理
                continue

    for r in rows:
        cid, rev = str(r["character_id"]), int(r["revision"])
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            defn = read_character_definition_conn(conn, cid)
            expected_sha = expected_character_content_sha(defn)
            snap_row = conn.execute(
                "SELECT status, revision, content_sha256 FROM json_snapshots WHERE object_type='character' AND object_id=?",
                (cid,),
            ).fetchone()
        consistent = is_character_snapshot_file_consistent(project_dir, cid, rev, expected_sha)
        row_ok = (
            snap_row is not None
            and snap_row["status"] == "synced"
            and int(snap_row["revision"]) == rev
            and str(snap_row["content_sha256"]) == expected_sha
        )
        if consistent and row_ok:
            continue
        with closing(open_connection(db_path, busy_timeout_ms=busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                upsert_snapshot_row(
                    tx, character_id=cid, revision=rev, content_sha=expected_sha, status="pending_export", now_str=_now_iso()
                )
        warns = sync_character_snapshot(project_dir, db_path, defn, busy_timeout_ms)
        if warns:
            warnings.extend(warns)
        else:
            repaired += 1

    if repaired > 0:
        warnings.append(
            ApiWarning(
                code="CHARACTER_SNAPSHOT_REPAIRED",
                message=f"检测到 {repaired} 个角色 JSON 快照缺失、过期或与数据库不一致，已根据 SQLite 事实数据自动重建",
                suggestion="角色 JSON 仅为导出快照，请勿手工编辑 characters/*.json 代替保存",
            )
        )
    return repaired, warnings


def validate_character_components_or_raise(components: list[CharacterComponent]) -> None:
    validate_component_tree(components)
