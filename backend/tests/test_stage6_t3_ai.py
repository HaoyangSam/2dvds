"""阶段 6-T3：AI 提案→强类型 DSL→预检→本地可撤销草稿→手动保存原子落生成记录后端闭环测试。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from app.core.config import AppConfig
from app.core.dsl_compiler import canonical_json_sha256
from app.db.connection import DB_FILENAME
from app.main import create_app
from fastapi.testclient import TestClient

from test_stage3_motion import _close, _open_client
from test_stage6_t2_dsl import _full_env, _pure_doc, _vid, _save_tl_body
from test_stage3_motion import _tl_ev

SECRET_KEY = "sk-dvds-SUPERSECRET-9f8e7d6c5b4a"


def _enable_profile(client: TestClient, profile_key: str, **overrides) -> dict:
    ov = client.get("/api/v1/model-adapters/overview")
    assert ov.status_code == 200, ov.text
    prof = next(p for p in ov.json()["profiles"] if p["profile_key"] == profile_key)
    body = {
        "enabled": True, "model_name": prof["model_name"], "base_url": prof["base_url"],
        "device": prof["device"], "vram_budget_mb": prof["vram_budget_mb"],
        "allow_cpu_fallback": prof["allow_cpu_fallback"], "timeout_sec": prof["timeout_sec"],
        "seed": prof["seed"], "temperature": prof["temperature"],
        "api_key_env_var": prof["api_key_env_var"],
    }
    body.update(overrides)
    r = client.put(f"/api/v1/model-adapters/profiles/{profile_key}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _propose(client: TestClient, pid: str, sid: str, prompt: str, profile_key: str = "text.mock_dsl", base_rev: int = 0, seed: int | None = None, extra: dict | None = None):
    body = {"prompt": prompt, "profile_key": profile_key, "base_timeline_revision": base_rev}
    if seed is not None:
        body["seed"] = seed
    if extra:
        body.update(extra)
    return client.post(f"/api/v1/projects/{pid}/scenes/{sid}/ai-timeline/propose", json=body)


def _origin_from_proposal(prop: dict, prompt: str, candidate_ids: list[str] | None = None) -> dict:
    meta = prop["adapter"]
    return {
        "origin_kind": "ai_prompt_dsl",
        "profile_key": "text.mock_dsl",
        "plugin_name": meta["plugin_name"],
        "provider": meta["provider"],
        "model_name": meta["model_name"],
        "mock": True,
        "device_used": meta["device_used"],
        "seed": prop["document"]["seed"],
        "prompt_text": prompt,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "dsl_document": prop["document"],
        "proposal_sha256": prop["proposal_sha256"],
        "candidate_event_ids": candidate_ids if candidate_ids is not None else [e["id"] for e in prop["proposed_events"]],
    }


def _ai_journal_rows(proj_dir: Path, op: str | None = None) -> list[tuple]:
    with sqlite3.connect(f"file:{proj_dir / DB_FILENAME}?mode=ro", uri=True) as c:
        if op is None:
            return c.execute("SELECT command_id, operation_type, revision_after FROM operation_journal ORDER BY rowid").fetchall()
        return c.execute("SELECT command_id, operation_type, revision_after FROM operation_journal WHERE operation_type=? ORDER BY rowid", (op,)).fetchall()


# ---------- 提案与适配器守卫 ----------

def test_t3_overview_nine_profiles_default_disabled(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "ov")
    try:
        r = env["client"].get("/api/v1/model-adapters/overview")
        assert r.status_code == 200
        profs = r.json()["profiles"]
        assert len(profs) == 9 and all(p["enabled"] is False for p in profs)
        assert not any(p["api_key_source"] == "manual" and p.get("api_key") for p in profs)
    finally:
        _close(env["client"])


def test_t3_mock_disabled_503_then_enable_propose_zero_write(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "pr0")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        r_off = _propose(client, pid, sid, "小明开心 持续0.5秒")
        assert r_off.status_code == 503 and r_off.json()["error"]["code"] == "MODEL_NOT_ENABLED"

        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒；小明右移100 持续0.6秒；镜头推近到1.2 持续0.5秒"
        r = _propose(client, pid, sid, prompt, seed=123)
        assert r.status_code == 200, r.text
        p = r.json()
        assert p["persisted"] is False and p["can_apply"] is True and p["adapter"]["mock"] is True
        assert p["adapter"]["device_used"] == "cpu" and "Mock 模拟，未调用真实模型" in p["notice"]
        assert len(p["proposal_sha256"]) == 64 and len(p["proposed_events"]) >= 3
        assert all(e["target_instance_id"] in (env["char_id"], "scene_camera") for e in p["proposed_events"])
        # 提案接口绝不写项目时间轴或生成记录
        assert _ai_journal_rows(proj_dir, "ai_generation_record") == [] and _ai_journal_rows(proj_dir, "save_scene_timeline") == []
        tl = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
        assert tl["revision"] == 0 and tl["events"] == []
    finally:
        _close(env["client"])


def test_t3_mock_proposal_deterministic_seed_and_prompt_sensitive(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "pr_det")
    try:
        client, pid, sid = env["client"], env["pid"], env["sid"]
        _enable_profile(client, "text.mock_dsl")
        r1 = _propose(client, pid, sid, "小明右移50 持续1秒", seed=42).json()
        r2 = _propose(client, pid, sid, "小明右移50 持续1秒", seed=42).json()
        r3 = _propose(client, pid, sid, "小明右移50 持续1秒", seed=99).json()
        assert r1["proposal_sha256"] == r2["proposal_sha256"] and r1["proposed_events"] == r2["proposed_events"]
        assert r1["proposed_events"][0]["id"] != r3["proposed_events"][0]["id"]
    finally:
        _close(env["client"])


def test_t3_mock_unparseable_prompt_422(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "pr_unp")
    try:
        client, pid, sid = env["client"], env["pid"], env["sid"]
        _enable_profile(client, "text.mock_dsl")
        r = _propose(client, pid, sid, "今天天气晴朗万里无云适合散步")
        assert r.status_code == 422 and r.json()["error"]["code"] == "AI_DSL_UNPARSEABLE"
    finally:
        _close(env["client"])


def test_t3_external_stub_enabled_still_503_model_feature_not_configured(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "ext")
    try:
        client, pid, sid = env["client"], env["pid"], env["sid"]
        _enable_profile(client, "text.deepseek", enabled=True, api_key="sk-local-test-only-123456")
        r = _propose(client, pid, sid, "小明开心", profile_key="text.deepseek")
        assert r.status_code == 503 and r.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED"
        # 响应不含密钥
        assert "sk-local-test-only-123456" not in r.text
    finally:
        _close(env["client"])


def test_t3_capability_mismatch_unknown_profile_and_stale_revision(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "badp")
    try:
        client, pid, sid = env["client"], env["pid"], env["sid"]
        r_img = _propose(client, pid, sid, "画一只猫", profile_key="image.mock")
        assert r_img.status_code == 422 and r_img.json()["error"]["code"] == "MODEL_CAPABILITY_MISMATCH"
        r_unknown = _propose(client, pid, sid, "小明开心", profile_key="text.not_exists")
        assert r_unknown.status_code == 404
        _enable_profile(client, "text.mock_dsl")
        r_stale = _propose(client, pid, sid, "小明开心", base_rev=99)
        assert r_stale.status_code == 409 and r_stale.json()["error"]["code"] == "REVISION_CONFLICT"
    finally:
        _close(env["client"])


def test_t3_propose_hard_overlap_returns_structured_can_apply_false(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "pconf")
    try:
        client, pid, sid = env["client"], env["pid"], env["sid"]
        existing = _tl_ev("motion", env["char_id"], start_us=0, dur_us=1_000_000, channel="position")
        s = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_pre_existing_tl", [existing]))
        assert s.status_code == 200, s.text
        _enable_profile(client, "text.mock_dsl")
        r = _propose(client, pid, sid, "小明右移100 持续0.5秒", base_rev=1)
        assert r.status_code == 200, r.text
        p = r.json()
        assert p["can_apply"] is False and any(c["code"] == "TIMELINE_OVERLAP_CONFLICT" for c in p["conflicts"])
        assert p["persisted"] is False
    finally:
        _close(env["client"])


# ---------- 手动保存原子落生成记录、幂等与对账 ----------

def test_t3_save_with_ai_origin_atomic_record_list_and_verify(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "sav1")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒；小明右移80 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        body = _save_tl_body(0, "cmd_ai_save_atomic_1", prop["proposed_events"], duration_us=1_000_000)
        body["ai_origin"] = _origin_from_proposal(prop, prompt)
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["committed"] is True and res["revision"] == 1 and res["idempotent_replay"] is False
        rec = res["ai_generation_record"]
        assert rec is not None and rec["record_id"].startswith("agr_") and rec["applied_event_ids"] == [e["id"] for e in prop["proposed_events"]]
        assert rec["timeline_revision_before"] == 0 and rec["timeline_revision"] == 1
        assert rec["context_summary"]["scene_revision"] >= 1 and len(rec["context_summary"]["node_refs"]) >= 1
        # 与普通时间轴保存账本同事务共存，合计恰好 2 行
        rows = _ai_journal_rows(proj_dir, "save_scene_timeline") + _ai_journal_rows(proj_dir, "ai_generation_record")
        assert len(rows) == 2 and {row[1] for row in rows} == {"save_scene_timeline", "ai_generation_record"}

        lst = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations").json()
        assert lst["total"] == 1 and lst["records"][0]["record_id"] == rec["record_id"]
        ver = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations/{rec['record_id']}/verify")
        assert ver.status_code == 200
        vb = ver.json()
        assert vb["proposal_hash_valid"] is True and vb["events_present_in_saved_timeline"] is True
        # 后续修改一个 AI 事件参数再普通保存 → verify 不报错，仅 detail 说明已修改且仍在时间轴
        evs = list(prop["proposed_events"])
        ev0 = dict(evs[0])
        ev0["params"] = {**ev0["params"], "expression": "sad"} if ev0["event_kind"] == "expression" else {**ev0["params"], "target_x": 999.0}
        evs[0] = ev0
        s2 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(1, "cmd_after_ai_manual_edit", evs))
        assert s2.status_code == 200, s2.text
        ver2 = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations/{rec['record_id']}/verify").json()
        assert ver2["proposal_hash_valid"] is True and ver2["current_timeline_revision"] == 2
    finally:
        _close(env["client"])


def test_t3_idempotent_replay_returns_same_record_without_duplicate_rows(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "sav2")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        body = _save_tl_body(0, "cmd_ai_idem_replay_001", prop["proposed_events"])
        body["ai_origin"] = _origin_from_proposal(prop, prompt)
        r1 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        r2 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r1.status_code == 200 and r2.status_code == 200, r2.text
        assert r2.json()["idempotent_replay"] is True
        assert r2.json()["ai_generation_record"]["record_id"] == r1.json()["ai_generation_record"]["record_id"]
        assert len(_ai_journal_rows(proj_dir, "ai_generation_record")) == 1
        assert len(_ai_journal_rows(proj_dir, "save_scene_timeline")) == 1
    finally:
        _close(env["client"])


def test_t3_plain_save_without_ai_origin_creates_no_ai_record(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "sav3")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        ev = _tl_ev("expression", env["char_id"], start_us=0, dur_us=500_000)
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=_save_tl_body(0, "cmd_plain_save_only_1", [ev]))
        assert r.status_code == 200, r.text
        assert r.json()["ai_generation_record"] is None
        assert _ai_journal_rows(proj_dir, "ai_generation_record") == []
    finally:
        _close(env["client"])


def test_t3_tampered_proposal_sha_rejected_and_full_rollback(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "tam1")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        origin = _origin_from_proposal(prop, prompt)
        origin["proposal_sha256"] = "0" * 64
        body = _save_tl_body(0, "cmd_tamper_proposal_01", prop["proposed_events"])
        body["ai_origin"] = origin
        before_j = _ai_journal_rows(proj_dir)
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "AI_PROPOSAL_INTEGRITY_MISMATCH"
        assert _ai_journal_rows(proj_dir) == before_j, "事务未完全回滚（账本残留）"
        tl = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
        assert tl["revision"] == 0 and tl["events"] == [], "伪造请求污染了时间轴事实表"
        # 失败后同 command_id 修正可正常提交（未消耗 command_id）
        body["ai_origin"]["proposal_sha256"] = prop["proposal_sha256"]
        r2 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r2.status_code == 200 and r2.json()["revision"] == 1
    finally:
        _close(env["client"])


def test_t3_tampered_prompt_sha_rejected_and_rollback(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "tam2")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prop = _propose(client, pid, sid, "小明开心 持续0.5秒").json()
        origin = _origin_from_proposal(prop, "真实提示词内容")
        origin["prompt_sha256"] = "1" * 64
        body = _save_tl_body(0, "cmd_tamper_prompt_001", prop["proposed_events"])
        body["ai_origin"] = origin
        before_j = _ai_journal_rows(proj_dir)
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "AI_PROPOSAL_INTEGRITY_MISMATCH"
        assert _ai_journal_rows(proj_dir) == before_j
    finally:
        _close(env["client"])


def test_t3_candidate_event_mismatch_422_and_rollback_both_missing_cases(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "tam3")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒；小明难过 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        # 1) candidate id 不在 DSL 重编译集合中
        o1 = _origin_from_proposal(prop, prompt, candidate_ids=[_vid("forged_candidate")])
        b1 = _save_tl_body(0, "cmd_bad_cand_000001", prop["proposed_events"])
        b1["ai_origin"] = o1
        r1 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=b1)
        assert r1.status_code == 422 and r1.json()["error"]["code"] == "AI_PROPOSAL_EVENT_MISMATCH"
        # 2) candidate id 在 DSL 中，但用户从保存列表里删掉了它
        o2 = _origin_from_proposal(prop, prompt)
        b2 = _save_tl_body(0, "cmd_bad_cand_000002", prop["proposed_events"][:1])
        b2["ai_origin"] = o2
        before_j = _ai_journal_rows(proj_dir)
        r2 = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=b2)
        assert r2.status_code == 422 and r2.json()["error"]["code"] == "AI_PROPOSAL_EVENT_MISMATCH"
        assert _ai_journal_rows(proj_dir) == before_j
        tl = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/timeline").json()
        assert tl["revision"] == 0
    finally:
        _close(env["client"])


def test_t3_manual_dsl_origin_kind_and_secret_redaction(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "man1")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        # 在机器级密钥库写入测试密钥（DPAPI 加密存于临时 DVDS_HOME）
        _enable_profile(client, "text.deepseek", enabled=False, api_key=SECRET_KEY)
        prompt_with_secret = f"手动外部剧本参考 {SECRET_KEY} 莫泄漏"
        doc = _pure_doc(items=[{
            "id": _vid("manual_dsl_1"), "kind": "motion", "target": env["char_id"], "start": "0", "duration": "1",
            "params": {"kind": "transform", "target_x": 456.0},
        }])
        cres = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/dsl/compile", json={"document": doc}).json()
        evs = cres["compile"]["events"]
        origin = {
            "origin_kind": "manual_dsl",
            "profile_key": "manual.dsl",
            "plugin_name": "manual.dsl_compiler",
            "provider": "local",
            "model_name": "external-script-dsl-v1",
            "mock": False,
            "device_used": "cpu",
            "seed": doc["seed"],
            "prompt_text": prompt_with_secret,
            "prompt_sha256": hashlib.sha256(prompt_with_secret.encode("utf-8")).hexdigest(),
            "dsl_document": doc,
            "proposal_sha256": canonical_json_sha256(doc),  # doc 经 Pydantic 规范化（rounding=None 等默认值补齐）后哈希，见下一行
        }
        # 按 Pydantic 规范化后的完整字段构造 origin
        from app.schemas.dsl import AnimationDslDocument
        canon_doc = AnimationDslDocument.model_validate(doc).model_dump(mode="json")
        origin["dsl_document"] = canon_doc
        origin["candidate_event_ids"] = [evs[0]["id"]]
        origin["proposal_sha256"] = canonical_json_sha256(canon_doc)
        body = _save_tl_body(0, "cmd_manual_dsl_save_01", evs, duration_us=1_000_000)
        body["ai_origin"] = origin
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r.status_code == 200, r.text
        rec = r.json()["ai_generation_record"]
        assert rec["origin_kind"] == "manual_dsl" and rec["applied_event_ids"] == [evs[0]["id"]]
        assert SECRET_KEY not in rec["prompt_text"] and "REDACTED" in rec["prompt_text"]
        lst_text = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations").text
        assert SECRET_KEY not in lst_text, "生成记录列表泄漏了明文密钥"
        ver = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations/{rec['record_id']}/verify").json()
        assert ver["proposal_hash_valid"] is True and ver["events_present_in_saved_timeline"] is True
    finally:
        _close(env["client"])


def test_t3_server_ignores_client_fabricated_context_summary(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "ctx1")
    try:
        client, pid, sid = env["client"], env["pid"], env["sid"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        origin = _origin_from_proposal(prop, prompt)
        origin["context_summary"] = {"scene_id": "fake_scene", "scene_revision": 9999, "fps_num": 1, "fps_den": 1, "node_refs": [], "audio_clip_refs": []}
        body = _save_tl_body(0, "cmd_fabricated_ctx_01", prop["proposed_events"])
        body["ai_origin"] = origin
        r = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert r.status_code == 200, r.text
        ctx = r.json()["ai_generation_record"]["context_summary"]
        assert ctx["scene_id"] == sid and ctx["scene_revision"] != 9999 and ctx["fps_num"] != 1
    finally:
        _close(env["client"])


def test_t3_close_and_reopen_preserves_generation_records_and_verify(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "reop")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        body = _save_tl_body(0, "cmd_reopen_ai_rec_01", prop["proposed_events"])
        body["ai_origin"] = _origin_from_proposal(prop, prompt)
        s = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert s.status_code == 200, s.text
        rid = s.json()["ai_generation_record"]["record_id"]
        c = client.post("/api/v1/projects/close")
        assert c.status_code == 200
        o = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
        assert o.status_code == 200, o.text
        lst = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations").json()
        assert lst["total"] == 1 and lst["records"][0]["record_id"] == rid
        v = client.post(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations/{rid}/verify").json()
        assert v["proposal_hash_valid"] is True and v["events_present_in_saved_timeline"] is True
    finally:
        _close(env["client"])


def test_t3_save_as_copy_has_no_generation_records_while_source_keeps_them(tmp_path: Path) -> None:
    env = _full_env(tmp_path, "sasrc")
    try:
        client, pid, sid, proj_dir = env["client"], env["pid"], env["sid"], env["proj_dir"]
        _enable_profile(client, "text.mock_dsl")
        prompt = "小明开心 持续0.5秒"
        prop = _propose(client, pid, sid, prompt).json()
        body = _save_tl_body(0, "cmd_save_as_src_ai_1", prop["proposed_events"])
        body["ai_origin"] = _origin_from_proposal(prop, prompt)
        s = client.put(f"/api/v1/projects/{pid}/scenes/{sid}/timeline", json=body)
        assert s.status_code == 200, s.text
        src_copy_saved = s.json()["ai_generation_record"]["record_id"]
        sa_dir = tmp_path / "sa_copy_dest"
        sa = client.post("/api/v1/projects/save-as", json={"new_directory": str(sa_dir), "new_name": "AI副本项目"})
        assert sa.status_code == 200, sa.text
        cur_after = client.get("/api/v1/projects/current").json()["project"]
        # save-as 后当前打开项目可能是源也可能是副本，两种情况都显式打开各自项目核验
        client.post("/api/v1/projects/close")
        o_copy = client.post("/api/v1/projects/open", json={"directory": str(sa_dir)})
        assert o_copy.status_code == 200, o_copy.text
        copy_pid = o_copy.json()["project"]["id"]
        lst_copy = client.get(f"/api/v1/projects/{copy_pid}/scenes/{sid}/ai-generations")
        assert lst_copy.status_code == 200 and lst_copy.json()["total"] == 0, "副本应按既定边界清空 operation_journal 生成记录"
        # 副本时间轴事件本身仍在（不丢数据）
        tl_copy = client.get(f"/api/v1/projects/{copy_pid}/scenes/{sid}/timeline").json()
        assert len(tl_copy["events"]) == len(prop["proposed_events"])
        # 源项目记录完好
        client.post("/api/v1/projects/close")
        o_src = client.post("/api/v1/projects/open", json={"directory": str(proj_dir)})
        assert o_src.status_code == 200
        lst_src = client.get(f"/api/v1/projects/{pid}/scenes/{sid}/ai-generations").json()
        assert lst_src["total"] == 1 and lst_src["records"][0]["record_id"] == src_copy_saved
        _ = cur_after
    finally:
        _close(env["client"])
