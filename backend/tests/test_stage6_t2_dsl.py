"""阶段 6-T2：外部剧本 Animation DSL 编译内核、跨语言向量与纯预览 API 验收。"""
from __future__ import annotations

import ast
import hashlib
import json
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from app.core.config import AppConfig
from app.core.errors import DomainError
from app.core.external_dsl import canonical_json_sha256, compile_external_dsl, compile_external_script_to_dsl
from app.core.timeline_eval import evaluate_timeline_at, resolve_event_bounds_us
from app.db.connection import DB_FILENAME, open_connection
from app.main import create_app
from app.schemas.base import new_id
from app.schemas.timeline import TimelineEventEntity
from app.schemas.scene import CameraState, SceneNode
from test_stage3_motion import _char_node, _create_char_with_2parts, _img_node, _upload_img
from test_stage4_api import _import_ttf_http, _synth_ttf, _text_node
from test_stage5_t2_audio_api import _clip_in, _import_audio, _save_audio, _wav

ROOT_DIR = Path(__file__).resolve().parents[2]
EV_ADAPTER: TypeAdapter = TypeAdapter(TimelineEventEntity)


def _err_code(r) -> str:
    return r.json()["error"]["code"]


def _cmd() -> str:
    return "cmd_s6_" + uuid.uuid4().hex[:20]


def _tree_sha_map(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig(dvds_home=str(tmp_path / "isolated_home"), enable_file_logging=False)
    with TestClient(create_app(config=cfg)) as client:
        r = client.post("/api/v1/projects", json={"directory": str(tmp_path / "proj"), "name": "阶段6-T2测试"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        proj_dir = tmp_path / "proj"
        yield client, pid, proj_dir, tmp_path


def _build_full_scene(client: TestClient, pid: str, work: Path):
    aid = _upload_img(client, pid, "body.png", (120, 90, 60))
    char = _create_char_with_2parts(client, pid, aid, aid)
    f = _import_ttf_http(client, pid, _synth_ttf(work / f"synth_{uuid.uuid4().hex[:6]}.ttf"))
    fid = f["font_id"]
    cid_node = new_id("node")
    tid_node = new_id("node")
    prop_nid = new_id("node")
    nodes = [
        _char_node(cid_node, char["id"], "normal"),
        _img_node(prop_nid, "prop_image", aid, name="道具"),
        _text_node(tid_node, fid, "你好世界，今天开始制作动画。", bw=800.0).model_dump(mode="json"),
    ]
    # text node id 必须满足 ID_PATTERN，new_id('node') 已符合
    sc = client.post(f"/api/v1/projects/{pid}/scenes", json={"name": "DSL场景", "nodes": nodes, "command_id": _cmd()})
    assert sc.status_code == 200, sc.text
    sid = sc.json()["scene"]["id"]

    # 导入音频并保存音频轨片段（起点 1.5s）
    ar = _import_audio(client, pid, "voice.wav", _wav(48000, 1, 2, 2.0))
    assert ar.status_code == 200, ar.text
    audio_aid = ar.json()["asset"]["asset_id"]
    sr = _save_audio(client, pid, sid, 0, [_clip_in(audio_aid, lane=0, start_us=1_500_000, sr=48000, count=96000, label="对白片段")])
    assert sr.status_code == 200, sr.text
    tv = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/audio-track").json()
    clip_id = tv["clips"][0]["clip_instance_id"]
    return sid, cid_node, tid_node, prop_nid, clip_id


# ==================== 1. 黄金向量与纯内核 ====================


def test_all_shared_golden_vectors_python_side_and_input_immutability() -> None:
    data = json.loads((ROOT_DIR / "contracts/vectors/external_dsl_vectors.json").read_text(encoding="utf-8"))
    vecs = data["vectors"]
    assert len(vecs) == 18
    for v in vecs:
        snap = json.dumps({"d": v["dsl"], "s": v["script"]}, ensure_ascii=False, sort_keys=True)
        if v["expect_error"]:
            with pytest.raises(DomainError) as e:
                py_dsl = compile_external_script_to_dsl(v["script"]).model_dump(mode="json") if v["script"] is not None else v["dsl"]
                compile_external_dsl(
                    py_dsl,
                    nodes=[SimpleNamespace(**n) for n in v["nodes"]],
                    fps_num=v["fps_num"], fps_den=v["fps_den"],
                    audio_anchor_starts_us=v["audio_anchor_starts_us"], duration_us=v["duration_us"],
                )
            assert e.value.code == v["expect_error"], f"{v['name']} 实际 {e.value.code} != {v['expect_error']}"
        else:
            py_dsl = compile_external_script_to_dsl(v["script"]).model_dump(mode="json") if v["script"] is not None else v["dsl"]
            canon, dur, softs = compile_external_dsl(
                py_dsl,
                nodes=[SimpleNamespace(**n) for n in v["nodes"]],
                fps_num=v["fps_num"], fps_den=v["fps_den"],
                audio_anchor_starts_us=v["audio_anchor_starts_us"], duration_us=v["duration_us"],
            )
            ev_json = [e.model_dump(mode="json") for e in canon]
            assert dur == v["expected"]["duration_us"], v["name"]
            assert ev_json == v["expected"]["events"], v["name"]
            assert [s.model_dump(mode="json") for s in softs] == v["expected"]["soft_overlaps"], v["name"]
            assert canonical_json_sha256([e["id"] for e in ev_json]) == v["expected"]["event_ids_sha256"]
        assert json.dumps({"d": v["dsl"], "s": v["script"]}, ensure_ascii=False, sort_keys=True) == snap


def test_audio_relative_span_start_zero_and_resolved_bounds_formula() -> None:
    data = json.loads((ROOT_DIR / "contracts/vectors/external_dsl_vectors.json").read_text(encoding="utf-8"))
    v = next(x for x in data["vectors"] if x["name"] == "audio_relative_offset_and_lipsync_cues")
    nodes = [SimpleNamespace(**n) for n in v["nodes"]]
    canon, _dur, _softs = compile_external_dsl(v["dsl"], nodes=nodes, fps_num=v["fps_num"], fps_den=v["fps_den"], audio_anchor_starts_us=v["audio_anchor_starts_us"])
    for ev in canon:
        if ev.anchor.anchor_mode == "audio_relative":
            s, e = resolve_event_bounds_us(ev, v["fps_num"], v["fps_den"], v["audio_anchor_starts_us"])
            assert int(s) == v["audio_anchor_starts_us"][ev.anchor.audio_clip_instance_id] + ev.anchor.offset_us
            if ev.span.mode == "microsecond":
                assert ev.span.start_us == 0 and int(s) - ev.anchor.offset_us == v["audio_anchor_starts_us"][ev.anchor.audio_clip_instance_id]


def test_external_script_rule_importer_recompiles_to_identical_events() -> None:
    script = {
        "title": "剧本测试", "default_shot_duration": "1.2",
        "default_character_target": "char_" + "1" * 32, "default_subtitle_target": "text_" + "2" * 32,
        "shots": [{"dialogue": "第一句", "expression": "normal"}, {"dialogue": "第二句", "expression": "happy"}],
    }
    doc1 = compile_external_script_to_dsl(script)
    doc2 = compile_external_script_to_dsl(script)
    assert doc1.model_dump(mode="json") == doc2.model_dump(mode="json")
    # 顺序镜头游标 0 与 1.2s，字幕不重叠
    nodes = [SimpleNamespace(node_id="char_" + "1" * 32, node_kind="character_instance"), SimpleNamespace(node_id="text_" + "2" * 32, node_kind="text")]
    canon, _d, _s = compile_external_dsl(doc1, nodes=nodes, fps_num=24, fps_den=1)
    tw = [e for e in canon if e.channel == "typewriter"]
    starts = sorted(span_start for span_start in [e.span.start_us for e in tw])
    assert starts == [0, 1_200_000]


# ==================== 2. 纯预览 API：绝不写库/推进 revision/改文件 ====================


def test_dsl_preview_api_pure_readonly_zero_db_or_file_changes(env) -> None:
    client, pid, proj_dir, tmp = env
    sid, cid, tid, prid, clip_id = _build_full_scene(client, pid, tmp)
    tl_before = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
    scene_before = client.get(f"/api/v1/projects/{pid}/scenes/{sid}").json()
    proj_rev_before = client.get("/api/v1/projects/current").json()["project"]["revision"]

    # 先落一版普通时间轴（确保 scene_timelines 行存在、revision=1），再验证预览完全不改它
    save0 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json={
        "base_revision": tl_before["revision"], "command_id": _cmd(), "duration_us": 2_000_000,
        "events": [{"id": new_id("evt"), "event_kind": "motion", "target_instance_id": prid, "track_id": "t", "channel": "position", "span": {"mode": "microsecond", "start_us": 0, "duration_us": 500_000}, "anchor": {"anchor_mode": "absolute", "audio_clip_instance_id": None, "offset_us": 0}, "priority": 0, "allow_overlap": False, "easing": "linear", "params": {"kind": "transform", "target_x": 50}}],
    })
    assert save0.status_code == 200, save0.text
    tl_stored = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
    assert tl_stored["revision"] == 1

    dsl = {"schema_version": "1.0", "meta": {"title": "API纯预览"}, "events": [
        {"type": "motion", "target": cid, "channel": "position", "start": 0.5, "duration": 0.5, "target_x": 420},
        {"type": "expression", "target": cid, "expression": "angry", "start": 0.5, "duration": 0.6},
        {"type": "subtitle", "target": tid, "text": "你好", "start": 0.1, "duration": 0.4, "anchor": {"mode": "audio_relative", "clip_id": clip_id}, "highlight": {"from_char": 0, "to_char": 2, "color": {"r": 1, "g": 0.2, "b": 0.2, "a": 1}}},
    ]}
    # 注意 audio_relative 的 start 是相对片段起点的偏移（0.1s 对应 1.6s 绝对起点：1.5s + 0.1s）
    dsl["events"][2]["start"] = "0.1"

    before_hashes = _tree_sha_map(proj_dir)
    with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
        db_rows_before = list(conn.execute("SELECT scene_id, duration_us, events_json, revision, updated_at FROM scene_timelines ORDER BY scene_id"))
        journal_before = list(conn.execute("SELECT command_id, operation_type, revision_after FROM operation_journal ORDER BY command_id"))

    for _ in range(3):
        r = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/dsl/preview", json={"dsl": dsl, "base_revision": 1})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["persisted"] is False and body["preflight_ok"] is True and body["revision_matches"] is True
        assert body["event_count"] == 4 and len(body["events"]) == 4
        assert body["current_revision"] == 1
        assert body["duration_us"] == 2_000_000  # 音频片段 1.5s + 字幕偏移 0.1s + 时长 0.4s = 2.0s

    # 校验纯预览返回的事件直接求值可得到预期坐标
    parsed_evs = [EV_ADAPTER.validate_python(e) for e in body["events"]]
    eval_at = evaluate_timeline_at(parsed_evs, [SceneNode(**n) for n in scene_before["nodes"]], CameraState(**scene_before["camera"]), time_us=1_050_000, fps_num=24, fps_den=1, audio_anchor_starts_us={clip_id: 1_500_000})
    m = next(m for m in eval_at.motions if m.node_id == cid)
    assert m.x == pytest.approx(420.0)

    after_hashes = _tree_sha_map(proj_dir)
    assert after_hashes == before_hashes, "DSL 纯预览不得新增、删除或修改任何项目文件（含 JSON 快照）"
    with closing(open_connection(proj_dir / DB_FILENAME)) as conn:
        assert list(conn.execute("SELECT scene_id, duration_us, events_json, revision, updated_at FROM scene_timelines ORDER BY scene_id")) == db_rows_before
        assert list(conn.execute("SELECT command_id, operation_type, revision_after FROM operation_journal ORDER BY command_id")) == journal_before
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"] == 1
    assert client.get("/api/v1/projects/current").json()["project"]["revision"] == proj_rev_before


def test_dsl_preview_stale_base_revision_reported_not_written(env) -> None:
    client, pid, _proj_dir, tmp = env
    sid, cid, _tid, _prid, _clip = _build_full_scene(client, pid, tmp)
    r = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/dsl/preview", json={
        "base_revision": 99,
        "dsl": {"events": [{"type": "expression", "target": cid, "expression": "happy", "start": 0}]},
    })
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["preflight_ok"] is False and b["revision_matches"] is False
    assert any(i["code"] == "REVISION_CONFLICT" for i in b["issues"])
    assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["revision"] == 0


def test_dsl_preview_error_status_codes_and_clean_db(env) -> None:
    client, pid, proj_dir, tmp = env
    sid, cid, tid, _prid, clip_id = _build_full_scene(client, pid, tmp)
    base_url = f"/api/v1/projects/{pid}/scenes/{sid}/dsl/preview"

    cases = [
        ({"events": [{"type": "motion", "target": cid, "channel": "position", "start": 0, "duration": 1, "target_x": 1, "extra_k": 1}]}, 422, "REQUEST_VALIDATION_ERROR"),
        ({"events": [{"type": "motion", "target": cid, "channel": "position", "start": "0.1234567", "duration": 1, "target_x": 1}]}, 422, "TIME_PRECISION_OVERFLOW"),
        ({"events": [{"type": "motion", "target": cid, "channel": "position", "start": 0, "duration": 1, "target_x": 1}, {"type": "motion", "target": cid, "channel": "position", "start": 0.5, "duration": 1, "target_x": 2}]}, 409, "TIMELINE_OVERLAP_CONFLICT"),
        ({"events": [{"type": "motion", "target": "node_" + "0" * 32, "channel": "position", "start": 0, "duration": 1, "target_x": 1}]}, 422, "TIMELINE_TARGET_NOT_FOUND"),
        ({"events": [{"type": "expression", "target": tid, "expression": "sad", "start": 0}]}, 422, "TIMELINE_TARGET_TYPE_MISMATCH"),
        ({"events": [{"type": "lip_sync", "target": cid, "viseme": "A", "start": 0, "anchor": {"mode": "audio_relative", "clip_id": "acl_missing_" + "1"*32}}]}, 409, "AUDIO_ANCHOR_UNRESOLVED"),
        ({"events": [{"type": "lip_sync", "target": cid, "viseme": "A", "start": 0, "anchor": {"mode": "audio_relative", "clip_id": clip_id}}, {"type": "lip_sync", "target": cid, "viseme": "I", "start": 0.1, "anchor": {"mode": "audio_relative", "clip_id": clip_id}}]}, 409, "TIMELINE_OVERLAP_CONFLICT"),
    ]
    for dsl, expected_http, expected_code in cases:
        r = client.post(base_url, json={"dsl": dsl, "base_revision": 0})
        assert r.status_code == expected_http and _err_code(r) == expected_code, f"{expected_code} -> {r.status_code} {r.text[:200]}"
        # 失败预览不消耗 command_id、不写任何时间轴行
        assert client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()["exists"] is False

    # 不同 project_id 拒绝
    r_wrong = client.post(f"/api/v1/projects/proj_wrong/scenes/{sid}/dsl/preview", json={"dsl": {"events": [{"type": "expression", "target": cid, "expression": "happy", "start": 0}]}})
    assert r_wrong.status_code in (400, 404, 409)


def test_dsl_from_script_preview_roundtrip_and_validation(env) -> None:
    client, pid, proj_dir, tmp = env
    sid, cid, tid, _prid, clip_id = _build_full_scene(client, pid, tmp)
    before_hashes = _tree_sha_map(proj_dir)
    script = {
        "title": "剧本导入测试", "default_shot_duration": "1.0",
        "default_character_target": cid, "default_subtitle_target": tid,
        "shots": [
            {"dialogue": "开场白。", "expression": "happy"},
            {"dialogue": "跟着音频。", "expression": "surprised", "audio_clip_id": clip_id, "duration": "0.6"},
        ],
    }
    r = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/dsl/from-script", json={"script": script, "base_revision": 0})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["persisted"] is False and b["event_count"] == 4  # 2 字幕打字机 + 2 表情
    # 生成的规范化 dsl_document 重新提交 dsl/preview 得到完全一致的事件与 dsl_sha256
    r2 = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/dsl/preview", json={"dsl": b["dsl_document"], "base_revision": 0})
    assert r2.status_code == 200
    assert r2.json()["events"] == b["events"] and r2.json()["dsl_sha256"] == b["dsl_sha256"]
    assert _tree_sha_map(proj_dir) == before_hashes

    bad = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/dsl/from-script", json={"script": {"shots": []}, "base_revision": 0})
    assert bad.status_code == 422 and _err_code(bad) in ("DSL_SCRIPT_INVALID", "REQUEST_VALIDATION_ERROR")


def test_dsl_core_ast_purity_no_io_time_random_network() -> None:
    src = (ROOT_DIR / "backend/app/core/external_dsl.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    banned_imports = {"sqlite3", "socket", "requests", "httpx", "subprocess", "random", "uuid", "os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] not in banned_imports, f"DSL 内核禁止导入 {a.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned_imports, f"DSL 内核禁止导入 {node.module}"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id != "open", "DSL 内核禁止 open() 文件写入"
    assert "datetime.now" not in src and "time.time" not in src
