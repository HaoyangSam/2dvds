"""ProjectService 生命周期、乐观锁、幂等、快照同步失败与自动修复测试。"""
from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import DB_FILENAME, open_connection
from app.schemas.persistence import CreateProjectRequest, ProjectSnapshotFile, SaveProjectRequest
from app.schemas.project import ProjectMediaSettings
from app.services.project_service import ProjectService
from app.services.snapshot_service import export_project_snapshot


def make_service(tmp_path: Path, name: str = "dvds_home") -> ProjectService:
    return ProjectService(AppConfig(dvds_home=str(tmp_path / name), enable_file_logging=False))


def _read_snap_row(project_dir: Path) -> tuple:
    with closing(sqlite3.connect(str(project_dir / DB_FILENAME))) as conn:
        return conn.execute("SELECT status, revision, content_sha256 FROM json_snapshots WHERE object_type='project'").fetchone()


def test_full_create_save_close_reopen_and_defaults(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    proj_dir = tmp_path / "proj_full"
    created = svc.create_project(CreateProjectRequest(directory=str(proj_dir), name="动画短片A", description="第一版"))
    assert created.project.revision == 1
    assert created.warnings == []
    assert (proj_dir / "project.json").is_file()
    assert svc.is_open

    # 用初始快照模型验证信封与 _snapshot 别名
    raw_json = (proj_dir / "project.json").read_text(encoding="utf-8")
    envelope = ProjectSnapshotFile.model_validate_json(raw_json)
    assert envelope.snapshot_info.revision == 1
    assert envelope.snapshot_info.object_id == created.project.id

    # 保存修改：分辨率/帧率设置 + 名称 + default_font_id
    settings = ProjectMediaSettings(width=1280, height=720, fps_num=30000, fps_den=1001)
    saved = svc.save_project(
        SaveProjectRequest(
            base_revision=1,
            command_id=uuid.uuid4().hex,
            name="动画短片A_精修",
            settings=settings,
            default_font_id="font_msyh_ttc",
        )
    )
    assert saved.committed and saved.snapshot_synced
    assert saved.revision == 2
    assert saved.project.settings.width == 1280 and saved.project.settings.fps_num == 30000 and saved.project.settings.fps_den == 1001
    assert svc.read_default_font_id() == "font_msyh_ttc"
    assert _read_snap_row(proj_dir)[0] == "synced"

    closed = svc.close_project()
    assert closed.closed and svc.is_open is False
    # 正常关闭不增加内容 revision
    assert svc.close_project().closed is False

    # 重新打开验证持久化结果与上次会话已关闭
    reopened = svc.open_project(proj_dir)
    assert reopened.project.revision == 2
    assert reopened.project.name == "动画短片A_精修"
    assert reopened.project.settings.height == 720
    assert reopened.snapshots_repaired is False
    assert svc.read_default_font_id() == "font_msyh_ttc"

    raw = sqlite3.connect(str(proj_dir / DB_FILENAME))
    try:
        assert raw.execute("SELECT status FROM project_sessions WHERE session_id=?", (created.session_id,)).fetchone()[0] == "closed"
    finally:
        raw.close()

    # 显式清空 default_font_id（区别于未传字段）
    cleared = svc.save_project(
        SaveProjectRequest(base_revision=2, command_id=uuid.uuid4().hex, default_font_id=None)
    )
    assert cleared.revision == 3
    assert svc.read_default_font_id() is None


def test_stale_revision_and_idempotent_command_dedup(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    proj_dir = tmp_path / "proj_opt"
    svc.create_project(CreateProjectRequest(directory=str(proj_dir), name="并发项目"))

    cmd = uuid.uuid4().hex
    req1 = SaveProjectRequest(base_revision=1, command_id=cmd, name="第一次写入")
    r1 = svc.save_project(req1)
    assert r1.revision == 2 and not r1.idempotent_replay

    # 同 command_id + 完全相同请求体重试（即使携带旧的 base_revision=1）：返回原结果，revision 不变
    replay = svc.save_project(req1)
    assert replay.idempotent_replay and replay.revision == 2 and replay.project.name == "第一次写入"
    assert svc.get_current().project.revision == 2

    # 同 command_id 不同请求内容：明确拒绝
    with pytest.raises(DomainError) as e_cmd:
        svc.save_project(SaveProjectRequest(base_revision=2, command_id=cmd, name="完全不同的请求"))
    assert e_cmd.value.code == "COMMAND_CONFLICT"
    assert svc.get_current().project.revision == 2

    # 不同 command_id 但过期 base_revision：乐观锁拒绝
    with pytest.raises(DomainError) as e_rev:
        svc.save_project(SaveProjectRequest(base_revision=1, command_id=uuid.uuid4().hex, name="过期写入"))
    assert e_rev.value.code == "REVISION_CONFLICT"
    assert e_rev.value.details["current_revision"] == 2
    assert svc.get_current().project.name == "第一次写入"
    assert svc.get_current().project.revision == 2


def test_two_service_instances_concurrent_write_optimistic_lock(tmp_path: Path) -> None:
    svc_a = make_service(tmp_path, "home_a")
    svc_b = make_service(tmp_path, "home_b")
    proj_dir = tmp_path / "proj_shared"
    svc_a.create_project(CreateProjectRequest(directory=str(proj_dir), name="共享项目"))
    svc_b.open_project(proj_dir)  # 模拟第二个窗口/进程同时打开同一个项目库

    sa = svc_a.save_project(SaveProjectRequest(base_revision=1, command_id=uuid.uuid4().hex, description="来自A"))
    assert sa.revision == 2

    with pytest.raises(DomainError) as exc:
        svc_b.save_project(SaveProjectRequest(base_revision=1, command_id=uuid.uuid4().hex, description="来自B的并发覆盖"))
    assert exc.value.code == "REVISION_CONFLICT"

    # B 的数据没有覆盖 A 的数据
    svc_b.close_project()
    svc_a.close_project()
    svc_a.open_project(proj_dir)
    assert svc_a.get_current().project.description == "来自A"


def test_snapshot_failure_keeps_db_commit_and_reopen_repairs(tmp_path: Path) -> None:
    state = {"fail": False}

    def controllable_writer(root: Path, entity) -> str:
        if state["fail"]:
            raise OSError("simulated disk full during snapshot write")
        return export_project_snapshot(root, entity)

    svc = ProjectService(
        AppConfig(dvds_home=str(tmp_path / "home_fail"), enable_file_logging=False),
        snapshot_writer=controllable_writer,
    )
    proj_dir = tmp_path / "proj_snap_fail"
    svc.create_project(CreateProjectRequest(directory=str(proj_dir), name="快照容错项目"))
    old_json_bytes = (proj_dir / "project.json").read_bytes()

    cmd_fail = uuid.uuid4().hex
    state["fail"] = True
    res = svc.save_project(SaveProjectRequest(base_revision=1, command_id=cmd_fail, name="磁盘满仍然入库"))
    assert res.committed is True
    assert res.snapshot_synced is False
    assert any(w.code == "SNAPSHOT_EXPORT_FAILED" for w in res.warnings)
    assert res.revision == 2

    # 数据库已提交 revision=2，json_snapshots 标为 export_failed，磁盘 JSON 仍是旧的 rev=1
    assert svc.get_current().project.revision == 2
    assert svc.get_current().project.name == "磁盘满仍然入库"
    assert _read_snap_row(proj_dir)[0] == "export_failed"
    assert (proj_dir / "project.json").read_bytes() == old_json_bytes

    # 幂等重放同一命令：在磁盘恢复后可顺带把失败的快照补齐同步
    state["fail"] = False
    replay = svc.save_project(SaveProjectRequest(base_revision=1, command_id=cmd_fail, name="磁盘满仍然入库"))
    assert replay.idempotent_replay is True and replay.snapshot_synced is True
    assert replay.revision == 2

    # 再制造一次快照失败，然后走“关闭 + 重新打开”自动修复流程
    state["fail"] = True
    svc.save_project(SaveProjectRequest(base_revision=2, command_id=uuid.uuid4().hex, description="第二次提交"))
    assert svc.get_current().project.revision == 3
    state["fail"] = False
    svc.close_project()

    reopened = svc.open_project(proj_dir)
    assert reopened.project.revision == 3
    assert reopened.project.description == "第二次提交"
    assert reopened.snapshots_repaired is True
    assert any(w.code == "SNAPSHOT_REPAIRED_FROM_DB" for w in reopened.warnings)
    assert _read_snap_row(proj_dir)[0] == "synced"


def test_corrupted_json_snapshot_never_overwrites_db(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    proj_dir = tmp_path / "proj_corrupt"
    svc.create_project(CreateProjectRequest(directory=str(proj_dir), name="数据库是权威"))
    svc.save_project(SaveProjectRequest(base_revision=1, command_id=uuid.uuid4().hex, name="权威数据库名称"))
    svc.close_project()

    # 手工篡改 project.json 为更高版本号和不同名字
    (proj_dir / "project.json").write_text(
        '{"_snapshot": {"object_type": "project", "object_id": "x", "schema_version": 1, "revision": 99, "content_sha256": "bad"}, "data": {"name": "伪造JSON"}}',
        encoding="utf-8",
    )

    reopened = svc.open_project(proj_dir)
    assert reopened.project.name == "权威数据库名称"
    assert reopened.project.revision == 2
    assert reopened.snapshots_repaired is True

    fixed = ProjectSnapshotFile.model_validate_json((proj_dir / "project.json").read_text(encoding="utf-8"))
    assert fixed.snapshot_info.revision == 2 and fixed.data.name == "权威数据库名称"


def test_manual_save_supersedes_active_recovery_snapshots_in_same_tx(tmp_path: Path) -> None:
    svc = make_service(tmp_path)
    proj_dir = tmp_path / "proj_draft"
    svc.create_project(CreateProjectRequest(directory=str(proj_dir), name="草稿失效测试"))
    conn = sqlite3.connect(str(proj_dir / DB_FILENAME))
    conn.execute(
        "INSERT INTO recovery_snapshots (snapshot_id, base_revision, payload_json, status, label, created_at) "
        "VALUES ('rec_1', 1, '{}', 'active', 'auto', '2026-12-29T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()

    svc.save_project(SaveProjectRequest(base_revision=1, command_id=uuid.uuid4().hex, name="手动保存生效"))
    check = sqlite3.connect(str(proj_dir / DB_FILENAME))
    try:
        status, resolved_at = check.execute("SELECT status, resolved_at FROM recovery_snapshots WHERE snapshot_id='rec_1'").fetchone()
        assert status == "superseded_by_save" and resolved_at is not None
    finally:
        check.close()
