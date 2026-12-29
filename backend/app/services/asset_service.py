"""阶段 2 素材库服务：图片上传导入、不可变素材版本、引用保护与缺失/哈希完整性检测。

复用 0002 表结构与 1B 字体导入的「账本 pending → 同盘原子落位 → 同事务写业务表+账本 committed」协议。
所有物理文件路径通过 paths.resolve_within_root 沙箱校验；不物理删除用户文件。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import BinaryIO

from PIL import Image

from datetime import datetime, timezone
from app.core.errors import DomainError
from app.core.paths import resolve_within_root
from app.db.connection import immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.repositories import asset_repo
from app.schemas.asset_library import (
    AssetImportResult,
    AssetIntegrityIssueItem,
    AssetIntegrityReport,
    AssetLibraryItem,
    AssetLibraryPage,
    AssetLibraryReferenceItem,
    AssetReferencesResponse,
    AssetVersionItem,
    AssetVersionListResponse,
    RemoveAssetResult,
    ReplaceAssetVersionResult,
    UpdateAssetMetaRequest,
)
from app.schemas.base import new_id
from app.services.font_metadata import stream_sha256
from app.services.project_service import ProjectService

MAX_IMAGE_UPLOAD_MB = 50
MAX_IMAGE_DIMENSION = 16384
MAX_IMAGE_TOTAL_PIXELS = 64_000_000  # 6400 万像素上限，防解压炸弹拖垮低内存 Windows 机器
PARTS_IMAGE_REL_DIR = "assets/images"

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MIME_BY_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
EXPECTED_PIL_FORMAT = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
VALID_ASSET_TYPES = {"image", "svg", "audio", "font", "effect", "other"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unlink_quietly(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def open_connection_for(db_path: Path, service: ProjectService) -> sqlite3.Connection:
    return open_connection(db_path, busy_timeout_ms=service._config.sqlite_busy_timeout_ms)


def _open_conn(service: ProjectService) -> sqlite3.Connection:
    _root, db_path = service.require_open_paths()
    return open_connection_for(db_path, service)


def _ensure_db_version(conn: sqlite3.Connection, min_version: int = 2) -> None:
    ver = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
    if ver < min_version:
        raise DomainError(
            "ASSET_SCHEMA_NOT_READY",
            f"项目数据库迁移版本 {ver} 低于素材功能所需的 {min_version}，请先完成项目迁移",
            category="conflict",
            source="asset_service",
        )


def sanitize_image_filename(raw: str | None) -> tuple[str, str]:
    base = (raw or "").replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in base if ord(ch) >= 32 and ch not in '<>:"|?*').strip().rstrip(". ").strip()
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    if not cleaned or len(cleaned) > 180 or cleaned.upper().split(".")[0] in reserved:
        raise DomainError("IMAGE_FILENAME_INVALID", f"上传图片文件名无效或为系统保留名：{raw!r}", source="asset_service")
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise DomainError(
            "IMAGE_EXTENSION_UNSUPPORTED",
            "素材库当前仅支持导入 .png/.jpg/.jpeg/.webp 光栅图片（SVG 与音频导入不在阶段 2 开放）",
            source="asset_service",
        )
    return cleaned, ext


def _stage_upload_to_temp(file_obj: BinaryIO, incoming_dir: Path, max_bytes: int) -> tuple[Path, int, str]:
    incoming_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = incoming_dir / f"{uuid.uuid4().hex}.tmp"
    h = hashlib.sha256()
    total = 0
    try:
        with open(tmp_path, "wb") as out:
            while True:
                chunk = file_obj.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise DomainError(
                        "ASSET_FILE_TOO_LARGE",
                        f"图片文件大小超过上限 {max_bytes // (1024 * 1024)}MB，已中止上传并清理临时文件",
                        source="asset_service",
                        details={"max_bytes": max_bytes},
                    )
                out.write(chunk)
                h.update(chunk)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        _unlink_quietly(tmp_path)
        raise
    if total == 0:
        _unlink_quietly(tmp_path)
        raise DomainError("IMAGE_FILE_INVALID", "上传图片为空文件", source="asset_service")
    return tmp_path, total, h.hexdigest()


def _verify_raster_image(path: Path, ext: str) -> tuple[int, int]:
    """Pillow verify() + 重新打开完整像素 load() 双重校验；核对实际编码格式与扩展名一致。"""
    try:
        with Image.open(path) as img:
            if (img.format or "").upper() != EXPECTED_PIL_FORMAT[ext]:
                raise DomainError(
                    "IMAGE_FILE_INVALID",
                    f"图片实际编码格式 {img.format} 与扩展名 {ext} 不符",
                    source="asset_service",
                )
            w, h = int(img.width), int(img.height)
            if w <= 0 or h <= 0 or w > MAX_IMAGE_DIMENSION or h > MAX_IMAGE_DIMENSION or w * h > MAX_IMAGE_TOTAL_PIXELS:
                raise DomainError(
                    "IMAGE_DIMENSIONS_TOO_LARGE",
                    f"图片尺寸 {w}x{h} 超出允许范围（单边上限 {MAX_IMAGE_DIMENSION}，总像素上限 {MAX_IMAGE_TOTAL_PIXELS}）",
                    source="asset_service",
                    details={"width": w, "height": h},
                )
            img.verify()
        with Image.open(path) as img2:
            img2.load()  # 强制完整解码像素，捕获截断 JPEG 等 verify 不易发现的问题
            return int(img2.width), int(img2.height)
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError(
            "IMAGE_FILE_INVALID",
            f"图片无法被真实解码（可能损坏、截断或伪造文件头）：{type(exc).__name__}",
            source="asset_service",
        ) from exc


def _dedup_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for t in tags:
        c = str(t).strip()[:40]
        if c and c not in seen:
            seen.add(c)
            out.append(c)
        if len(out) >= 50:
            break
    return out


def _parse_bool_or_none(val) -> bool | None:
    if val is None:
        return None
    return bool(int(val))


def _row_to_item(conn: sqlite3.Connection, asset_row: sqlite3.Row, ver_row: sqlite3.Row | None) -> AssetLibraryItem:
    tags: list[str] = []
    try:
        raw_tags = json.loads(asset_row["tags_json"] or "[]")
        if isinstance(raw_tags, list):
            tags = [str(t) for t in raw_tags][:50]
    except Exception:
        tags = []
    return AssetLibraryItem(
        asset_id=str(asset_row["asset_id"]),
        name=str(asset_row["name"]),
        original_filename=asset_row["original_filename"],
        asset_type=asset_row["asset_type"],
        current_revision=int(asset_row["current_revision"]),
        sha256=str(asset_row["sha256"]),
        byte_size=int(asset_row["byte_size"]),
        mime_type=str(asset_row["mime_type"]),
        source=asset_row["source"],
        owner_character_id=asset_row["owner_character_id"],
        contains_text=_parse_bool_or_none(asset_row["contains_text"]),
        tags=tags,
        width=int(ver_row["width"]) if ver_row is not None and ver_row["width"] is not None else None,
        height=int(ver_row["height"]) if ver_row is not None and ver_row["height"] is not None else None,
        duration_us=int(ver_row["duration_us"]) if ver_row is not None and "duration_us" in ver_row.keys() and ver_row["duration_us"] is not None else None,
        sample_rate=int(ver_row["sample_rate"]) if ver_row is not None and "sample_rate" in ver_row.keys() and ver_row["sample_rate"] is not None else None,
        channels=int(ver_row["channels"]) if ver_row is not None and "channels" in ver_row.keys() and ver_row["channels"] is not None else None,
        relative_path=str(ver_row["relative_path"]) if ver_row is not None else "",
        reference_count=0,
        created_at=str(asset_row["created_at"]),
        updated_at=str(asset_row["updated_at"]),
    )


def _fetch_item(conn: sqlite3.Connection, asset_id: str) -> AssetLibraryItem:
    row = asset_repo.get_asset(conn, asset_id)
    if row is None:
        raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
    ver_row = asset_repo.get_asset_version(conn, asset_id)
    item = _row_to_item(conn, row, ver_row)
    item.reference_count = len(collect_asset_references(conn, asset_id))
    return item


def collect_asset_references(conn: sqlite3.Connection, asset_id: str) -> list[AssetLibraryReferenceItem]:
    """汇总素材的全部引用方（asset_references 镜像 + 组件表直接引用 + 字体表外键引用），去重排序。"""
    ver_db = current_db_version(conn, PROJECT_MIGRATIONS_DIR)
    seen: dict[tuple[str, str, int, str], AssetLibraryReferenceItem] = {}

    comp_map: dict[str, sqlite3.Row] = {}
    comp_rev_map: dict[str, int] = {}
    if ver_db >= 3:
        for r in conn.execute(
            "SELECT cc.component_id, cc.asset_revision, cc.character_id, cc.name AS comp_name, c.name AS char_name "
            "FROM character_components cc JOIN characters c ON c.character_id=cc.character_id "
            "WHERE cc.asset_id=?",
            (asset_id,),
        ).fetchall():
            comp_map[str(r["component_id"])] = r
            comp_rev_map[str(r["component_id"])] = int(r["asset_revision"])

    font_map: dict[str, sqlite3.Row] = {}
    if ver_db >= 2:
        for r in conn.execute("SELECT font_id, family_name FROM project_fonts WHERE font_asset_id=?", (asset_id,)).fetchall():
            font_map[str(r["font_id"])] = r

    scene_node_map: dict[str, sqlite3.Row] = {}
    expr_comp_map: dict[str, sqlite3.Row] = {}
    if ver_db >= 4:
        for r in conn.execute(
            "SELECT n.node_id, n.node_kind, n.name AS node_name, s.name AS scene_name "
            "FROM scene_nodes n JOIN scenes s ON s.scene_id=n.scene_id WHERE n.asset_id=?",
            (asset_id,),
        ).fetchall():
            scene_node_map[str(r["node_id"])] = r
        for r in conn.execute(
            "SELECT cc.component_id, cc.character_id, cc.name AS comp_name, c.name AS char_name "
            "FROM character_components cc JOIN characters c ON c.character_id=cc.character_id"
        ).fetchall():
            expr_comp_map[str(r["component_id"])] = r

    def _add(source_type: str, source_id: str, ref_role: str, target_rev: int) -> None:
        key = (source_type, source_id, target_rev, ref_role)
        if key in seen:
            return
        cid = cname = comp_id = comp_name = None
        if source_type == "character_component":
            r = comp_map.get(source_id)
            if r is not None:
                cid, cname, comp_id, comp_name = str(r["character_id"]), str(r["char_name"]), str(r["component_id"]), str(r["comp_name"])
                label = f"角色「{cname}」部件「{comp_name}」"
            else:
                label = f"角色部件 {source_id}"
        elif source_type in ("scene_background", "scene_prop"):
            sr = scene_node_map.get(source_id)
            if sr is not None:
                kind_txt = "背景" if str(sr["node_kind"]) == "background_image" else "道具"
                label = f"场景「{sr['scene_name']}」{kind_txt}节点「{sr['node_name']}」"
            else:
                label = f"场景节点 {source_id}（{'背景' if source_type == 'scene_background' else '道具'}）"
        elif source_type == "expression_part":
            er = expr_comp_map.get(source_id)
            if er is not None:
                cid, cname, comp_id, comp_name = str(er["character_id"]), str(er["char_name"]), str(er["component_id"]), str(er["comp_name"])
                label = f"角色「{cname}」部件「{comp_name}」（表情映射）"
            else:
                label = f"部件 {source_id}（表情映射）"
        elif source_type == "project_font":
            fr = font_map.get(source_id)
            label = f"项目字体绑定（{fr['family_name']}）" if fr is not None else f"字体绑定 {source_id}"
        elif source_type == "scene_text":
            sr = conn.execute(
                "SELECT n.name AS node_name, s.name AS scene_name FROM scene_nodes n JOIN scenes s ON s.scene_id=n.scene_id WHERE n.node_id=?",
                (source_id,),
            ).fetchone()
            if sr is not None:
                label = f"场景「{sr['scene_name']}」文字节点「{sr['node_name']}」（字体）"
            else:
                label = f"场景文字节点字体引用（{source_id}）"
        elif source_type == "timeline_audio":
            has_tbl = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scene_audio_clips'").fetchone()
            ar = conn.execute(
                "SELECT c.label AS clip_label, s.name AS scene_name FROM scene_audio_clips c "
                "JOIN scenes s ON s.scene_id=c.scene_id WHERE c.clip_instance_id=? LIMIT 1",
                (source_id,),
            ).fetchone() if has_tbl else None
            label = f"场景「{ar['scene_name']}」音频片段「{ar['clip_label']}」（{source_id}）" if ar is not None and ar["clip_label"] else f"音频轨片段（{source_id}）"
        else:
            label = f"{source_type} 引用 {source_id}（{ref_role}）"
        seen[key] = AssetLibraryReferenceItem(
            source_type=source_type,
            source_id=source_id,
            ref_role=ref_role,
            target_asset_id=asset_id,
            target_asset_revision=int(target_rev),
            label=label,
            character_id=cid,
            character_name=cname,
            component_id=comp_id,
            component_name=comp_name,
        )

    for r in conn.execute(
        "SELECT source_type, source_id, target_asset_revision, ref_role FROM asset_references WHERE target_asset_id=?",
        (asset_id,),
    ).fetchall():
        _add(str(r["source_type"]), str(r["source_id"]), str(r["ref_role"]), int(r["target_asset_revision"]))

    for comp_id in comp_map:
        _add("character_component", comp_id, "component_image", comp_rev_map[comp_id])

    for font_id in font_map:
        _add("project_font", font_id, "font_file", 1)

    return sorted(seen.values(), key=lambda x: (x.source_type, x.source_id, x.target_asset_revision, x.ref_role))


def list_library_assets(
    service: ProjectService,
    *,
    asset_type: str | None = None,
    q: str | None = None,
    tag: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> AssetLibraryPage:
    if asset_type is not None and asset_type not in VALID_ASSET_TYPES:
        raise DomainError("ASSET_TYPE_INVALID", f"不支持的素材类型筛选值：{asset_type}", source="asset_service")
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 200))
    where: list[str] = []
    params: list = []
    if asset_type:
        where.append("a.asset_type=?")
        params.append(asset_type)
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(
            "(a.name LIKE ? ESCAPE '\\' OR COALESCE(a.original_filename, '') LIKE ? ESCAPE '\\' OR a.tags_json LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like])
    if tag and tag.strip():
        where.append("EXISTS (SELECT 1 FROM json_each(a.tags_json) jt WHERE jt.value=?)")
        params.append(tag.strip())

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with closing(_open_conn(service)) as conn:
        _ensure_db_version(conn, 2)
        total = int(conn.execute(f"SELECT COUNT(*) FROM assets a{where_sql}", params).fetchone()[0])
        rows = conn.execute(
            f"SELECT a.*, r.relative_path, r.width, r.height, r.duration_us, r.sample_rate, r.channels FROM assets a "
            f"LEFT JOIN asset_revisions r ON r.asset_id=a.asset_id AND r.asset_revision=a.current_revision"
            f"{where_sql} ORDER BY a.updated_at DESC, a.asset_id ASC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        items = [_row_to_item(conn, r, r) for r in rows]
        for it in items:
            it.reference_count = len(collect_asset_references(conn, it.asset_id))
        return AssetLibraryPage(items=items, total=total, offset=offset, limit=limit)


def get_library_asset(service: ProjectService, asset_id: str) -> AssetLibraryItem:
    with closing(_open_conn(service)) as conn:
        _ensure_db_version(conn, 2)
        return _fetch_item(conn, asset_id)


def import_image_upload(
    service: ProjectService,
    *,
    filename: str | None,
    file_obj: BinaryIO,
    tags: list[str] | None = None,
    contains_text: bool | None = None,
    owner_character_id: str | None = None,
) -> AssetImportResult:
    clean_name, ext = sanitize_image_filename(filename)
    max_bytes = MAX_IMAGE_UPLOAD_MB * 1024 * 1024
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(_open_conn(service)) as c0:
            _ensure_db_version(c0, 2)

        incoming_tmp: Path | None = None
        final_target: Path | None = None
        operation_id: str | None = None
        placed_new_file = False
        try:
            incoming_tmp, total, sha256 = _stage_upload_to_temp(file_obj, root / "cache" / ".incoming", max_bytes)
            width, height = _verify_raster_image(incoming_tmp, ext)

            with closing(open_connection_for(db_path, service)) as conn:
                existing = asset_repo.find_asset_by_sha256(conn, sha256, "image")
            if existing is not None:
                with closing(open_connection_for(db_path, service)) as cex:
                    _ensure_db_version(cex, 2)
                    item = _fetch_item(cex, str(existing["asset_id"]))
                return AssetImportResult(
                    asset=item,
                    deduplicated=True,
                    message="相同内容的图片素材已存在于项目中，已直接复用，未重复写入文件",
                )

            now = _now_iso()
            asset_id = new_id("asset")
            rel_target = f"{PARTS_IMAGE_REL_DIR}/{asset_id}_v1{ext}"
            target_abs = resolve_within_root(root, rel_target)
            target_abs.parent.mkdir(parents=True, exist_ok=True)
            if target_abs.exists():
                raise DomainError("FILE_TARGET_CONFLICT", f"目标素材文件路径意外冲突：{rel_target}", source="asset_service")
            final_target = target_abs

            operation_id = uuid.uuid4().hex
            with closing(open_connection_for(db_path, service)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "INSERT INTO file_operation_journal (operation_id, status, target_relative_path, expected_sha256, asset_id, created_at, updated_at) "
                        "VALUES (?, 'pending', ?, ?, ?, ?, ?)",
                        (operation_id, rel_target, sha256, asset_id, now, now),
                    )
            if stream_sha256(incoming_tmp) != sha256:
                raise DomainError("FILE_OPERATION_HASH_MISMATCH", "临时图片在上传过程中被外部修改，已中止", category="data_safety", source="asset_service")
            os.replace(incoming_tmp, target_abs)
            placed_new_file = True

            clean_tags = _dedup_tags(tags)
            display_name = Path(clean_name).stem[:200] or clean_name
            with closing(open_connection_for(db_path, service)) as conn:
                if stream_sha256(target_abs) != sha256:
                    raise DomainError("FILE_OPERATION_HASH_MISMATCH", "落位后图片文件哈希校验失败", category="data_safety", source="asset_service")
                with immediate_transaction(conn) as tx:
                    asset_repo.insert_asset_with_initial_version(
                        tx,
                        asset_id=asset_id,
                        asset_type="image",
                        name=display_name,
                        sha256=sha256,
                        byte_size=total,
                        mime_type=MIME_BY_EXT[ext],
                        source="user_import",
                        relative_path=rel_target,
                        original_filename=clean_name,
                        created_at=now,
                        width=width,
                        height=height,
                        contains_text=contains_text,
                        tags=clean_tags,
                        owner_character_id=owner_character_id,
                    )
                    tx.execute(
                        "UPDATE file_operation_journal SET status='committed', asset_id=?, updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                        (asset_id, now, now, operation_id),
                    )
            placed_new_file = False
            item = get_library_asset(service, asset_id)
            return AssetImportResult(asset=item, deduplicated=False, message="图片素材导入成功并已登记到项目素材库")
        finally:
            if incoming_tmp is not None:
                _unlink_quietly(incoming_tmp)
            if placed_new_file and final_target is not None:
                _unlink_quietly(final_target)
            if operation_id and placed_new_file:
                try:
                    with closing(open_connection_for(db_path, service)) as c3:
                        with immediate_transaction(c3) as tx3:
                            tx3.execute(
                                "UPDATE file_operation_journal SET status='aborted', updated_at=? WHERE operation_id=? AND status='pending'",
                                (_now_iso(), operation_id),
                            )
                except Exception:
                    pass


def replace_asset_file(
    service: ProjectService,
    asset_id: str,
    *,
    filename: str | None,
    file_obj: BinaryIO,
    expected_asset_revision: int | None = None,
) -> ReplaceAssetVersionResult:
    clean_name, ext = sanitize_image_filename(filename)
    max_bytes = MAX_IMAGE_UPLOAD_MB * 1024 * 1024
    with service.operation_lock:
        root, db_path = service.require_open_paths()
        with closing(_open_conn(service)) as c0:
            _ensure_db_version(c0, 2)
            row0 = asset_repo.get_asset(c0, asset_id)
            if row0 is None:
                raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
            if row0["asset_type"] != "image":
                raise DomainError(
                    "ASSET_TYPE_MISMATCH",
                    f"仅允许通过素材库替换图片文件；当前素材类型为 {row0['asset_type']}（字体文件请使用字体管理导入）",
                    category="conflict",
                    source="asset_service",
                )
            prev_rev = int(row0["current_revision"])
            if expected_asset_revision is not None and expected_asset_revision != prev_rev:
                raise DomainError(
                    "REVISION_CONFLICT",
                    f"素材版本已更新：期望 current_revision={expected_asset_revision}，实际 {prev_rev}",
                    category="conflict",
                    source="asset_service",
                    details={"current_asset_revision": prev_rev},
                )
            current_sha = str(row0["sha256"])

        incoming_tmp: Path | None = None
        final_target: Path | None = None
        operation_id: str | None = None
        placed_new_file = False
        try:
            incoming_tmp, total, sha256 = _stage_upload_to_temp(file_obj, root / "cache" / ".incoming", max_bytes)
            width, height = _verify_raster_image(incoming_tmp, ext)
            if sha256 == current_sha:
                item = get_library_asset(service, asset_id)
                return ReplaceAssetVersionResult(
                    asset=item,
                    previous_revision=prev_rev,
                    new_revision=prev_rev,
                    reused_existing_version=True,
                    message="替换图片与当前最新版本内容完全相同（SHA-256 一致），未生成冗余新版本",
                )

            now = _now_iso()
            new_rev = prev_rev + 1
            rel_target = f"{PARTS_IMAGE_REL_DIR}/{asset_id}_v{new_rev}{ext}"
            target_abs = resolve_within_root(root, rel_target)
            target_abs.parent.mkdir(parents=True, exist_ok=True)
            if target_abs.exists():
                raise DomainError("FILE_TARGET_CONFLICT", f"新版本目标路径已存在：{rel_target}", source="asset_service")
            final_target = target_abs

            operation_id = uuid.uuid4().hex
            with closing(open_connection_for(db_path, service)) as conn:
                with immediate_transaction(conn) as tx:
                    tx.execute(
                        "INSERT INTO file_operation_journal (operation_id, status, target_relative_path, expected_sha256, asset_id, created_at, updated_at) "
                        "VALUES (?, 'pending', ?, ?, ?, ?, ?)",
                        (operation_id, rel_target, sha256, asset_id, now, now),
                    )
            if stream_sha256(incoming_tmp) != sha256:
                raise DomainError("FILE_OPERATION_HASH_MISMATCH", "临时图片在替换过程中被外部修改，已中止", category="data_safety", source="asset_service")
            os.replace(incoming_tmp, target_abs)
            placed_new_file = True

            with closing(open_connection_for(db_path, service)) as conn:
                if stream_sha256(target_abs) != sha256:
                    raise DomainError("FILE_OPERATION_HASH_MISMATCH", "新版本图片落位后哈希校验失败", category="data_safety", source="asset_service")
                with immediate_transaction(conn) as tx:
                    locked = asset_repo.get_asset(tx, asset_id)
                    if locked is None or int(locked["current_revision"]) != prev_rev:
                        actual = int(locked["current_revision"]) if locked is not None else prev_rev
                        raise DomainError(
                            "REVISION_CONFLICT",
                            f"素材版本在替换期间被其他操作修改（当前 {actual}，预期 {prev_rev}），本次替换已整体回滚",
                            category="conflict",
                            source="asset_service",
                            details={"current_asset_revision": actual},
                        )
                    asset_repo.insert_asset_version(
                        tx,
                        asset_id=asset_id,
                        asset_revision=new_rev,
                        relative_path=rel_target,
                        sha256=sha256,
                        byte_size=total,
                        width=width,
                        height=height,
                        created_at=now,
                    )
                    asset_repo.update_asset_head(
                        tx,
                        asset_id=asset_id,
                        current_revision=new_rev,
                        sha256=sha256,
                        byte_size=total,
                        mime_type=MIME_BY_EXT[ext],
                        original_filename=clean_name,
                        updated_at=now,
                    )
                    tx.execute(
                        "UPDATE file_operation_journal SET status='committed', asset_id=?, updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                        (asset_id, now, now, operation_id),
                    )
            placed_new_file = False
            item = get_library_asset(service, asset_id)
            return ReplaceAssetVersionResult(
                asset=item,
                previous_revision=prev_rev,
                new_revision=new_rev,
                reused_existing_version=False,
                message=f"已生成不可变素材新版本 v{new_rev}；既有引用仍固定绑定原版本，可在角色装配中显式升级",
            )
        finally:
            if incoming_tmp is not None:
                _unlink_quietly(incoming_tmp)
            if placed_new_file and final_target is not None:
                _unlink_quietly(final_target)
            if operation_id and placed_new_file:
                try:
                    with closing(open_connection_for(db_path, service)) as c3:
                        with immediate_transaction(c3) as tx3:
                            tx3.execute(
                                "UPDATE file_operation_journal SET status='aborted', updated_at=? WHERE operation_id=? AND status='pending'",
                                (_now_iso(), operation_id),
                            )
                except Exception:
                    pass


def list_asset_versions(service: ProjectService, asset_id: str) -> AssetVersionListResponse:
    with closing(_open_conn(service)) as conn:
        _ensure_db_version(conn, 2)
        row = asset_repo.get_asset(conn, asset_id)
        if row is None:
            raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
        cur = int(row["current_revision"])
        vers = conn.execute(
            "SELECT * FROM asset_revisions WHERE asset_id=? ORDER BY asset_revision DESC",
            (asset_id,),
        ).fetchall()
        return AssetVersionListResponse(
            asset_id=asset_id,
            current_revision=cur,
            items=[
                AssetVersionItem(
                    asset_id=asset_id,
                    asset_revision=int(v["asset_revision"]),
                    relative_path=str(v["relative_path"]),
                    sha256=str(v["sha256"]),
                    byte_size=int(v["byte_size"]),
                    width=int(v["width"]) if v["width"] is not None else None,
                    height=int(v["height"]) if v["height"] is not None else None,
                    created_at=str(v["created_at"]),
                    is_current=int(v["asset_revision"]) == cur,
                )
                for v in vers
            ],
        )


def update_asset_metadata(service: ProjectService, asset_id: str, req: UpdateAssetMetaRequest) -> AssetLibraryItem:
    with service.operation_lock:
        with closing(_open_conn(service)) as conn:
            _ensure_db_version(conn, 2)
            row = asset_repo.get_asset(conn, asset_id)
            if row is None:
                raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
            fields_set = req.model_fields_set
            new_name = (req.name.strip() if req.name else str(row["name"])) or str(row["name"])
            if "tags" in fields_set and req.tags is not None:
                new_tags_json = json.dumps(_dedup_tags(req.tags), ensure_ascii=False)
            elif "tags" in fields_set:
                new_tags_json = "[]"
            else:
                new_tags_json = str(row["tags_json"] or "[]")
            new_contains: bool | None
            if "contains_text" in fields_set:
                new_contains = req.contains_text
            else:
                new_contains = _parse_bool_or_none(row["contains_text"])
            with immediate_transaction(conn) as tx:
                asset_repo.update_asset_meta(
                    tx,
                    asset_id=asset_id,
                    name=new_name,
                    tags_json=new_tags_json,
                    contains_text=new_contains,
                    updated_at=_now_iso(),
                )
            return _fetch_item(conn, asset_id)


def get_asset_references(service: ProjectService, asset_id: str) -> AssetReferencesResponse:
    with closing(_open_conn(service)) as conn:
        _ensure_db_version(conn, 2)
        if asset_repo.get_asset(conn, asset_id) is None:
            raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
        refs = collect_asset_references(conn, asset_id)
        return AssetReferencesResponse(asset_id=asset_id, references=refs, removable=len(refs) == 0)


def remove_asset_record(service: ProjectService, asset_id: str) -> RemoveAssetResult:
    """仅移除无引用素材的数据库登记记录；磁盘原文件一律保留，绝不物理删除用户文件。"""
    with service.operation_lock:
        with closing(_open_conn(service)) as conn:
            _ensure_db_version(conn, 2)
            row = asset_repo.get_asset(conn, asset_id)
            if row is None:
                raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
            refs = collect_asset_references(conn, asset_id)
            if refs:
                sample = "；".join(r.label for r in refs[:3])
                raise DomainError(
                    "ASSET_IN_USE",
                    f"素材仍被 {len(refs)} 处引用，禁止移除登记：{sample}",
                    category="conflict",
                    source="asset_service",
                    details={
                        "reference_count": len(refs),
                        "sample_references": sample,
                    },
                )
            vers = conn.execute(
                "SELECT relative_path FROM asset_revisions WHERE asset_id=? ORDER BY asset_revision",
                (asset_id,),
            ).fetchall()
            retained = [str(v["relative_path"]) for v in vers]
            try:
                with immediate_transaction(conn) as tx:
                    asset_repo.delete_asset_rows(tx, asset_id)
            except sqlite3.IntegrityError as exc:
                raise DomainError(
                    "ASSET_IN_USE",
                    "素材仍受数据库外键约束保护，无法移除登记",
                    category="conflict",
                    source="asset_service",
                ) from exc
            return RemoveAssetResult(removed=True, asset_id=asset_id, retained_relative_paths=retained)


def check_assets_integrity(service: ProjectService, *, asset_id: str | None = None) -> AssetIntegrityReport:
    """逐版本检查磁盘文件存在性与 SHA-256 内容一致性（流式 1MB 哈希，路由以 def 运行在线程池）。"""
    with closing(_open_conn(service)) as conn:
        _ensure_db_version(conn, 2)
        if asset_id is not None and asset_repo.get_asset(conn, asset_id) is None:
            raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
        sql = "SELECT asset_id, asset_revision, relative_path, sha256 FROM asset_revisions"
        params: tuple = ()
        if asset_id is not None:
            sql += " WHERE asset_id=?"
            params = (asset_id,)
        sql += " ORDER BY asset_id ASC, asset_revision ASC"
        rows = conn.execute(sql, params).fetchall()
        root, _ = service.require_open_paths()
        scope = f"asset:{asset_id}" if asset_id is not None else "project_all_asset_versions"
        issues: list[AssetIntegrityIssueItem] = []

    checked = 0
    for r in rows:
        checked += 1
        rel = str(r["relative_path"])
        try:
            abs_path = resolve_within_root(root, rel)
        except DomainError as exc:
            issues.append(AssetIntegrityIssueItem(
                asset_id=str(r["asset_id"]), asset_revision=int(r["asset_revision"]),
                relative_path=rel, issue_kind="missing_file", detail=f"路径越界或非法：{exc.message}",
            ))
            continue
        if not abs_path.is_file():
            issues.append(AssetIntegrityIssueItem(
                asset_id=str(r["asset_id"]), asset_revision=int(r["asset_revision"]),
                relative_path=rel, issue_kind="missing_file", detail="素材文件在磁盘上不存在",
            ))
            continue
        actual_sha = stream_sha256(abs_path)
        if actual_sha != str(r["sha256"]):
            issues.append(AssetIntegrityIssueItem(
                asset_id=str(r["asset_id"]), asset_revision=int(r["asset_revision"]),
                relative_path=rel, issue_kind="sha256_mismatch", detail="磁盘文件 SHA-256 与登记版本不一致（可能被外部篡改）",
            ))
    return AssetIntegrityReport(scope=scope, checked_count=checked, issue_count=len(issues), issues=issues)


def get_asset_version_content(service: ProjectService, asset_id: str, asset_revision: int | None = None) -> tuple[Path, str, str, int]:
    with closing(_open_conn(service)) as conn:
        _ensure_db_version(conn, 2)
        row = asset_repo.get_asset(conn, asset_id)
        if row is None:
            raise DomainError("ASSET_NOT_FOUND", f"素材不存在：{asset_id}", category="not_found", source="asset_service")
        rev = int(row["current_revision"]) if asset_revision is None else int(asset_revision)
        ver = asset_repo.get_asset_version(conn, asset_id, rev)
        if ver is None:
            raise DomainError(
                "ASSET_VERSION_NOT_FOUND",
                f"素材 {asset_id} 不存在版本 v{rev}",
                category="not_found",
                source="asset_service",
            )
        root, _ = service.require_open_paths()
        abs_path = resolve_within_root(root, str(ver["relative_path"]))
        if not abs_path.is_file():
            raise DomainError(
                "ASSET_FILE_MISSING",
                f"素材版本文件在磁盘上缺失：{ver['relative_path']}",
                category="not_found",
                source="asset_service",
            )
        return abs_path, str(ver["sha256"]), str(row["mime_type"]), int(ver["byte_size"])
