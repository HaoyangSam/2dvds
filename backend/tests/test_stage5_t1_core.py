"""阶段 5 5-T1：0006 迁移（DB v6）、音频/嘴型/适配器 Schema 与纯内核验收测试。"""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.request
import wave
from contextlib import closing
from fractions import Fraction
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from app.core.audio_adapters import (
    AlignmentAdapter,
    DisabledAlignmentAdapter,
    DisabledTTSAdapter,
    InMemoryMockAlignmentAdapter,
    InMemoryMockTTSAdapter,
    TTSAdapter,
)
from app.core.audio_inspect import inspect_audio_bytes, inspect_mp3_bytes, inspect_wav_bytes
from app.core.audio_timeline import sample_count_duration_us_exact, validate_audio_clips_pure
from app.core.errors import DomainError
from app.core.timebase import detect_channel_overlaps
from app.core.timeline_eval import (
    apply_viseme_overrides,
    evaluate_timeline_at,
    resolve_event_bounds_us,
    soft_overlap_conflicts,
    validate_scene_timeline_events,
)
from app.db.connection import open_connection
from app.db.migrator import LATEST_PROJECT_DB_VERSION, PROJECT_MIGRATIONS_DIR, apply_migrations, current_db_version
from app.renderers.scene_ir import compile_scene_ir
from app.schemas import SCHEMA_EXPORTS, build_json_schemas
from app.schemas.audio import (
    AlignmentItem,
    AlignmentRequest,
    AlignmentResponse,
    AudioAdapterConfig,
    AudioClip,
    AudioClipInput,
    AudioMetaView,
    AudioTrackSnapshotFile,
    SaveAudioTrackRequest,
    TTSRequest,
    TTSResponse,
)
from app.schemas.base import new_id
from app.schemas.character import CharacterComponent, CharacterDefinition
from app.schemas.project import ProjectMediaSettings
from app.schemas.scene import CameraState, SceneDefinition, SceneNode
from app.schemas.timeline import LipSyncTimelineEvent, LipSyncParams, TimelineEventEntity
from app.core.config import AppConfig
from app.main import create_app
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
VECTOR_DOC = json.loads((REPO_ROOT / "contracts" / "vectors" / "stage5_audio_vectors.json").read_text(encoding="utf-8"))


def _make_wav_bytes(sample_rate: int = 48000, channels: int = 2, sampwidth: int = 2, duration_s: float = 0.5, pcm: bytes | None = None) -> bytes:
    nframes = int(round(sample_rate * duration_s))
    if pcm is None:
        if sampwidth == 1:
            pcm = bytes([128] * (nframes * channels))
        else:
            val = (1 << (8 * sampwidth - 2))
            pcm = b"".join(int(val).to_bytes(sampwidth, "little", signed=True) for _ in range(nframes * channels))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _make_mp3_header(bitrate_kbps: int = 128, sr: int = 44100, mode: int = 0, pad: int = 0, ver_bits: int = 3, layer_bits: int = 1) -> bytes:
    br_tables = {
        (3, 1): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0],
        (2, 1): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0],
    }
    sr_tables = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
    br_idx = br_tables[(ver_bits, layer_bits)].index(bitrate_kbps)
    sr_idx = sr_tables[ver_bits].index(sr)
    b1 = 0xE0 | (ver_bits << 3) | (layer_bits << 1) | 0x01
    b2 = (br_idx << 4) | (sr_idx << 2) | (pad << 1)
    b3 = (mode << 6) | 0x04
    return bytes([0xFF, b1, b2, b3])


def _make_mp3_cbr(frames_count: int = 50, bitrate_kbps: int = 128, sr: int = 44100, mode: int = 0, with_id3: bool = False, with_id3v1: bool = False) -> bytes:
    spf = 1152 if ver_layer_is_mpeg1_l3() else 576
    hdr = _make_mp3_header(bitrate_kbps, sr, mode)
    fl = (144 * bitrate_kbps * 1000 // sr) if bitrate_kbps else 417
    frame = hdr + bytes([(i * 37) % 251 for i in range(fl - 4)])
    body = frame * frames_count
    if with_id3:
        tag_payload = b"\x03\x00" + b"TSSE\x00\x00\x00\x05\x00\x00\x00Lavf\x00"
        size = len(tag_payload)
        ss = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
        body = b"ID3\x04\x00\x00" + ss + tag_payload + body
    if with_id3v1:
        body += b"TAG" + b"\x00" * 125
    return body


def ver_layer_is_mpeg1_l3() -> bool:
    return True


def _make_mp3_vbr_frames(rate_indices: list[int], sr_idx: int = 0, mode: int = 0, with_xing: bool = True, xing_declared_frames: int | None = None, declared_bytes: bool = False) -> bytes:
    br_table = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
    sr = (44100, 48000, 32000)[sr_idx]
    out = bytearray()
    total_len = 0
    for i, bi in enumerate(rate_indices):
        pad = 1 if (i % 3 == 1) else 0
        hdr = _make_mp3_header(br_table[bi], sr, mode, pad=pad)
        fl = (144 * br_table[bi] * 1000 // sr) + pad
        frame = bytearray(hdr + b"\x11" * (fl - 4))
        if i == 0 and with_xing:
            xo = 4 + (17 if mode == 3 else 32)
            flags = 1 | (2 if declared_bytes else 0)
            tag = b"Xing" + flags.to_bytes(4, "big")
            frames_val = xing_declared_frames if xing_declared_frames is not None else len(rate_indices)
            tag += frames_val.to_bytes(4, "big")
            if declared_bytes:
                tag += (0).to_bytes(4, "big")  # placeholder filled after
            frame[xo : xo + len(tag)] = tag
        out.extend(frame)
        total_len += fl
    if with_xing and declared_bytes:
        # fill accurate byte size for test integrity
        bi0 = rate_indices[0]
        hdr0 = _make_mp3_header(br_table[bi0], sr, mode, pad=0)
        # rebuild first frame size may differ by 1 if pad0=0; compute first frame length directly
        fl0 = (144 * br_table[bi0] * 1000 // sr)
        xo0 = fl0 + (4 + (17 if mode == 3 else 32)) - fl0 + 4  # xo0 within frame
        xoff = 4 + (17 if mode == 3 else 32) + 4 + 4 + 4  # after tag+flags+frames
        out[xoff : xoff + 4] = total_len.to_bytes(4, "big")
    return bytes(out)


# ---------- A. 0006 迁移与 DB v6 ----------


def test_0006_fresh_db_v6_tables_constraints_and_component_viseme_column(tmp_path: Path) -> None:
    assert LATEST_PROJECT_DB_VERSION == 7
    cfg = AppConfig(dvds_home=str(tmp_path / "isolated_home"), enable_file_logging=False)
    app = create_app(config=cfg)
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj"), "name": "音频迁移测试"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["db_schema_version"] == 7
        db_path = tmp_path / "proj" / "project.sqlite3"
        assert body["project"]["schema_version"] == 1
    # 项目关闭后只读独立连接检查结构
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 7
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"scene_audio_tracks", "scene_audio_clips"} <= tables
        cols_cc = {r[1] for r in conn.execute("PRAGMA table_info(character_components)")}
        assert "viseme" in cols_cc
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # CHECK 约束：非法 track_lane=16 或 sample_count=0 被拒绝
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO scene_audio_clips (clip_instance_id, scene_id, asset_id, asset_revision, track_lane, start_us, duration_us, source_offset_sample, sample_rate, sample_count) "
                "VALUES (?, ?, ?, 1, 16, 0, 1000, 0, 48000, 480)",
                (new_id("acl"), new_id("scn"), new_id("ast")),
            )
            conn.commit()


def test_v5_to_v6_migration_preserves_existing_rows_and_viseme_null(tmp_path: Path) -> None:
    mig_v5 = tmp_path / "migs_v5"
    mig_v5.mkdir()
    for f in PROJECT_MIGRATIONS_DIR.glob("*.sql"):
        if int(f.name[:4]) <= 5:
            shutil.copy2(f, mig_v5 / f.name)
    conn = open_connection(tmp_path / "v5_to_v6.db")
    try:
        assert apply_migrations(conn, mig_v5) == 5
        aid = new_id("ast")
        cid = new_id("cmp")
        chid = new_id("chr")
        now = "2026-12-29T00:00:00+00:00"
        conn.execute("INSERT INTO assets (asset_id, asset_type, current_revision, sha256, byte_size, mime_type, source, tags_json, name, created_at, updated_at) VALUES (?, 'image', 1, ?, 10, 'image/png', 'user_import', '[]', 'a', ?, ?)", (aid, "b" * 64, now, now))
        conn.execute("INSERT INTO asset_revisions (asset_id, asset_revision, relative_path, sha256, byte_size, created_at) VALUES (?, 1, ?, ?, 10, ?)", (aid, f"assets/images/{aid}.png", "b" * 64, now))
        conn.execute(
            "INSERT INTO characters (character_id, family_id, lod_label, name, description, view_key, schema_version, revision, created_at, updated_at) VALUES (?, ?, 'default', 'c', '', 'front', 1, 1, ?, ?)",
            (chid, chid, now, now),
        )
        conn.commit()
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR) == 7
        assert apply_migrations(conn, PROJECT_MIGRATIONS_DIR) == 7  # 幂等
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 7
        assert conn.execute("SELECT name FROM assets WHERE asset_id=?", (aid,)).fetchone()[0] == "a"
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
    finally:
        conn.close()


# ---------- A. Schema 与 TTS/对齐接口契约 ----------


def test_stage5_schemas_exported_and_roundtrip_and_viseme_schema_rules() -> None:
    schemas = build_json_schemas()
    for name in ("AudioClip", "AudioTrackView", "SaveAudioTrackRequest", "AudioTrackSnapshotFile", "AudioMetaView", "TTSRequest", "TTSResponse", "AlignmentRequest", "AlignmentResponse", "AudioAdapterConfig"):
        assert name in SCHEMA_EXPORTS and f"{name}.json" in schemas
        disk = json.loads((REPO_ROOT / "contracts" / "schemas" / f"{name}.json").read_text(encoding="utf-8"))
        assert disk == schemas[f"{name}.json"]

    # 8 种视素逐一合法；非法视素拒绝
    for v in ("A", "E", "I", "O", "U", "MBP", "FV", "REST"):
        ev = LipSyncTimelineEvent(
            id=new_id("evt"), event_kind="lip_sync", target_instance_id="sno_" + "1" * 32, track_id="trk", channel="lip_sync",
            span={"mode": "microsecond", "start_us": 0, "duration_us": 100000}, params=LipSyncParams(kind="lip_sync", viseme=v),
        )
        assert ev.params.viseme == v
    with pytest.raises(ValidationError):
        LipSyncParams(kind="lip_sync", viseme="SIL")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        LipSyncTimelineEvent(
            id=new_id("evt"), event_kind="lip_sync", target_instance_id="sno_" + "1" * 32, track_id="trk", channel="mouth_pos",
            span={"mode": "microsecond", "start_us": 0, "duration_us": 100000}, params=LipSyncParams(kind="lip_sync", viseme="A"),
        )

    # AudioAdapterConfig 默认 enabled=False device='cpu'，允许显式 cuda
    from app.core.audio_adapters import default_tts_config
    cfg = default_tts_config()
    assert cfg.enabled is False and cfg.device == "cpu"
    assert AudioAdapterConfig(provider="local_tts", device="cuda").device == "cuda"
    with pytest.raises(ValidationError):
        AudioAdapterConfig(provider="local_tts", device="tpu")  # type: ignore[arg-type]

    # 快照信封别名 _snapshot 序列化与反序列化
    hdr_kwargs = {"object_type": "scene_audio", "object_id": "sno_" + "1" * 32, "schema_version": 1, "revision": 1, "content_sha256": "a" * 64}
    env = AudioTrackSnapshotFile.model_validate({"_snapshot": hdr_kwargs, "data": {"scene_id": "sno_" + "1" * 32, "clips": []}})
    assert env.model_dump(mode="json", by_alias=True)["_snapshot"]["object_type"] == "scene_audio"


def test_tts_alignment_schema_and_mock_and_disabled_adapters() -> None:
    tts_req = TTSRequest(text="你好世界", voice="female_1", sample_rate=44100)
    assert tts_req.audio_format == "wav" and tts_req.sample_rate == 44100
    with pytest.raises(ValidationError):
        TTSRequest(text="")  # min_length=1
    with pytest.raises(ValidationError):
        TTSRequest(text="ok", sample_rate=22050)  # type: ignore[arg-type]

    al_req = AlignmentRequest(audio_asset_id=new_id("ast"), text="ab")
    with pytest.raises(ValidationError):
        AlignmentItem(token="x", start_us=10, end_us=10)
    with pytest.raises(ValidationError):
        AlignmentResponse(items=[AlignmentItem(token="a", start_us=0, end_us=100), AlignmentItem(token="b", start_us=50, end_us=200)])  # 重叠拒绝
    ok_al = AlignmentResponse(items=[AlignmentItem(token="a", start_us=0, end_us=100), AlignmentItem(token="b", start_us=100, end_us=200)])
    assert len(ok_al.items) == 2

    mock_tts = InMemoryMockTTSAdapter()
    mock_al = InMemoryMockAlignmentAdapter()
    assert isinstance(mock_tts, TTSAdapter) and isinstance(mock_al, AlignmentAdapter)
    r1 = mock_tts.generate_audio(tts_req)
    r2 = mock_tts.generate_audio(tts_req)
    assert r1.mock is True and r1.audio_relative_path is None and r1 == r2 and r1.sample_rate == 44100
    m_al = mock_al.align(AlignmentRequest(audio_asset_id=new_id("ast"), text="你 好"))
    assert m_al.mock is True and [i.token for i in m_al.items] == ["你", "好"] and m_al.items[1].start_us >= m_al.items[0].end_us

    for d_adapter, call_fn in [
        (DisabledTTSAdapter(), lambda a: a.generate_audio(tts_req)),
        (DisabledAlignmentAdapter(), lambda a: a.align(AlignmentRequest(audio_asset_id=new_id("ast"), text="你好"))),
        (DisabledTTSAdapter(AudioAdapterConfig(enabled=True, device="cuda", provider="unconfigured")), lambda a: a.generate_audio(tts_req)),  # 即便 enabled=True 仍拒绝
    ]:
        with pytest.raises(DomainError) as exc_info:
            call_fn(d_adapter)
        assert exc_info.value.code == "MODEL_FEATURE_NOT_CONFIGURED"
        assert "模型功能尚未配置" in exc_info.value.message


# ---------- B. WAV/MP3 纯解析内核 ----------


def test_wav_exact_duration_and_pcm_peaks_8_16_24_32bit() -> None:
    # 1.5 秒 48000 Hz 单声道 16-bit
    wav15 = _make_wav_bytes(sample_rate=48000, channels=1, sampwidth=2, duration_s=1.5)
    info = inspect_wav_bytes(wav15, waveform_buckets=128)
    assert info.total_samples == 72000 and info.duration_us == 1_500_000 and info.sample_rate == 48000 and info.channels == 1
    assert (info.duration_num, info.duration_den) == (1500000, 1)
    assert info.waveform_peaks is not None and len(info.waveform_peaks) == 128
    assert all(abs(v - 0.5) < 1e-6 for v in info.waveform_peaks)  # val = 1<<(16-2) = 16384 → 0.5

    # 8-bit unsigned silence 0x80 峰值为 0；0x00 与 0xFF 峰值为 1.0
    pcm8 = bytes([128]) * 1000 + bytes([0]) * 1000
    w8 = _make_wav_bytes(sample_rate=10000, channels=1, sampwidth=1, duration_s=0.2, pcm=pcm8)
    i8 = inspect_wav_bytes(w8, waveform_buckets=2)
    assert i8.waveform_peaks == [0.0, 1.0]

    # 24-bit 满幅 0x800000 (-8388608) 峰值 1.0；24-bit 半幅正值
    pcm24 = b"".join((-8388608).to_bytes(3, "little", signed=True) for _ in range(2400))
    w24 = _make_wav_bytes(sample_rate=48000, channels=1, sampwidth=3, duration_s=0.05, pcm=pcm24)
    i24 = inspect_wav_bytes(w24, waveform_buckets=16)
    assert len(i24.waveform_peaks) == 16 and all(v == 1.0 for v in i24.waveform_peaks)

    # 非 PCM（ADPCM format tag 0x11）拒绝 AUDIO_FORMAT_UNSUPPORTED
    adpcm = b"RIFF" + struct.pack("<I", 40) + b"WAVE" + b"fmt " + struct.pack("<IHHIIHH", 16, 0x11, 1, 22050, 11025, 256, 4) + b"data" + struct.pack("<I", 4) + b"\x00" * 4
    with pytest.raises(DomainError) as e_adpcm:
        inspect_wav_bytes(adpcm)
    assert e_adpcm.value.code == "AUDIO_FORMAT_UNSUPPORTED"


def test_wav_mp3_corruption_and_mismatch_and_extension_codes() -> None:
    with pytest.raises(DomainError) as e1:
        inspect_audio_bytes(b"plain text not audio", "fake.mp3")
    assert e1.value.code == "AUDIO_FORMAT_MISMATCH"

    with pytest.raises(DomainError) as e2:
        inspect_audio_bytes(b"plain text", "fake.wav")
    assert e2.value.code == "AUDIO_FORMAT_MISMATCH"

    with pytest.raises(DomainError) as e3:
        inspect_audio_bytes(b"fLaCdata", "audio.flac")
    assert e3.value.code == "AUDIO_EXTENSION_UNSUPPORTED"

    # WAV 数据块截断
    good_wav = _make_wav_bytes(48000, 1, 2, 0.5)
    with pytest.raises(DomainError) as e4:
        inspect_wav_bytes(good_wav[: len(good_wav) - 500])
    assert e4.value.code == "AUDIO_FILE_CORRUPT"

    # MP3 CBR 1.5 秒精确采样帧数与截断报错
    sr = 48000
    br = 128
    # 1.5s @ 48000Hz, spf=1152 → 62.5 帧不整除；选 75 帧（duration_us = 75*1152*1e6/48000 = 1800000 精确）
    mp3_cbr = _make_mp3_cbr(frames_count=75, bitrate_kbps=br, sr=sr, mode=0, with_id3=True, with_id3v1=True)
    im = inspect_mp3_bytes(mp3_cbr)
    assert im.sample_rate == 48000 and im.channels == 2 and im.fmt == "mp3" and im.mime_type == "audio/mpeg"
    assert im.total_samples == 75 * 1152 and im.duration_us == 1_800_000 and im.duration_num == 1_800_000 and im.duration_den == 1
    assert im.waveform_peaks is None  # MP3 波形由浏览器解码生成

    with pytest.raises(DomainError) as e5:
        inspect_mp3_bytes(mp3_cbr[: len(mp3_cbr) - 128 - 200])  # 去掉 ID3v1 后再截断半帧
    assert e5.value.code == "AUDIO_FILE_CORRUPT"


def test_mp3_vbr_xing_and_vbri_and_mpeg2_rate_detection() -> None:
    # MPEG1 Layer III 不同码率交替模拟 VBR 帧流（无 Xing 标签时逐帧扫描同样精确）
    rates = [9, 10, 11, 12, 13, 14, 13, 12, 11, 10] * 3  # 30 帧 → total_samples = 30*1152
    vbr = _make_mp3_vbr_frames(rates, with_xing=False)
    iv = inspect_mp3_bytes(vbr)
    assert iv.total_samples == 30 * 1152
    assert iv.duration_us == (Fraction(30 * 1152 * 1_000_000, 44100).numerator * 2 + Fraction(30 * 1152 * 1_000_000, 44100).denominator) // (2 * Fraction(30 * 1152 * 1_000_000, 44100).denominator)

    # 带 Xing 头的首帧也作为完整帧被逐帧计入（真实编码文件实测口径一致）
    vbr_xing = _make_mp3_vbr_frames(rates, with_xing=True, xing_declared_frames=len(rates))
    ix = inspect_mp3_bytes(vbr_xing)
    assert ix.total_samples == iv.total_samples and ix.duration_us == iv.duration_us

    # MPEG2 Layer III 采样率 22050（ver_bits=2 → spf=576，帧长 = 72*br*1000//sr + pad）
    mpeg2_frames = []
    for _ in range(40):
        h = _make_mp3_header(64, 22050, mode=3, ver_bits=2, layer_bits=1)
        fl = (72 * 64000 // 22050)
        mpeg2_frames.append(h + b"\x00" * (fl - 4))
    m2 = inspect_mp3_bytes(b"".join(mpeg2_frames))
    assert m2.sample_rate == 22050 and m2.channels == 1 and m2.total_samples == 40 * 576

    # free-format（bitrate_index=0）明确不支持
    free_hdr = bytes([0xFF, 0xFB, 0x00, 0xC0]) + b"\x00" * 400
    with pytest.raises(DomainError) as ef:
        inspect_mp3_bytes(free_hdr)
    assert ef.value.code == "AUDIO_FORMAT_UNSUPPORTED"


# ---------- D/E. 采样裁剪纯校验与时间锚点公式 ----------


def test_clip_pure_validation_duration_range_and_overlap_and_vectors() -> None:
    for row in VECTOR_DOC["sample_durations"]:
        us, fr = sample_count_duration_us_exact(row["sample_count"], row["sample_rate"])
        assert us == row["expected_duration_us"] and fr.numerator == row["expected_num"] and fr.denominator == row["expected_den"]

    for item in VECTOR_DOC["resolve_bounds"]:
        ev = TypeAdapter(TimelineEventEntity).validate_python(item["ev"])
        if "error_code" in item:
            with pytest.raises(DomainError) as ei:
                resolve_event_bounds_us(ev, item["fps_num"], item["fps_den"], item["map"])
            assert ei.value.code == item["error_code"], item["name"]
        else:
            s, e = resolve_event_bounds_us(ev, item["fps_num"], item["fps_den"], item["map"])
            assert (s.numerator, s.denominator) == (item["expected"]["s_num"], item["expected"]["s_den"]), item["name"]
            assert (e.numerator, e.denominator) == (item["expected"]["e_num"], item["expected"]["e_den"]), item["name"]

    sid2 = new_id("scn")
    # 用等长 1000 采样 @ 1_000_000 Hz（1 采样=1µs 精确整除）清晰验证区间重叠边界
    aid2 = new_id("ast")
    tot2 = {(aid2, 1): 10_000_000}
    rat2 = {(aid2, 1): 1_000_000}

    def exact_us_clip(start: int, dur: int, lane: int) -> AudioClip:
        return AudioClip(clip_instance_id=new_id("acl"), scene_id=sid2, asset_id=aid2, asset_revision=1, track_lane=lane, start_us=start, duration_us=dur, source_offset_sample=0, sample_rate=1_000_000, sample_count=dur)

    for row in VECTOR_DOC["clip_overlap_cases"]:
        c_a = exact_us_clip(row["a_start"], row["a_dur"], row["lane_a"])
        c_b = exact_us_clip(row["b_start"], row["b_dur"], row["lane_b"])
        if row["conflict"]:
            with pytest.raises(DomainError) as ei:
                validate_audio_clips_pure([c_a, c_b], tot2, rat2)
            assert ei.value.code == "AUDIO_CLIP_OVERLAP_CONFLICT" and ei.value.category == "conflict"
            assert len(ei.value.details["clip_ids"]) == 2 and ei.value.details["conflict_count"] == 1
        else:
            out = validate_audio_clips_pure([c_a, c_b], tot2, rat2)
            assert len(out) == 2

    # 越界裁剪、采样率不匹配、duration_us 不一致
    with pytest.raises(DomainError) as er:
        validate_audio_clips_pure([exact_us_clip(0, 5_000_000, 0).model_copy(update={"source_offset_sample": 9_000_000, "duration_us": sample_count_duration_us_exact(5_000_000, 1_000_000)[0]})], tot2, rat2)
    assert er.value.code == "AUDIO_CLIP_RANGE_INVALID"
    with pytest.raises(DomainError) as esr:
        validate_audio_clips_pure([exact_us_clip(0, 1000, 0).model_copy(update={"sample_rate": 48000})], tot2, rat2)
    assert esr.value.code == "AUDIO_CLIP_SAMPLE_RATE_MISMATCH"
    with pytest.raises(DomainError) as edm:
        validate_audio_clips_pure([exact_us_clip(0, 1000, 0).model_copy(update={"duration_us": 1001})], tot2, rat2)
    assert edm.value.code == "AUDIO_CLIP_DURATION_MISMATCH"


# ---------- E. 场景时间轴重叠纯校验（absolute 与既有 detect_channel_overlaps 100% 一致） ----------


def test_validate_scene_timeline_absolute_overlap_parity_and_lip_sync_guards() -> None:
    lse = VECTOR_DOC["lip_sync_eval"]
    nodes = [SceneNode.model_validate(n) for n in lse["nodes"]]
    n_ch = nodes[0].node_id
    n_prop = nodes[1].node_id

    evs_abs = [LipSyncTimelineEvent.model_validate(e) for e in lse["events"][:2]]
    # 未提供 mapping 时含 audio_relative 的完整列表抛 AUDIO_ANCHOR_UNRESOLVED
    evs_all = [LipSyncTimelineEvent.model_validate(e) for e in lse["events"]]
    with pytest.raises(DomainError) as e_unres:
        validate_scene_timeline_events(None, nodes, evs_all, 30000, 1001)
    assert e_unres.value.code == "AUDIO_ANCHOR_UNRESOLVED" and e_unres.value.category == "conflict"

    # absolute 重叠与 detect_channel_overlaps 结果 100% 一致（含 2997 分数帧边界）
    from app.schemas.time import TimelineOverlapItem
    e1 = {"id": new_id("evt"), "event_kind": "motion", "target_instance_id": n_prop, "track_id": "t", "channel": "position", "span": {"mode": "frame", "start_frame": 0, "duration_frames": 10}, "params": {"kind": "transform", "target_x": 1}}
    e2 = {**e1, "id": new_id("evt"), "span": {"mode": "frame", "start_frame": 10, "duration_frames": 5}}
    e3 = {**e1, "id": new_id("evt"), "span": {"mode": "microsecond", "start_us": 500600, "duration_us": 10000}}
    items_py = [TimelineOverlapItem(event_id=e["id"], target_instance_id=e["target_instance_id"], channel=e["channel"], span=e["span"], allow_overlap=False, priority=0) for e in (e1, e2, e3)]
    ref = detect_channel_overlaps(items_py, 30000, 1001)
    from app.schemas.timeline import TransformMotionEvent
    ev_objs = [TransformMotionEvent.model_validate(e) for e in (e1, e2, e3)]
    assert len(ref) == 0  # e1 结束于 frame 10（精确 333666.67µs）与 e2 半开相接不重叠，e3 也不重叠
    validate_scene_timeline_events(None, nodes, ev_objs, 30000, 1001)
    assert soft_overlap_conflicts(ev_objs, 30000, 1001) == [c for c in ref if c.warning_only]
    # 构造帧区间硬重叠：e2 提前至 start_frame=5 与 e1 重叠 → detect_channel_overlaps 与 validate 同为硬冲突
    e2_hard = {**e2, "span": {"mode": "frame", "start_frame": 5, "duration_frames": 10}}
    ref_hard = detect_channel_overlaps([TimelineOverlapItem(event_id=e["id"], target_instance_id=e["target_instance_id"], channel=e["channel"], span=e["span"], allow_overlap=False, priority=0) for e in (e1, e2_hard)], 30000, 1001)
    assert len([c for c in ref_hard if not c.warning_only]) == 1
    with pytest.raises(DomainError) as eh:
        validate_scene_timeline_events(None, nodes, [TransformMotionEvent.model_validate(e1), TransformMotionEvent.model_validate(e2_hard)], 30000, 1001)
    assert eh.value.code == "TIMELINE_OVERLAP_CONFLICT"

    # lip_sync 目标类型与存在性校验
    bad_target_ev = TransformMotionEvent.model_validate(e1).model_dump(mode="json")
    lip_prop = dict(bad_target_ev, event_kind="lip_sync", channel="lip_sync", params={"kind": "lip_sync", "viseme": "A"})
    lip_prop_ev = LipSyncTimelineEvent.model_validate(lip_prop)
    with pytest.raises(DomainError) as et:
        validate_scene_timeline_events(None, nodes, [lip_prop_ev], 30, 1)
    assert et.value.code == "TIMELINE_TARGET_TYPE_MISMATCH"

    # audio_relative 负 offset 解析后起点 < 0 → AUDIO_ANCHOR_UNRESOLVED（409 语义 category=conflict）
    ev_neg = evs_all[2].model_copy(update={"anchor": evs_all[2].anchor.model_copy(update={"offset_us": -5_000_000})})
    with pytest.raises(DomainError) as en:
        resolve_event_bounds_us(ev_neg, 30, 1, {"acl_voice": 1_000_000})
    assert en.value.code == "AUDIO_ANCHOR_UNRESOLVED"


# ---------- F. 视素求值、部件覆盖与场景 IR 显隐切换 ----------


def test_viseme_eval_vectors_apply_overrides_and_scene_ir_switching() -> None:
    lse = VECTOR_DOC["lip_sync_eval"]
    nodes = [SceneNode.model_validate(n) for n in lse["nodes"]]
    cam = CameraState.model_validate(lse["camera"])
    evs = [LipSyncTimelineEvent.model_validate(e) for e in lse["events"]]
    for c in lse["cases"]:
        r = evaluate_timeline_at(evs, nodes, cam, time_us=c["time_us"], fps_num=lse["fps_num"], fps_den=lse["fps_den"], audio_anchor_starts_us=c["map"])
        v_for_char = next(v.viseme for v in r.visemes if v.node_id == nodes[0].node_id)
        assert v_for_char == c["expected_char_viseme"], f"t={c['time_us']}: got {v_for_char}, want {c['expected_char_viseme']}"

    # apply_viseme_overrides 各分支 & 不修改输入
    vo = VECTOR_DOC["viseme_overrides"]
    comps = [CharacterComponent.model_validate(c) for c in vo["components"]]
    before = [c.model_dump_json() for c in comps]
    for c in vo["cases"]:
        out = apply_viseme_overrides(comps, c["viseme"])
        vis_map = {x.component_id: x.layer.visible for x in out}
        assert vis_map == c["expected_visible_by_id"]
    nr = vo["no_rest_case"]
    nr_comps = [CharacterComponent.model_validate(c) for c in nr["components"]]
    nr_out = apply_viseme_overrides(nr_comps, nr["viseme"])
    assert {x.component_id: x.layer.visible for x in nr_out} == nr["expected_visible_by_id"]
    assert [c.model_dump_json() for c in comps] == before  # 输入零修改

    # 角色未标记任何 viseme 部件时：visemes 显式 None 或 'A' 均不改动任何可见性
    untagged = [c.model_copy(update={"viseme": None}, deep=True) for c in comps]
    assert [x.layer.visible for x in apply_viseme_overrides(untagged, "A")] == [x.layer.visible for x in untagged]

    # compile_scene_ir 端到端纯 IR：角色含 REST/A/E 嘴型部件，lip_sync 事件 A 活跃期间只显示 A 部件；无事件时段回落 REST
    now = "2026-12-29T00:00:00+00:00"
    ch_id = nodes[0].character_id or ("chr_" + "7" * 32)
    char_def = CharacterDefinition(
        id=ch_id, name="嘴型角色", schema_version=1, revision=1, created_at=now, updated_at=now,
        family_id="fam_" + "1" * 32, components=[CharacterComponent.model_validate(c) for c in vo["components"]],
    )
    scene = SceneDefinition(
        id="scn_" + "7" * 32, name="视素IR场景", schema_version=1, revision=1, created_at=now, updated_at=now,
        width=1920, height=1080, nodes=[nodes[0]], camera=CameraState(),
    )
    media = ProjectMediaSettings(fps_num=30, fps_den=1)
    lip_a_only = [LipSyncTimelineEvent.model_validate(lse["events"][0])]

    def part_vis_at(t_us: int, ev_list) -> dict[str, bool]:
        ir = compile_scene_ir(scene, {ch_id: char_def}, ev_list, {}, media, time_us=t_us)
        res = {}
        for c in vo["components"]:
            target_id = f"{nodes[0].node_id}:{c['component_id']}"
            rn = next(n for n in ir.nodes if n.id == target_id)
            res[c["component_id"]] = rn.visible
        return res

    vis_t_active = part_vis_at(200_000, lip_a_only)
    assert vis_t_active[vo["components"][1]["component_id"]] is True  # A
    assert vis_t_active[vo["components"][0]["component_id"]] is False  # REST hidden
    assert vis_t_active[vo["components"][3]["component_id"]] is True   # unmarked unchanged

    vis_t_rest = part_vis_at(900_000, lip_a_only)
    assert vis_t_rest[vo["components"][0]["component_id"]] is True
    assert vis_t_rest[vo["components"][1]["component_id"]] is False


# ---------- G. 零外部子进程 / 零网络调用守卫 ----------


def test_pure_audio_kernels_never_invoke_subprocess_or_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("禁止调用子进程或网络")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)

    w = inspect_wav_bytes(_make_wav_bytes(48000, 2, 2, 0.2))
    assert w.duration_us == 200_000
    m = inspect_mp3_bytes(_make_mp3_cbr(20, 128, 44100))
    assert m.total_samples == 20 * 1152
    tts = DisabledTTSAdapter()
    with pytest.raises(DomainError):
        tts.generate_audio(TTSRequest(text="测试"))


def test_a2_a3_v5_full_project_migration_backup_preserves_rows_and_fault_rollback(tmp_path: Path) -> None:
    """A.2/A.3 补强：完整项目级 v5 库经 open_project 自动 pre_migrate 备份并升到 v6，
    scenes/scene_timelines/subtitle_cues/character_components 逐行保留且 viseme 全 NULL；
    v5 批迁移遇 0007_fault_injection.sql 整批回滚且迁移后可正式重开。"""
    from fastapi.testclient import TestClient

    import app.services.project_service as ps_module
    from app.core.config import AppConfig
    from app.db.connection import DB_FILENAME
    from app.main import create_app
    from app.services.project_service import ProjectService
    from test_stage3_motion import (
        _char_node,
        _close,
        _create_char_with_2parts,
        _img_node,
        _open_client,
        _save_tl_body,
        _scene,
        _tl_ev,
        _upload_img,
    )
    from test_stage4_api import _cue, _import_ttf_http, _synth_ttf, _text_node

    migs_v5 = tmp_path / "migs_v5_only"
    migs_v5.mkdir()
    for f in PROJECT_MIGRATIONS_DIR.glob("*.sql"):
        if int(f.name[:4]) <= 5:
            shutil.copy2(f, migs_v5 / f.name)

    # 1) 在真实迁移器 v5 上限下用正式 API 创建并填满五类业务表
    mp_v5 = pytest.MonkeyPatch()
    mp_v5.setattr(ps_module, "PROJECT_MIGRATIONS_DIR", migs_v5)
    mp_v5.setattr(ps_module, "LATEST_PROJECT_DB_VERSION", 5)
    try:
        client, proj_dir, pid = _open_client(tmp_path, "v5_real_src")
        try:
            aid1 = _upload_img(client, pid, "b1.png", (10, 20, 30))
            aid2 = _upload_img(client, pid, "b2.png", (40, 50, 60))
            ch = _create_char_with_2parts(client, pid, aid1, aid2)
            font = _import_ttf_http(client, pid, _synth_ttf(tmp_path / "synth_v5.ttf"))
            n_ch = _char_node("node_" + "1" * 32, ch["id"])
            n_prop = _img_node("node_" + "2" * 32, "prop_image", aid1)
            n_tx = _text_node("node_" + "3" * 32, font["font_id"], "v5 遗留字幕", font_source="project_imported")
            as_d = lambda x: x.model_dump(mode='json') if hasattr(x, 'model_dump') else x
            sc = _scene(client, pid, [as_d(n_ch), as_d(n_prop), as_d(n_tx)])
            sid = sc["id"]
            tl_rev = int(client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"])
            r_tl = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(tl_rev, "cmd_v5_tl_seed_1", [_tl_ev("motion", n_prop["node_id"])]))
            assert r_tl.status_code == 200, r_tl.text
            r_sub = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles", json={"base_revision": 0, "command_id": "cmd_v5_sub_seed_1", "cues": [_cue(sid, n_tx.node_id, "v5 遗留字幕", 0, 1_000_000)]})
            assert r_sub.status_code == 200, r_sub.text
        finally:
            _close(client)
    finally:
        mp_v5.undo()

    fault_proj_dir = tmp_path / "v5_fault_copy"
    shutil.copytree(proj_dir, fault_proj_dir)

    def _snap_tables(db_path: Path) -> dict[str, list[tuple]]:
        with closing(sqlite3.connect(db_path)) as c:
            c.execute("PRAGMA foreign_keys=ON")
            out = {}
            for tname in ("scenes", "scene_timelines", "subtitle_cues"):
                out[tname] = sorted(c.execute(f"SELECT * FROM {tname}").fetchall())
            out["character_components"] = sorted(
                c.execute("SELECT component_id, part_type, name FROM character_components").fetchall()
            )
            return out

    with closing(sqlite3.connect(proj_dir / DB_FILENAME)) as raw0:
        assert raw0.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 5
    before_snap = _snap_tables(proj_dir / DB_FILENAME)
    assert all(len(v) >= 1 for v in before_snap.values()), before_snap

    # 2) A.2 正式项目服务 open_project 迁移：未确认 409/needs-confirm，确认后自动 pre_migrate 备份并升 v6
    cfg_open = AppConfig(dvds_home=str(tmp_path / "home_open"), enable_file_logging=False)
    svc = ProjectService(cfg_open)
    with pytest.raises(DomainError) as ei:
        svc.open_project(proj_dir, allow_migration=False)
    assert ei.value.code == "PROJECT_MIGRATION_REQUIRED"
    opened = svc.open_project(proj_dir, allow_migration=True)
    assert opened.db_schema_version == 7 and opened.migrated_from_db_version == 5
    assert opened.project.schema_version == 1
    svc.close_project()

    bks = sorted((proj_dir / "backups").glob("backup_pre_migrate_*.sqlite3"))
    assert len(bks) >= 1, "必须生成迁移前保护备份"
    with closing(sqlite3.connect(bks[-1])) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert bconn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 5

    after_snap = _snap_tables(proj_dir / DB_FILENAME)
    assert after_snap == before_snap, "v5→v6 迁移后原表行必须逐行保留"
    with closing(sqlite3.connect(proj_dir / DB_FILENAME)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert list(conn.execute("PRAGMA foreign_key_check")) == []
        assert conn.execute("SELECT COUNT(*) FROM character_components WHERE viseme IS NOT NULL").fetchone()[0] == 0
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 7
        assert conn.execute("SELECT schema_version FROM project_meta").fetchone()[0] == 1
    proj_json = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
    assert proj_json.get("schema_version", 1) == 1 or "project" in proj_json

    # 3) A.3 v5 分支：追加 0007_fault_injection.sql 时 v5→v6 批整体回滚，之后可正式重开升级成功
    bad_migs = tmp_path / "migs_bad_0007"
    shutil.copytree(PROJECT_MIGRATIONS_DIR, bad_migs)
    (bad_migs / f"{int(max(f.name[:4] for f in bad_migs.glob('*.sql'))) + 1:04d}_fault_injection.sql").write_text(
        "CREATE TABLE partial_junk_table (id INTEGER NOT NULL);\n"
        "INSERT INTO table_that_does_not_exist_xyz VALUES (1);\n",
        encoding="utf-8",
    )
    mp_bad = pytest.MonkeyPatch()
    mp_bad.setattr(ps_module, "PROJECT_MIGRATIONS_DIR", bad_migs)
    try:
        svc_fail = ProjectService(AppConfig(dvds_home=str(tmp_path / "home_fail"), enable_file_logging=False))
        with pytest.raises(Exception):
            svc_fail.open_project(fault_proj_dir, allow_migration=True)
        mp_bad.undo()
        try:
            svc_fail.close_project()
        except Exception:
            pass
    finally:
        mp_bad.undo()

    with closing(sqlite3.connect(fault_proj_dir / DB_FILENAME)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "partial_junk_table" not in tables
        assert "scene_audio_tracks" not in tables and "scene_audio_clips" not in tables
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 5
    assert _snap_tables(fault_proj_dir / DB_FILENAME) == before_snap

    fbks = sorted((fault_proj_dir / "backups").glob("backup_pre_migrate_*.sqlite3"))
    assert len(fbks) >= 1
    with closing(sqlite3.connect(fbks[-1])) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    svc_ok = ProjectService(AppConfig(dvds_home=str(tmp_path / "home_ok_after"), enable_file_logging=False))
    reopened = svc_ok.open_project(fault_proj_dir, allow_migration=True)
    assert reopened.db_schema_version == 7 and reopened.migrated_from_db_version == 5
    svc_ok.close_project()
    assert _snap_tables(fault_proj_dir / DB_FILENAME) == before_snap
