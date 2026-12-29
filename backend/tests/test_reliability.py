"""1A-3 可靠性机制集成测试（全部使用 tmp_path 隔离项目与 DVDS_HOME）。"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.atomic_io import read_json_file
from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import open_connection
from app.main import create_app
from app.schemas.persistence import CreateProjectRequest, OpenProjectRequest, SaveProjectRequest
from app.schemas.project import ProjectEntity
from app.schemas.reliability import (
    AutosaveDraftContent,
    AutosaveDraftRequest,
    HeartbeatRequest,
    OrphanResolveRequest,
    RecoveryMergePreviewRequest,
    RestoreBackupRequest,
    SaveAsRequest,
    SessionTakeoverRequest,
)
from app.services.backup_service import create_backup, list_backups, restore_backup, save_as_project
from app.services.file_journal_service import (
    begin_file_operation,
    complete_file_operation,
    import_file_transactional,
    place_staged_file,
    resolve_orphan_file,
    scan_orphan_files,
)
from app.services.project_service import ProjectService
from app.services.recovery_service import (
    export_recovery_draft_copy,
    list_recovery_candidates,
    preview_recovery_merge,
    session_heartbeat,
    takeover_session,
    write_autosave_draft,
)


def _cfg(tmp_path: Path, name: str = "home", **kw) -> AppConfig:
    return AppConfig(dvds_home=str(tmp_path / name), **kw)


def _make_service(tmp_path: Path, name: str = "home") -> ProjectService:
    return ProjectService(_cfg(tmp_path, name))


def _create_open(service: ProjectService, project_dir: Path) -> ProjectEntity:
    res = service.create_project(CreateProjectRequest(directory=str(project_dir), name="项目"))
    return res.project


def test_online_backup_restore_requires_confirm_pre_restore_and_undoes_restore(tmp_path: Path):
    root = tmp_path / "proj_backup"
    svc = _make_service(tmp_path)
    _create_open(svc, root)

    r1 = svc.save_project(SaveProjectRequest(command_id="cmd_0001", base_revision=1, name="版本一"))
    assert r1.committed and r1.project.revision == 2
    b1 = create_backup(svc)
    assert b1.integrity_check_ok and b1.revision == 2
    bpath = root / b1.relative_path
    assert bpath.is_file() and not Path(str(bpath) + "-wal").exists()

    # 更新到 revision 3
    r2 = svc.save_project(SaveProjectRequest(command_id="cmd_0002", base_revision=2, name="版本二"))
    assert r2.project.revision == 3

    # 未确认恢复：明确拒绝，数据库仍保持 revision 3
    with pytest.raises(DomainError) as exc:
        restore_backup(svc, RestoreBackupRequest(backup_id=b1.backup_id, confirm=False))
    assert exc.value.code == "RESTORE_CONFIRMATION_REQUIRED"
    assert svc.get_current().project.revision == 3

    # 确认恢复：回到 revision 2，并自动产生 pre_restore 保护备份
    rr = restore_backup(svc, RestoreBackupRequest(backup_id=b1.backup_id, confirm=True))
    assert rr.restored and rr.restored_revision == 2
    assert rr.pre_restore_backup.revision == 3 and rr.pre_restore_backup.kind == "pre_restore"
    assert svc.get_current().project.name == "版本一"
    assert svc.get_current().project.revision == 2

    # 检查 project.json 快照与恢复的 DB 一致（revision=2）
    snap = read_json_file(root / "project.json")
    assert snap["_snapshot"]["revision"] == 2 and snap["data"]["name"] == "版本一"

    # 可用 pre_restore 备份撤销刚才的恢复，回到“版本二” revision 3
    undo = restore_backup(svc, RestoreBackupRequest(backup_id=rr.pre_restore_backup.backup_id, confirm=True))
    assert undo.restored_revision == 3
    cur = svc.get_current().project
    assert cur.name == "版本二" and cur.revision == 3
    assert svc.save_project(SaveProjectRequest(command_id="after_restore_save", base_revision=3, name="恢复后正常保存")).committed

    # 列表包含所有备份
    assert len(list_backups(svc).backups) >= 3

    # 篡改备份文件：哈希不匹配，拒绝恢复且不改变当前数据库
    with open(bpath, "ab") as fh:
        fh.write(b"tampered")
    with pytest.raises(DomainError) as exc2:
        restore_backup(svc, RestoreBackupRequest(backup_id=b1.backup_id, confirm=True))
    assert exc2.value.code == "BACKUP_INTEGRITY_MISMATCH"
    assert svc.get_current().project.name == "恢复后正常保存"


def test_cross_project_backup_restore_rejected(tmp_path: Path):
    svc = _make_service(tmp_path, "h1")
    _create_open(svc, tmp_path / "pA")
    b = create_backup(svc)
    # 把项目 A 的备份文件与清单复制到项目 B 的 backups 下
    svc2 = _make_service(tmp_path, "h2")
    _create_open(svc2, tmp_path / "pB")
    import shutil

    (tmp_path / "pB" / "backups").mkdir(exist_ok=True)
    shutil.copy2(tmp_path / "pA" / b.relative_path, tmp_path / "pB" / b.relative_path)
    mp = next((tmp_path / "pA" / "backups").glob("*.manifest.json"))
    shutil.copy2(mp, tmp_path / "pB" / "backups" / mp.name)

    with pytest.raises(DomainError) as exc:
        restore_backup(svc2, RestoreBackupRequest(backup_id=b.backup_id, confirm=True))
    assert exc.value.code == "BACKUP_PROJECT_MISMATCH"


def test_save_as_copies_assets_scenes_not_cache_and_tracks_origin(tmp_path: Path):
    src_dir = tmp_path / "src_proj"
    dst_dir = tmp_path / "dst_proj"
    svc = _make_service(tmp_path)
    orig = _create_open(svc, src_dir)
    svc.save_project(SaveProjectRequest(command_id="orig_save_0001", base_revision=1, description="源项目描述"))
    current_rev = svc.get_current().project.revision

    (src_dir / "assets" / "images").mkdir(parents=True)
    (src_dir / "assets" / "images" / "bg.png").write_bytes(b"\x89PNG-fake-binary")
    (src_dir / "scenes").mkdir(exist_ok=True)
    (src_dir / "scenes" / "scene01.json").write_text('{"scene": 1}', encoding="utf-8")
    (src_dir / "cache").mkdir(exist_ok=True)
    (src_dir / "cache" / "temp_cache.bin").write_bytes(b"CACHE_SHOULD_NOT_COPY")
    write_autosave_draft(svc, AutosaveDraftRequest(base_revision=current_rev, content=AutosaveDraftContent(name="草稿")))

    res = save_as_project(svc, SaveAsRequest(new_directory=str(dst_dir), new_name="另存副本"))
    assert res.new_project_id != orig.id
    assert res.origin_project_id == orig.id and res.origin_revision == current_rev
    assert res.new_revision == 1
    assert res.copied_asset_files == 1 and res.copied_scene_files == 1
    assert (dst_dir / "assets" / "images" / "bg.png").read_bytes() == b"\x89PNG-fake-binary"
    assert (dst_dir / "scenes" / "scene01.json").read_text(encoding="utf-8") == '{"scene": 1}'
    assert not (dst_dir / "cache").exists()
    assert not (dst_dir / "backups").exists()

    # 原项目仍打开且不受影响；独立打开新项目副本验证 revision=1、provenance 与独立修改
    assert svc.get_current().project.id == orig.id and svc.get_current().project.revision == current_rev
    svc_b = _make_service(tmp_path, "home_b")
    ob = svc_b.open_project(dst_dir)
    assert ob.project.id == res.new_project_id and ob.project.revision == 1
    assert ob.snapshots_repaired is False and not any(w.code == "SNAPSHOT_REPAIRED_FROM_DB" for w in ob.warnings)
    assert ob.project.provenance is not None
    assert ob.project.provenance.origin_project_id == orig.id
    assert ob.project.provenance.origin_revision == current_rev
    svc_b.save_project(SaveProjectRequest(command_id="dst_edit", base_revision=1, name="副本改名"))
    assert svc_b.get_current().project.revision == 2
    assert svc.get_current().project.name != "副本改名"

    # 目标非空目录拒绝且不破坏已有文件
    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "keep.txt").write_text("user data", encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        save_as_project(svc, SaveAsRequest(new_directory=str(nonempty)))
    assert exc.value.code == "PROJECT_DIR_NOT_EMPTY"
    assert (nonempty / "keep.txt").read_text(encoding="utf-8") == "user data"

    # 父子/自身目录重叠拒绝
    with pytest.raises(DomainError) as exc2:
        save_as_project(svc, SaveAsRequest(new_directory=str(src_dir / "nested_copy")))
    assert exc2.value.code == "SAVE_AS_PATH_OVERLAP"


def test_autosave_does_not_touch_main_tables_or_snapshot_and_keeps_ten(tmp_path: Path):
    proj = tmp_path / "autosave_proj"
    svc = _make_service(tmp_path)
    _create_open(svc, proj)
    svc.save_project(SaveProjectRequest(command_id="cmd_0000s1", base_revision=1, name="已保存主数据"))
    rev_before = svc.get_current().project.revision

    snap_file = proj / "project.json"
    snap_bytes_before = snap_file.read_bytes()
    snap_mtime_before = snap_file.stat().st_mtime_ns

    ids = []
    for i in range(13):
        info = write_autosave_draft(
            svc,
            AutosaveDraftRequest(base_revision=rev_before, content=AutosaveDraftContent(name=f"自动草稿{i}"), label=f"auto-{i}"),
        )
        ids.append(info.snapshot_id)
        time.sleep(0.002)  # 保证 created_at 严格递增

    assert svc.get_current().project.revision == rev_before
    assert svc.get_current().project.name == "已保存主数据"
    assert snap_file.read_bytes() == snap_bytes_before
    assert snap_file.stat().st_mtime_ns == snap_mtime_before

    listed = list_recovery_candidates(svc)
    assert listed.current_revision == rev_before
    assert len(listed.items) == 10
    active_ids = {it.snapshot_id for it in listed.items}
    assert ids[0] not in active_ids and ids[1] not in active_ids and ids[2] not in active_ids
    assert ids[3] in active_ids and ids[-1] in active_ids

    # 手动保存后 active 草稿在同一事务标记 superseded_by_save
    svc.save_project(SaveProjectRequest(command_id="save_main_0002", base_revision=rev_before, name="主数据v3"))
    after_save = list_recovery_candidates(svc)
    assert len(after_save.items) == 0
    all_items = list_recovery_candidates(svc, include_superseded=True).items
    statuses = {it.status for it in all_items if it.snapshot_id in active_ids}
    assert statuses == {"superseded_by_save"}


def test_recovery_tiers_stale_diff_merge_preview_and_export(tmp_path: Path):
    proj = tmp_path / "rec_proj"
    svc = _make_service(tmp_path)
    _create_open(svc, proj)  # rev 1
    # 客户端基于 rev1 做自动保存草稿，包含修改 name 和 description
    d1 = write_autosave_draft(
        svc,
        AutosaveDraftRequest(
            base_revision=1,
            content=AutosaveDraftContent(name="草稿标题", description="草稿简介"),
        ),
    )
    # 同时写入另一条基于 rev1 的其他字段草稿，测试不受保存清理前先保留另一个副本：
    # 手动保存推进主库到 rev2（注意这会把 active 草稿标记 superseded_by_save）
    svc.save_project(SaveProjectRequest(command_id="cmd_main_0001", base_revision=1, name="主库标题"))

    # 为模拟崩溃后新发现的未处理草稿：重新开启一个 active 草稿 base_revision=1（客户端离线编辑基线仍为 1）
    # 由于 base_revision(1) < current_revision(2) 且允许（< 当前是合法的历史基线），直接写一条新草稿
    d_stale = write_autosave_draft(
        svc,
        AutosaveDraftRequest(
            base_revision=1,
            content=AutosaveDraftContent(name="草稿标题", description="草稿简介", default_font_id="font_001"),
        ),
    )
    d_clean = write_autosave_draft(
        svc,
        AutosaveDraftRequest(base_revision=2, content=AutosaveDraftContent(name="干净草稿")),
    )
    listed = list_recovery_candidates(svc)
    by_id = {it.snapshot_id: it for it in listed.items}
    assert by_id[d_stale.snapshot_id].classification == "stale_recovery_candidate"
    assert by_id[d_clean.snapshot_id].classification == "clean_recovery"

    # 1) 默认不勾选任何字段：预览结果保持主库当前值，绝不覆盖
    prev_default = preview_recovery_merge(svc, d_stale.snapshot_id, RecoveryMergePreviewRequest())
    assert prev_default.classification == "stale_recovery_candidate"
    assert prev_default.current_revision == 2 and prev_default.base_revision_for_editor == 2
    assert prev_default.resulting_preview.name == "主库标题"
    assert prev_default.resulting_preview.default_font_id is None
    assert not any(f.selected or f.will_apply for f in prev_default.fields)
    assert any(w.code == "STALE_RECOVERY_REQUIRES_SELECTION" for w in prev_default.warnings)
    # 预览不写库
    assert svc.get_current().project.revision == 2 and svc.get_current().project.name == "主库标题"

    # 2) 只勾选 name 字段：预览 name=草稿标题，description 保持主库原值（空串），default_font_id 保持 None
    prev_sel = preview_recovery_merge(
        svc, d_stale.snapshot_id, RecoveryMergePreviewRequest(selected_fields=["name"])
    )
    assert prev_sel.resulting_preview.name == "草稿标题"
    assert prev_sel.resulting_preview.description == ""
    assert prev_sel.resulting_preview.default_font_id is None
    # 预览本身依然不写库
    assert svc.get_current().project.name == "主库标题"

    # 4) 先导出草稿参考副本到 backups/recovery_drafts/，验证不改变 active 草稿状态
    exp = export_recovery_draft_copy(svc, d_clean.snapshot_id)
    exp_file = proj / exp.exported_relative_path
    assert exp_file.is_file()
    data = read_json_file(exp_file)
    assert data["content"]["name"] == "干净草稿" and data["base_revision"] == 2 and data["status"] == "active"
    still_active = {it.snapshot_id for it in list_recovery_candidates(svc).items}
    assert d_clean.snapshot_id in still_active

    # 5) 用当前主库 revision 作为 base_revision 手动保存预览后的值 → 真正提交并在同一事务 supersede active 草稿
    saved = svc.save_project(
        SaveProjectRequest(
            command_id="merge_commit",
            base_revision=prev_sel.base_revision_for_editor,
            name=prev_sel.resulting_preview.name,
            description=prev_sel.resulting_preview.description,
            default_font_id=prev_sel.resulting_preview.default_font_id,
        )
    )
    assert saved.committed and saved.project.revision == 3 and saved.project.name == "草稿标题"
    remaining = list_recovery_candidates(svc).items
    assert all(it.snapshot_id not in (d_stale.snapshot_id, d_clean.snapshot_id) for it in remaining)


def test_session_heartbeat_takeover_and_timeout_expiration(tmp_path: Path):
    proj = tmp_path / "sess_proj"
    cfg = _cfg(tmp_path, session_timeout_sec=0.2)
    svc_a = ProjectService(cfg)
    _create_open(svc_a, proj)
    sid_a = svc_a.current_session_id()
    assert sid_a is not None

    hb = session_heartbeat(svc_a, HeartbeatRequest(session_id=sid_a))
    assert hb.status == "active" and hb.heartbeat_interval_sec == 15.0 and hb.timeout_sec == 0.2

    # 超时时间过去后，另一个实例打开项目时会把超时未心跳的旧会话标记 expired
    time.sleep(0.3)
    svc_b = ProjectService(cfg)
    svc_b.open_project(proj)
    with open_connection(proj / "project.sqlite3") as conn:
        st_a = conn.execute("SELECT status FROM project_sessions WHERE session_id=?", (sid_a,)).fetchone()[0]
    assert st_a == "expired"
    # 已被 expired 的旧会话继续心跳会收到明确拒绝
    with pytest.raises(DomainError) as exc:
        session_heartbeat(svc_a, HeartbeatRequest(session_id=sid_a))
    assert exc.value.code == "SESSION_NOT_ACTIVE"

    # 显式接管：把 B 的会话标记 superseded
    sid_b = svc_b.current_session_id()
    assert sid_b is not None
    tk = takeover_session(svc_a, SessionTakeoverRequest(target_session_id=sid_b))
    assert tk.status == "superseded"
    with pytest.raises(DomainError):
        session_heartbeat(svc_b, HeartbeatRequest(session_id=sid_b))


def test_file_journal_ledger_orphans_quarantine_and_manual_files_untouched(tmp_path: Path):
    proj = tmp_path / "fj_proj"
    svc = _make_service(tmp_path)
    _create_open(svc, proj)

    # 1) 正常完整导入：账本 committed
    op_ok = import_file_transactional(svc, "assets/fonts/imported.bin", b"FONT-BYTES")
    assert (proj / "assets" / "fonts" / "imported.bin").read_bytes() == b"FONT-BYTES"
    scan0 = scan_orphan_files(svc)
    assert scan0.candidates == []

    # 用户手动拷入的文件（无账本记录）：绝不删除、绝不改名、绝不移动
    manual1 = proj / "assets" / "manual_keep.txt"
    manual1.write_bytes(b"USER MANUAL CONTENT")
    manual2 = proj / "assets" / "fonts" / "手动字体.TTF"
    manual2.parent.mkdir(parents=True, exist_ok=True)
    manual2.write_bytes(b"MANUAL TTF BYTES")

    # 2) 模拟进程在“文件已移动到正式位置、账本仍 pending”处中断
    op_orphan = begin_file_operation(svc, "assets/fonts/orphan_font.ttf", b"ORPHAN-FONT")
    place_staged_file(svc, op_orphan)

    # 关闭并重新打开项目：open_project 给出非阻断警告
    svc.close_project()
    svc_reopen = _make_service(tmp_path)
    opened = svc_reopen.open_project(proj)
    assert any(w.code == "PENDING_FILE_OPERATIONS_FOUND" for w in opened.warnings)

    scan = scan_orphan_files(svc_reopen)
    assert len(scan.candidates) == 1
    cand = scan.candidates[0]
    assert cand.operation_id == op_orphan and cand.state == "ready_to_recover"
    assert scan.untracked_file_count_info >= 2

    # 伪造/非账本 operation_id（例如试图传手动文件的编号）不可执行对账操作
    with pytest.raises(DomainError) as exc:
        resolve_orphan_file(svc_reopen, OrphanResolveRequest(operation_id="not-in-ledger-1234", action="quarantine"))
    assert exc.value.code == "ORPHAN_LEDGER_ENTRY_NOT_FOUND"

    # 恢复入库：标记 committed，文件原地保留
    res_rec = resolve_orphan_file(svc_reopen, OrphanResolveRequest(operation_id=op_orphan, action="recover_import"))
    assert res_rec.resolved
    assert (proj / "assets" / "fonts" / "orphan_font.ttf").read_bytes() == b"ORPHAN-FONT"
    with open_connection(proj / "project.sqlite3") as conn:
        st = conn.execute("SELECT status FROM file_operation_journal WHERE operation_id=?", (op_orphan,)).fetchone()[0]
    assert st == "committed"

    # 3) 再模拟一个中断孤儿，选择隔离：文件移入 backups/orphan_quarantine（不物理删除）
    op_q = begin_file_operation(svc_reopen, "assets/fonts/quarantine_me.ttf", b"QUARANTINE-ME")
    place_staged_file(svc_reopen, op_q)
    res_q = resolve_orphan_file(svc_reopen, OrphanResolveRequest(operation_id=op_q, action="quarantine"))
    assert res_q.moved_to_relative_path is not None and res_q.moved_to_relative_path.startswith("backups/orphan_quarantine/")
    assert not (proj / "assets" / "fonts" / "quarantine_me.ttf").exists()
    assert (proj / res_q.moved_to_relative_path).read_bytes() == b"QUARANTINE-ME"

    # 4) 仅写了 pending 账本和 .incoming 临时文件、尚未移动到正式位置的残留 → abort_ledger 清理账本和临时文件
    op_tmp = begin_file_operation(svc_reopen, "assets/fonts/never_placed.ttf", b"TEMP-ONLY")
    scan2 = scan_orphan_files(svc_reopen)
    assert len(scan2.candidates) == 1 and scan2.candidates[0].state == "target_missing_or_mismatch"
    resolve_orphan_file(svc_reopen, OrphanResolveRequest(operation_id=op_tmp, action="abort_ledger"))
    assert scan_orphan_files(svc_reopen).candidates == []
    assert not list((proj / "assets" / "fonts").glob("*.incoming"))

    # 用户手动文件全程原地未动、字节不变
    assert manual1.read_bytes() == b"USER MANUAL CONTENT"
    assert manual2.read_bytes() == b"MANUAL TTF BYTES"

    # complete_file_operation 对哈希不一致会拒绝提交 committed（校验内容保护）
    op_bad = begin_file_operation(svc_reopen, "assets/fonts/hash_check.bin", b"EXPECTED")
    place_staged_file(svc_reopen, op_bad)
    (proj / "assets" / "fonts" / "hash_check.bin").write_bytes(b"TAMPERED")
    with pytest.raises(DomainError) as exc3:
        complete_file_operation(svc_reopen, op_bad)
    assert exc3.value.code == "FILE_OPERATION_HASH_MISMATCH"


def test_wal_crash_recovery_after_subprocess_kill(tmp_path: Path):
    proj = tmp_path / "crash_proj"
    svc = _make_service(tmp_path)
    _create_open(svc, proj)
    db_file = proj / "project.sqlite3"

    # 子进程：写入已提交记录 + 开启一个尚未提交的写事务，输出 READY 后挂起；父进程直接 kill()
    child_code = r"""
import sqlite3, sys, time
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
conn.execute('PRAGMA journal_mode=WAL')
conn.execute('PRAGMA synchronous=FULL')
conn.execute('CREATE TABLE IF NOT EXISTS crash_probe (id INTEGER PRIMARY KEY, payload TEXT)')
for i in range(5):
    conn.execute('BEGIN IMMEDIATE')
    for j in range(10):
        conn.execute('INSERT INTO crash_probe (payload) VALUES (?)', (f'committed_{i}_{j}',))
    conn.execute('COMMIT')
conn.execute('BEGIN IMMEDIATE')
for k in range(20):
    conn.execute('INSERT INTO crash_probe (payload) VALUES (?)', (f'uncommitted_{k}',))
conn.execute("UPDATE project_meta SET name='SHOULD_NOT_BE_COMMITTED' WHERE id=1")
print('READY', flush=True)
time.sleep(60)
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code, str(db_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline().strip() if proc.stdout is not None else ""
        assert line == "READY", f"子进程未就绪即退出：{line}; stderr={proc.stderr.read() if proc.stderr else ''}"
        time.sleep(0.2)
        proc.kill()  # Windows TerminateProcess 强杀，不执行任何清理代码
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    # 重新打开项目：WAL 恢复自动完成
    svc_after = _make_service(tmp_path)
    opened = svc_after.open_project(proj)
    assert opened.project.name != "SHOULD_NOT_BE_COMMITTED"

    with open_connection(db_file) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        rows = conn.execute("SELECT payload FROM crash_probe ORDER BY id").fetchall()
        assert integrity == "ok" and fk == []
        # 已提交的 50 条完整保留；未提交的 20 条全部回滚（all-or-nothing，无半提交）
        assert len(rows) == 50
        assert all(r[0].startswith("committed_") for r in rows)

    # 恢复后业务读写完全正常
    saved = svc_after.save_project(SaveProjectRequest(command_id="post_crash_save", base_revision=1, description="崩溃恢复后写入"))
    assert saved.committed and saved.project.revision == 2


def test_reliability_api_endpoints_integration(tmp_path: Path):
    cfg = _cfg(tmp_path, "api_home")
    app = create_app(cfg)
    with TestClient(app) as client:
        proj = tmp_path / "api_proj"
        r = client.post("/api/v1/projects", json={"directory": str(proj), "name": "API可靠性"})
        assert r.status_code == 200, r.text
        session_id = r.json()["session_id"]

        # 备份 / 列表
        rb = client.post("/api/v1/projects/backup")
        assert rb.status_code == 200 and rb.json()["integrity_check_ok"] is True
        b_id = rb.json()["backup_id"]
        assert client.get("/api/v1/projects/backups").json()["backups"][0]["backup_id"] == b_id

        # 保存推进 revision
        rs = client.put("/api/v1/projects/current", json={"command_id": "apik_0001", "base_revision": 1, "name": "API主库"})
        assert rs.status_code == 200 and rs.json()["project"]["revision"] == 2

        # 自动保存与恢复列表/预览/导出
        ra = client.post(
            "/api/v1/projects/autosave",
            json={"base_revision": 1, "content": {"name": "API草稿名"}, "label": "api-auto"},
        )
        assert ra.status_code == 200
        draft_id = ra.json()["snapshot_id"]
        assert ra.json()["classification"] == "stale_recovery_candidate"
        drafts = client.get("/api/v1/projects/recovery/drafts").json()
        assert any(it["snapshot_id"] == draft_id for it in drafts["items"])
        prev = client.post(f"/api/v1/projects/recovery/drafts/{draft_id}/preview", json={"selected_fields": ["name"]})
        assert prev.status_code == 200 and prev.json()["resulting_preview"]["name"] == "API草稿名"
        exp = client.post(f"/api/v1/projects/recovery/drafts/{draft_id}/export")
        assert exp.status_code == 200

        # 恢复未确认 → HTTP 409
        rr_bad = client.post("/api/v1/projects/restore", json={"backup_id": b_id, "confirm": False})
        assert rr_bad.status_code == 409 and rr_bad.json()["error"]["code"] == "RESTORE_CONFIRMATION_REQUIRED"
        rr_ok = client.post("/api/v1/projects/restore", json={"backup_id": b_id, "confirm": True})
        assert rr_ok.status_code == 200 and rr_ok.json()["restored_revision"] == 1

        # 另存为
        new_dir = tmp_path / "api_saved_as"
        rsa = client.post("/api/v1/projects/save-as", json={"new_directory": str(new_dir)})
        assert rsa.status_code == 200 and rsa.json()["new_revision"] == 1

        # 心跳与接管（恢复后旧会话已被恢复流程关闭，心跳返回 409 SESSION_NOT_ACTIVE；当前活跃会话可正常心跳）
        hb_old = client.post("/api/v1/sessions/heartbeat", json={"session_id": session_id})
        assert hb_old.status_code == 409 and hb_old.json()["error"]["code"] == "SESSION_NOT_ACTIVE"
        cur_now = client.get("/api/v1/projects/current").json()
        assert cur_now["project"]["name"] == "版本一" or cur_now["project"]["name"] == "API可靠性"

        # 文件账本对账接口（通过服务层制造 pending 孤儿供 HTTP 查询/处理）
        svc = app.state.project_service
        op = begin_file_operation(svc, "assets/api_orphan.bin", b"123")
        place_staged_file(svc, op)
        so = client.post("/api/v1/files/scan-orphans")
        assert so.status_code == 200 and any(c["operation_id"] == op for c in so.json()["candidates"])
        ro = client.post("/api/v1/files/resolve-orphan", json={"operation_id": op, "action": "quarantine"})
        assert ro.status_code == 200 and ro.json()["resolved"] is True

        # 非法请求体 → 422 统一错误格式
        rv = client.post("/api/v1/projects/restore", json={"confirm": False, "unexpected": 1})
        assert rv.status_code == 422 and rv.json()["error"]["code"] == "REQUEST_VALIDATION_ERROR"
