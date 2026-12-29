"""阶段 5-T2：音频素材导入/元数据/版本替换/Range 流、音频轨 CRUD/乐观锁/幂等、真实 DB 音频锚点与快照/引用保护 API 验收。"""
from __future__ import annotations

import ast
import io
import json
import math
import os
import sqlite3
import struct
import uuid
import wave
from contextlib import closing
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import AppConfig
from app.core.subtitle_eval import resolve_cue_bounds_us
from app.core.timeline_eval import resolve_event_bounds_us
from app.db.connection import DB_FILENAME, open_connection
from app.main import create_app
from app.schemas.audio import AudioTrackSnapshotFile
from app.schemas.base import new_id
from app.schemas.time import AudioAnchor, FrameSpan
from test_stage4_api import _cue, _import_ttf_http, _synth_ttf, _text_node
from test_stage5_t1_core import _make_mp3_cbr


def _cmd() -> str:
    return "cmd_" + uuid.uuid4().hex[:24]


def _wav(sr: int, ch: int, width: int, dur_s: float, mode: str = "sine") -> bytes:
    n = int(sr * dur_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(width)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            val = math.sin(2 * math.pi * 440.0 * i / sr) if mode == "sine" else 0.0
            if width == 1:
                amp = 0.85 if mode == "sine" else 0.0
                v8 = int(round(128 + 127 * amp * math.sin(2 * math.pi * 440.0 * i / sr))) if mode == "sine" else 0x80
                for _ in range(ch):
                    frames.append(v8)
            elif width == 2:
                v = int(val * 32767 * (0.85 if mode == "sine" else 1.0)) if mode == "sine" else 0
                for _ in range(ch):
                    frames.extend(struct.pack("<h", v))
            else:
                v = int(val * 8388607 * (0.85 if mode == "sine" else 1.0)) if mode == "sine" else 0
                for _ in range(ch):
                    frames.extend(v.to_bytes(3, "little", signed=True))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig(dvds_home=str(tmp_path / "isolated_home"), enable_file_logging=False)
    with TestClient(create_app(config=cfg)) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj"), "name": "阶段5-T2测试"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        proj_dir = Path(r.json()["project"]["directory"]) if "directory" in r.json()["project"] else (tmp_path / "proj")
        yield client, pid, tmp_path / "proj", tmp_path


def _import_audio(client: TestClient, pid: str, name: str, raw: bytes, tags: str = ""):
    data = {"tags": tags} if tags else {}
    return client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": (name, raw, "application/octet-stream")}, data=data)


def _err_details(resp_json: dict) -> dict:
    out = {}
    for item in resp_json["error"].get("details", []):
        v = item["value"]
        try:
            out[item["key"]] = ast.literal_eval(v)
        except Exception:
            out[item["key"]] = v
    return out


def _db_rows(proj_dir: Path, sql: str, params: tuple = ()) -> list[tuple]:
    with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]


def _audio_track(client: TestClient, pid: str, sid: str) -> dict:
    r = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track")
    assert r.status_code == 200, r.text
    return r.json()


def _save_audio(client: TestClient, pid: str, sid: str, base_rev: int, clips: list[dict], **extra):
    return client.put(
        f"/api/v1/projects/{pid}/scenes/{sid}/audio-track",
        json={"base_revision": base_rev, "command_id": extra.pop("command_id", _cmd()), "clips": clips, **extra},
    )


def _clip_in(aid: str, *, cid: str | None = None, rev: int = 1, lane: int = 0, start_us: int = 0, sr: int = 48000, count: int = 24000, offset: int = 0, label: str = "片段") -> dict:
    return {
        "clip_instance_id": cid, "asset_id": aid, "asset_revision": rev, "track_lane": lane,
        "start_us": start_us, "source_offset_sample": offset, "sample_rate": sr,
        "sample_count": count, "volume": 1.0, "muted": False, "label": label,
    }


def _make_simple_scene(client: TestClient, pid: str, tmp: Path) -> tuple[str, str, str]:
    f = _import_ttf_http(client, pid, _synth_ttf(tmp / f"f_{uuid.uuid4().hex[:8]}.ttf"))
    fid = f["font_id"]
    nid = new_id("node")
    node = _text_node(nid, fid, "Hello A")
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "测试场景", "nodes": [node.model_dump(mode="json")], "command_id": _cmd()})
    assert sc.status_code == 200, sc.text
    sid = sc.json()["scene"]["id"]
    return sid, nid, fid


# ---------- B. 音频素材导入 / 元数据 / 版本 / 完整性 ----------


def test_b1_import_wav_variants_and_mp3_and_db_rows_and_files(env) -> None:
    client, pid, proj_dir, _ = env
    wav16 = _wav(48000, 2, 2, 1.5)
    wav8 = _wav(44100, 1, 1, 0.5)
    wav24 = _wav(44100, 1, 3, 0.5)
    mp3 = _make_mp3_cbr(frames_count=75, bitrate_kbps=128, sr=48000, mode=0, with_id3=True, with_id3v1=True)

    r1 = _import_audio(client, pid, "语音48k.wav", wav16, "voice")
    r2 = _import_audio(client, pid, "小8bit.wav", wav8)
    r3 = _import_audio(client, pid, "24bit.wav", wav24)
    r4 = _import_audio(client, pid, "测试音频.mp3", mp3)
    for r in (r1, r2, r3, r4):
        assert r.status_code == 200, r.text
        assert r.json()["asset"]["asset_type"] == "audio"
        assert not r.json()["deduplicated"]
    a1 = r1.json()["asset"]
    assert a1["mime_type"] == "audio/wav" and a1["duration_us"] == 1_500_000 and a1["sample_rate"] == 48000 and a1["channels"] == 2
    assert r4.json()["asset"]["mime_type"] == "audio/mpeg"

    files = list((proj_dir / "assets" / "audio").glob("*"))
    assert len(files) == 4
    import hashlib
    for item in (r1, r2, r3, r4):
        aid = item.json()["asset"]["asset_id"]
        row = _db_rows(proj_dir, "SELECT asset_type, mime_type, sha256 FROM assets WHERE asset_id=?", (aid,))[0]
        ver = _db_rows(proj_dir, "SELECT duration_us, sample_rate, channels, sha256, relative_path FROM asset_revisions WHERE asset_id=? AND asset_revision=1", (aid,))[0]
        assert row[0] == "audio"
        fpath = proj_dir / ver[4]
        assert fpath.is_file() and fpath.relative_to(proj_dir).as_posix().startswith("assets/audio/")
        assert hashlib.sha256(fpath.read_bytes()).hexdigest() == ver[3] == row[2] == item.json()["asset"]["sha256"]
    assert _db_rows(proj_dir, "SELECT duration_us, sample_rate, channels FROM asset_revisions WHERE asset_id=?", (a1["asset_id"],)) == [(1_500_000, 48000, 2)]

    lst = client.get(f"/api/v1/projects/{pid}/assets", params={"asset_type": "audio"}).json()
    assert lst["total"] == 4 and all(x["asset_type"] == "audio" and x["duration_us"] and x["sample_rate"] and x["channels"] for x in lst["items"])

    dup = _import_audio(client, pid, "另一个名字.wav", wav16)
    assert dup.status_code == 200 and dup.json()["deduplicated"] is True and dup.json()["asset"]["asset_id"] == a1["asset_id"]


def test_b2_waveform_peaks_exact_fraction_and_mp3_browser_decode(env) -> None:
    client, pid, _, _ = env
    wav_sine = _import_audio(client, pid, "sine.wav", _wav(48000, 2, 2, 1.5, "sine")).json()["asset"]["asset_id"]
    wav_sil = _import_audio(client, pid, "silence.wav", _wav(44100, 1, 2, 0.5, "silence")).json()["asset"]["asset_id"]
    mp3_id = _import_audio(client, pid, "m.mp3", _make_mp3_cbr(50, 128, 44100)).json()["asset"]["asset_id"]

    m1 = client.get(f"/api/v1/projects/{pid}/assets/{wav_sine}/audio-meta").json()
    m2 = client.get(f"/api/v1/projects/{pid}/assets/{wav_sine}/audio-meta").json()
    assert m1 == m2
    assert m1["waveform_source"] == "backend_pcm" and len(m1["waveform_peaks"]) == 128 and max(m1["waveform_peaks"]) > 0.5
    m64 = client.get(f"/api/v1/projects/{pid}/assets/{wav_sine}/audio-meta", params={"waveform_buckets": 64}).json()
    assert len(m64["waveform_peaks"]) == 64
    sil = client.get(f"/api/v1/projects/{pid}/assets/{wav_sil}/audio-meta").json()
    assert all(p == 0.0 for p in sil["waveform_peaks"]) and sil["waveform_source"] == "backend_pcm"
    for m in (m1, sil):
        assert Fraction(m["duration_num"], m["duration_den"]) == Fraction(m["total_samples"] * 1_000_000, m["sample_rate"])

    mm = client.get(f"/api/v1/projects/{pid}/assets/{mp3_id}/audio-meta").json()
    assert mm["format"] == "mp3" and mm["waveform_peaks"] is None and mm["waveform_source"] == "browser_decode"
    assert mm["sample_rate"] == 44100 and mm["channels"] == 2 and Fraction(mm["duration_num"], mm["duration_den"]) == Fraction(mm["total_samples"] * 1_000_000, mm["sample_rate"])


def test_b3_invalid_audio_rejected_zero_db_zero_files_and_image_endpoint_rejects_audio(env) -> None:
    client, pid, proj_dir, _ = env
    wav_ok = _wav(48000, 1, 2, 0.1)
    mp3_ok = _make_mp3_cbr(20, 128, 44100)
    bad_cases = [
        ("bad.ogg", b"OggS" + b"\x00" * 100),
        ("bad.flac", b"fLaC" + b"\x00" * 100),
        ("wrongext.wav", mp3_ok),
        ("text.mp3", b"this is plain text not an mp3 stream at all" * 10),
        ("trunc.wav", wav_ok[:60]),
        ("empty.wav", b""),
        ("free.mp3", bytes([0xFF, 0xFB, 0x00, 0xC0]) + b"\x00" * 400),
    ]
    for name, data in bad_cases:
        before_assets = _db_rows(proj_dir, "SELECT COUNT(*) FROM assets WHERE asset_type='audio'")[0][0]
        before_files = set((proj_dir / "assets" / "audio").glob("*")) if (proj_dir / "assets" / "audio").exists() else set()
        r = _import_audio(client, pid, name, data)
        assert 400 <= r.status_code < 500, f"{name} -> {r.status_code} {r.text}"
        after_assets = _db_rows(proj_dir, "SELECT COUNT(*) FROM assets WHERE asset_type='audio'")[0][0]
        after_files = set((proj_dir / "assets" / "audio").glob("*")) if (proj_dir / "assets" / "audio").exists() else set()
        assert before_assets == after_assets and before_files == after_files, name
        assert r.json()["error"]["code"] != "INTERNAL_ERROR"
        if not name.startswith(".."):
            assert not list((proj_dir / "cache" / ".incoming").glob("*.tmp"))
        else:
            assert not (proj_dir.parent / "evil.wav").exists()

    r_img = client.post(f"/api/v1/projects/{pid}/assets/import", files={"file": ("audio.wav", wav_ok, "audio/wav")})
    assert r_img.status_code == 422 and r_img.json()["error"]["code"] == "IMAGE_EXTENSION_UNSUPPORTED"
    assert _db_rows(proj_dir, "SELECT COUNT(*) FROM assets")[0][0] == 0

    # ../evil.wav 文件名按 basename 清洗，落盘限定在 assets/audio/ 沙箱内，绝不越界写盘
    clean = _import_audio(client, pid, "../evil.wav", wav_ok)
    assert clean.status_code == 200 and clean.json()["asset"]["original_filename"] == "evil.wav"
    assert not (proj_dir.parent / "evil.wav").exists()
    rel_clean = client.get(f"/api/v1/projects/{pid}/assets/{clean.json()['asset']['asset_id']}").json()["relative_path"]
    assert rel_clean.startswith("assets/audio/") and (proj_dir / rel_clean).is_file()


def test_b4_replace_audio_version_pins_old_revision_and_patch_meta_keeps_binary(env) -> None:
    client, pid, proj_dir, _ = env
    wav_a = _wav(48000, 1, 2, 1.5)
    wav_b = _wav(44100, 2, 2, 0.75)
    aid = _import_audio(client, pid, "v1.wav", wav_a).json()["asset"]["asset_id"]
    sid, _, _ = _make_simple_scene(client, pid, proj_dir.parent)
    r0 = _save_audio(client, pid, sid, 0, [_clip_in(aid, lane=0, start_us=0, sr=48000, count=24000, label="旧版本片段")])
    assert r0.status_code == 200

    rep = client.post(
        f"/api/v1/projects/{pid}/assets/{aid}/replace",
        files={"file": ("v2.wav", wav_b, "audio/wav")},
        data={"expected_asset_revision": "1"},
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["new_revision"] == 2 and rep.json()["asset"]["current_revision"] == 2
    m1 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/audio-meta", params={"asset_revision": 1}).json()
    m2 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/audio-meta").json()
    assert m1["asset_revision"] == 1 and m1["sample_rate"] == 48000 and m1["duration_us"] == 1_500_000
    assert m2["asset_revision"] == 2 and m2["sample_rate"] == 44100 and m2["duration_us"] == 750_000 and m2["channels"] == 2

    # 旧片段仍钉住 asset_revision=1 且音频轨 revision 未被版本替换改变
    trk = _audio_track(client, pid, sid)
    assert trk["revision"] == 1 and trk["clips"][0]["asset_revision"] == 1
    c1 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content", params={"asset_revision": 1})
    c2 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content")
    assert c1.content == wav_a and c1.headers["content-type"].startswith("audio/wav")
    assert c2.content == wav_b and c2.headers["content-type"].startswith("audio/wav")

    # B.7 PATCH 元数据不动二进制
    sha_before = client.get(f"/api/v1/projects/{pid}/assets/{aid}").json()["sha256"]
    pr = client.patch(f"/api/v1/projects/{pid}/assets/{aid}", json={"name": "改名字音频", "tags": ["v2", "配音"], "contains_text": None})
    assert pr.status_code == 200 and pr.json()["name"] == "改名字音频" and pr.json()["sha256"] == sha_before
    assert client.get(f"/api/v1/projects/{pid}/assets/{aid}/content").content == wav_b


def test_b6_metadata_cache_does_not_skip_integrity_sha_check(env) -> None:
    client, pid, proj_dir, _ = env
    raw = _wav(48000, 2, 2, 0.5)
    aid = _import_audio(client, pid, "cache.wav", raw).json()["asset"]["asset_id"]
    first = client.get(f"/api/v1/projects/{pid}/assets/{aid}/audio-meta")
    second = client.get(f"/api/v1/projects/{pid}/assets/{aid}/audio-meta")
    assert first.json() == second.json()

    rel = client.get(f"/api/v1/projects/{pid}/assets/{aid}").json()["relative_path"]
    target = proj_dir / rel
    orig = target.read_bytes()
    try:
        tampered = bytearray(orig)
        tampered[-20] ^= 0xFF
        target.write_bytes(bytes(tampered))
        rep = client.get(f"/api/v1/projects/{pid}/assets/integrity", params={"asset_id": aid}).json()
        assert rep["issue_count"] == 1 and rep["issues"][0]["issue_kind"] == "sha256_mismatch"
    finally:
        target.write_bytes(orig)
    rep_ok = client.get(f"/api/v1/projects/{pid}/assets/integrity", params={"asset_id": aid}).json()
    assert rep_ok["issue_count"] == 0


# ---------- C. 内容流 / ETag / Range ----------


def test_c1_c2_c3_content_etag_304_range_206_416_and_pinned_versions(env) -> None:
    client, pid, _, _ = env
    wav = _wav(48000, 2, 2, 1.5)
    mp3 = _make_mp3_cbr(40, 128, 44100)
    aid_w = _import_audio(client, pid, "w.wav", wav).json()["asset"]["asset_id"]
    aid_m = _import_audio(client, pid, "m.mp3", mp3).json()["asset"]["asset_id"]

    r_full = client.get(f"/api/v1/projects/{pid}/assets/{aid_w}/content")
    assert r_full.status_code == 200 and r_full.headers["content-type"].startswith("audio/wav") and r_full.content == wav
    etag = r_full.headers["etag"]
    sha = client.get(f"/api/v1/projects/{pid}/assets/{aid_w}").json()["sha256"]
    assert etag.strip('"') == sha
    assert client.get(f"/api/v1/projects/{pid}/assets/{aid_w}/content", headers={"If-None-Match": etag}).status_code == 304
    assert client.get(f"/api/v1/projects/{pid}/assets/{aid_w}/content", headers={"If-None-Match": f"W/{etag}"}).status_code == 304

    r_range = client.get(f"/api/v1/projects/{pid}/assets/{aid_w}/content", headers={"Range": "bytes=0-99"})
    assert r_range.status_code == 206 and r_range.headers["content-range"] == f"bytes 0-99/{len(wav)}"
    assert int(r_range.headers["content-length"]) == 100 and r_range.content == wav[:100]

    r_416 = client.get(f"/api/v1/projects/{pid}/assets/{aid_w}/content", headers={"Range": f"bytes={len(wav) + 10}-"})
    assert r_416.status_code == 416

    r_mp3 = client.get(f"/api/v1/projects/{pid}/assets/{aid_m}/content", headers={"Range": "bytes=10-109"})
    assert r_mp3.status_code == 206 and r_mp3.headers["content-type"].startswith("audio/mpeg") and r_mp3.content == mp3[10:110]


# ---------- D. 音频轨 CRUD / 校验 / 乐观锁 / 幂等 ----------


def test_d1_d7_audio_track_revision_isolation_refs_and_integer_fields(env) -> None:
    client, pid, proj_dir, _ = env
    a1 = _import_audio(client, pid, "a1.wav", _wav(48000, 1, 2, 1.5)).json()["asset"]["asset_id"]
    a2 = _import_audio(client, pid, "a2.wav", _wav(48000, 1, 2, 1.5)).json()["asset"]["asset_id"]
    sid, _, _ = _make_simple_scene(client, pid, proj_dir.parent)
    scene_rev0 = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()["revision"]
    tl_rev0 = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"]

    clips = [
        _clip_in(a1, lane=0, start_us=0, count=24000, label="L0-1"),
        _clip_in(a2, lane=1, start_us=100_000, count=48000, label="L1-1"),
    ]
    r = _save_audio(client, pid, sid, 0, clips)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["committed"] and j["snapshot_synced"] and j["revision"] == 1
    trk = j["track"]
    assert trk["duration_hint_us"] == 100_000 + 1_000_000
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()["revision"] == scene_rev0
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"] == tl_rev0

    refs = _db_rows(proj_dir, "SELECT source_type, ref_role, target_asset_id FROM asset_references WHERE source_type='timeline_audio'")
    assert len(refs) == 2 and all(x[0] == "timeline_audio" and x[1] == "audio_clip" for x in refs)

    # 所有 *_us / sample_* 字段均为 int（非 bool）
    def check_ints(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k.endswith("_us") or k.startswith("sample_"):
                    assert isinstance(v, int) and not isinstance(v, bool), f"{k}={v!r}"
                else:
                    check_ints(v)
        elif isinstance(obj, list):
            for x in obj:
                check_ints(x)
    check_ints(trk)

    r_empty = _save_audio(client, pid, sid, 1, [])
    assert r_empty.status_code == 200 and r_empty.json()["track"]["duration_hint_us"] == 0 and r_empty.json()["revision"] == 2
    assert _db_rows(proj_dir, "SELECT COUNT(*) FROM asset_references WHERE source_type='timeline_audio'")[0][0] == 0


def test_d2_d3_d4_d5_audio_validation_overlap_lanes_optimistic_idempotency(env) -> None:
    client, pid, _, tmp = env
    aid = _import_audio(client, pid, "a.wav", _wav(48000, 1, 2, 1.5)).json()["asset"]["asset_id"]
    sid, _, _ = _make_simple_scene(client, pid, tmp)

    # D.2 伪造 duration_us 被服务端按采样事实重算；越界 422
    forged = _clip_in(aid, start_us=0, count=48000) | {"duration_us": 12345}
    r = _save_audio(client, pid, sid, 0, [forged])
    assert r.status_code == 200 and r.json()["track"]["clips"][0]["duration_us"] == 1_000_000

    out_of_range = _clip_in(aid, start_us=0, count=48000, offset=50_000)  # 50000+48000 > 72000
    cmd_id = _cmd()
    r_bad = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track", json={"base_revision": 1, "command_id": cmd_id, "clips": [out_of_range]})
    assert r_bad.status_code == 422 and r_bad.json()["error"]["code"] == "AUDIO_CLIP_RANGE_INVALID"
    assert _audio_track(client, pid, sid)["revision"] == 1
    # 失败不消耗 command_id
    r_reuse = _save_audio(client, pid, sid, 1, [_clip_in(aid, start_us=0, count=24000)], command_id=cmd_id)
    assert r_reuse.status_code == 200 and r_reuse.json()["revision"] == 2

    # D.3 同 lane 重叠 409，跨 lane 允许
    ov = [_clip_in(aid, start_us=0, count=48000), _clip_in(aid, start_us=500_000, count=48000)]
    r_ov = _save_audio(client, pid, sid, 2, ov)
    assert r_ov.status_code == 409 and r_ov.json()["error"]["code"] == "AUDIO_CLIP_OVERLAP_CONFLICT"
    assert _audio_track(client, pid, sid)["revision"] == 2

    ov_cross = [_clip_in(aid, lane=0, start_us=0, count=48000), _clip_in(aid, lane=2, start_us=500_000, count=48000)]
    assert _save_audio(client, pid, sid, 2, ov_cross).status_code == 200

    # lane 越界 422、采样率不匹配 422
    for lane in (-1, 16):
        assert _save_audio(client, pid, sid, 3, [_clip_in(aid, lane=lane)]).status_code == 422
    assert _save_audio(client, pid, sid, 3, [_clip_in(aid, sr=44100)]).status_code == 422
    assert _audio_track(client, pid, sid)["revision"] == 3

    # D.4 乐观锁 409 + 幂等重放
    r_lock = _save_audio(client, pid, sid, 0, [_clip_in(aid, start_us=2_000_000, count=24000)])
    assert r_lock.status_code == 409 and r_lock.json()["error"]["code"] == "REVISION_CONFLICT"
    assert "3" in str(_err_details(r_lock.json()))

    body_clips = [_clip_in(aid, start_us=3_000_000, count=24000)]
    cid1 = _cmd()
    p1 = _save_audio(client, pid, sid, 3, body_clips, command_id=cid1)
    p2 = _save_audio(client, pid, sid, 3, body_clips, command_id=cid1)
    assert p1.status_code == 200 and p2.status_code == 200
    assert p1.json()["revision"] == 4 and p2.json()["revision"] == 4 and p2.json()["idempotent_replay"] is True
    assert len(_audio_track(client, pid, sid)["clips"]) == 1

    p_conflict = _save_audio(client, pid, sid, 3, [_clip_in(aid, start_us=4_000_000, count=24000)], command_id=cid1)
    assert p_conflict.status_code == 409 and p_conflict.json()["error"]["code"] == "COMMAND_CONFLICT"


# ---------- E. 真实 DB 音频锚点与时间轴/字幕解析 ----------


def test_e1_e2_e3_audio_relative_timeline_resolve_follow_and_overlap(env) -> None:
    client, pid, _, tmp = env
    aid = _import_audio(client, pid, "a.wav", _wav(48000, 1, 2, 3.0)).json()["asset"]["asset_id"]
    sid, nid, _ = _make_simple_scene(client, pid, tmp)
    clip_id = new_id("acl")
    r = _save_audio(client, pid, sid, 0, [_clip_in(aid, cid=clip_id, start_us=1_000_000, count=96000)])
    assert r.status_code == 200

    # E.2 未解析/负起点 409 零写入
    ev_missing = _tl_motion(nid, "nonexist_clip", 0, -100_000, 100_000)
    r_miss = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 5_000_000, "events": [ev_missing]})
    assert r_miss.status_code == 409 and r_miss.json()["error"]["code"] == "AUDIO_ANCHOR_UNRESOLVED"
    ev_neg = _tl_motion(nid, clip_id, 0, -2_000_000, 100_000)
    r_neg = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 5_000_000, "events": [ev_neg]})
    assert r_neg.status_code == 409 and r_neg.json()["error"]["code"] == "AUDIO_ANCHOR_UNRESOLVED"
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"] == 0

    # E.1 不传请求级 map 保存：公式 start = clip.start_us + offset_us，忽略 span.start_us
    ev_ok = _tl_motion(nid, clip_id, 50_000, -30_000, 100_000)
    r_ok = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 5_000_000, "events": [ev_ok]})
    assert r_ok.status_code == 200, r_ok.text
    ev_obj = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["events"][0]
    from pydantic import TypeAdapter
    from app.schemas.timeline import TimelineEventEntity
    ev_model = TypeAdapter(TimelineEventEntity).validate_python(ev_obj)
    s, e = resolve_event_bounds_us(ev_model, 30, 1, {clip_id: 1_000_000})
    assert (s, e) == (Fraction(970_000), Fraction(1_070_000))

    # E.3 硬重叠按解析后区间检测：第二事件落在 [1_050_000, 1_120_000) 与 [970_000, 1_070_000) 重叠
    ev_ov = _tl_motion(nid, clip_id, 50_000, 50_000, 70_000)
    r_ov = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 1, "command_id": _cmd(), "duration_us": 5_000_000, "events": [ev_ok, ev_ov]})
    assert r_ov.status_code == 409 and r_ov.json()["error"]["code"] == "TIMELINE_OVERLAP_CONFLICT"

    # E.3 preview-ir 激活随音频片段移动自动跟随
    def world_x_at(t: int) -> float:
        ir = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir", params={"time_us": t}).json()
        return next(n for n in ir["nodes"] if n["id"] == nid)["world_matrix"]["e"]

    base_x = world_x_at(100_000)
    assert world_x_at(970_000 - 1) == base_x
    assert world_x_at(970_000 + 50_000) != base_x  # 原锚点窗口内动画生效

    trk_rev = _audio_track(client, pid, sid)["revision"]
    moved = _save_audio(client, pid, sid, trk_rev, [_clip_in(aid, cid=clip_id, start_us=3_000_000, count=96000)])
    assert moved.status_code == 200
    # 新窗口 [2_970_000, 3_070_000)：原时刻已不在新窗口（前置 ended 保持语义使原窗口末态仍成立，故断言新窗口中点与纯内核一致）
    assert world_x_at(2_970_000 - 1) == base_x and world_x_at(1_020_000) == base_x
    assert world_x_at(3_020_000) != base_x
    assert resolve_event_bounds_us(ev_model, 30, 1, {clip_id: 3_000_000}) == (Fraction(2_970_000), Fraction(3_070_000))


def _tl_motion(nid: str, clip_id: str, span_start_us: int, offset_us: int, dur_us: int, eid: str | None = None) -> dict:
    return {
        "id": eid or new_id("evt"), "target_instance_id": nid, "track_id": "trk_pos", "channel": "position",
        "span": {"mode": "microsecond", "start_us": span_start_us, "duration_us": dur_us},
        "anchor": {"anchor_mode": "audio_relative", "audio_clip_instance_id": clip_id, "offset_us": offset_us},
        "priority": 0, "allow_overlap": False, "easing": "linear", "event_kind": "motion",
        "params": {"kind": "transform", "target_x": 500.0},
    }


def test_e4_subtitle_audio_relative_cross_session_reopen_and_preview_preflight(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home_e4"), enable_file_logging=False)
    proj_dir = tmp_path / "proj_e4"
    with TestClient(create_app(config=cfg)) as client:
        pid = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "E4跨会话"}).json()["project"]["id"]
        aid = _import_audio(client, pid, "voice.wav", _wav(48000, 1, 2, 2.0)).json()["asset"]["asset_id"]
        sid, nid, _ = _make_simple_scene(client, pid, tmp_path)
        clip_id = new_id("acl")
        assert _save_audio(client, pid, sid, 0, [_clip_in(aid, cid=clip_id, start_us=2_000_000, count=96000)]).status_code == 200
        cue = _cue(sid, nid, "Hello A", 0, 250_000, anchor_mode="audio_relative", clip_id=clip_id, offset_us=120_000)
        rs = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles", json={"base_revision": 0, "command_id": _cmd(), "cues": [cue]})
        assert rs.status_code == 200, rs.text

        assert client.post("/api/v1/projects/close").status_code == 200
        ro = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
        assert ro.status_code == 200, ro.text

        # 不传请求级 audio_anchor_starts_us：预检 ready=true 且预览按时激活
        pf = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/text-preflight", json={}).json()
        assert pf["ready"] is True and pf["unresolved_audio_anchor_cues"] == []

        def active(t: int) -> bool:
            ir = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir", params={"time_us": t}).json()
            return next(n for n in ir["nodes"] if n["id"] == nid)["text"]["subtitle_active"]

        # 预期区间 [2_120_000, 2_370_000)
        assert not active(2_119_999) and active(2_120_000) and active(2_369_999) and not active(2_370_000)


def test_e5_e6_remove_referenced_clip_reject_and_unanchor_exact_states(env) -> None:
    client, pid, proj_dir, tmp = env
    aid = _import_audio(client, pid, "voice.wav", _wav(48000, 1, 2, 3.0)).json()["asset"]["asset_id"]
    f = _import_ttf_http(client, pid, _synth_ttf(tmp / "font2.ttf"))
    fid = f["font_id"]
    n1, n2 = new_id("node"), new_id("node")
    nodes = [_text_node(n1, fid, "Hello A"), _text_node(n2, fid, "Hello B")]
    nodes[1].transform.x = 300.0
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "sc", "nodes": [n.model_dump(mode="json") for n in nodes], "command_id": _cmd()}).json()
    sid = sc["scene"]["id"]

    clip_id = new_id("acl")
    assert _save_audio(client, pid, sid, 0, [_clip_in(aid, cid=clip_id, start_us=2_000_000, count=96000)]).status_code == 200
    cues = [
        _cue(sid, n1, "Hello A", 0, 300_000, anchor_mode="audio_relative", clip_id=clip_id, offset_us=200_000),
        _cue(sid, n2, "Hello B", 0, 200_000, anchor_mode="audio_relative", clip_id=clip_id, offset_us=500_000),
    ]
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles", json={"base_revision": 0, "command_id": _cmd(), "cues": cues}).status_code == 200
    tl_ev = [_tl_motion(n1, clip_id, 10_000, 100_000, 400_000)]
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 5_000_000, "events": tl_ev}).status_code == 200

    a_rev = _audio_track(client, pid, sid)["revision"]
    s_rev = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles").json()["revision"]
    t_rev = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"]
    scene_rev = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()["revision"]

    # E.5 reject：三轨与场景 revision 均不变，details 列出引用 ID
    rj = _save_audio(client, pid, sid, a_rev, [], on_remove_anchor="reject")
    assert rj.status_code == 409 and rj.json()["error"]["code"] == "AUDIO_CLIP_IN_USE"
    det = _err_details(rj.json())
    assert clip_id in det["removed_clip_ids"] and len(det["subtitle_cue_ids"]) == 2 and len(det["timeline_event_ids"]) == 1
    assert _audio_track(client, pid, sid)["revision"] == a_rev
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles").json()["revision"] == s_rev
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"] == t_rev
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()["revision"] == scene_rev
    assert len(_audio_track(client, pid, sid)["clips"]) == 1

    sample_ts = [
        2_099_999, 2_100_000, 2_199_999, 2_200_000, 2_249_999, 2_250_000, 2_399_999, 2_400_000,
        2_499_999, 2_500_000, 2_699_999, 2_700_000, 2_800_000, 2_800_001, 1_000_000, 4_000_000,
    ] + [2_100_000 + k * 37_913 for k in range(40)]

    def snapshot_states() -> list[tuple]:
        out = []
        for t in sample_ts:
            ir = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir", params={"time_us": t}).json()
            by_id = {n["id"]: n for n in ir["nodes"]}
            out.append((
                t,
                by_id[n1]["text"]["subtitle_active"], by_id[n1]["text"]["content"],
                by_id[n2]["text"]["subtitle_active"], by_id[n2]["text"]["content"],
                tuple(by_id[n1]["world_matrix"].items()),
            ))
        return out

    before = snapshot_states()

    # E.6 unanchor_to_absolute：解锚删除后多时刻激活与求值完全一致
    un = _save_audio(client, pid, sid, a_rev, [], on_remove_anchor="unanchor_to_absolute")
    assert un.status_code == 200 and un.json()["revision"] == a_rev + 1 and un.json()["snapshot_synced"] is True
    assert _audio_track(client, pid, sid)["clips"] == []
    assert _db_rows(proj_dir, "SELECT COUNT(*) FROM asset_references WHERE source_type='timeline_audio' AND source_id=?", (clip_id,))[0][0] == 0
    for c in client.get(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles").json()["cues"]:
        assert c["anchor"]["anchor_mode"] == "absolute" and c["anchor"]["audio_clip_instance_id"] is None
    after = snapshot_states()
    assert after == before


def test_e7_ntsc_frame_span_audio_relative_exact_fraction_no_drift() -> None:
    # 30000/1001 下，audio_relative 帧跨度时长保留精确分数微秒，连续 10000 帧无累计浮点误差
    ev = {
        "id": new_id("evt"), "event_kind": "motion", "target_instance_id": new_id("node"), "track_id": "t",
        "channel": "position", "span": {"mode": "frame", "start_frame": 1, "duration_frames": 10},
        "anchor": {"anchor_mode": "audio_relative", "audio_clip_instance_id": "c1", "offset_us": 500},
        "priority": 0, "allow_overlap": False, "easing": "linear", "params": {"kind": "transform", "target_x": 100.0},
    }
    from pydantic import TypeAdapter
    from app.schemas.timeline import TimelineEventEntity
    m = TypeAdapter(TimelineEventEntity).validate_python(ev)
    s, e = resolve_event_bounds_us(m, 30000, 1001, {"c1": 1_000_000})
    assert s == Fraction(1_000_500)
    assert e - s == Fraction(10 * 1001 * 1_000_000, 30000) and e.denominator in (1, 3)
    # 连续 10000 帧纯分数微秒精确性（不与 float 累积比较）
    for k in (1, 1000, 9999):
        assert Fraction(k * 1001 * 1_000_000, 30000) * 30000 == k * 1001 * 1_000_000


# ---------- H. 音频快照 / 备份恢复 / 引用保护 ----------


def test_h1_h2_audio_snapshot_consistency_and_export_failure_retry(env, monkeypatch) -> None:
    client, pid, proj_dir, tmp = env
    aid = _import_audio(client, pid, "a.wav", _wav(48000, 1, 2, 1.5)).json()["asset"]["asset_id"]
    sid, _, _ = _make_simple_scene(client, pid, tmp)
    r = _save_audio(client, pid, sid, 0, [_clip_in(aid, start_us=0, count=24000)])
    assert r.status_code == 200 and r.json()["snapshot_synced"] is True

    fpath = proj_dir / "scenes" / f"{sid}.audio.json"
    assert fpath.is_file()
    parsed = AudioTrackSnapshotFile.model_validate_json(fpath.read_text(encoding="utf-8"))
    assert parsed.snapshot_info.object_type == "scene_audio" and parsed.snapshot_info.object_id == sid
    assert parsed.snapshot_info.revision == 1 and len(parsed.data.clips) == 1

    rows = _db_rows(proj_dir, "SELECT status, revision FROM json_snapshots WHERE object_type='scene_audio' AND object_id=?", (sid,))
    assert rows == [("synced", 1)]

    from app.services import scene_snapshot_service as ssnap
    orig_fn = ssnap.export_audio_snapshot_file

    def _boom(*args, **kwargs):
        raise RuntimeError("injected snapshot write failure")

    monkeypatch.setattr(ssnap, "export_audio_snapshot_file", _boom)
    r_fail = _save_audio(client, pid, sid, 1, [_clip_in(aid, start_us=100_000, count=24000)])
    assert r_fail.status_code == 200 and r_fail.json()["committed"] is True and r_fail.json()["snapshot_synced"] is False
    assert any(w["code"] == "SNAPSHOT_EXPORT_FAILED" for w in r_fail.json()["warnings"])

    st = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track/snapshot-status").json()
    assert st["status"] == "export_failed" and st["last_error"] and st["db_revision"] == 2

    monkeypatch.setattr(ssnap, "export_audio_snapshot_file", orig_fn)
    r_ret = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track/snapshot-retry")
    assert r_ret.status_code == 200, r_ret.text
    assert r_ret.json()["status"] == "synced" and r_ret.json()["db_revision"] == 2 and r_ret.json()["file_revision"] == 2


def test_h3_backup_restore_and_save_as_audio_track_roundtrip(env) -> None:
    client, pid, proj_dir, tmp = env
    aid = _import_audio(client, pid, "a.wav", _wav(48000, 1, 2, 2.0)).json()["asset"]["asset_id"]
    sid, _, _ = _make_simple_scene(client, pid, tmp)
    r = _save_audio(client, pid, sid, 0, [_clip_in(aid, lane=1, start_us=500_000, count=48000)])
    assert r.status_code == 200 and r.json()["revision"] == 1

    b = client.post("/api/v1/projects/backup")
    assert b.status_code == 200, b.text
    bid = b.json()["backup_id"]

    # 备份后修改音频轨
    mod = _save_audio(client, pid, sid, 1, [_clip_in(aid, lane=2, start_us=1_200_000, count=48000)])
    assert mod.status_code == 200 and mod.json()["revision"] == 2

    rs = client.post("/api/v1/projects/restore", json={"backup_id": bid, "confirm": True})
    assert rs.status_code == 200, rs.text
    # 恢复后重新打开项目确保关闭句柄再重开也一致
    client.post("/api/v1/projects/close")
    ro = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
    assert ro.status_code == 200, ro.text
    trk = _audio_track(client, pid, sid)
    assert trk["revision"] == 1 and len(trk["clips"]) == 1
    assert trk["clips"][0]["start_us"] == 500_000 and trk["clips"][0]["track_lane"] == 1

    new_dir = tmp / "proj_copy"
    sa = client.post("/api/v1/projects/save-as", json={"new_directory": str(new_dir), "new_name": "音频副本"})
    assert sa.status_code == 200, sa.text
    client.post("/api/v1/projects/close")
    ro2 = client.post("/api/v1/projects/open", json={"directory": str(new_dir)})
    assert ro2.status_code == 200, ro2.text
    pid2 = client.get("/api/v1/projects/current").json()["project"]["id"]
    trk2 = _audio_track(client, pid2, sid)
    assert trk2["revision"] == 1 and trk2["clips"][0]["start_us"] == 500_000 and trk2["clips"][0]["track_lane"] == 1
    meta = client.get(f"/api/v1/projects/{pid2}/assets/{aid}/audio-meta").json()
    assert meta["duration_us"] == 2_000_000 and meta["sample_rate"] == 48000


def test_h4_h5_asset_reference_protection_removal_missing_file_and_font_protection(env) -> None:
    client, pid, proj_dir, tmp = env
    aid = _import_audio(client, pid, "a.wav", _wav(48000, 1, 2, 1.5)).json()["asset"]["asset_id"]
    sid, _, _ = _make_simple_scene(client, pid, tmp)
    assert _save_audio(client, pid, sid, 0, [_clip_in(aid, start_us=0, count=24000)]).status_code == 200

    rd = client.delete(f"/api/v1/projects/{pid}/assets/{aid}")
    assert rd.status_code == 409
    refs = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()
    assert refs["removable"] is False and any(r["source_type"] == "timeline_audio" and r["ref_role"] == "audio_clip" for r in refs["references"])

    # 移除引用后可移除登记，物理文件保留
    assert _save_audio(client, pid, sid, 1, []).status_code == 200
    refs2 = client.get(f"/api/v1/projects/{pid}/assets/{aid}/references").json()
    assert refs2["removable"] is True
    rm = client.delete(f"/api/v1/projects/{pid}/assets/{aid}")
    assert rm.status_code == 200 and rm.json()["removed"] is True
    for rel in rm.json()["retained_relative_paths"]:
        assert (proj_dir / rel).is_file()

    # 移走物理文件后完整性检测报 missing_file（测试后恢复）
    aid2 = _import_audio(client, pid, "b.wav", _wav(48000, 1, 2, 0.2)).json()["asset"]["asset_id"]
    rel2 = client.get(f"/api/v1/projects/{pid}/assets/{aid2}").json()["relative_path"]
    abs2 = proj_dir / rel2
    moved_tmp = proj_dir.parent / "b_hidden.wav"
    os.replace(abs2, moved_tmp)
    try:
        rep = client.get(f"/api/v1/projects/{pid}/assets/integrity", params={"asset_id": aid2}).json()
        assert rep["issue_count"] == 1 and rep["issues"][0]["issue_kind"] == "missing_file"
    finally:
        os.replace(moved_tmp, abs2)
    assert client.get(f"/api/v1/projects/{pid}/assets/integrity", params={"asset_id": aid2}).json()["issue_count"] == 0
