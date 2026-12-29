"""文件操作账本与孤儿文件对账（1A-3 通用机制；1B 字体导入直接复用）。

严格安全约束：
- 只处理在 file_operation_journal 中由软件自己写入 pending 记录的目标文件；
- 绝不动用户在目录中手动拷入、无账本记录的文件（不删除、不改名、不移动）；
- 对孤儿文件绝不物理删除，只提供“确认入库（账本转 committed）”或“移入 backups/orphan_quarantine 隔离”。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.core.atomic_io import write_bytes_atomic
from app.core.errors import DomainError
from app.core.paths import resolve_within_root, validate_strict_relative_path
from app.db.connection import immediate_transaction, open_connection
from app.schemas.reliability import (
    OrphanFileCandidate,
    OrphanResolveRequest,
    OrphanResolveResult,
    OrphanScanResponse,
)
from app.services.project_service import ProjectService


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _temp_path_for(root: Path, target_rel: str, operation_id: str) -> Path:
    target = Path(target_rel)
    return resolve_within_root(root, (target.parent / f".{target.name}.{operation_id}.incoming").as_posix())


def _sha256_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def begin_file_operation(
    project_service: ProjectService,
    target_relative_path: str,
    content: bytes,
    *,
    asset_id: str | None = None,
) -> str:
    """先写同目录临时文件，再提交 status='pending' 账本记录（含目标相对路径与期望 SHA-256）。

    若调用方在调用 complete_file_operation 前崩溃/中断，将留下可由对账识别的 pending 残留。
    """
    root, db_path = project_service.require_open_paths()
    validate_strict_relative_path(target_relative_path)
    operation_id = os.urandom(16).hex()
    temp_path = _temp_path_for(root, target_relative_path, operation_id)
    target_path = resolve_within_root(root, target_relative_path)
    temp_path.parent.mkdir(parents=True, exist_ok=True)
    import hashlib

    expected_sha = hashlib.sha256(content).hexdigest()

    write_bytes_atomic(temp_path, content)
    now_str = _now_iso()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        with immediate_transaction(conn) as tx:
            tx.execute(
                "INSERT INTO file_operation_journal (operation_id, status, target_relative_path, expected_sha256, asset_id, created_at, updated_at) "
                "VALUES (?, 'pending', ?, ?, ?, ?, ?)",
                (operation_id, target_relative_path, expected_sha, asset_id, now_str, now_str),
            )
    # 放置前先确认目标父目录有效；正式落位在 commit_file_operation_placement 中完成
    return operation_id


def place_staged_file(project_service: ProjectService, operation_id: str) -> Path:
    """把已登记 pending 的临时文件移动到正式位置（与账本 committed 提交分开，模拟可中断窗口）。"""
    root, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        row = conn.execute("SELECT * FROM file_operation_journal WHERE operation_id=?", (operation_id,)).fetchone()
    if row is None or row["status"] != "pending":
        raise DomainError("FILE_OPERATION_INVALID_STATE", f"文件操作 {operation_id} 不存在或已结束", source="file_journal_service")

    temp_path = _temp_path_for(root, row["target_relative_path"], operation_id)
    target_path = resolve_within_root(root, row["target_relative_path"])
    if not temp_path.is_file():
        raise DomainError("FILE_OPERATION_TEMP_MISSING", "待移动临时文件不存在", category="filesystem", source="file_journal_service")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temp_path, target_path)
    return target_path


def complete_file_operation(project_service: ProjectService, operation_id: str) -> None:
    """确认目标文件哈希与 expected_sha256 一致后，把账本状态提交为 committed。"""
    root, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        row = conn.execute("SELECT * FROM file_operation_journal WHERE operation_id=?", (operation_id,)).fetchone()
        if row is None:
            raise DomainError("FILE_OPERATION_NOT_FOUND", f"未找到文件账本操作 {operation_id}", category="not_found", source="file_journal_service")
        target_path = resolve_within_root(root, row["target_relative_path"])
        if not target_path.is_file() or _sha256_file(target_path) != row["expected_sha256"]:
            raise DomainError("FILE_OPERATION_HASH_MISMATCH", "正式目标文件不存在或哈希与账本期望不一致，不能标记 committed", category="data_safety", source="file_journal_service")
        now_str = _now_iso()
        with immediate_transaction(conn) as tx:
            tx.execute(
                "UPDATE file_operation_journal SET status='committed', updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                (now_str, now_str, operation_id),
            )


def import_file_transactional(project_service: ProjectService, target_relative_path: str, content: bytes, *, asset_id: str | None = None) -> str:
    """正常完整流程：暂存 → 账本 pending → 原子落位 → 校验哈希并置 committed。"""
    operation_id = begin_file_operation(project_service, target_relative_path, content, asset_id=asset_id)
    place_staged_file(project_service, operation_id)
    complete_file_operation(project_service, operation_id)
    return operation_id


def _iter_tracked_target_paths(rows: list[sqlite3.Row]) -> set[str]:
    return {str(r["target_relative_path"]) for r in rows}


def scan_orphan_files(project_service: ProjectService) -> OrphanScanResponse:
    root, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        pending = conn.execute("SELECT * FROM file_operation_journal WHERE status='pending' ORDER BY created_at, operation_id").fetchall()
        all_rows = conn.execute("SELECT target_relative_path FROM file_operation_journal").fetchall()

    candidates: list[OrphanFileCandidate] = []
    for row in pending:
        target_path = resolve_within_root(root, row["target_relative_path"])
        exists_ok = target_path.is_file()
        actual_sha = _sha256_file(target_path) if exists_ok else None
        size_bytes = target_path.stat().st_size if exists_ok else None
        matches = exists_ok and actual_sha == row["expected_sha256"]
        candidates.append(
            OrphanFileCandidate(
                operation_id=row["operation_id"],
                target_relative_path=row["target_relative_path"],
                expected_sha256=row["expected_sha256"],
                actual_sha256=actual_sha,
                size_bytes=size_bytes,
                state="ready_to_recover" if matches else "target_missing_or_mismatch",
                recommended_actions=["recover_import", "quarantine"] if matches else ["abort_ledger"],
            )
        )

    # 仅统计 assets/ 下无账本记录的用户文件数量供界面展示（只读统计，绝不触碰）
    tracked_all = _iter_tracked_target_paths(list(all_rows))
    untracked_count = 0
    assets_dir = root / "assets"
    if assets_dir.is_dir():
        for p in assets_dir.rglob("*"):
            if p.is_file() and not p.name.endswith(".incoming"):
                rel = p.relative_to(root).as_posix()
                if rel not in tracked_all:
                    untracked_count += 1

    return OrphanScanResponse(candidates=candidates, untracked_file_count_info=untracked_count)


def resolve_orphan_file(project_service: ProjectService, req: OrphanResolveRequest) -> OrphanResolveResult:
    root, db_path = project_service.require_open_paths()
    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        row = conn.execute("SELECT * FROM file_operation_journal WHERE operation_id=?", (req.operation_id,)).fetchone()
    if row is None or row["status"] != "pending":
        raise DomainError(
            "ORPHAN_LEDGER_ENTRY_NOT_FOUND",
            "该操作不存在于待处理文件账本中（用户手动文件或无记录文件不属于可处理范围）",
            category="data_safety",
            source="file_journal_service",
        )

    target_path = resolve_within_root(root, row["target_relative_path"])
    temp_path = _temp_path_for(root, row["target_relative_path"], req.operation_id)
    now_str = _now_iso()
    moved_to_rel: str | None = None

    with closing(open_connection(db_path, busy_timeout_ms=project_service._config.sqlite_busy_timeout_ms)) as conn:
        if req.action == "recover_import":
            if not target_path.is_file() or _sha256_file(target_path) != row["expected_sha256"]:
                raise DomainError(
                    "ORPHAN_TARGET_NOT_RECOVERABLE",
                    "目标文件不存在或哈希与账本不一致，不能恢复入库；可选 abort_ledger 结束账本记录",
                    category="data_safety",
                    source="file_journal_service",
                )
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE file_operation_journal SET status='committed', updated_at=?, committed_at=? WHERE operation_id=? AND status='pending'",
                    (now_str, now_str, req.operation_id),
                )
        elif req.action == "quarantine":
            if target_path.is_file():
                q_dir = root / "backups" / "orphan_quarantine"
                q_dir.mkdir(parents=True, exist_ok=True)
                q_path = q_dir / f"{target_path.name}.q_{req.operation_id[:8]}"
                while q_path.exists():
                    q_path = q_dir / f"{target_path.stem}_{req.operation_id[:8]}{target_path.suffix}"
                os.replace(target_path, q_path)
                moved_to_rel = q_path.relative_to(root).as_posix()
            if temp_path.is_file():
                # 临时残留一并移入隔离区而非物理删除
                q_dir = root / "backups" / "orphan_quarantine"
                q_dir.mkdir(parents=True, exist_ok=True)
                qt = q_dir / f"{temp_path.name}.q_{req.operation_id[:8]}"
                os.replace(temp_path, qt)
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE file_operation_journal SET status='aborted', updated_at=? WHERE operation_id=? AND status='pending'",
                    (now_str, req.operation_id),
                )
        elif req.action == "abort_ledger":
            with immediate_transaction(conn) as tx:
                tx.execute(
                    "UPDATE file_operation_journal SET status='aborted', updated_at=? WHERE operation_id=? AND status='pending'",
                    (now_str, req.operation_id),
                )
            # abort_ledger 只清理软件自建且带 operation_id 的 .incoming 临时残留；不动正式目标文件
            if temp_path.is_file():
                temp_path.unlink()
        else:
            raise DomainError("UNSUPPORTED_ORPHAN_ACTION", f"不支持的对账动作：{req.action}", source="file_journal_service")

    return OrphanResolveResult(
        operation_id=req.operation_id,
        action=req.action,
        resolved=True,
        target_relative_path=row["target_relative_path"],
        moved_to_relative_path=moved_to_rel,
    )
