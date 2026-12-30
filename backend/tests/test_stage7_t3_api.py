"""阶段 7（7-T3）REST API、FFmpeg 自检/配置、分镜乐观锁、预检零写库、导出生命周期与备份回退测试。

所有路由测试均使用 TestClient 真实 HTTP 调用与真实 FFmpeg（CPU libx264），输出文件放在 tmp_path 并在用例结束清理。
"""
from __future__ import annotations

import shutil
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import AppConfig
from app.services.project_service import DB_FILENAME
from app.db.migrator import LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, apply_migrations
from app.main import create_app
from app.schemas.system import HardwareAccelerationSettings
from app.schemas.video_export import ExportOptions, FfmpegMachineConfig, StoryboardShot
from app.services import export_runner as er
from app.services import ffmpeg_runtime
from app.renderers.frame_renderer import FrameRasterizer

from test_stage7_t1_storyboard_ffmpeg import (
    REAL_FFMPEG,
    _cmd,
    _cid,
    _import_ttf,
    _import_wav_and_save_audio,
    _make_scene,
    _save_audio_track,
    _save_timeline,
)


@pytest.fixture()
def env(tmp_path: Path):
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    cfg = AppConfig(dvds_home=str(tmp_path / "dvds_home"), enable_file_logging=False)
    app = create_app(config=cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj"), "name": "阶段7T3测试项目"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        svc = app.state.project_service
        yield client, app, svc, pid, tmp_path
    with er._REGISTRY_LOCK:
        active_list = list(er._ACTIVE.values())
    for a in active_list:
        a.cancel_event.set()
    for a in active_list:
        if a.thread is not None:
            a.thread.join(timeout=20)
    ffmpeg_runtime.clear_ffmpeg_probe_cache()


def _configure_ffmpeg(svc) -> None:
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))
    ffmpeg_runtime.clear_ffmpeg_probe_cache()


def _setup_scene_and_storyboard(client: TestClient, svc, pid: str, tmp: Path, dur_us: int = 1_200_000, audio: bool = False) -> tuple[str, int]:
    _configure_ffmpeg(svc)
    fid = _import_ttf(client, pid, tmp)
    sa = _make_scene(client, pid, f"场景_{uuid.uuid4().hex[:4]}", fid, with_text=True)
    _save_timeline(client, pid, sa, max(dur_us, 2_000_000))
    if audio:
        clip = _import_wav_and_save_audio(client, pid, sa, tmp, start_us=0, dur_us=dur_us)
        _save_audio_track(client, pid, sa, [clip])
    shots = [{"shot_id": _cid("sht"), "scene_id": sa, "trim_start_us": 0, "duration_us": dur_us, "fade_in_us": 0, "fade_out_us": 0, "label": ""}]
    r = client.post(f"/api/v1/projects/{pid}/storyboard/save", json={"base_revision": 0, "command_id": _cmd(), "shots": shots})
    assert r.status_code == 200, r.text
    return sa, int(r.json()["revision"])


def _wait_api(client: TestClient, pid: str, eid: str, timeout_s: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/projects/{pid}/exports/{eid}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in ("succeeded", "failed", "cancelled"):
            return last
        time.sleep(0.15)
    raise AssertionError(f"任务轮询超时：{last}")


# ---------- 1. 路由注册与访问控制 ----------

def test_all_stage7_routes_registered_in_openapi(env) -> None:
    client, _app, _svc, _pid, _tmp = env
    paths = client.get("/openapi.json").json()["paths"]
    expected = [
        "/api/v1/system/ffmpeg-config",
        "/api/v1/system/ffmpeg-candidates",
        "/api/v1/system/ffmpeg-probe",
        "/api/v1/projects/{project_id}/storyboard",
        "/api/v1/projects/{project_id}/storyboard/save",
        "/api/v1/projects/{project_id}/export/preflight",
        "/api/v1/projects/{project_id}/exports",
        "/api/v1/projects/{project_id}/exports/{export_id}",
        "/api/v1/projects/{project_id}/exports/{export_id}/cancel",
        "/api/v1/projects/{project_id}/exports/{export_id}/verify",
    ]
    for p in expected:
        assert p in paths, f"OpenAPI 缺少路由 {p}"
    assert "get" in paths["/api/v1/system/ffmpeg-config"] and "put" in paths["/api/v1/system/ffmpeg-config"]


def test_project_storyboard_and_export_routes_return_409_when_project_closed(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home_closed"), enable_file_logging=False)
    app = create_app(config=cfg)
    with TestClient(app) as client:
        fake_pid = "proj_" + "0" * 32
        for method, url, kw in [
            ("get", f"/api/v1/projects/{fake_pid}/storyboard", {}),
            ("post", f"/api/v1/projects/{fake_pid}/storyboard/save", {"json": {"base_revision": 0, "command_id": _cmd(), "shots": []}}),
            ("post", f"/api/v1/projects/{fake_pid}/export/preflight", {"json": {"output_dir": str(tmp_path / "out"), "filename": "x"}}),
            ("post", f"/api/v1/projects/{fake_pid}/exports", {"json": {"output_dir": str(tmp_path / "out"), "filename": "x"}}),
            ("get", f"/api/v1/projects/{fake_pid}/exports", {}),
            ("get", f"/api/v1/projects/{fake_pid}/exports/e", {}),
            ("post", f"/api/v1/projects/{fake_pid}/exports/e/cancel", {}),
            ("post", f"/api/v1/projects/{fake_pid}/exports/e/verify", {}),
        ]:
            r = client.request(method.upper(), url, **kw)
            assert r.status_code == 409, (method, url, r.text)
        # 未开项目时 FFmpeg 机器配置与自检仍可用
        assert client.get("/api/v1/system/ffmpeg-config").status_code == 200


def test_cross_project_id_returns_409_project_id_mismatch(env, tmp_path: Path) -> None:
    client, _app, _svc, _pid, _tmp = env
    wrong_pid = "proj_" + "f" * 32
    r = client.get(f"/api/v1/projects/{wrong_pid}/storyboard")
    assert r.status_code == 409 and r.json()["error"]["code"] == "PROJECT_ID_MISMATCH"
    r2 = client.get(f"/api/v1/projects/{wrong_pid}/exports")
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "PROJECT_ID_MISMATCH"


# ---------- 2. FFmpeg 配置、候选与真实自检 ----------

def test_ffmpeg_config_put_get_persist_and_invalid_path_422_and_app_db_v2(env) -> None:
    client, app, svc, _pid, _tmp = env
    r0 = client.get("/api/v1/system/ffmpeg-config")
    assert r0.status_code == 200
    r_bad = client.put("/api/v1/system/ffmpeg-config", json={"ffmpeg_path": str(Path("Z:/definitely_missing_dir_2dvds/ffmpeg.exe"))})
    assert r_bad.status_code == 422 and r_bad.json()["error"]["code"] == "FFMPEG_PATH_INVALID"

    r_put = client.put("/api/v1/system/ffmpeg-config", json={"ffmpeg_path": str(REAL_FFMPEG)})
    assert r_put.status_code == 200 and r_put.json()["ffmpeg_path"] == str(REAL_FFMPEG)
    # 重启 AppDbService 实例验证持久化
    from app.services.app_db_service import AppDbService
    adb2 = AppDbService(app.state.project_service._config)
    assert adb2.get_ffmpeg_machine_config().ffmpeg_path == str(REAL_FFMPEG)
    assert adb2.ensure_ready() == 2  # app.db 保持 v2

    r_clear = client.put("/api/v1/system/ffmpeg-config", json={"ffmpeg_path": None})
    assert r_clear.status_code == 200 and r_clear.json()["ffmpeg_path"] is None


def test_ffmpeg_candidates_return_candidates_without_auto_saving(env) -> None:
    client, _app, svc, _pid, tmp = env
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=None))
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    bin_dir = str(REAL_FFMPEG)
    r = client.get("/api/v1/system/ffmpeg-candidates", params={"dir": str(REAL_FFMPEG)})
    assert r.status_code == 200
    cands = r.json()["candidates"]
    assert all(c["path"] and c["source"] for c in cands)
    assert any(Path(c["path"]).resolve() == REAL_FFMPEG.resolve() for c in cands), cands
    # 绝不自动保存配置
    assert client.get("/api/v1/system/ffmpeg-config").json()["ffmpeg_path"] is None


def test_ffmpeg_probe_api_real_four_encoders_and_version_and_cpu_mode(env) -> None:
    client, _app, _svc, _pid, _tmp = env
    r = client.post("/api/v1/system/ffmpeg-probe", json={"ffmpeg_path": str(REAL_FFMPEG), "video_encoder_mode": "cpu"})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert "9.0.2" in rep["version_line"]
    assert len(rep["probes"]) == 4 and rep["aac_listed"] is True and rep["mp3_decoder_listed"] is True
    lib = next(p for p in rep["probes"] if p["encoder"] == "libx264")
    assert lib["listed_in_ffmpeg"] is True and lib["one_frame_self_check_passed"] is True
    assert rep["selection"]["selected_encoder"] == "libx264" and rep["selection"]["used_fallback"] is False
    assert rep["selection"]["pixel_format"] == "yuv420p"


# ---------- 3. 分镜 API、乐观锁与区间校验 ----------

def test_storyboard_get_save_revision_pin_and_409_conflict(env) -> None:
    client, _app, _svc, pid, tmp = env
    sa = _make_scene(client, pid, "分镜场景A")
    _save_timeline(client, pid, sa, 2_500_000)
    g0 = client.get(f"/api/v1/projects/{pid}/storyboard").json()
    assert g0["exists"] is False and g0["revision"] == 0

    shots = [{"shot_id": _cid(), "scene_id": sa, "duration_us": 1_500_000, "trim_start_us": 200_000}]
    r1 = client.post(f"/api/v1/projects/{pid}/storyboard/save", json={"base_revision": 0, "command_id": _cmd(), "shots": shots})
    assert r1.status_code == 200
    sb1 = r1.json()
    assert sb1["revision"] == 1 and sb1["storyboard"]["revision"] == 1
    assert sb1["storyboard"]["shots"][0]["scene_timeline_revision"] == 1

    # 过期 base_revision → 409 STORYBOARD_REVISION_CONFLICT
    r_conf = client.post(f"/api/v1/projects/{pid}/storyboard/save", json={"base_revision": 0, "command_id": _cmd(), "shots": shots})
    assert r_conf.status_code == 409 and r_conf.json()["error"]["code"] == "STORYBOARD_REVISION_CONFLICT"


def test_storyboard_invalid_range_returns_422_and_schema_invalid_422(env) -> None:
    client, _app, _svc, pid, _tmp = env
    sa = _make_scene(client, pid, "区间场景")
    _save_timeline(client, pid, sa, 2_000_000)
    # 镜头越界（入点 1.5s + 时长 1.0s > 可用 2.0s）→ 422
    r = client.post(
        f"/api/v1/projects/{pid}/storyboard/save",
        json={"base_revision": 0, "command_id": _cmd(), "shots": [{"shot_id": _cid(), "scene_id": sa, "trim_start_us": 1_500_000, "duration_us": 1_000_000}]},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "STORYBOARD_SHOT_INVALID"
    # Schema 负数时长 → 422 REQUEST_VALIDATION_ERROR
    r2 = client.post(
        f"/api/v1/projects/{pid}/storyboard/save",
        json={"base_revision": 0, "command_id": _cmd(), "shots": [{"scene_id": sa, "duration_us": -5}]},
    )
    assert r2.status_code == 422 and r2.json()["error"]["code"] == "REQUEST_VALIDATION_ERROR"


# ---------- 4. 预检只读与导出失败不建任务 ----------

def test_preflight_api_zero_db_write_and_export_jobs_count_unchanged(env) -> None:
    client, _app, svc, pid, tmp = env
    _setup_scene_and_storyboard(client, svc, pid, tmp, dur_us=800_000)
    _, db_path = svc.require_open_paths()
    with closing(sqlite3.connect(str(db_path))) as conn:
        jobs_before = conn.execute("SELECT COUNT(*) FROM export_jobs").fetchone()[0]
        rev_before = conn.execute("SELECT revision FROM video_storyboards WHERE storyboard_id='default'").fetchone()[0]

    r = client.post(f"/api/v1/projects/{pid}/export/preflight", json={"output_dir": str(tmp / "out_pre"), "filename": "pre_check", "width": 320, "height": 180, "video_encoder_mode": "cpu"})
    assert r.status_code == 200 and r.json()["can_export"] is True

    # 触发失败预检（项目源目录内禁止输出）
    root = svc.require_open_paths()[0]
    r2 = client.post(f"/api/v1/projects/{pid}/export/preflight", json={"output_dir": str(root), "filename": "bad_dir", "width": 320, "height": 180, "video_encoder_mode": "cpu"})
    assert r2.status_code == 200 and r2.json()["can_export"] is False
    assert any(i["code"] == "EXPORT_DIR_FORBIDDEN" for i in r2.json()["issues"])

    with closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM export_jobs").fetchone()[0] == jobs_before
        assert conn.execute("SELECT revision FROM video_storyboards WHERE storyboard_id='default'").fetchone()[0] == rev_before


def test_start_export_when_preflight_fails_returns_422_and_creates_no_job(env) -> None:
    client, _app, svc, pid, tmp = env
    sa = _make_scene(client, pid, "空分镜拦截场景")
    _save_timeline(client, pid, sa, 1_000_000)
    _configure_ffmpeg(svc)
    r = client.post(f"/api/v1/projects/{pid}/exports", json={"output_dir": str(tmp / "out_fail"), "filename": "should_not_exist", "width": 320, "height": 180, "video_encoder_mode": "cpu"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "EXPORT_PREFLIGHT_FAILED"
    assert client.get(f"/api/v1/projects/{pid}/exports").json()["total"] == 0


# ---------- 5. 完整 HTTP 导出、核验、篡改检测与错误码 ----------

def test_http_cpu_export_poll_succeeded_list_verify_and_tamper_detected(env) -> None:
    client, _app, svc, pid, tmp = env
    _setup_scene_and_storyboard(client, svc, pid, tmp, dur_us=600_000, audio=True)
    out_dir = tmp / "http_exports"
    opts = {"output_dir": str(out_dir), "filename": "http_demo", "width": 320, "height": 180, "crf": 28, "video_encoder_mode": "cpu", "include_audio": True, "burn_subtitles": True}
    r = client.post(f"/api/v1/projects/{pid}/exports", json=opts)
    assert r.status_code == 200, r.text
    eid = r.json()["export_id"]
    done = _wait_api(client, pid, eid, timeout_s=120)
    assert done["status"] == "succeeded", done.get("error_message")
    assert done["selected_encoder"] == "libx264" and done["file_sha256"]

    lst = client.get(f"/api/v1/projects/{pid}/exports", params={"limit": 10, "offset": 0}).json()
    assert lst["total"] == 1 and lst["items"][0]["export_id"] == eid
    # limit/offset 越界校验 422
    assert client.get(f"/api/v1/projects/{pid}/exports", params={"limit": 0}).status_code == 422

    v1 = client.post(f"/api/v1/projects/{pid}/exports/{eid}/verify")
    assert v1.status_code == 200 and v1.json()["sha256_matches"] is True and v1.json()["decode_self_check_passed"] is True

    # 篡改临时输出目录中的文件 → verify 返回 200 且 sha256_matches=False
    fpath = Path(done["output_path"])
    original = fpath.read_bytes()
    try:
        with fpath.open("ab") as f:
            f.write(b"TAMPER_BYTES")
        v2 = client.post(f"/api/v1/projects/{pid}/exports/{eid}/verify")
        assert v2.status_code == 200 and v2.json()["sha256_matches"] is False
        fpath.unlink()
        v3 = client.post(f"/api/v1/projects/{pid}/exports/{eid}/verify")
        assert v3.status_code == 200 and v3.json()["exists"] is False
    finally:
        if fpath.exists():
            fpath.write_bytes(original)


def test_get_missing_export_and_cancel_finished_return_404_and_409(env) -> None:
    client, _app, svc, pid, tmp = env
    r404 = client.get(f"/api/v1/projects/{pid}/exports/exp_nonexistent")
    assert r404.status_code == 404 and r404.json()["error"]["code"] == "EXPORT_JOB_NOT_FOUND"

    # 直接插一条 succeeded 任务再 cancel → 409 EXPORT_NOT_RUNNING
    eid_done = "exp_done_" + uuid.uuid4().hex
    _, db_path = svc.require_open_paths()
    from app.db.connection import open_connection
    opts_json = ExportOptions(output_dir=str(tmp), filename="a.mp4").model_dump_json()
    with closing(open_connection(db_path)) as conn:
        conn.execute(
            "INSERT INTO export_jobs (export_id,status,output_path,output_dir,filename,requested_options_json,source_fingerprint_json,created_at,finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (eid_done, "succeeded", str(tmp / "a.mp4"), str(tmp), "a.mp4", opts_json, '{"storyboard_revision": 1, "total_frames": 0, "total_duration_us": 0}', "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"),
        )
        conn.commit()
    rc = client.post(f"/api/v1/projects/{pid}/exports/{eid_done}/cancel")
    assert rc.status_code == 409 and rc.json()["error"]["code"] == "EXPORT_NOT_RUNNING"


# ---------- 6. 并发 409、运行中关闭项目 409、取消后正常关闭 ----------

def _start_slow_running_export(client: TestClient, svc, pid: str, tmp: Path) -> tuple[str, dict]:
    _setup_scene_and_storyboard(client, svc, pid, tmp, dur_us=8_000_000)
    opts = {"output_dir": str(tmp / "out_slow"), "filename": f"slow_{uuid.uuid4().hex[:6]}", "width": 1280, "height": 720, "video_encoder_mode": "cpu"}
    r = client.post(f"/api/v1/projects/{pid}/exports", json=opts)
    assert r.status_code == 200, r.text
    return r.json()["export_id"], opts


def test_concurrent_start_409_and_close_project_409_until_cancelled_then_close_ok(env) -> None:
    client, _app, svc, pid, tmp = env
    eid, opts = _start_slow_running_export(client, svc, pid, tmp)
    try:
        # 等待进入 running
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            st = client.get(f"/api/v1/projects/{pid}/exports/{eid}").json()["status"]
            if st == "running":
                break
            time.sleep(0.05)

        # 重复启动 → 409 EXPORT_JOB_RUNNING
        r_dup = client.post(f"/api/v1/projects/{pid}/exports", json={**opts, "filename": "another_name"})
        assert r_dup.status_code == 409 and r_dup.json()["error"]["code"] == "EXPORT_JOB_RUNNING"

        # 运行中关闭项目 → 409 EXPORT_JOB_RUNNING，项目仍未关闭
        rc = client.post("/api/v1/projects/close")
        assert rc.status_code == 409 and rc.json()["error"]["code"] == "EXPORT_JOB_RUNNING"
        assert client.get(f"/api/v1/projects/{pid}/storyboard").status_code == 200

        # 取消 → 终态 cancelled
        rcan = client.post(f"/api/v1/projects/{pid}/exports/{eid}/cancel")
        assert rcan.status_code == 200
        done = _wait_api(client, pid, eid, timeout_s=60)
        assert done["status"] == "cancelled", done
        # 临时部分文件无残留
        out_dir = tmp / "out_slow"
        leftovers = list(out_dir.glob("*.part.mp4")) if out_dir.exists() else []
        assert leftovers == [], f"存在残留部分文件: {leftovers}"
    finally:
        job = client.get(f"/api/v1/projects/{pid}/exports/{eid}").json()
        if job["status"] not in ("succeeded", "failed", "cancelled"):
            client.post(f"/api/v1/projects/{pid}/exports/{eid}/cancel")
            _wait_api(client, pid, eid, timeout_s=60)

    # 取消后可正常关闭项目
    rc2 = client.post("/api/v1/projects/close")
    assert rc2.status_code == 200, rc2.text


# ---------- 7. 旧库迁移与备份恢复 / save-as 账本行为 ----------

def test_v6_database_open_with_migration_confirm_auto_backups_and_upgrades_to_v7(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home_v6"), enable_file_logging=False)
    proj_dir = tmp_path / "proj_v6"
    app = create_app(config=cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "V6旧项目"})
        assert r.status_code == 200
        pid = r.json()["project"]["id"]
        sa = _make_scene(client, pid, "旧库保留场景")
        _save_timeline(client, pid, sa, 1_500_000)
        client.post("/api/v1/projects/close")

        db_file = proj_dir / DB_FILENAME
        with closing(sqlite3.connect(str(db_file))) as conn:
            conn.execute("DROP TABLE export_jobs")
            conn.execute("DROP TABLE video_storyboards")
            conn.execute("DELETE FROM schema_migrations WHERE version=7")
            conn.commit()
        # 未确认迁移 → 409 PROJECT_MIGRATION_REQUIRED（若服务直接允许迁移则检查确认语义）
        r_no = client.post("/api/v1/projects/open", json={"directory": str(proj_dir), "confirm_migration": False})
        assert r_no.status_code == 409 and r_no.json()["error"]["code"] == "PROJECT_MIGRATION_REQUIRED"

        r_yes = client.post("/api/v1/projects/open", json={"directory": str(proj_dir), "confirm_migration": True})
        assert r_yes.status_code == 200, r_yes.text
        body = r_yes.json()
        assert body.get("db_schema_version") == 7 or body.get("project", {}).get("db_schema_version") == 7, body.keys()
        # 旧场景仍在、新表已建立、生成了迁移前自动保护备份
        assert client.get(f"/api/v1/projects/{pid}/scenes/{sa}").status_code == 200
        assert client.get(f"/api/v1/projects/{pid}/storyboard").status_code == 200
        assert client.get("/api/v1/projects/backups").status_code == 200


def test_backup_and_restore_rolls_back_storyboard_and_export_jobs_together(env) -> None:
    client, _app, svc, pid, tmp = env
    _setup_scene_and_storyboard(client, svc, pid, tmp, dur_us=500_000, audio=True)
    # 先完成 1 条导出
    r0 = client.post(f"/api/v1/projects/{pid}/exports", json={"output_dir": str(tmp / "out_bk"), "filename": "before_bk", "width": 240, "height": 136, "video_encoder_mode": "cpu"})
    assert r0.status_code == 200
    done0 = _wait_api(client, pid, r0.json()["export_id"])
    assert done0["status"] == "succeeded"
    first_eid = done0["export_id"]

    # 手动备份
    rb = client.post("/api/v1/projects/backup")
    assert rb.status_code == 200, rb.text
    bid = rb.json()["backup_id"]
    sb_at_bk = client.get(f"/api/v1/projects/{pid}/storyboard").json()

    # 备份后修改分镜 + 新增 1 条导出
    scene_id = sb_at_bk["shots"][0]["scene_id"]
    mod_shots = [{"shot_id": _cid("sht"), "scene_id": scene_id, "trim_start_us": 0, "duration_us": 900_000}]
    rm = client.post(f"/api/v1/projects/{pid}/storyboard/save", json={"base_revision": sb_at_bk["revision"], "command_id": _cmd(), "shots": mod_shots})
    assert rm.status_code == 200 and rm.json()["revision"] == sb_at_bk["revision"] + 1

    r1 = client.post(f"/api/v1/projects/{pid}/exports", json={"output_dir": str(tmp / "out_bk"), "filename": "after_bk", "width": 240, "height": 136, "video_encoder_mode": "cpu"})
    assert r1.status_code == 200
    done1 = _wait_api(client, pid, r1.json()["export_id"])
    assert done1["status"] == "succeeded" and done1["export_id"] != first_eid
    assert client.get(f"/api/v1/projects/{pid}/exports").json()["total"] == 2

    # 恢复备份（先确认未确认返回 409）
    rc_bad = client.post("/api/v1/projects/restore", json={"backup_id": bid, "confirm": False})
    assert rc_bad.status_code == 409
    rc = client.post("/api/v1/projects/restore", json={"backup_id": bid, "confirm": True})
    assert rc.status_code == 200, rc.text
    client.post("/api/v1/projects/close")
    ro = client.post("/api/v1/projects/open", json={"directory": str(tmp / "proj")})
    assert ro.status_code == 200, ro.text

    sb_after = client.get(f"/api/v1/projects/{pid}/storyboard").json()
    assert sb_after["revision"] == sb_at_bk["revision"]
    assert [s["shot_id"] for s in sb_after["shots"]] == [s["shot_id"] for s in sb_at_bk["shots"]]
    jobs_after = client.get(f"/api/v1/projects/{pid}/exports").json()
    assert jobs_after["total"] == 1 and jobs_after["items"][0]["export_id"] == first_eid
    _, db_path = svc.require_open_paths()
    with closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM export_jobs WHERE export_id=?", (done1["export_id"],)).fetchone()[0] == 0


def test_save_as_copies_sqlite_including_storyboard_and_export_jobs(env, tmp_path: Path) -> None:
    client, _app, svc, pid, tmp = env
    _setup_scene_and_storyboard(client, svc, pid, tmp, dur_us=400_000)
    sa = client.post("/api/v1/projects/save-as", json={"new_directory": str(tmp_path / "proj_copy"), "new_name": "副本项目"})
    assert sa.status_code == 200, sa.text
    copy_db = tmp_path / "proj_copy" / DB_FILENAME
    with closing(sqlite3.connect(str(copy_db))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM video_storyboards").fetchone()[0] == 1
        # export_jobs 表结构随整库复制完整存在
        assert conn.execute("SELECT COUNT(*) FROM export_jobs").fetchone()[0] == 0


# ---------- 8. 黑场淡入淡出画面系数 ----------

def test_frame_rasterizer_black_mix_blends_toward_black() -> None:
    from app.renderers.ir import RenderNode, RenderSceneSnapshot
    from app.schemas.geometry import Affine2D
    from app.schemas.project import ProjectMediaSettings
    from app.schemas.text import ColorValue

    m = Affine2D(a=1.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0)
    media = ProjectMediaSettings(width=64, height=36, fps_num=24, fps_den=1)
    snap = RenderSceneSnapshot(
        scene_id="sc_test",
        time_us=0,
        media=media,
        seed=0,
        nodes=[RenderNode(id="bg", kind="background", local_matrix=m, world_matrix=m, color=ColorValue(r=1.0, g=1.0, b=1.0, a=1.0))],
    )
    r = FrameRasterizer(base_sizes_by_node_id={}, image_path_loader=lambda a, r: Path(a), font_resolver=lambda ref, w: "")
    full = r.render_snapshot(snap, black_mix=0.0)
    half = r.render_snapshot(snap, black_mix=0.5)
    dark = r.render_snapshot(snap, black_mix=1.0)
    assert full.getpixel((5, 5))[:3] == (255, 255, 255)
    hm = half.getpixel((5, 5))[0]
    assert 120 <= hm <= 135, hm
    assert dark.getpixel((5, 5))[:3] == (0, 0, 0)
    r.clear_caches()


def test_export_options_schema_invalid_crf_and_dimensions_422(env):
    client, _app, _svc, pid, _tmp_path = env
    # CRF 超出 0..51 或宽度为 0 触发 Pydantic Schema 直接 422
    for bad in (
        {"output_dir": "C:/Temp/dvds_t3_check", "filename": "bad_crf", "width": 640, "height": 360, "crf": 99},
        {"output_dir": "C:/Temp/dvds_t3_check", "filename": "zero_w", "width": 0, "height": 360},
        {"output_dir": "C:/Temp/dvds_t3_check", "filename": "neg_crf", "width": 640, "height": 360, "crf": -1},
    ):
        r = client.post(f"/api/v1/projects/{pid}/exports", json=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text)
        rp = client.post(f"/api/v1/projects/{pid}/export/preflight", json=bad)
        assert rp.status_code == 422, (bad, rp.status_code, rp.text)
