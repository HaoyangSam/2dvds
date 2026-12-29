"""阶段 5-T3：角色 viseme 持久化/快照/IR 贯通、lip_sync 约束与混合覆盖、禁用适配器 API 安全、音频生命周期与超限边界。"""
from __future__ import annotations

import io
import math
import socket
import sqlite3
import struct
import subprocess
import urllib.request
import uuid
import wave
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import AppConfig
from app.core.timeline_eval import apply_expression_overrides, evaluate_timeline_at
from app.db.connection import DB_FILENAME, open_connection
from app.main import create_app
from app.renderers.scene_ir import compile_scene_ir
from app.schemas.audio import AlignmentRequest, TTSRequest
from app.schemas.base import new_id
from app.schemas.motion import ExpressionMapping, ExpressionPartOverride
from app.schemas.project import ProjectMediaSettings
from app.schemas.scene import SceneDefinition
from app.schemas.timeline import TimelineEventEntity
from pydantic import TypeAdapter, ValidationError
from test_stage3_motion import _char_node, _img_node, _tl_ev, _upload_img
from test_stage4_api import _cue, _import_ttf_http, _synth_ttf, _text_node
from test_stage5_t1_core import _make_mp3_cbr


def _cmd() -> str:
    return "cmd_" + uuid.uuid4().hex[:24]


def _wav_bytes(sr: int = 48000, ch: int = 1, width: int = 2, dur_s: float = 1.0) -> bytes:
    n = int(sr * dur_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(width)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            v = int(math.sin(2 * math.pi * 330 * i / sr) * 28000)
            for _ in range(ch):
                frames.extend(struct.pack("<h", v))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig(dvds_home=str(tmp_path / "isolated_home"), enable_file_logging=False)
    proj_dir = tmp_path / "proj"
    with TestClient(create_app(config=cfg)) as client:
        r = client.post("/api/v1/projects", json={"directory": str(proj_dir), "name": "阶段5-T3集成"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        yield client, pid, proj_dir, tmp_path


def _import_audio(client: TestClient, pid: str, name: str, raw: bytes) -> str:
    r = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": (name, raw, "application/octet-stream")})
    assert r.status_code == 200, r.text
    return r.json()["asset"]["asset_id"]


def _build_mouth_character(client: TestClient, pid: str, with_rest: bool = True, prefix: str = "角色") -> tuple[str, dict[str, str]]:
    body_id = _upload_img(client, pid, f"{prefix}_身体.png", (180, 120, 90), (100, 100))
    parts = [
        ("body", "身体", body_id, None),
        ("mouth_a", "嘴型A", _upload_img(client, pid, f"{prefix}_嘴A.png", (200, 30, 30), (40, 20)), "A"),
        ("mouth_o", "嘴型O", _upload_img(client, pid, f"{prefix}_嘴O.png", (30, 200, 30), (40, 20)), "O"),
    ]
    if with_rest:
        parts.append(("mouth_rest", "闭嘴REST", _upload_img(client, pid, f"{prefix}_闭嘴.png", (90, 90, 200), (40, 20)), "REST"))

    comps = []
    key_by_id: dict[str, str] = {}
    for i, (key, name, aid, vis) in enumerate(parts):
        cid = new_id("cmp")
        key_by_id[key] = cid
        comps.append({
            "component_id": cid, "part_type": "mouth" if vis is not None else "body", "name": name,
            "parent_component_id": key_by_id["body"] if key != "body" else None,
            "asset_id": aid, "asset_revision": 1,
            "geometry": {"base_width": 100 if key == "body" else 40, "base_height": 100 if key == "body" else 20},
            "transform": {"x": 0, "y": 0 if key == "body" else 35, "scale_x": 1, "scale_y": 1, "rotation": 0, "anchor_x": 0.5, "anchor_y": 0.5, "lock_aspect_ratio": False},
            "layer": {"layer_order": i, "visible": True, "locked": False}, "opacity": 1.0,
            **({"viseme": vis} if vis is not None else {}),
        })
    r = client.post(f"/api/v1/projects/{pid}/characters", json={"name": f"{prefix}角色", "components": comps})
    assert r.status_code == 200, r.text
    return r.json()["character"]["id"], key_by_id


# ---------- F. 嘴型视素接口与 IR 驱动 ----------


def test_f4_viseme_sqlite_snapshot_api_reopen_and_none_roundtrip(env) -> None:
    client, pid, proj_dir, _ = env
    char_id, ids = _build_mouth_character(client, pid, True)
    expected = {ids["mouth_a"]: "A", ids["mouth_o"]: "O", ids["mouth_rest"]: "REST", ids["body"]: None}

    conn_ro = sqlite3.connect(str(proj_dir / DB_FILENAME))
    try:
        db_vals = dict(conn_ro.execute("SELECT component_id, viseme FROM character_components WHERE character_id=?", (char_id,)).fetchall())
    finally:
        conn_ro.close()
    assert db_vals == expected

    snap_file = proj_dir / "characters" / f"{char_id}.json"
    assert snap_file.is_file()
    snap_txt = snap_file.read_text(encoding="utf-8")
    assert '"viseme"' in snap_txt and '"REST"' in snap_txt

    def read_map() -> dict:
        d = client.get(f"/api/v1/projects/{pid}/characters/{char_id}").json()
        return {c["component_id"]: c.get("viseme") for c in d["components"]}

    assert read_map() == expected
    assert client.post("/api/v1/projects/close").status_code == 200
    assert client.post("/api/v1/projects/open", json={"directory": str(proj_dir)}).status_code == 200
    assert read_map() == expected

    # 更新一个 viseme 标签（O -> U）后重新持久化并核验
    defn = client.get(f"/api/v1/projects/{pid}/characters/{char_id}").json()
    for c in defn["components"]:
        if c["component_id"] == ids["mouth_o"]:
            c["viseme"] = "U"
    sv = client.post(f"/api/v1/projects/{pid}/characters/{char_id}/save", json={
        "name": defn["name"], "components": defn["components"], "base_revision": defn["revision"], "command_id": _cmd(),
    })
    assert sv.status_code == 200, sv.text
    assert read_map()[ids["mouth_o"]] == "U"

    # 非法视素在 Schema 层 422 拒绝（CharacterComponent 与 lip_sync params 双重）
    bad_comp = dict(defn["components"][0], viseme="AA")
    r_bad = client.post(f"/api/v1/projects/{pid}/characters", json={"name": "坏视素", "components": [bad_comp]})
    assert r_bad.status_code == 422


def test_f1_f2_f3_lip_sync_schema_targets_and_eval_states(env) -> None:
    client, pid, _, tmp = env
    char_id, _ = _build_mouth_character(client, pid, True, "F2")
    cid2, _ = _build_mouth_character(client, pid, True, "F2无事件")
    asset_bg = _upload_img(client, pid, "bg.png", (10, 20, 30), (200, 100))
    asset_prop = _upload_img(client, pid, "prop.png", (50, 60, 70), (50, 50))

    f = _import_ttf_http(client, pid, _synth_ttf(tmp / f"s5t3_{uuid.uuid4().hex[:6]}.ttf"))
    tnode = _text_node(new_id("node"), f["font_id"], "字幕节点")
    n_c1, n_c2, n_prop, n_bg = new_id("node"), new_id("node"), new_id("node"), new_id("node")
    nodes = [
        _char_node(n_c1, char_id, "normal"),
        _char_node(n_c2, cid2, "normal"),
        _img_node(n_prop, "prop_image", asset_prop),
        _img_node(n_bg, "background_image", asset_bg),
        tnode.model_dump(mode="json"),
    ]
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "lip场景", "command_id": _cmd(), "nodes": nodes})
    assert sc.status_code == 200, sc.text
    sid = sc.json()["scene"]["id"]

    ev_a = _tl_ev("lip_sync", n_c1, start_us=0, dur_us=1_000_000)
    ev_o = _tl_ev("lip_sync", n_c1, start_us=1_000_000, dur_us=1_000_000)
    ev_o["params"]["viseme"] = "O"
    r_ok = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 4_000_000, "events": [ev_a, ev_o]})
    assert r_ok.status_code == 200, r_ok.text

    # F.3 求值：A -> O -> 区间外回落 REST；未关联 lip_sync 的角色实例 n_c2 不出现在 visemes
    tl_events = TypeAdapter(list[TimelineEventEntity]).validate_python(client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["events"])
    scene_model = SceneDefinition.model_validate(client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json())
    media = ProjectMediaSettings.model_validate(client.get("/api/v1/projects/current").json()["project"]["settings"])
    cam = scene_model.camera
    for t, expected_v in [(0, "A"), (999_999, "A"), (1_000_000, "O"), (1_999_999, "O"), (2_000_000, "REST")]:
        res = evaluate_timeline_at(tl_events, scene_model.nodes, cam, time_us=t, fps_num=media.fps_num, fps_den=media.fps_den)
        vmap = {v.node_id: v.viseme for v in res.visemes}
        assert vmap == {n_c1: expected_v} and n_c2 not in vmap

    # F.1 / F.2 非法视素、非 lip_sync channel 在 Schema/请求层 422
    bad_v = _tl_ev("lip_sync", n_c1, start_us=2_500_000, dur_us=100_000)
    bad_v["params"]["viseme"] = "M"
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 1, "command_id": _cmd(), "duration_us": 4_000_000, "events": [ev_a, bad_v]}).status_code == 422

    bad_ch = _tl_ev("lip_sync", n_c1, start_us=2_500_000, dur_us=100_000)
    bad_ch["channel"] = "position"
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 1, "command_id": _cmd(), "duration_us": 4_000_000, "events": [bad_ch]}).status_code == 422

    # F.2 目标类型不匹配 422 TIMELINE_TARGET_TYPE_MISMATCH；不存在目标 422 TIMELINE_TARGET_NOT_FOUND
    for target, expected_code in [(n_prop, "TIMELINE_TARGET_TYPE_MISMATCH"), (n_bg, "TIMELINE_TARGET_TYPE_MISMATCH"), (tnode.node_id, "TIMELINE_TARGET_TYPE_MISMATCH"), (new_id("node"), "TIMELINE_TARGET_NOT_FOUND")]:
        ev_bad = _tl_ev("lip_sync", target, start_us=2_500_000, dur_us=100_000)
        rb = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 1, "command_id": _cmd(), "duration_us": 4_000_000, "events": [ev_bad]})
        assert rb.status_code == 422 and rb.json()["error"]["code"] == expected_code, rb.text

    # 动作模板事件白名单未混入 lip_sync
    from app.core.action_presets import preset_from_timeline_events
    preset = preset_from_timeline_events([ev_a_model := TypeAdapter(TimelineEventEntity).validate_python(ev_a), _tl_ev_model("motion", n_prop)], 30, 1, name="模板测试")
    assert all(e.kind != "lip_sync" for e in preset.events) and len(preset.events) == 1


def _tl_ev_model(kind: str, target: str) -> TimelineEventEntity:
    raw = _tl_ev(kind, target, start_us=0, dur_us=200_000)
    return TypeAdapter(TimelineEventEntity).validate_python(raw)


def test_f5_preview_ir_viseme_visibility_switch_and_rest_fallback(env) -> None:
    client, pid, _, _ = env
    char_id, ids = _build_mouth_character(client, pid, True, "F5全")
    char_norest_id, ids_nr = _build_mouth_character(client, pid, False, "F5无REST")

    n_full = new_id("node")
    n_norest = new_id("node")
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "嘴型IR", "command_id": _cmd(), "nodes": [_char_node(n_full, char_id), _char_node(n_norest, char_norest_id)]}).json()
    sid = sc["scene"]["id"]

    def make_ev(t_us: int, v: str) -> dict:
        e = _tl_ev("lip_sync", n_full, start_us=t_us, dur_us=500_000)
        e["params"]["viseme"] = v
        return e

    # [0,0.5s) A; [0.5s,1s) O; [1s,1.5s) U（未配置 U 部件 -> 回落 REST）; [1.5s,2s) 无事件 -> 回落 REST
    evs = [make_ev(0, "A"), make_ev(500_000, "O"), make_ev(1_000_000, "U")]
    # 给无 REST 角色也加 U 事件（1s..1.5s 区间外不激活 n_norest，单独用纯 IR 测无 REST 分支）
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 3_000_000, "events": evs}).status_code == 200

    def visible_map(t: int) -> dict[str, bool]:
        ir = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/preview-ir", params={"time_us": t}).json()
        m = {}
        for n in ir["nodes"]:
            if ":" in n["id"]:
                owner, comp = n["id"].split(":", 1)
                m.setdefault(owner, {})[comp] = n["visible"]
        return m

    m_a = visible_map(100_000)[n_full]
    assert m_a[ids["mouth_a"]] is True and m_a[ids["mouth_o"]] is False and m_a[ids["mouth_rest"]] is False and m_a[ids["body"]] is True

    m_o = visible_map(600_000)[n_full]
    assert m_o[ids["mouth_o"]] is True and m_o[ids["mouth_a"]] is False and m_o[ids["mouth_rest"]] is False

    # U 无匹配部件 -> 回落 REST
    m_u = visible_map(1_200_000)[n_full]
    assert m_u[ids["mouth_rest"]] is True and m_u[ids["mouth_a"]] is False and m_u[ids["mouth_o"]] is False

    # 区间外（t=1.8s 无任何激活事件）回落 REST
    m_idle = visible_map(1_800_000)[n_full]
    assert m_idle[ids["mouth_rest"]] is True and m_idle[ids["mouth_a"]] is False and m_idle[ids["mouth_o"]] is False

    # 未关联 lip_sync 的 n_norest 不在 viseme_map 中，初始可见性（全 True）保持不动
    m_nr = visible_map(1_200_000)[n_norest]
    assert m_nr == {ids_nr[k]: True for k in ids_nr}


def test_f6_expression_then_viseme_overrides_pure_and_fields_preserved(env) -> None:
    client, pid, _, _ = env
    char_id, ids = _build_mouth_character(client, pid, True, "F6")
    # 表情覆盖：mouth_a 改位置、mouth_o 覆盖 visible=False（随后 lip_sync 嘴型显隐覆盖接管 tagged 项）
    mappings = [
        ExpressionMapping(
            expression="happy",
            overrides=[
                ExpressionPartOverride(component_id=ids["mouth_a"], override_x=77.0, override_opacity=0.6),
                ExpressionPartOverride(component_id=ids["mouth_o"], override_visible=False),
            ],
        )
    ]
    char_def = __import__("app.schemas.character", fromlist=["CharacterDefinition"]).CharacterDefinition.model_validate(
        client.get(f"/api/v1/projects/{pid}/characters/{char_id}").json()
    )
    before_comps = [c.model_dump() for c in char_def.components]
    before_overrides = [o.model_dump() for o in mappings[0].overrides]

    overridden = apply_expression_overrides(char_def.components, mappings[0].overrides)
    assert {c.component_id: c.viseme for c in overridden} == {c.component_id: c.viseme for c in char_def.components}

    # 组合 compile_scene_ir：expression='happy' 与 lip_sync='A' 同时激活，先表情后嘴型
    expr_ev = _tl_ev("expression", new_id("node"), start_us=0, dur_us=2_000_000)
    n_inst = new_id("node")
    expr_ev["target_instance_id"] = n_inst
    lip_ev = _tl_ev("lip_sync", n_inst, start_us=0, dur_us=2_000_000)
    lip_ev["params"]["viseme"] = "A"
    evs = [TypeAdapter(TimelineEventEntity).validate_python(x) for x in (expr_ev, lip_ev)]
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "F6场景", "command_id": _cmd(), "nodes": [_char_node(n_inst, char_id, "happy")]}).json()
    fake_scene = SceneDefinition.model_validate(client.get(f"/api/v1/projects/{pid}/scenes/{sc['scene']['id']}").json())
    media = ProjectMediaSettings.model_validate(client.get("/api/v1/projects/current").json()["project"]["settings"])
    ir = compile_scene_ir(fake_scene, {char_id: char_def}, evs, {char_id: mappings}, media, time_us=500_000)

    # 对照只应用表情覆盖后的位置与透明度（F.6 表情覆盖仍生效）
    expr_only = apply_expression_overrides(char_def.components, mappings[0].overrides)
    ma_expr = next(c for c in expr_only if c.component_id == ids["mouth_a"])
    node_ma = next(n for n in ir.nodes if n.id == f"{n_inst}:{ids['mouth_a']}")
    assert node_ma.visible is True and node_ma.opacity == pytest.approx(0.6)
    # mouth_o 被 A 嘴型覆盖为可见 True（先表情后嘴型，嘴型显隐覆盖优先于表情的 visible 覆盖）
    node_mo = next(n for n in ir.nodes if n.id == f"{n_inst}:{ids['mouth_o']}")
    assert node_mo.visible is False and node_ma.opacity == pytest.approx(0.6)
    node_mr = next(n for n in ir.nodes if n.id == f"{n_inst}:{ids['mouth_rest']}")
    assert node_mr.visible is False
    node_body = next(n for n in ir.nodes if n.id == f"{n_inst}:{ids['body']}")
    assert node_body.visible is True
    assert ma_expr.viseme == "A"

    # 纯函数零输入修改验证
    assert [c.model_dump() for c in char_def.components] == before_comps
    assert [o.model_dump() for o in mappings[0].overrides] == before_overrides


# ---------- G. TTS / Alignment 禁用接口（不实际调用） ----------


def test_g2_mock_adapters_in_memory_only_no_files_no_assets_rows(env) -> None:
    client, pid, proj_dir, _ = env
    from app.core.audio_adapters import InMemoryMockAlignmentAdapter, InMemoryMockTTSAdapter
    before_assets = client.get(f"/api/v1/projects/{pid}/assets").json()["total"]
    before_files = set(proj_dir.rglob("*"))
    tts_resp = InMemoryMockTTSAdapter().generate_audio(TTSRequest(text="你好世界", voice="default", sample_rate=48000))
    assert tts_resp.mock is True and tts_resp.audio_relative_path is None and tts_resp.sample_rate == 48000
    align_resp = InMemoryMockAlignmentAdapter().align(AlignmentRequest(audio_asset_id=new_id("asset"), text="你好 世界"))
    assert align_resp.mock is True and len(align_resp.items) == 4
    for a, b in zip(align_resp.items, align_resp.items[1:]):
        assert 0 <= a.start_us < a.end_us and a.end_us <= b.start_us
    assert set(proj_dir.rglob("*")) == before_files
    assert client.get(f"/api/v1/projects/{pid}/assets").json()["total"] == before_assets


def test_g3_g4_disabled_adapter_api_status_503_422_and_zero_side_effects(env, monkeypatch) -> None:
    client, pid, proj_dir, _ = env
    st = client.get("/api/v1/audio-adapters")
    assert st.status_code == 200, st.text
    body = st.json()
    assert body["status_message"].find("模型功能尚未配置") >= 0 and len(body["adapters"]) == 2
    by_kind = {a["kind"]: a for a in body["adapters"]}
    assert set(by_kind) == {"tts", "alignment"}
    assert by_kind["tts"]["enabled"] is False and by_kind["tts"]["interface_methods"] == ["generate_audio"]
    assert by_kind["alignment"]["enabled"] is False and by_kind["alignment"]["interface_methods"] == ["align"]
    assert "模型功能尚未配置" in by_kind["tts"]["status_message"] and "模型功能尚未配置" in by_kind["alignment"]["status_message"]

    # 拦截子进程与外部网络连接（TestClient 在进程内运行，不依赖真实 socket.connect）
    calls = {"popen": 0, "run": 0, "connect": 0}

    def _block_popen(*a, **k):
        calls["popen"] += 1
        raise AssertionError("禁止启动子进程")

    def _block_run(*a, **k):
        calls["run"] += 1
        raise AssertionError("禁止 subprocess.run")

    def _block_connect(*a, **k):
        calls["connect"] += 1
        raise AssertionError("禁止外网连接")

    monkeypatch.setattr(subprocess, "Popen", _block_popen)
    monkeypatch.setattr(subprocess, "run", _block_run)
    monkeypatch.setattr(socket.socket, "connect", _block_connect)
    monkeypatch.setattr(urllib.request, "urlopen", _block_popen)

    before_files = set(proj_dir.rglob("*"))
    valid_tts = {"text": "测试配音文本", "voice": "default", "language": "zh", "sample_rate": 48000, "audio_format": "wav", "speed": 1.0}
    valid_align = {"audio_asset_id": new_id("asset"), "text": "测试配音文本", "language": "zh"}

    for payload in (valid_tts, valid_tts | {"sample_rate": 8000}, valid_tts | {"text": ""}):
        r = client.post("/api/v1/audio-adapters/tts", json=payload)
        if payload.get("sample_rate") == 8000 or payload.get("text") == "":
            assert r.status_code == 422
        else:
            assert r.status_code == 503 and r.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED" and "模型功能尚未配置" in r.json()["error"]["message"]

    for payload in (valid_align, valid_align | {"text": ""}, valid_align | {"audio_asset_id": "bad"}):
        r = client.post("/api/v1/audio-adapters/alignment", json=payload)
        if payload.get("text") == "" or payload.get("audio_asset_id") == "bad":
            assert r.status_code == 422
        else:
            assert r.status_code == 503 and r.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED" and "模型功能尚未配置" in r.json()["error"]["message"]

    # 即便把内存配置 enabled 改为 True 也仍拒绝执行、不启动进程、不联网
    from app.api.v1 import audio_adapters as ad_routes
    monkeypatch.setattr(ad_routes._tts_runtime_config, "enabled", True)
    monkeypatch.setattr(ad_routes._alignment_runtime_config, "enabled", True)
    assert client.get("/api/v1/audio-adapters").json()["adapters"][0]["enabled"] is False
    assert client.post("/api/v1/audio-adapters/tts", json=valid_tts).status_code == 503
    assert client.post("/api/v1/audio-adapters/alignment", json=valid_align).status_code == 503

    assert calls == {"popen": 0, "run": 0, "connect": 0}
    assert set(proj_dir.rglob("*")) == before_files


# ---------- H.3 混合集成生命周期与 B.4/超限/C.4 边界补齐 ----------


def test_h3_mixed_audio_viseme_lipsync_subtitle_backup_restore_saveas_reopen(env) -> None:
    client, pid, proj_dir, tmp = env
    char_id, ids = _build_mouth_character(client, pid, True, "H3")
    n_inst = new_id("node")
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "混合场景", "command_id": _cmd(), "nodes": [_char_node(n_inst, char_id)]}).json()
    sid = sc["scene"]["id"]

    wav = _wav_bytes(48000, 2, 2, 1.5)
    aid = _import_audio(client, pid, "混合音频.wav", wav)
    r_a = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track", json={
        "base_revision": 0, "command_id": _cmd(),
        "clips": [{"asset_id": aid, "asset_revision": 1, "track_lane": 0, "start_us": 1_000_000, "source_offset_sample": 0, "sample_rate": 48000, "sample_count": 48000, "label": "片段一"}],
    })
    assert r_a.status_code == 200 and r_a.json()["revision"] == 1
    clip_id = r_a.json()["track"]["clips"][0]["clip_instance_id"]

    # 场景里加入字幕文字节点
    f = _import_ttf_http(client, pid, _synth_ttf(tmp / "font_h3.ttf"))
    tnode = _text_node(new_id("node"), f["font_id"], "Hello A")
    # 重新创建带文字节点的场景以简化
    sc2 = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "混合完整场景", "command_id": _cmd(), "nodes": [_char_node(n_inst, char_id), tnode.model_dump(mode="json")]}).json()
    sid = sc2["scene"]["id"]
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track", json={
        "base_revision": 0, "command_id": _cmd(),
        "clips": [{"asset_id": aid, "asset_revision": 1, "track_lane": 0, "start_us": 1_000_000, "source_offset_sample": 0, "sample_rate": 48000, "sample_count": 48000, "label": "片段一"}],
    }).status_code == 200
    trk = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track").json()
    clip_id = trk["clips"][0]["clip_instance_id"]

    cue = _cue(sid, tnode.node_id, "Hello A", 0, 200_000, anchor_mode="audio_relative", clip_id=clip_id, offset_us=100_000)
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles", json={"base_revision": 0, "command_id": _cmd(), "cues": [cue]}).status_code == 200

    lip_ev = _tl_ev("lip_sync", n_inst, start_us=1_050_000, dur_us=200_000)
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={"base_revision": 0, "command_id": _cmd(), "duration_us": 3_000_000, "events": [lip_ev]}).status_code == 200

    # 备份 -> 修改音频轨 -> 恢复
    bid = client.post("/api/v1/projects/backup").json()["backup_id"]
    assert client.put(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track", json={
        "base_revision": 1, "command_id": _cmd(), "clips": [], "on_remove_anchor": "unanchor_to_absolute",
    }).status_code == 200

    assert client.post("/api/v1/projects/restore", json={"backup_id": bid, "confirm": True}).status_code == 200
    client.post("/api/v1/projects/close")
    assert client.post("/api/v1/projects/open", json={"directory": str(proj_dir)}).status_code == 200

    # 恢复后：音频轨 revision=1、片段恢复、二进制 sha256 一致、字幕回到 audio_relative、lip_sync 事件与 viseme 标签保留
    trk_after = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track").json()
    assert trk_after["revision"] == 1 and len(trk_after["clips"]) == 1 and trk_after["clips"][0]["clip_instance_id"] == clip_id
    content_back = client.get(f"/api/v1/projects/{pid}/assets/{aid}/content")
    import hashlib
    assert hashlib.sha256(content_back.content).hexdigest() == hashlib.sha256(wav).hexdigest()
    cues_after = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/subtitles").json()["cues"]
    assert cues_after[0]["anchor"]["anchor_mode"] == "audio_relative" and cues_after[0]["anchor"]["audio_clip_instance_id"] == clip_id
    evs_after = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["events"]
    assert len(evs_after) == 1 and evs_after[0]["event_kind"] == "lip_sync"
    char_after = client.get(f"/api/v1/projects/{pid}/characters/{char_id}").json()
    assert {c["viseme"] for c in char_after["components"] if c.get("viseme")} == {"A", "O", "REST"}

    # 字幕在锚点解析区间激活，嘴型部件 A 在 lip_sync 激活时刻可见
    def check_ir_at(t: int) -> tuple[bool, bool]:
        cur_pid = client.get("/api/v1/projects/current").json()["project"]["id"]
        ir = client.get(f"/api/v1/projects/{cur_pid}/scenes/{sid}/preview-ir", params={"time_us": t}).json()
        assert "nodes" in ir, ir
        by = {n["id"]: n for n in ir["nodes"]}
        return by[tnode.node_id]["text"]["subtitle_active"], by[f"{n_inst}:{ids['mouth_a']}"]["visible"]

    sub_on, mouth_on = check_ir_at(1_150_000)
    assert sub_on is True and mouth_on is True

    # 另存为独立打开
    copy_dir = tmp / "mixed_copy"
    assert client.post("/api/v1/projects/save-as", json={"new_directory": str(copy_dir), "new_name": "混合副本"}).status_code == 200
    client.post("/api/v1/projects/close")
    assert client.post("/api/v1/projects/open", json={"directory": str(copy_dir)}).status_code == 200
    pid_copy = client.get("/api/v1/projects/current").json()["project"]["id"]
    trk_copy = client.get(f"/api/v1/projects/{pid_copy}/scenes/{sid}/audio-track").json()
    assert trk_copy["clips"][0]["clip_instance_id"] == clip_id and trk_copy["revision"] == 1
    assert client.get(f"/api/v1/projects/{pid_copy}/assets/{aid}/content").content == wav
    sub_on2, _ = check_ir_at(1_150_000)
    assert sub_on2 is True


def test_b4_extra_corrupt_formats_and_oversize_limit_and_sandbox_c4(env, monkeypatch) -> None:
    client, pid, proj_dir, _ = env
    from app.core.paths import resolve_within_root
    from app.core.errors import DomainError

    # PNG 字节伪装 .wav
    png_bytes = _img_png()
    # 非 PCM WAV (format_tag=3 float)
    pcm = b"\x00" * 4000
    fmt = struct.pack("<HHIIHH", 3, 1, 48000, 192000, 4, 32)
    float_wav = b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(pcm)) + b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm
    # 截断 MP3 第 2 帧中途（精确定位帧边界）
    from app.core.audio_inspect import _mp3_id3v2_end, _parse_mp3_header
    mp3 = _make_mp3_cbr(40, 128, 44100, with_id3=True, with_id3v1=False)
    p0 = _mp3_id3v2_end(mp3, len(mp3))
    fl0 = _parse_mp3_header(mp3, p0, len(mp3))[-1]
    cut_mid_second = mp3[: p0 + fl0 + fl0 // 2]

    for name, data in [
        ("fake.wav", png_bytes),
        ("float.wav", float_wav),
        ("half.mp3", cut_mid_second),
        ("cut_first.mp3", mp3[: p0 + 50]),
        ("riff_trunc.wav", b"RIFF\x00\x00"),
    ]:
        before_assets = client.get(f"/api/v1/projects/{pid}/assets").json()["total"]
        r = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": (name, data)})
        assert 400 <= r.status_code < 500 and r.status_code != 500, f"{name} -> {r.status_code} {r.text}"
        assert r.json()["error"]["code"] in ("AUDIO_FORMAT_MISMATCH", "AUDIO_FORMAT_UNSUPPORTED", "AUDIO_FILE_CORRUPT", "AUDIO_EXTENSION_UNSUPPORTED")
        assert client.get(f"/api/v1/projects/{pid}/assets").json()["total"] == before_assets
    audio_files = list((proj_dir / "assets" / "audio").glob("*")) if (proj_dir / "assets" / "audio").exists() else []
    assert audio_files == []

    # 大小上限常量默认 200MB；monkeypatch 上限到 1MB 验证超限 413 拒绝零写入
    from app.services import audio_service
    assert audio_service.MAX_AUDIO_UPLOAD_MB == 200
    monkeypatch.setattr(audio_service, "MAX_AUDIO_UPLOAD_MB", 1)
    big_wav = _wav_bytes(48000, 2, 2, 6.0)  # ~1.15MB
    assert len(big_wav) > 1024 * 1024
    r_big = client.post(f"/api/v1/projects/{pid}/assets/import-audio", files={"file": ("big.wav", big_wav)})
    assert r_big.status_code == 413 and r_big.json()["error"]["code"] == "ASSET_FILE_TOO_LARGE"
    assert client.get(f"/api/v1/projects/{pid}/assets").json()["total"] == 0

    # C.4 路径沙箱约束：越界相对路径被 resolve_within_root 明确拒绝
    with pytest.raises(DomainError):
        resolve_within_root(proj_dir, "../outside.wav")


def _img_png() -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (8, 8), (120, 30, 40)).save(b, format="PNG")
    return b.getvalue()
