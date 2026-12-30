"""阶段 7-T1 测试：DB v7 迁移、分镜乐观锁/幂等与区间规则、FFmpeg 真实 1 帧自检、导出预检与纯函数边界。"""
from __future__ import annotations

import ast
import math
import os
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
import wave
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.db.connection import open_connection
from app.db.migrator import (
    APP_MIGRATIONS_DIR,
    LATEST_APP_DB_VERSION,
    LATEST_PROJECT_DB_VERSION,
    PROJECT_MIGRATIONS_DIR,
    apply_migrations,
    current_db_version,
)
from app.main import create_app
from app.schemas.system import HardwareAccelerationSettings
from app.schemas.video_export import (
    ExportOptions,
    FfmpegMachineConfig,
    SaveStoryboardRequest,
    StoryboardShot,
)
from app.services import ffmpeg_runtime, storyboard_service as sbs
from app.services import text_render_service as trs
from app.services.app_db_service import AppDbService
from app.services.export_preflight import run_export_preflight
from app.services.storyboard_service import (
    compute_master_frame_time_us,
    compute_shot_plans,
    compute_total_frames,
    get_storyboard,
    locate_shot_at_us,
    save_storyboard,
)
from test_stage4_api import _synth_ttf, _text_node


def _find_real_ffmpeg() -> Path:
    env_p = os.environ.get("DVDS_TEST_FFMPEG_PATH", "").strip()
    candidates: list[Path] = []
    if env_p:
        candidates.append(Path(env_p))
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(Path(which))
    bin_dir = Path.home() / "Documents" / "transcribe" / ".venv" / "Lib" / "site-packages" / "imageio_ffmpeg" / "binaries"
    if bin_dir.is_dir():
        for p in sorted(bin_dir.glob("ffmpeg*.exe")):
            candidates.append(p)
    candidates.append(Path(r"C:\Users\admin\Documents\transcribe\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe"))
    for p in candidates:
        if p.is_file():
            try:
                r = subprocess.run([str(p), "-hide_banner", "-encoders"], capture_output=True, timeout=15, shell=False)
                if r.returncode == 0 and b"libx264" in r.stdout:
                    return p.resolve()
            except Exception:
                continue
    pytest.fail("未找到含 libx264 的完整 FFmpeg（本阶段测试要求真实 FFmpeg 自检，禁止跳过或伪造）")
    raise AssertionError("unreachable")


REAL_FFMPEG = _find_real_ffmpeg()


@pytest.fixture()
def env(tmp_path: Path):
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    cfg = AppConfig(dvds_home=str(tmp_path / "dvds_home"), enable_file_logging=False)
    app = create_app(config=cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj"), "name": "阶段7T1测试项目"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        svc = app.state.project_service
        yield client, app, svc, pid, tmp_path
    ffmpeg_runtime.clear_ffmpeg_probe_cache()


def _cmd() -> str:
    return "cmd_" + uuid.uuid4().hex[:16]


def _cid(prefix: str = "sht") -> str:
    return f"{prefix}_" + uuid.uuid4().hex


def _import_ttf(client: TestClient, pid: str, tmp_path: Path) -> str:
    ttf = _synth_ttf(tmp_path / f"synth_font_{uuid.uuid4().hex[:6]}.ttf")
    r = client.post(
        f"/api/v1/projects/{pid}/fonts/import",
        files={"file": ("synth_font.ttf", ttf.read_bytes(), "font/ttf")},
        data={"user_license_note": "测试合成字体", "confirm_license_reviewed": "true"},
    )
    assert r.status_code == 200, r.text
    return r.json()["font"]["font_id"]


def _make_scene(client: TestClient, pid: str, name: str, fid: str | None = None, with_text: bool = False) -> str:
    nodes = []
    if with_text and fid:
        n = _text_node(_cid("txt"), fid, "你好世界 ABC", bw=400.0, bh=80.0)
        nodes.append(n.model_dump(mode="json"))
    r = client.post(
        f"/api/v1/projects/{pid}/scenes",
        json={"name": name, "nodes": nodes, "command_id": _cmd()},
    )
    assert r.status_code == 200, r.text
    return r.json()["scene"]["id"]


def _save_timeline(client: TestClient, pid: str, sid: str, dur_us: int = 3_000_000) -> int:
    r = client.put(
        f"/api/v1/projects/{pid}/scenes/{sid}/timeline",
        json={"base_revision": 0, "command_id": _cmd(), "duration_us": dur_us, "events": []},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    return int(body.get("timeline", {}).get("revision", body.get("revision", 1)))


def _import_wav_and_save_audio(client: TestClient, pid: str, sid: str, tmp_path: Path, start_us: int = 0, dur_us: int = 1_000_000) -> dict:
    sr = 48000
    wav_path = tmp_path / f"tone_{uuid.uuid4().hex[:6]}.wav"
    frames = int(sr * dur_us / 1_000_000)
    buf = bytearray()
    for i in range(frames):
        val = int(12000 * math.sin(2 * math.pi * 440 * i / sr))
        buf.extend(int(val).to_bytes(2, "little", signed=True))
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))
    r = client.post(
        f"/api/v1/projects/{pid}/assets/import-audio",
        files={"file": (wav_path.name, wav_path.read_bytes(), "audio/wav")},
    )
    assert r.status_code == 200, r.text
    asset = r.json()["asset"]
    clip = {
        "clip_instance_id": _cid("acl"),
        "asset_id": asset["asset_id"],
        "asset_revision": int(asset["current_revision"]),
        "track_lane": 0,
        "start_us": start_us,
        "duration_us": dur_us,
        "source_offset_sample": 0,
        "sample_rate": sr,
        "sample_count": int(sr * dur_us / 1_000_000),
        "volume": 1.0,
        "muted": False,
        "label": "测试片段",
    }
    return clip


def _save_audio_track(client: TestClient, pid: str, sid: str, clips: list[dict]) -> None:
    r = client.put(
        f"/api/v1/projects/{pid}/scenes/{sid}/audio-track",
        json={"base_revision": 0, "command_id": _cmd(), "clips": clips},
    )
    assert r.status_code == 200, r.text


# ---------- A. DB v7 迁移与结构 ----------

def test_latest_db_version_is_7_and_app_db_stays_v2(tmp_path: Path) -> None:
    assert LATEST_PROJECT_DB_VERSION == 7
    assert LATEST_APP_DB_VERSION == 2
    cfg = AppConfig(dvds_home=str(tmp_path / "home"), enable_file_logging=False)
    adb = AppDbService(cfg)
    assert adb.ensure_ready() == 2
    with closing(open_connection(adb.db_path)) as conn:
        assert current_db_version(conn, APP_MIGRATIONS_DIR) == 2


def test_0007_new_tables_exist_and_check_constraints_enforced(env) -> None:
    _, _, svc, _, _ = env
    _, db_path = svc.require_open_paths()
    with closing(open_connection(db_path)) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"video_storyboards", "export_jobs"} <= names
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO export_jobs (export_id,status,output_path,output_dir,filename,requested_options_json,source_fingerprint_json,created_at) "
                "VALUES ('exp_bad','bogus_status','a','b','c.mp4','{}','{}','2026-01-01T00:00:00+00:00')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO video_storyboards (storyboard_id, shots_json, revision, updated_at) VALUES ('other','[]',1,'now')")


def test_v6_to_v7_upgrade_preserves_existing_project_meta_rows(tmp_path: Path) -> None:
    tmp_migs = tmp_path / "migs_to_v6"
    tmp_migs.mkdir()
    for f in sorted(PROJECT_MIGRATIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 6:
            shutil.copy2(f, tmp_migs / f.name)
    conn = open_connection(tmp_path / "up.db")
    try:
        assert apply_migrations(conn, tmp_migs, atomic_batch=True) == 6
        with conn:
            conn.execute(
                "INSERT INTO project_meta (id, project_id, name, description, schema_version, revision, created_at, updated_at, closed_cleanly) "
                "VALUES (1, 'proj_x', '旧库', '', 1, 4, '2026-01-01', '2026-01-01', 1)"
            )
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR, atomic_batch=True) == 7
        assert conn.execute("SELECT name, revision FROM project_meta WHERE id=1").fetchone()[1] == 4
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "video_storyboards" in names and "export_jobs" in names
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
    finally:
        conn.close()


def test_v7_batch_fault_rolls_back_to_v6_and_new_tables_absent(tmp_path: Path) -> None:
    tmp_migs6 = tmp_path / "migs_6_only"
    tmp_migs6.mkdir()
    for f in sorted(PROJECT_MIGRATIONS_DIR.glob("*.sql")):
        if int(f.name[:4]) <= 6:
            shutil.copy2(f, tmp_migs6 / f.name)
    conn6 = open_connection(tmp_path / "db6.db")
    try:
        assert apply_migrations(conn6, tmp_migs6, atomic_batch=True) == 6
        shutil.copy2(PROJECT_MIGRATIONS_DIR / "0007_video_export.sql", tmp_migs6 / "0007_video_export.sql")
        (tmp_migs6 / "0008_injected_bad.sql").write_text(
            "CREATE TABLE junk_0008 (id TEXT);\nINSERT INTO no_such_table_xyz VALUES (1);\n", encoding="utf-8"
        )
        with pytest.raises(Exception):
            apply_migrations(conn6, tmp_migs6, atomic_batch=True)
        assert conn6.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 6
        tables = {r[0] for r in conn6.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "video_storyboards" not in tables and "export_jobs" not in tables and "junk_0008" not in tables
        assert list(conn6.execute("PRAGMA integrity_check"))[0][0] == "ok"
    finally:
        conn6.close()


# ---------- B. 分镜保存、乐观锁、幂等、区间与纯时间映射 ----------

def test_storyboard_initial_empty_and_first_save_pins_timeline_revision(env) -> None:
    client, _, svc, pid, tmp = env
    fid = _import_ttf(client, pid, tmp)
    sa = _make_scene(client, pid, "场景A", fid, with_text=True)
    sb = _make_scene(client, pid, "场景B")
    _save_timeline(client, pid, sa, 3_000_000)
    rb = _save_timeline(client, pid, sb, 2_000_000)
    assert get_storyboard(svc).exists is False and get_storyboard(svc).revision == 0

    shots = [
        StoryboardShot(shot_id=_cid(), scene_id=sa, scene_timeline_revision=99, duration_us=1_500_000, fade_in_us=100_000),
        StoryboardShot(shot_id=_cid(), scene_id=sb, scene_timeline_revision=88, trim_start_us=500_000, duration_us=1_500_000),
    ]
    res = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=shots))
    assert res.committed and res.revision == 1 and not res.idempotent_replay
    assert res.storyboard.total_duration_us == 3_000_000
    assert res.storyboard.shots[0].scene_timeline_revision == 1
    assert res.storyboard.shots[1].scene_timeline_revision == rb
    again = get_storyboard(svc)
    assert again.revision == 1 and again.shots[1].trim_start_us == 500_000
    assert shots[0].scene_timeline_revision == 99


def test_storyboard_optimistic_lock_conflict_and_recovery(env) -> None:
    client, _, svc, pid, tmp = env
    sa = _make_scene(client, pid, "场景A")
    _save_timeline(client, pid, sa, 2_000_000)
    ok = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sa, duration_us=1_000_000)]))
    assert ok.revision == 1
    cmd_retry = _cmd()
    with pytest.raises(DomainError) as ei:
        save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=cmd_retry, shots=[StoryboardShot(scene_id=sa, duration_us=500_000)]))
    assert ei.value.code == "STORYBOARD_REVISION_CONFLICT"
    ok2 = save_storyboard(svc, SaveStoryboardRequest(base_revision=1, command_id=cmd_retry, shots=[StoryboardShot(scene_id=sa, duration_us=800_000)]))
    assert ok2.revision == 2 and ok2.storyboard.total_duration_us == 800_000


def test_storyboard_command_id_idempotent_replay_and_payload_conflict(env) -> None:
    client, _, svc, pid, tmp = env
    sa = _make_scene(client, pid, "场景A")
    _save_timeline(client, pid, sa, 2_000_000)
    cmd = _cmd()
    shot = StoryboardShot(scene_id=sa, duration_us=1_000_000)
    r1 = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=cmd, shots=[shot]))
    r2 = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=cmd, shots=[shot]))
    assert r1.revision == 1 and r2.revision == 1 and r2.idempotent_replay is True and r2.storyboard.idempotent_replay is True
    with pytest.raises(DomainError) as ei:
        save_storyboard(svc, SaveStoryboardRequest(base_revision=1, command_id=cmd, shots=[StoryboardShot(scene_id=sa, duration_us=900_000)]))
    assert ei.value.code in ("COMMAND_CONFLICT", "STORYBOARD_REVISION_CONFLICT")


def test_storyboard_rejects_duplicate_shot_id_out_of_range_and_missing_timeline(env) -> None:
    client, _, svc, pid, tmp = env
    sa = _make_scene(client, pid, "场景A")
    st_only = _make_scene(client, pid, "未保存时间轴场景")
    _save_timeline(client, pid, sa, 2_000_000)

    dup_id = _cid()
    with pytest.raises(DomainError) as e1:
        save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[
            StoryboardShot(shot_id=dup_id, scene_id=sa, duration_us=500_000),
            StoryboardShot(shot_id=dup_id, scene_id=sa, duration_us=500_000),
        ]))
    assert e1.value.code == "STORYBOARD_SHOT_INVALID"

    with pytest.raises(DomainError) as e2:
        save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[
            StoryboardShot(scene_id=sa, trim_start_us=1_500_000, duration_us=1_000_000)
        ]))
    assert e2.value.code == "STORYBOARD_SHOT_INVALID"

    ok = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[
        StoryboardShot(scene_id=sa, trim_start_us=1_000_000, duration_us=1_000_000)
    ]))
    assert ok.revision == 1

    with pytest.raises(DomainError) as e3:
        save_storyboard(svc, SaveStoryboardRequest(base_revision=1, command_id=_cmd(), shots=[
            StoryboardShot(scene_id=st_only, duration_us=500_000)
        ]))
    assert e3.value.code == "STORYBOARD_SHOT_INVALID"

    with pytest.raises(DomainError) as e4:
        save_storyboard(svc, SaveStoryboardRequest(base_revision=1, command_id=_cmd(), shots=[
            StoryboardShot(scene_id="sce_" + "f" * 32, duration_us=500_000)
        ]))
    assert e4.value.code == "STORYBOARD_SHOT_INVALID"


def test_storyboard_fade_schema_validation_and_static_zero_duration_scene(env) -> None:
    with pytest.raises(ValidationError):
        StoryboardShot(scene_id="sce_" + "1" * 32, duration_us=1_000_000, fade_in_us=600_000, fade_out_us=500_000)
    ok_s = StoryboardShot(scene_id="sce_" + "1" * 32, duration_us=1_000_000, fade_in_us=500_000, fade_out_us=500_000)
    assert ok_s.fade_out_us == 500_000

    client, _, svc, pid, tmp = env
    st = _make_scene(client, pid, "纯静态空时长场景")
    r = client.put(
        f"/api/v1/projects/{pid}/scenes/{st}/timeline",
        json={"base_revision": 0, "command_id": _cmd(), "duration_us": 0, "events": []},
    )
    assert r.status_code == 200, r.text
    saved = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[
        StoryboardShot(scene_id=st, trim_start_us=0, duration_us=2_500_000)
    ]))
    assert saved.storyboard.total_duration_us == 2_500_000
    with pytest.raises(DomainError):
        save_storyboard(svc, SaveStoryboardRequest(base_revision=1, command_id=_cmd(), shots=[
            StoryboardShot(scene_id=st, trim_start_us=100, duration_us=2_000_000)
        ]))


def test_storyboard_range_includes_unmuted_audio_end_when_larger_than_timeline(env, tmp_path) -> None:
    client, _, svc, pid, tmp = env
    sa = _make_scene(client, pid, "音频长场景")
    _save_timeline(client, pid, sa, 1_000_000)
    clip = _import_wav_and_save_audio(client, pid, sa, tmp, start_us=1_000_000, dur_us=2_000_000)
    _save_audio_track(client, pid, sa, [clip])
    res = save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[
        StoryboardShot(scene_id=sa, trim_start_us=1_000_000, duration_us=2_000_000)
    ]))
    assert res.storyboard.shots[0].duration_us == 2_000_000


def test_shot_plans_and_frame_count_fraction_exactness_and_locate() -> None:
    s1 = StoryboardShot(scene_id="sce_" + "a" * 32, duration_us=1_000_000)
    s2 = StoryboardShot(scene_id="sce_" + "b" * 32, duration_us=1_000_000)
    dur, plans = compute_shot_plans([s1, s2], 30, 1)
    assert dur == 2_000_000 and plans[0].global_start_us == 0 and plans[0].global_end_us == 1_000_000 and plans[1].global_start_us == 1_000_000
    assert sum(p.frame_count for p in plans) == dur * 30 // 1_000_000 == 60
    assert compute_total_frames(1_000_000, 30000, 1001) == 30
    assert compute_master_frame_time_us(0, 30, 1) == 0
    assert compute_master_frame_time_us(30, 30, 1) == 1_000_000
    times = [compute_master_frame_time_us(f, 30000, 1001) for f in range(120)]
    assert all(b > a for a, b in zip(times, times[1:]))
    assert all(33_360 <= (b - a) <= 33_372 for a, b in zip(times, times[1:]))

    p0, local0 = locate_shot_at_us(plans, 0)
    assert p0.shot_id == plans[0].shot_id and local0 == 0
    p_end0, local_end0 = locate_shot_at_us(plans, 999_999)
    assert p_end0.shot_id == plans[0].shot_id and local_end0 == 999_999
    p1, local1 = locate_shot_at_us(plans, 1_000_000)
    assert p1.shot_id == plans[1].shot_id and local1 == 0
    plast, local_last = locate_shot_at_us(plans, 5_000_000)
    assert plast.shot_id == plans[1].shot_id and local_last == 999_999

    for d1, d2 in [(333_333, 777_777), (16_667, 16_667), (50_000, 33_333)]:
        _, ps = compute_shot_plans([s1.model_copy(update={"duration_us": d1}), s2.model_copy(update={"duration_us": d2})], 24, 1)
        assert sum(p.frame_count for p in ps) == compute_total_frames(d1 + d2, 24, 1)


# ---------- C. FFmpeg 机器配置与真实自检 ----------

def test_machine_ffmpeg_kv_persist_and_app_db_v2(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home"), enable_file_logging=False)
    adb = AppDbService(cfg)
    assert adb.get_ffmpeg_machine_config().ffmpeg_path is None
    saved = adb.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))
    assert saved.ffmpeg_path == str(REAL_FFMPEG)
    adb2 = AppDbService(cfg)
    assert adb2.get_ffmpeg_machine_config().ffmpeg_path == str(REAL_FFMPEG)
    adb2.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=None))
    assert adb2.get_ffmpeg_machine_config().ffmpeg_path is None
    with closing(open_connection(adb2.db_path)) as conn:
        assert current_db_version(conn, APP_MIGRATIONS_DIR) == 2


def test_ffmpeg_machine_config_rejects_newline_and_control_chars() -> None:
    with pytest.raises(ValidationError):
        FfmpegMachineConfig(ffmpeg_path="C:\\ffmpeg.exe\n--evil")


def test_resolve_ffmpeg_path_priority_explicit_kv_env(tmp_path: Path, monkeypatch) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home"), enable_file_logging=False)
    adb = AppDbService(cfg)
    monkeypatch.delenv("DVDS_FFMPEG_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(DomainError) as e0:
        ffmpeg_runtime.resolve_ffmpeg_path(adb)
    assert e0.value.code == "FFMPEG_UNAVAILABLE"

    monkeypatch.setenv("DVDS_FFMPEG_PATH", str(REAL_FFMPEG))
    assert ffmpeg_runtime.resolve_ffmpeg_path(adb) == REAL_FFMPEG.resolve()
    adb.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))
    assert ffmpeg_runtime.resolve_ffmpeg_path(adb) == REAL_FFMPEG.resolve()
    assert ffmpeg_runtime.resolve_ffmpeg_path(adb, explicit_path=str(REAL_FFMPEG)) == REAL_FFMPEG.resolve()


def test_validate_ffmpeg_executable_rejects_bad_paths(tmp_path: Path) -> None:
    with pytest.raises(DomainError) as e1:
        ffmpeg_runtime.validate_ffmpeg_executable(str(tmp_path / "missing.exe"))
    assert e1.value.code == "FFMPEG_PATH_INVALID"
    txt = tmp_path / "ffmpeg.txt"
    txt.write_text("x")
    with pytest.raises(DomainError):
        ffmpeg_runtime.validate_ffmpeg_executable(str(txt))
    with pytest.raises(DomainError):
        ffmpeg_runtime.validate_ffmpeg_executable(str(tmp_path))


def test_probe_ffmpeg_real_libx264_self_check_and_cpu_decision_and_no_temp_leak(env) -> None:
    _, _, svc, _, _ = env
    before_tmp = set(Path(tempfile.gettempdir()).glob("dvds_ffprobe_*"))
    rep = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=HardwareAccelerationSettings(video_encoder_mode="cpu"), use_cache=False)
    after_tmp = set(Path(tempfile.gettempdir()).glob("dvds_ffprobe_*"))
    assert after_tmp == before_tmp, "自检临时目录未清理干净"
    assert "ffmpeg" in rep.version_line.lower()
    lib = next(p for p in rep.probes if p.encoder == "libx264")
    assert lib.listed_in_ffmpeg is True and lib.one_frame_self_check_passed is True
    assert rep.selection.selected_encoder == "libx264" and rep.selection.used_fallback is False
    assert rep.selection.pixel_format == "yuv420p" and rep.selection.color_matrix == "bt709"
    assert rep.aac_listed is True


def test_probe_ffmpeg_auto_selection_invariant_and_nvenc_consistency(env) -> None:
    _, _, svc, _, _ = env
    rep = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=HardwareAccelerationSettings(video_encoder_mode="auto"), use_cache=False)
    sel = rep.selection.selected_encoder
    chosen_probe = next(p for p in rep.probes if p.encoder == sel)
    assert chosen_probe.one_frame_self_check_passed is True and chosen_probe.listed_in_ffmpeg is True
    for p in rep.probes:
        if p.one_frame_self_check_passed:
            assert p.listed_in_ffmpeg is True
        if not p.one_frame_self_check_passed and p.listed_in_ffmpeg:
            assert "失败" in p.note or "超时" in p.note
    nv = next(p for p in rep.probes if p.encoder == "h264_nvenc")
    if nv.listed_in_ffmpeg and not nv.one_frame_self_check_passed:
        assert sel != "h264_nvenc"


def test_probe_ffmpeg_preferred_unusable_falls_back_to_libx264_used_fallback_true(env) -> None:
    _, _, svc, _, _ = env
    rep = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=HardwareAccelerationSettings(video_encoder_mode="auto"), use_cache=False)
    nv = next(p for p in rep.probes if p.encoder == "h264_nvenc")
    if not nv.one_frame_self_check_passed:
        from app.services.encoder_policy import select_video_encoder
        hw = HardwareAccelerationSettings(video_encoder_mode="hardware", preferred_encoder="h264_nvenc")
        d = select_video_encoder(hw, rep.probes)
        assert d.selected_encoder == "libx264" and d.used_fallback is True
        rep_hw = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=hw, use_cache=False)
        assert rep_hw.selection.selected_encoder == "libx264" and rep_hw.selection.used_fallback is True


def test_probe_ffmpeg_cache_and_clear(env) -> None:
    _, _, svc, _, _ = env
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    hw = HardwareAccelerationSettings(video_encoder_mode="cpu")
    r1 = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=hw, use_cache=True)
    r2 = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=hw, use_cache=True)
    assert r1 is r2
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    r3 = ffmpeg_runtime.probe_ffmpeg(svc.app_db, explicit_path=str(REAL_FFMPEG), hw_settings=hw, use_cache=True)
    assert r3 is not r1


# ---------- D. 导出预检（只读零写业务库） ----------

def _counts_for_zero_write_check(svc) -> tuple[int, int]:
    _, db_path = svc.require_open_paths()
    with closing(sqlite3.connect(str(db_path))) as conn:
        sb_cnt = conn.execute("SELECT COUNT(*) FROM video_storyboards").fetchone()[0]
        job_cnt = conn.execute("SELECT COUNT(*) FROM export_jobs").fetchone()[0]
    return int(sb_cnt), int(job_cnt)


def test_preflight_empty_storyboard_blocked_and_zero_db_writes(env) -> None:
    _, _, svc, pid, tmp = env
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))
    before = _counts_for_zero_write_check(svc)
    opts = ExportOptions(output_dir=str(tmp / "out"), filename="test_empty", width=640, height=360, video_encoder_mode="cpu")
    rep = run_export_preflight(svc, opts)
    after = _counts_for_zero_write_check(svc)
    assert rep.can_export is False
    assert any(i.code == "EXPORT_STORYBOARD_EMPTY" for i in rep.issues if i.severity == "error")
    assert before == after == (0, 0)


def test_preflight_happy_path_with_real_font_cpu_encoder(env) -> None:
    client, _, svc, pid, tmp = env
    fid = _import_ttf(client, pid, tmp)
    sa = _make_scene(client, pid, "场景A", fid, with_text=True)
    sb = _make_scene(client, pid, "场景B")
    _save_timeline(client, pid, sa, 3_000_000)
    _save_timeline(client, pid, sb, 2_000_000)
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[
        StoryboardShot(scene_id=sa, duration_us=2_000_000),
        StoryboardShot(scene_id=sb, trim_start_us=0, duration_us=1_000_000, fade_in_us=100_000),
    ]))
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))
    before = _counts_for_zero_write_check(svc)
    opts = ExportOptions(output_dir=str(tmp / "render_out"), filename="成品.mp4", width=640, height=360, video_encoder_mode="cpu")
    rep = run_export_preflight(svc, opts)
    after = _counts_for_zero_write_check(svc)
    assert rep.can_export is True, [i.message for i in rep.issues if i.severity == "error"]
    assert before == after
    assert rep.total_duration_us == 3_000_000 and rep.total_frames == 90 and len(rep.shot_plans) == 2
    assert rep.encoder_summary.selected_encoder == "libx264" and rep.encoder_summary.used_fallback is False
    assert rep.estimated_video_bytes_uncompressed_per_frame == 640 * 360 * 4


def test_preflight_font_missing_blocks_without_silent_fallback(env) -> None:
    client, _, svc, pid, tmp = env
    fid = _import_ttf(client, pid, tmp)
    sa = _make_scene(client, pid, "字体场景", fid, with_text=True)
    _save_timeline(client, pid, sa, 3_000_000)
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sa, duration_us=2_000_000)]))
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))

    _, db_path = svc.require_open_paths()
    root = svc.require_open_paths()[0]
    with closing(open_connection(db_path)) as conn:
        rf = trs._resolve_font(conn, root, svc, fid, "project_imported", 400)
    assert rf.font_path is not None and rf.font_path.is_file()
    moved = rf.font_path.with_suffix(rf.font_path.suffix + ".bak_test")
    rf.font_path.rename(moved)
    try:
        opts = ExportOptions(output_dir=str(tmp / "out_missing_font"), filename="out_font", width=640, height=360, video_encoder_mode="cpu")
        rep = run_export_preflight(svc, opts)
        codes = {i.code for i in rep.issues if i.severity == "error"}
        assert "EXPORT_FONT_MISSING" in codes and rep.can_export is False
    finally:
        moved.rename(rf.font_path)


def test_preflight_unresolved_audio_anchor_blocks(env, tmp_path) -> None:
    client, _, svc, pid, tmp = env
    fid = _import_ttf(client, pid, tmp)
    sb2 = _make_scene(client, pid, "锚点场景2", fid, with_text=True)
    clip2 = _import_wav_and_save_audio(client, pid, sb2, tmp, start_us=0, dur_us=1_500_000)
    _save_audio_track(client, pid, sb2, [clip2])
    r_sc = client.get(f"/api/v1/projects/{pid}/scenes/{sb2}")
    assert r_sc.status_code == 200
    sc_body = r_sc.json()
    if "scene" in sc_body and isinstance(sc_body["scene"], dict):
        sc_body = sc_body["scene"]
    text_node_id = next(nd["node_id"] for nd in sc_body["nodes"] if nd["node_kind"] == "text")

    ev = {
        "id": _cid("evt"), "event_kind": "motion", "target_instance_id": text_node_id, "track_id": "trk_1", "channel": "position",
        "span": {"mode": "microsecond", "start_us": 0, "duration_us": 500_000},
        "anchor": {"anchor_mode": "audio_relative", "audio_clip_instance_id": clip2["clip_instance_id"], "offset_us": 0},
        "priority": 0, "allow_overlap": False, "easing": "linear",
        "params": {"kind": "transform", "target_x": 100.0, "target_y": 50.0},
    }
    rt = client.put(
        f"/api/v1/projects/{pid}/scenes/{sb2}/timeline",
        json={"base_revision": 0, "command_id": _cmd(), "duration_us": 3_000_000, "events": [ev]},
    )
    assert rt.status_code == 200, rt.text
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sb2, duration_us=2_000_000)]))
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))

    opts = ExportOptions(output_dir=str(tmp / "out_anchor"), filename="anchor_ok", width=640, height=360, video_encoder_mode="cpu")
    rep_ok = run_export_preflight(svc, opts)
    assert not any(i.code == "EXPORT_ANCHOR_UNRESOLVED" for i in rep_ok.issues)

    _, db_path = svc.require_open_paths()
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("DELETE FROM scene_audio_clips WHERE scene_id=? AND clip_instance_id=?", (sb2, clip2["clip_instance_id"]))
        conn.commit()
    rep_bad = run_export_preflight(svc, opts)
    assert rep_bad.can_export is False
    assert any(i.code == "EXPORT_ANCHOR_UNRESOLVED" for i in rep_bad.issues if i.severity == "error")


def test_preflight_forbidden_dirs_and_overwrite_protection_and_filename(env, tmp_path) -> None:
    client, _, svc, pid, tmp = env
    sa = _make_scene(client, pid, "场景A")
    _save_timeline(client, pid, sa, 3_000_000)
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sa, duration_us=2_000_000)]))
    svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))
    root = svc.require_open_paths()[0]

    r1 = run_export_preflight(svc, ExportOptions(output_dir=str(root / "assets"), filename="x", width=640, height=360, video_encoder_mode="cpu"), probe_capability=False)
    assert r1.can_export is False and any(i.code == "EXPORT_DIR_FORBIDDEN" for i in r1.issues)
    r2 = run_export_preflight(svc, ExportOptions(output_dir=str(Path(root.anchor)), filename="x", width=640, height=360, video_encoder_mode="cpu"), probe_capability=False)
    assert r2.can_export is False and any(i.code == "EXPORT_DIR_FORBIDDEN" for i in r2.issues)
    with pytest.raises(ValidationError):
        ExportOptions(output_dir=str(tmp), filename="../evil")
    with pytest.raises(ValidationError):
        ExportOptions(output_dir="relative/dir", filename="x")
    with pytest.raises(ValidationError):
        ExportOptions(output_dir=str(tmp), filename="odd.mp4", width=641, height=360)

    out_d = tmp / "out_overwrite"
    out_d.mkdir()
    (out_d / "dup.mp4").write_bytes(b"existing")
    r3 = run_export_preflight(svc, ExportOptions(output_dir=str(out_d), filename="dup", width=640, height=360, overwrite_existing=False, video_encoder_mode="cpu"), probe_capability=False)
    assert r3.can_export is False and any(i.code == "EXPORT_OUTPUT_EXISTS" for i in r3.issues)
    r4 = run_export_preflight(svc, ExportOptions(output_dir=str(out_d), filename="dup.mp4", width=640, height=360, overwrite_existing=True, video_encoder_mode="cpu"), probe_capability=False)
    assert not any(i.code == "EXPORT_OUTPUT_EXISTS" for i in r4.issues)


def test_preflight_scene_asset_file_missing_detected(env, tmp_path) -> None:
    from PIL import Image

    client, _, svc, pid, tmp = env
    png = tmp / "prop.png"
    Image.new("RGBA", (64, 64), (200, 40, 40, 255)).save(png)
    r = client.post(
        f"/api/v1/projects/{pid}/assets/import",
        files={"file": ("prop.png", png.read_bytes(), "image/png")},
    )
    assert r.status_code == 200, r.text
    aid = r.json()["asset"]["asset_id"]
    prop_node = {
        "node_id": _cid("sno"), "node_kind": "prop_image", "name": "道具图",
        "asset_id": aid, "asset_revision": 1, "base_expression": "normal",
        "geometry": {"base_width": 64.0, "base_height": 64.0},
        "transform": {"x": 100, "y": 100, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
        "layer": {"layer_order": 0, "visible": True}, "opacity": 1.0,
    }
    rc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "带图场景", "nodes": [prop_node], "command_id": _cmd()})
    assert rc.status_code == 200, rc.text
    sid = rc.json()["scene"]["id"]
    _save_timeline(client, pid, sid, 3_000_000)
    save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sid, duration_us=1_000_000)]))

    _, dbp = svc.require_open_paths()
    with closing(open_connection(dbp)) as conn:
        rel_row = conn.execute("SELECT relative_path FROM asset_revisions WHERE asset_id=? LIMIT 1", (aid,)).fetchone()
    rel = rel_row["relative_path"] if isinstance(rel_row, sqlite3.Row) else rel_row[0]
    fp = Path(svc.require_open_paths()[0]) / str(rel)
    moved = fp.with_suffix(fp.suffix + ".moved")
    fp.rename(moved)
    try:
        rep = run_export_preflight(svc, ExportOptions(output_dir=str(tmp / "out_amiss"), filename="amiss", width=640, height=360, video_encoder_mode="cpu"), probe_capability=False)
        assert any(i.code == "EXPORT_ASSET_FILE_MISSING" for i in rep.issues if i.severity == "error")
    finally:
        moved.rename(fp)


def test_preflight_mp3_decoder_missing_and_encoder_unavailable_blocked(monkeypatch) -> None:
    """D 项补强：含 MP3 源但当前 FFmpeg 缺 mp3 解码器、以及选定编码器 1 帧自检失败，预检均阻断且零写库。"""
    # 该测试使用独立环境以避免改动共享 fixture 内的设置
    ffmpeg_runtime.clear_ffmpeg_probe_cache()
    tmp = Path(tempfile.mkdtemp(prefix="dvds_preflight_mp3_"))
    try:
        cfg = AppConfig(dvds_home=str(tmp / "home"), enable_file_logging=False)
        app = create_app(config=cfg)
        with TestClient(app) as client:
            r = client.post("/api/v1/projects", json={"directory": str(tmp / "proj"), "name": "MP3预检测试"})
            assert r.status_code == 200, r.text
            pid = r.json()["project"]["id"]
            svc = app.state.project_service
            sa = _make_scene(client, pid, "MP3场景")
            _save_timeline(client, pid, sa, 2_000_000)
            sr = 48000
            wav_path = tmp / "src.wav"
            import math as _m, wave as _w
            buf = bytearray()
            for i in range(sr):
                buf.extend(int(10000 * _m.sin(2 * _m.pi * 330 * i / sr)).to_bytes(2, "little", signed=True))
            with _w.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(bytes(buf))
            mp3_path = tmp / "src.mp3"
            subprocess.run([str(REAL_FFMPEG), "-v", "error", "-y", "-i", str(wav_path), "-c:a", "libmp3lame", str(mp3_path)], check=True, timeout=30)
            r_imp = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": (mp3_path.name, mp3_path.read_bytes(), "audio/mpeg")})
            assert r_imp.status_code == 200, r_imp.text
            asset = r_imp.json()["asset"]
            clip = {
                "clip_instance_id": _cid("acl"), "asset_id": asset["asset_id"], "asset_revision": int(asset["current_revision"]),
                "track_lane": 0, "start_us": 0, "duration_us": 800_000, "source_offset_sample": 0,
                "sample_rate": sr, "sample_count": int(sr * 0.8), "volume": 1.0, "muted": False, "label": "MP3片段",
            }
            _save_audio_track(client, pid, sa, [clip])
            save_storyboard(svc, SaveStoryboardRequest(base_revision=0, command_id=_cmd(), shots=[StoryboardShot(scene_id=sa, duration_us=1_000_000)]))
            svc.app_db.save_ffmpeg_machine_config(FfmpegMachineConfig(ffmpeg_path=str(REAL_FFMPEG)))

            hw_cpu = HardwareAccelerationSettings(video_encoder_mode="cpu")
            base_cap = ffmpeg_runtime.probe_ffmpeg(svc.app_db, hw_settings=hw_cpu)
            out_dir = tmp / "out_mp3"

            cap_no_mp3 = base_cap.model_copy(update={"mp3_decoder_listed": False})
            monkeypatch.setattr(ffmpeg_runtime, "probe_ffmpeg", lambda *a, **k: cap_no_mp3)
            before = _counts_for_zero_write_check(svc)
            rep1 = run_export_preflight(svc, ExportOptions(output_dir=str(out_dir), filename="m1", width=640, height=360, include_audio=True, video_encoder_mode="cpu"), probe_capability=True)
            after = _counts_for_zero_write_check(svc)
            assert rep1.can_export is False and any(i.code == "EXPORT_MP3_DECODER_MISSING" for i in rep1.issues if i.severity == "error")
            assert before == after

            sel = base_cap.selection.selected_encoder
            bad_probes = [p.model_copy(update={"one_frame_self_check_passed": False}) if p.encoder == sel else p for p in base_cap.probes]
            cap_bad_enc = base_cap.model_copy(update={"probes": bad_probes, "mp3_decoder_listed": True})
            monkeypatch.setattr(ffmpeg_runtime, "probe_ffmpeg", lambda *a, **k: cap_bad_enc)
            rep2 = run_export_preflight(svc, ExportOptions(output_dir=str(out_dir), filename="m2", width=640, height=360, include_audio=False, video_encoder_mode="cpu"), probe_capability=True)
            assert rep2.can_export is False and any(i.code == "FFMPEG_UNAVAILABLE" for i in rep2.issues if i.severity == "error")
            assert before == _counts_for_zero_write_check(svc)
    finally:
        ffmpeg_runtime.clear_ffmpeg_probe_cache()
        shutil.rmtree(tmp, ignore_errors=True)


def test_v3_database_open_with_migration_confirm_auto_backups_and_upgrades_to_v7(monkeypatch, tmp_path: Path) -> None:
    """A 项补强：真实 v3 库经 HTTP 未确认 409、确认后自动 pre_migrate 备份并升级到 v7，业务场景与数据完整保留。"""
    import app.db.migrator as migrator_mod
    import app.services.project_service as ps_mod

    migs_v3 = tmp_path / "migs_v3_only"
    migs_v3.mkdir()
    for f in PROJECT_MIGRATIONS_DIR.glob("*.sql"):
        if int(f.name[:4]) <= 3:
            shutil.copy2(f, migs_v3 / f.name)
    proj_dir = tmp_path / "proj_v3"
    pid = None
    with monkeypatch.context() as mp:
        mp.setattr(ps_mod, "PROJECT_MIGRATIONS_DIR", migs_v3)
        mp.setattr(ps_mod, "LATEST_PROJECT_DB_VERSION", 3)
        mp.setattr(migrator_mod, "LATEST_PROJECT_DB_VERSION", 3)
        cfg3 = AppConfig(dvds_home=str(tmp_path / "home_v3_seed"), enable_file_logging=False)
        with TestClient(create_app(config=cfg3)) as c3:
            r = c3.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "V3旧项目", "description": "V3原始描述保留"})
            assert r.status_code == 200, r.text
            pid = r.json()["project"]["id"]
            c3.post("/api/v1/projects/close")

    with closing(sqlite3.connect(str(proj_dir / "project.sqlite3"))) as conn:
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 3

    cfg_now = AppConfig(dvds_home=str(tmp_path / "home_v3_now"), enable_file_logging=False)
    with TestClient(create_app(config=cfg_now)) as client:
        r_no = client.post("/api/v1/projects/open", json={"directory": str(proj_dir), "confirm_migration": False})
        assert r_no.status_code == 409 and r_no.json()["error"]["code"] == "PROJECT_MIGRATION_REQUIRED"
        r_yes = client.post("/api/v1/projects/open", json={"directory": str(proj_dir), "confirm_migration": True})
        assert r_yes.status_code == 200, r_yes.text
        body = r_yes.json()
        assert body["db_schema_version"] == 7 and body.get("migrated_from_db_version") == 3
        assert body["project"]["name"] == "V3旧项目" and body["project"]["description"] == "V3原始描述保留"
        assert client.get(f"/api/v1/projects/{pid}/scenes").status_code == 200
        sb = client.get(f"/api/v1/projects/{pid}/storyboard")
        assert sb.status_code == 200
        backups = client.get("/api/v1/projects/backups").json()["backups"]
        assert any(b.get("kind") == "pre_migrate" for b in backups)
        client.post("/api/v1/projects/close")


# ---------- E. 纯内核 AST 边界审计 ----------

def test_storyboard_pure_functions_ast_no_subprocess_or_network() -> None:
    p = Path(sbs.__file__)
    tree = ast.parse(p.read_text(encoding="utf-8"))
    forbidden = {"subprocess", "urllib", "socket", "http", "httpx", "requests"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] not in forbidden
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                assert node.module.split(".")[0] not in forbidden
