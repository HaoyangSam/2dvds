"""1B 字体管理服务：系统字体只读扫描与增量缓存、项目字体导入/预览/默认选择/缺失检查。

铁律：
- 系统字体文件绝不复制进项目 assets/fonts/，也不通过后端文件流接口分发；
- 导入字体文件名仅作展示记录，磁盘文件名一律为后端生成的 <font_asset_id>_v1.<ext>；
- 字体缺失绝不自动替换；用户显式选择新 font_id 并保存才推进 revision；
- 许可信息只记录客观 fsType/内嵌文本/链接与用户备注、核对时间戳，绝不出具授权结论。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

from fontTools.ttLib import TTFont

from app.core.errors import DomainError
from app.core.paths import resolve_within_root
from app.db.connection import DB_FILENAME, immediate_transaction, open_connection
from app.db.migrator import PROJECT_MIGRATIONS_DIR, current_db_version
from app.repositories import asset_repo
from app.schemas.base import new_id
from app.schemas.font import FontDependencyItem, FontDependencyReport, FontLicenseInfo
from app.schemas.management import (
    FontImportResult,
    FontLicenseUpdateRequest,
    FontRegisterSystemRequest,
    ProjectFontItem,
    ProjectFontPage,
    SystemFontItem,
    SystemFontPage,
    SystemFontScanSummary,
)
from app.schemas.persistence import SaveProjectRequest, SaveProjectResult
from app.services.app_db_service import AppDbService
from app.services.font_metadata import (
    ALLOWED_IMPORT_EXTS,
    MIME_BY_EXT,
    UNSUPPORTED_SCAN_EXTS,
    check_magic_for_ext,
    num_faces_in_collection,
    parse_font_face,
    stream_sha256,
)
from app.services.project_service import ProjectService

_SYSTEM_FONT_EXTS = {".ttf", ".otf", ".ttc", ".fon", ".pfb", ".pfm"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# =====================================================================
# 一、系统字体扫描与缓存（写入 DVDS_HOME/app.db 的 system_fonts）
# =====================================================================

def _registry_font_files() -> list[Path]:
    paths: list[Path] = []
    if os.name != "nt":
        return paths
    import winreg

    subkeys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
    ]
    for hive, subkey in subkeys:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                idx = 0
                while True:
                    try:
                        _, val, _ = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    if not isinstance(val, str) or not val.strip():
                        continue
                    p = Path(val.strip())
                    if not p.is_absolute():
                        p = Path(r"C:\Windows\Fonts") / val.strip()
                    if p.suffix.lower() in _SYSTEM_FONT_EXTS:
                        paths.append(p)
        except OSError:
            continue
    return paths


def _discover_system_font_files(font_dirs: list[Path] | None) -> list[Path]:
    found: dict[str, Path] = {}
    candidates: list[Path] = []
    if font_dirs is not None:
        for d in font_dirs:
            if d.is_dir():
                candidates.extend(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in _SYSTEM_FONT_EXTS)
    else:
        candidates.extend(_registry_font_files())
        for d in (Path(r"C:\Windows\Fonts"), Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"):
            if d.is_dir():
                try:
                    candidates.extend(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in _SYSTEM_FONT_EXTS)
                except OSError:
                    continue
    for p in candidates:
        try:
            # 纯路径规范化去重：不调用 p.resolve() 触发 Windows Fonts 目录下近千次 NTFS 重解析点遍历（实测单次全量 ~2.6s）
            norm_str = os.path.normpath(os.path.abspath(str(p)))
            key = os.path.normcase(norm_str)
            found.setdefault(key, Path(norm_str))
        except OSError:
            continue
    return sorted(found.values(), key=lambda x: str(x).lower())


def _font_key_for(path: Path, face_index: int) -> str:
    raw = f"{os.path.normcase(os.path.normpath(str(path)))}#{face_index}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _sys_row_to_item(row: sqlite3.Row) -> SystemFontItem:
    try:
        flags = [str(x) for x in json.loads(row["fs_type_flags_json"] or "[]")]
    except Exception:
        flags = []
    return SystemFontItem(
        font_key=row["font_key"],
        family_name=row["family_name"],
        subfamily_name=row["subfamily_name"],
        postscript_name=row["postscript_name"],
        full_name=row["full_name"],
        weight=int(row["weight"]),
        italic=bool(row["italic"]),
        face_index=int(row["face_index"]),
        is_variable=bool(row["is_variable"]),
        wght_min=row["wght_min"],
        wght_max=row["wght_max"],
        font_version=row["font_version"],
        fs_type=row["fs_type"],
        fs_type_flags=flags,
        embedded_license_text=row["embedded_license_text"],
        embedded_license_url=row["embedded_license_url"],
        file_sha256=row["file_sha256"],
        file_size=int(row["file_size"]),
        supported=bool(row["supported"]),
        unsupported_reason=row["unsupported_reason"],
    )


def scan_system_fonts(app_db: AppDbService, *, font_dirs: list[Path] | None = None) -> SystemFontScanSummary:
    """只读扫描本机字体：增量缓存按 (path, size, mtime) 命中时完全跳过 fontTools 与文件哈希计算。"""
    t0 = time.perf_counter()
    files = _discover_system_font_files(font_dirs)
    now_str = _now_iso()

    with app_db.connect() as conn:
        all_cached = conn.execute("SELECT * FROM system_fonts").fetchall()
    cached_by_path: dict[str, list[sqlite3.Row]] = {}
    for row in all_cached:
        cached_by_path.setdefault(row["font_file_path"], []).append(row)

    parsed_files = 0
    reused_files = 0
    unsupported_files = 0
    supported_faces = 0
    total_faces = 0
    seen_paths: set[str] = set()
    to_upsert: list[dict] = []
    paths_to_clear: list[str] = []

    # 批量并发预计算未命中缓存字体的 SHA-256（hashlib 释放 GIL，磁盘读取并行；仅预计算哈希，不并发执行 SQLite 写事务）
    uncached_hash_paths: list[Path] = []
    for path in files:
        if path.suffix.lower() in UNSUPPORTED_SCAN_EXTS:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        cached = cached_by_path.get(os.path.normpath(str(path)), [])
        if cached and all(int(r["file_size"]) == st.st_size and abs(float(r["file_mtime"]) - st.st_mtime) < 1e-6 for r in cached):
            continue
        uncached_hash_paths.append(path)
    sha_map: dict[str, str] = {}
    if uncached_hash_paths:
        from concurrent.futures import ThreadPoolExecutor

        workers = min(8, max(2, (os.cpu_count() or 4) // 2))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            digests = list(pool.map(stream_sha256, uncached_hash_paths))
        for p_item, digest in zip(uncached_hash_paths, digests):
            sha_map[os.path.normpath(str(p_item))] = digest

    for path in files:
        norm_p = os.path.normpath(str(path))
        seen_paths.add(norm_p)
        try:
            st = path.stat()
        except OSError:
            continue

        suffix = path.suffix.lower()
        if suffix in UNSUPPORTED_SCAN_EXTS:
            unsupported_files += 1
            cached = cached_by_path.get(norm_p, [])
            if cached and all(int(r["file_size"]) == st.st_size and abs(float(r["file_mtime"]) - st.st_mtime) < 1e-6 for r in cached):
                total_faces += len(cached)
            else:
                paths_to_clear.append(norm_p)
                to_upsert.append(_unsupported_row(path, st.st_size, st.st_mtime, now_str, "legacy_bitmap_font" if suffix == ".fon" else "unsupported_font_format"))
                total_faces += 1
            continue

        cached = cached_by_path.get(norm_p, [])
        if cached and all(int(r["file_size"]) == st.st_size and abs(float(r["file_mtime"]) - st.st_mtime) < 1e-6 for r in cached):
            reused_files += 1
            total_faces += len(cached)
            supported_faces += sum(1 for r in cached if r["supported"])
            continue

        paths_to_clear.append(norm_p)
        try:
            sha = sha_map.get(norm_p) or stream_sha256(path)
            faces_idx = list(range(num_faces_in_collection(path))) if suffix == ".ttc" else [0]
            file_faces = 0
            for fi in faces_idx:
                meta = parse_font_face(path, fi)
                to_upsert.append(_meta_to_sys_row(path, meta, sha, st.st_size, st.st_mtime, now_str))
                total_faces += 1
                supported_faces += 1
                file_faces += 1
            if file_faces:
                parsed_files += 1
        except Exception as exc:  # 单个损坏字体文件不影响全机扫描
            paths_to_clear.append(norm_p)
            to_upsert.append(_unsupported_row(path, st.st_size, st.st_mtime, now_str, f"parse_failed:{type(exc).__name__}"))
            unsupported_files += 1
            total_faces += 1

    # 清理已不存在文件的缓存行（只动 system_fonts 缓存表）
    stale_paths = [p for p in cached_by_path.keys() if p not in seen_paths]

    if to_upsert or paths_to_clear or stale_paths:
        with app_db.connect() as conn:
            with immediate_transaction(conn) as tx:
                for p in set(paths_to_clear + stale_paths):
                    tx.execute("DELETE FROM system_fonts WHERE font_file_path=?", (p,))
                for row in to_upsert:
                    tx.execute(
                        "INSERT INTO system_fonts (font_key, family_name, subfamily_name, postscript_name, full_name, weight, italic, "
                        "face_index, is_variable, wght_min, wght_max, font_version, fs_type, fs_type_flags_json, embedded_license_text, "
                        "embedded_license_url, font_file_path, file_sha256, file_size, file_mtime, supported, unsupported_reason, scanned_at) "
                        "VALUES (:font_key, :family_name, :subfamily_name, :postscript_name, :full_name, :weight, :italic, :face_index, "
                        ":is_variable, :wght_min, :wght_max, :font_version, :fs_type, :fs_type_flags_json, :embedded_license_text, "
                        ":embedded_license_url, :font_file_path, :file_sha256, :file_size, :file_mtime, :supported, :unsupported_reason, :scanned_at) "
                        "ON CONFLICT(font_key) DO UPDATE SET family_name=excluded.family_name, subfamily_name=excluded.subfamily_name, "
                        "postscript_name=excluded.postscript_name, full_name=excluded.full_name, weight=excluded.weight, italic=excluded.italic, "
                        "is_variable=excluded.is_variable, wght_min=excluded.wght_min, wght_max=excluded.wght_max, font_version=excluded.font_version, "
                        "fs_type=excluded.fs_type, fs_type_flags_json=excluded.fs_type_flags_json, embedded_license_text=excluded.embedded_license_text, "
                        "embedded_license_url=excluded.embedded_license_url, file_sha256=excluded.file_sha256, file_size=excluded.file_size, "
                        "file_mtime=excluded.file_mtime, supported=excluded.supported, unsupported_reason=excluded.unsupported_reason, scanned_at=excluded.scanned_at",
                        row,
                    )

    duration_ms = (time.perf_counter() - t0) * 1000.0
    return SystemFontScanSummary(
        scanned_files=len(files),
        parsed_font_files=parsed_files,
        cached_font_files_reused=reused_files,
        skipped_unsupported_files=unsupported_files,
        total_faces=total_faces,
        supported_faces=supported_faces,
        duration_ms=round(duration_ms, 3),
    )


def _unsupported_row(path: Path, size: int, mtime: float, now_str: str, reason: str) -> dict:
    return {
        "font_key": _font_key_for(path, 0),
        "family_name": path.stem,
        "subfamily_name": "",
        "postscript_name": None,
        "full_name": None,
        "weight": 400,
        "italic": 0,
        "face_index": 0,
        "is_variable": 0,
        "wght_min": None,
        "wght_max": None,
        "font_version": None,
        "fs_type": None,
        "fs_type_flags_json": "[]",
        "embedded_license_text": None,
        "embedded_license_url": None,
        "font_file_path": os.path.normpath(str(path)),
        "file_sha256": None,
        "file_size": size,
        "file_mtime": mtime,
        "supported": 0,
        "unsupported_reason": reason,
        "scanned_at": now_str,
    }


def _meta_to_sys_row(path: Path, meta, sha: str, size: int, mtime: float, now_str: str) -> dict:
    return {
        "font_key": _font_key_for(path, meta.face_index),
        "family_name": meta.family_name,
        "subfamily_name": meta.subfamily_name,
        "postscript_name": meta.postscript_name,
        "full_name": meta.full_name,
        "weight": meta.weight,
        "italic": 1 if meta.italic else 0,
        "face_index": meta.face_index,
        "is_variable": 1 if meta.is_variable else 0,
        "wght_min": meta.wght_min,
        "wght_max": meta.wght_max,
        "font_version": meta.font_version,
        "fs_type": meta.fs_type,
        "fs_type_flags_json": json.dumps(meta.fs_type_flags, ensure_ascii=False),
        "embedded_license_text": meta.embedded_license_text,
        "embedded_license_url": meta.embedded_license_url,
        "font_file_path": os.path.normpath(str(path)),
        "file_sha256": sha,
        "file_size": size,
        "file_mtime": mtime,
        "supported": 1,
        "unsupported_reason": None,
        "scanned_at": now_str,
    }


def list_system_fonts(
    app_db: AppDbService,
    *,
    offset: int = 0,
    limit: int = 50,
    q: str | None = None,
    include_unsupported: bool = False,
) -> SystemFontPage:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where: list[str] = []
    params: list = []
    if not include_unsupported:
        where.append("supported=1")
    if q and q.strip():
        pat = f"%{_escape_like(q.strip())}%"
        where.append(r"(family_name LIKE ? ESCAPE '\' OR postscript_name LIKE ? ESCAPE '\' OR subfamily_name LIKE ? ESCAPE '\')")
        params.extend([pat, pat, pat])
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with app_db.connect() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) FROM system_fonts {clause}", tuple(params)).fetchone()[0])
        rows = conn.execute(
            f"SELECT * FROM system_fonts {clause} ORDER BY family_name COLLATE NOCASE ASC, weight ASC, face_index ASC LIMIT ? OFFSET ?",
            tuple(params + [limit, offset]),
        ).fetchall()
    return SystemFontPage(items=[_sys_row_to_item(r) for r in rows], total=total, offset=offset, limit=limit)


# =====================================================================
# 二、项目字体库（project_fonts 身份引用/导入记录）
# =====================================================================

def _row_to_project_font(row: sqlite3.Row, default_font_id: str | None) -> ProjectFontItem:
    try:
        flags = [str(x) for x in json.loads(row["fs_type_flags_json"] or "[]")]
    except Exception:
        flags = []
    reviewed_at = datetime.fromisoformat(row["user_reviewed_at"]) if row["user_reviewed_at"] else None
    lic = FontLicenseInfo(
        fs_type=row["fs_type"],
        fs_type_flags=flags,
        embedded_license_text=row["embedded_license_text"],
        embedded_license_url=row["embedded_license_url"],
        user_license_note=row["user_license_note"] or "",
        user_reviewed_at=reviewed_at,
    )
    arev = None
    return ProjectFontItem(
        font_id=row["font_id"],
        font_asset_id=row["font_asset_id"],
        asset_revision=arev,
        source_type=row["source_type"],
        system_font_key=row["system_font_key"],
        family_name=row["family_name"],
        subfamily_name=row["subfamily_name"] or "",
        postscript_name=row["postscript_name"],
        weight=int(row["weight"]),
        italic=bool(row["italic"]),
        face_index=int(row["face_index"]),
        is_variable=bool(row["is_variable"]),
        wght_min=row["wght_min"],
        wght_max=row["wght_max"],
        font_version=row["font_version"],
        expected_sha256=row["expected_sha256"],
        relative_path=row["relative_path"],
        original_filename=row["original_filename"],
        license=lic,
        is_default=(default_font_id is not None and row["font_id"] == default_font_id),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _fetch_font_item(conn: sqlite3.Connection, font_id: str, default_font_id: str | None = None) -> ProjectFontItem:
    row = conn.execute("SELECT * FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
    if row is None:
        raise DomainError("FONT_NOT_FOUND", f"项目字体记录不存在：{font_id}", category="not_found", source="font_service")
    if default_font_id is None:
        df_row = conn.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()
        default_font_id = df_row[0] if df_row else None
    item = _row_to_project_font(row, default_font_id)
    if item.font_asset_id and item.asset_revision is None:
        ver = asset_repo.get_asset_version(conn, item.font_asset_id)
        item = item.model_copy(update={"asset_revision": int(ver["asset_revision"]) if ver else None})
    return item


def register_system_fonts_to_project(project_service: ProjectService, req: FontRegisterSystemRequest) -> list[ProjectFontItem]:
    """把扫描到的系统字体身份引用登记进当前项目 project_fonts；绝不复制字体二进制文件。"""
    app_db: AppDbService = project_service.app_db
    out: list[ProjectFontItem] = []
    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with app_db.connect() as aconn:
            placeholders = ",".join("?" for _ in req.font_keys)
            srows = aconn.execute(
                f"SELECT * FROM system_fonts WHERE supported=1 AND font_key IN ({placeholders})",
                tuple(req.font_keys),
            ).fetchall()
        s_by_key = {r["font_key"]: r for r in srows}
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                default_font_id = tx.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
                now = _now_iso()
                for key in req.font_keys:
                    sr = s_by_key.get(key)
                    if sr is None:
                        raise DomainError("SYSTEM_FONT_NOT_FOUND", f"系统字体缓存中不存在或不支持 font_key={key}，请先扫描系统字体", category="not_found", source="font_service")
                    # 已按 postscript 或 family+weight+italic 登记过的系统字体直接复用身份引用
                    existing = None
                    if sr["postscript_name"]:
                        existing = tx.execute(
                            "SELECT * FROM project_fonts WHERE source_type='system' AND postscript_name=? AND weight=? AND italic=? LIMIT 1",
                            (sr["postscript_name"], sr["weight"], sr["italic"]),
                        ).fetchone()
                    if existing is None:
                        existing = tx.execute(
                            "SELECT * FROM project_fonts WHERE source_type='system' AND system_font_key=? LIMIT 1",
                            (key,),
                        ).fetchone()
                    if existing is not None:
                        out.append(_row_to_project_font(existing, default_font_id))
                        continue
                    from app.schemas.base import new_id

                    fid = new_id("font")
                    tx.execute(
                        "INSERT INTO project_fonts (font_id, font_asset_id, source_type, system_font_key, family_name, subfamily_name, "
                        "postscript_name, weight, italic, face_index, is_variable, wght_min, wght_max, font_version, expected_sha256, "
                        "fs_type, fs_type_flags_json, embedded_license_text, embedded_license_url, user_license_note, user_reviewed_at, "
                        "relative_path, original_filename, created_at, updated_at) "
                        "VALUES (?, NULL, 'system', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, NULL, NULL, ?, ?)",
                        (
                            fid, key, sr["family_name"], sr["subfamily_name"], sr["postscript_name"], sr["weight"], sr["italic"],
                            sr["face_index"], sr["is_variable"], sr["wght_min"], sr["wght_max"], sr["font_version"], sr["file_sha256"],
                            sr["fs_type"], sr["fs_type_flags_json"], sr["embedded_license_text"], sr["embedded_license_url"], now, now,
                        ),
                    )
                    out.append(_fetch_font_item(tx, fid, default_font_id))
        return out


def get_project_font(project_service: ProjectService, font_id: str) -> ProjectFontItem:
    _, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        return _fetch_font_item(conn, font_id)


def list_project_fonts(
    project_service: ProjectService,
    *,
    offset: int = 0,
    limit: int = 50,
    q: str | None = None,
    source_type: str | None = None,
) -> ProjectFontPage:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where: list[str] = []
    params: list = []
    if q and q.strip():
        pat = f"%{_escape_like(q.strip())}%"
        where.append(r"(family_name LIKE ? ESCAPE '\' OR postscript_name LIKE ? ESCAPE '\' OR subfamily_name LIKE ? ESCAPE '\')")
        params.extend([pat, pat, pat])
    if source_type in ("system", "project_imported"):
        where.append("source_type=?")
        params.append(source_type)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            default_font_id = conn.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
            total = int(conn.execute(f"SELECT COUNT(*) FROM project_fonts {clause}", tuple(params)).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM project_fonts {clause} ORDER BY (font_id != ?) ASC, family_name COLLATE NOCASE ASC, weight ASC, font_id ASC LIMIT ? OFFSET ?",
                tuple(params + [default_font_id or "", limit, offset]),
            ).fetchall()
            items = []
            for r in rows:
                item = _row_to_project_font(r, default_font_id)
                if item.font_asset_id:
                    ver = asset_repo.get_asset_version(conn, item.font_asset_id)
                    item = item.model_copy(update={"asset_revision": int(ver["asset_revision"]) if ver else None})
                items.append(item)
            return ProjectFontPage(items=items, total=total, offset=offset, limit=limit)


# =====================================================================
# 三、浏览器上传导入（multipart）：流式写盘、真实性校验、去重与账本原子入库
# =====================================================================

def sanitize_upload_filename(raw: str | None) -> tuple[str, str]:
    base = (raw or "").replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in base if ord(ch) >= 32 and ch not in '<>:"|?*').strip().rstrip(". ").strip()
    if not cleaned or len(cleaned) > 180:
        raise DomainError("FONT_FILENAME_INVALID", "上传字体文件名无效或为空", source="font_service")
    ext = Path(cleaned).suffix.lower()
    if ext == ".ttc":
        raise DomainError(
            "FONT_COLLECTION_IMPORT_UNSUPPORTED",
            "集合字体导入暂未开放，请选择单字体 TTF/OTF/WOFF/WOFF2，或在系统字体扫描中直接引用",
            source="font_service",
        )
    if ext not in ALLOWED_IMPORT_EXTS:
        raise DomainError("FONT_EXTENSION_UNSUPPORTED", "仅支持导入 .ttf/.otf/.woff/.woff2 单字体文件", source="font_service")
    return cleaned, ext


def _unlink_quietly(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _get_open_project_meta(conn: sqlite3.Connection) -> tuple[str, int]:
    row = conn.execute("SELECT project_id, revision FROM project_meta WHERE id=1").fetchone()
    return str(row[0]), int(row[1])


def import_font_upload(
    project_service: ProjectService,
    *,
    filename: str | None,
    file_obj: BinaryIO,
    user_license_note: str = "",
    confirm_license_reviewed: bool = False,
    expected_project_id: str | None = None,
) -> FontImportResult:
    """完整导入流水线：任何非提交路径均清理本次自建临时文件，绝不触碰已有资产与用户文件。"""
    root, db_path = project_service.require_open_paths()
    original_name, ext = sanitize_upload_filename(filename)
    max_mb = project_service.app_db.get_runtime_settings().max_font_upload_mb
    max_bytes = max_mb * 1024 * 1024

    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as c0:
        open_pid, _ = _get_open_project_meta(c0)
    if expected_project_id is not None and expected_project_id != open_pid:
        raise DomainError(
            "PROJECT_ID_MISMATCH",
            f"请求路径 project_id={expected_project_id} 与当前打开的项目 {open_pid} 不一致，已拒绝导入",
            category="conflict",
            source="font_service",
        )

    if not confirm_license_reviewed:
        raise DomainError(
            "LICENSE_REVIEW_CONFIRMATION_REQUIRED",
            "导入项目字体前必须由用户自行核对字体来源与使用/分发许可条款并勾选确认（未勾选禁止导入）",
            category="validation",
            source="font_service",
        )

    incoming_dir = root / "cache" / ".incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    incoming_tmp = incoming_dir / f"{uuid.uuid4().hex}.tmp"
    font_asset_id: str | None = None
    final_target: Path | None = None
    operation_id: str | None = None
    placed_new_file = False

    try:
        # 1. 分块流式写 .tmp（1MB 缓冲）+ 边写边算 SHA-256 + 超限立即中止
        h = hashlib.sha256()
        total = 0
        with open(incoming_tmp, "wb") as out:
            while True:
                chunk = file_obj.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise DomainError(
                        "FONT_FILE_TOO_LARGE",
                        f"字体文件大小超过上限 {max_mb}MB，已中止上传并清理临时文件",
                        source="font_service",
                        details={"max_font_upload_mb": max_mb},
                    )
                out.write(chunk)
                h.update(chunk)
            out.flush()
            os.fsync(out.fileno())
        sha256 = h.hexdigest()

        # 2. magic 与 fontTools 真实性校验（不信任扩展名）
        if not check_magic_for_ext(incoming_tmp, ext):
            raise DomainError("FONT_FILE_INVALID", f"文件内容与扩展名 {ext} 的字体文件头（magic）不匹配，不是有效字体文件", source="font_service")
        try:
            # 先做一次完整解析验证可打开，再提取元数据；parse_font_face 内部也会独立开关句柄
            vfont = TTFont(str(incoming_tmp), lazy=False)
            try:
                _ = len(vfont.keys())
            finally:
                vfont.close()
            meta = parse_font_face(incoming_tmp, 0)
        except DomainError:
            raise
        except Exception as exc:
            raise DomainError(
                "FONT_FILE_INVALID",
                f"字体文件无法被 fontTools 正确解析（可能损坏或被截断）：{type(exc).__name__}",
                source="font_service",
            ) from exc

        now = _now_iso()
        reviewed_at = now if confirm_license_reviewed else None
        note = (user_license_note or "")[:2000]
        font_id = ""

        # 3. 先按 SHA-256 查重：同内容不重复写盘
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            existing_asset = asset_repo.find_asset_by_sha256(conn, sha256, "font")

        if existing_asset is not None:
            asset_id = str(existing_asset["asset_id"])
            with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn2:
                arev_row = asset_repo.get_asset_version(conn2, asset_id)
                rel_path = arev_row["relative_path"] if arev_row else None
            with immediate_transaction_in_new_conn(db_path, project_service) as tx:
                default_font_id = tx.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
                exist_font = tx.execute(
                    "SELECT * FROM project_fonts WHERE font_asset_id=? ORDER BY created_at ASC LIMIT 1",
                    (asset_id,),
                ).fetchone()
                if exist_font is not None:
                    updates = {}
                    if note:
                        updates["user_license_note"] = note
                    if reviewed_at:
                        updates["user_reviewed_at"] = reviewed_at
                    if updates:
                        updates["updated_at"] = now
                        set_sql = ", ".join(f"{k}=?" for k in updates)
                        tx.execute(f"UPDATE project_fonts SET {set_sql} WHERE font_id=?", (*updates.values(), exist_font["font_id"]))
                    font_id = exist_font["font_id"]
                    msg = "相同内容的字体已存在于项目中，已直接关联，未重复复制文件"
                    item = _fetch_font_item(tx, font_id, default_font_id)
                    return FontImportResult(font=item, deduplicated=True, message=msg)
                else:
                    font_id = new_id("font")
                    tx.execute(
                        "INSERT INTO project_fonts (font_id, font_asset_id, source_type, system_font_key, family_name, subfamily_name, "
                        "postscript_name, weight, italic, face_index, is_variable, wght_min, wght_max, font_version, expected_sha256, "
                        "fs_type, fs_type_flags_json, embedded_license_text, embedded_license_url, user_license_note, user_reviewed_at, "
                        "relative_path, original_filename, created_at, updated_at) "
                        "VALUES (?, ?, 'project_imported', NULL, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            font_id, asset_id, meta.family_name, meta.subfamily_name, meta.postscript_name, meta.weight, int(meta.italic),
                            int(meta.is_variable), meta.wght_min, meta.wght_max, meta.font_version, sha256, meta.fs_type,
                            json.dumps(meta.fs_type_flags, ensure_ascii=False), meta.embedded_license_text, meta.embedded_license_url,
                            note, reviewed_at, rel_path, original_name, now, now,
                        ),
                    )
                    asset_repo.insert_reference(
                        tx, source_type="project_font", source_id=font_id, target_asset_id=asset_id,
                        target_asset_revision=int(arev_row["asset_revision"]) if arev_row else 1, ref_role="font_file", created_at=now,
                    )
                    item = _fetch_font_item(tx, font_id, default_font_id)
                    return FontImportResult(font=item, deduplicated=True, message="相同哈希的字体资产已存在，已复用资产并重新关联字体记录")

        # 4. 新内容：账本 pending 预写 → 原子移动到正式位置 → 同事务写业务表+账本 committed
        font_asset_id = new_id("asset")
        font_id = new_id("font")
        rel_target = f"assets/fonts/{font_asset_id}_v1{ext}"
        target_abs = resolve_within_root(root, rel_target)
        target_abs.parent.mkdir(parents=True, exist_ok=True)
        if target_abs.exists():
            raise DomainError("FILE_TARGET_CONFLICT", "目标字体文件名意外冲突，已中止", source="font_service")
        final_target = target_abs

        operation_id = uuid.uuid4().hex
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "INSERT INTO file_operation_journal (operation_id, status, target_relative_path, expected_sha256, asset_id, created_at, updated_at) "
                    "VALUES (?, 'pending', ?, ?, ?, ?, ?)",
                    (operation_id, rel_target, sha256, font_asset_id, now, now),
                )
        # 移动前二次校验临时文件哈希仍与解析时一致
        if stream_sha256(incoming_tmp) != sha256:
            raise DomainError("FILE_OPERATION_HASH_MISMATCH", "临时字体文件在导入过程中被外部修改，已中止", category="data_safety", source="font_service")
        os.replace(incoming_tmp, target_abs)  # 同盘原子移动
        placed_new_file = True

        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            if stream_sha256(target_abs) != sha256:
                raise DomainError("FILE_OPERATION_HASH_MISMATCH", "落位后字体文件哈希校验失败", category="data_safety", source="font_service")
            with immediate_transaction(conn) as tx:
                asset_repo.insert_asset_with_initial_version(
                    tx,
                    asset_id=font_asset_id,
                    asset_type="font",
                    name=meta.family_name,
                    sha256=sha256,
                    byte_size=total,
                    mime_type=MIME_BY_EXT[ext],
                    source="user_import",
                    relative_path=rel_target,
                    original_filename=original_name,
                    created_at=now,
                )
                tx.execute(
                    "INSERT INTO project_fonts (font_id, font_asset_id, source_type, system_font_key, family_name, subfamily_name, "
                    "postscript_name, weight, italic, face_index, is_variable, wght_min, wght_max, font_version, expected_sha256, "
                    "fs_type, fs_type_flags_json, embedded_license_text, embedded_license_url, user_license_note, user_reviewed_at, "
                    "relative_path, original_filename, created_at, updated_at) "
                    "VALUES (?, ?, 'project_imported', NULL, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        font_id, font_asset_id, meta.family_name, meta.subfamily_name, meta.postscript_name, meta.weight, int(meta.italic),
                        int(meta.is_variable), meta.wght_min, meta.wght_max, meta.font_version, sha256, meta.fs_type,
                        json.dumps(meta.fs_type_flags, ensure_ascii=False), meta.embedded_license_text, meta.embedded_license_url,
                        note, reviewed_at, rel_target, original_name, now, now,
                    ),
                )
                asset_repo.insert_reference(
                    tx, source_type="project_font", source_id=font_id, target_asset_id=font_asset_id,
                    target_asset_revision=1, ref_role="font_file", created_at=now,
                )
                # 业务表与文件账本在同一个事务提交（资产 ID 同步写回账本，闭环 1A 预留绑定）
                tx.execute(
                    "UPDATE file_operation_journal SET status='committed', asset_id=?, updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                    (font_asset_id, now, now, operation_id),
                )
            default_font_id = conn.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
            item = _fetch_font_item(conn, font_id, default_font_id)

        placed_new_file = False  # 已正式提交归属项目，不再作为失败孤儿清理
        return FontImportResult(font=item, deduplicated=False, message="字体导入成功并已登记到项目字体库")
    finally:
        # 清理本次上传临时文件（若仍在）；若数据库提交前失败，清理本次刚落位的自建文件并将账本标 aborted
        _unlink_quietly(incoming_tmp)
        if placed_new_file and final_target is not None:
            _unlink_quietly(final_target)
        if operation_id and placed_new_file:
            try:
                with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as c3:
                    with immediate_transaction(c3) as tx3:
                        tx3.execute(
                            "UPDATE file_operation_journal SET status='aborted', updated_at=? WHERE operation_id=? AND status='pending'",
                            (_now_iso(), operation_id),
                        )
            except Exception:
                pass


from contextlib import contextmanager


@contextmanager
def immediate_transaction_in_new_conn(db_path: Path, project_service: ProjectService):
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            yield tx


# =====================================================================
# 四、导入字体预览文件流（仅项目内字体，校验沙箱与内容哈希防外部换脸）
# =====================================================================

def get_imported_font_file_for_preview(project_service: ProjectService, font_id: str) -> tuple[Path, str, str]:
    root, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        row = conn.execute("SELECT * FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
        if row is None:
            raise DomainError("FONT_NOT_FOUND", f"项目字体不存在：{font_id}", category="not_found", source="font_service")
        if row["source_type"] != "project_imported" or not row["font_asset_id"]:
            raise DomainError(
                "SYSTEM_FONT_NO_FILE",
                "系统字体预览请使用浏览器 CSS font-family，后端不提供系统字体文件分发",
                category="forbidden",
                source="font_service",
            )
        asset = asset_repo.get_asset(conn, row["font_asset_id"])
        ver = asset_repo.get_asset_version(conn, row["font_asset_id"])
        if asset is None or ver is None:
            raise DomainError("FONT_ASSET_MISSING", "字体资产记录不完整", category="database", source="font_service")
        rel = ver["relative_path"]
        expected_sha = ver["sha256"]
        mime = asset["mime_type"]
    target = resolve_within_root(root, rel)  # 越界/junction 逃逸会直接抛 403
    if not target.is_file():
        raise DomainError("FONT_FILE_MISSING", "项目内导入字体文件在磁盘上缺失", category="not_found", source="font_service")
    if stream_sha256(target) != expected_sha:
        raise DomainError(
            "FONT_FILE_HASH_MISMATCH",
            "项目字体文件内容与登记 SHA-256 不一致（可能被外部修改），已拒绝加载以防静默换字体",
            category="data_safety",
            source="font_service",
        )
    return target, mime, expected_sha


# =====================================================================
# 五、许可维护、默认字体选择与缺失/版本差异检测
# =====================================================================

def update_font_license(project_service: ProjectService, font_id: str, req: FontLicenseUpdateRequest) -> ProjectFontItem:
    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            with immediate_transaction(conn) as tx:
                exists = tx.execute("SELECT font_id FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
                if exists is None:
                    raise DomainError("FONT_NOT_FOUND", f"项目字体不存在：{font_id}", category="not_found", source="font_service")
                now = _now_iso()
                if req.user_license_note is not None:
                    tx.execute("UPDATE project_fonts SET user_license_note=?, updated_at=? WHERE font_id=?", (req.user_license_note, now, font_id))
                if req.confirm_license_reviewed:
                    # 仅记录用户自行核对的时间戳，不产生任何授权结论字段
                    tx.execute("UPDATE project_fonts SET user_reviewed_at=?, updated_at=? WHERE font_id=?", (now, now, font_id))
                return _fetch_font_item(tx, font_id)


def set_default_font(project_service: ProjectService, font_id: str | None, base_revision: int) -> SaveProjectResult:
    with project_service.operation_lock:
        _, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            if font_id is not None:
                row = conn.execute("SELECT font_id FROM project_fonts WHERE font_id=?", (font_id,)).fetchone()
                if row is None:
                    raise DomainError(
                        "FONT_NOT_IN_PROJECT",
                        "该字体尚未登记到当前项目字体库，不能设为默认字体",
                        source="font_service",
                    )
    from app.schemas.base import new_id

    return project_service.save_project(
        SaveProjectRequest(base_revision=base_revision, command_id=new_id("cmd"), default_font_id=font_id)
    )


def _find_system_font_row(aconn: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row | None:
    ps = row["postscript_name"]
    if ps:
        found = aconn.execute(
            "SELECT * FROM system_fonts WHERE supported=1 AND postscript_name=? ORDER BY face_index LIMIT 1",
            (ps,),
        ).fetchone()
        if found is not None:
            return found
    return aconn.execute(
        "SELECT * FROM system_fonts WHERE supported=1 AND family_name=? AND weight=? AND italic=? ORDER BY face_index LIMIT 1",
        (row["family_name"], row["weight"], 1 if row["italic"] else 0),
    ).fetchone()


def check_font_dependencies(project_service: ProjectService) -> FontDependencyReport:
    with project_service.operation_lock:
        root, db_path = project_service.require_open_paths()
        with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
            default_font_id = conn.execute("SELECT default_font_id FROM project_settings WHERE id=1").fetchone()[0]
            frows = conn.execute("SELECT * FROM project_fonts ORDER BY created_at ASC").fetchall()
            asset_ref_rows = conn.execute(
                "SELECT source_type, source_id, target_asset_id FROM asset_references WHERE ref_role='font_file'"
            ).fetchall()
            text_font_usage: dict[str, list[str]] = {}
            from app.db.migrator import PROJECT_MIGRATIONS_DIR as _PM_DIR, current_db_version as _cur_ver
            if _cur_ver(conn, _PM_DIR) >= 5:
                import json as _json
                for nr in conn.execute(
                    "SELECT node_id, text_json FROM scene_nodes WHERE node_kind='text' AND text_json IS NOT NULL ORDER BY node_id ASC"
                ).fetchall():
                    try:
                        fref = ((_json.loads(str(nr["text_json"])) or {}).get("style") or {}).get("font") or {}
                        fid = fref.get("font_id")
                    except Exception:
                        fid = None
                    if isinstance(fid, str) and fid:
                        u = f"scene_text:{nr['node_id']}"
                        lst = text_font_usage.setdefault(fid, [])
                        if u not in lst:
                            lst.append(u)

    # 确保系统字体缓存已初始化（仅在缓存完全为空时自动扫描一次）
    app_db = project_service.app_db
    with app_db.connect() as aconn:
        sys_cache_empty = aconn.execute("SELECT COUNT(*) FROM system_fonts LIMIT 1").fetchone()[0] == 0
    if sys_cache_empty:
        scan_system_fonts(app_db)

    items: list[FontDependencyItem] = []
    resolved_count = missing_count = mismatch_count = 0

    # 先处理 default_font_id 未在 project_fonts 登记的情况（如跨机旧引用或未扫描先填的引用）
    registered_ids = {r["font_id"] for r in frows}
    if default_font_id and default_font_id not in registered_ids:
        items.append(
            FontDependencyItem(
                font_id=default_font_id,
                status="missing",
                used_by=["project_settings.default_font_id"],
                message=f"项目默认字体引用的 font_id={default_font_id} 未在当前项目字体库中登记，软件未自动替换",
                suggestion="请在本页扫描并登记所需系统字体或导入字体，然后显式选择新的字体保存",
            )
        )
        missing_count += 1

    with app_db.connect() as aconn, closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        for row in frows:
            used_by: list[str] = []
            if default_font_id and row["font_id"] == default_font_id:
                used_by.append("project_settings.default_font_id")
            if row["font_asset_id"]:
                for ar in asset_ref_rows:
                    if ar["target_asset_id"] == row["font_asset_id"] and ar["source_id"] not in ("project_settings", row["font_id"]):
                        u = f"{ar['source_type']}:{ar['source_id']}"
                        if u not in used_by:
                            used_by.append(u)
            for u in text_font_usage.get(str(row["font_id"]), []):
                if u not in used_by:
                    used_by.append(u)

            if row["source_type"] == "system":
                sr = _find_system_font_row(aconn, row)
                if sr is None:
                    status = "missing"
                    message = f"当前电脑系统中未找到系统字体「{row['family_name']}」，软件未做任何静默替换"
                    suggestion = "可安装对应系统字体后重新检测，或在界面显式选择另一款已登记字体替换并保存"
                else:
                    exp_sha = row["expected_sha256"]
                    cur_sha = sr["file_sha256"]
                    if exp_sha and cur_sha and exp_sha != cur_sha:
                        status = "version_mismatch"
                        message = f"系统字体「{row['family_name']}」在本机存在，但文件哈希/版本与源记录不同，跨设备字宽可能略有差异"
                        suggestion = "请检查样本预览效果确认排版是否可接受；此项仅提示差异，不强行阻断"
                    else:
                        status = "resolved"
                        message = "本机系统字体匹配正常（仅作 CSS 引用，不复制文件）"
                        suggestion = ""
            else:
                ver = asset_repo.get_asset_version(conn, row["font_asset_id"]) if row["font_asset_id"] else None
                if ver is None:
                    status = "missing"
                    message = f"导入字体「{row['family_name']}」的资产版本记录缺失"
                    suggestion = "请重新导入该字体文件或显式替换字体引用"
                else:
                    try:
                        fpath = resolve_within_root(root, ver["relative_path"])
                    except DomainError:
                        fpath = None
                    if fpath is None or not fpath.is_file():
                        status = "missing"
                        message = f"导入字体文件 {ver['relative_path']} 在项目中缺失"
                        suggestion = "请从备份找回字体文件，或在界面显式选择另一字体替换并保存"
                    elif row["expected_sha256"] and stream_sha256(fpath) != row["expected_sha256"]:
                        status = "version_mismatch"
                        message = f"导入字体「{row['family_name']}」文件哈希与导入记录不同，文件可能被外部改动"
                        suggestion = "建议重新导入原始字体文件或显式替换引用"
                    else:
                        status = "resolved"
                        message = "项目导入字体文件存在且哈希一致"
                        suggestion = ""

            if status == "resolved":
                resolved_count += 1
            elif status == "missing":
                missing_count += 1
            else:
                mismatch_count += 1

            items.append(
                FontDependencyItem(
                    font_id=row["font_id"],
                    status=status,  # type: ignore[arg-type]
                    used_by=used_by,
                    message=message,
                    suggestion=suggestion,
                )
            )

    return FontDependencyReport(
        project_id=_read_project_id(db_path),
        checked_at=datetime.now(timezone.utc),
        resolved_count=resolved_count,
        missing_count=missing_count,
        version_mismatch_count=mismatch_count,
        items=items,
    )


def _read_project_id(db_path: Path) -> str:
    with closing(open_connection(db_path, busy_timeout_ms=5000)) as c:
        return str(c.execute("SELECT project_id FROM project_meta WHERE id=1").fetchone()[0])
