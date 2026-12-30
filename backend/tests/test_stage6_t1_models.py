"""阶段 6-T1：通用模型适配器契约、插件注册、机器级配置、DPAPI 密钥、Mock 与禁用守卫验收。"""
from __future__ import annotations

import ast
import io
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from app.adapters.ai.base import (
    ImageGenerationAdapter,
    MultimodalAdapter,
    TextModelAdapter,
    ensure_adapter_enabled,
)
from app.adapters.model.common import MockImageParams, MockTextParams
from app.adapters.model.disabled_stubs import DisabledTextModelAdapter
from app.adapters.model.mock_adapters import MockImageGenerationAdapter, MockTextModelAdapter
from app.adapters.model.registry_factory import (
    PLUGIN_SPECS,
    build_model_plugin_registry,
    get_model_plugin_registry,
    list_model_plugin_infos,
)
from app.core.config import AppConfig
from app.core.dpapi import decrypt_secret, encrypt_secret, is_dpapi_supported, redact_secrets
from app.core.errors import DomainError
from app.main import create_app
from app.plugins.registry import DEFAULT_PLUGIN_CATEGORIES, PluginRegistration, PluginRegistry
from app.schemas.api import AdapterSwitchConfig
from app.schemas.base import BaseSchema
from app.schemas.model_adapter import (
    ModelAdapterProfile,
    ModelAdapterProfilePutRequest,
    TextGenerationRequest,
)
from app.schemas.system import GpuDeviceInfo, HardwareProfile
from app.services import model_config_service as mcs
from app.services.app_db_service import AppDbService

SECRET_1 = "sk-dvds-SUPERSECRET-9f8e7d6c5b4a"
SECRET_2 = "sk-dvds-SECONDSECRET-112233445566"
ROOT_DIR = Path(__file__).resolve().parents[2]


def _client(tmp_path: Path):
    cfg = AppConfig(dvds_home=str(tmp_path / "dvds_home"), enable_file_logging=False)
    return cfg, TestClient(create_app(config=cfg))


def _put_body(prof: dict | ModelAdapterProfile, **overrides):
    base = prof.model_dump(mode="json") if isinstance(prof, ModelAdapterProfile) else dict(prof)
    body = {
        "enabled": base["enabled"],
        "model_name": base["model_name"],
        "base_url": base.get("base_url", ""),
        "device": base.get("device", "cpu"),
        "vram_budget_mb": base.get("vram_budget_mb", 2048),
        "allow_cpu_fallback": base.get("allow_cpu_fallback", True),
        "timeout_sec": base.get("timeout_sec", 60),
        "seed": base.get("seed", 42),
        "temperature": base.get("temperature", 0.2),
        "api_key_env_var": base.get("api_key_env_var", ""),
        "plugin_name": base.get("plugin_name"),
        "api_key": None,
        "clear_api_key": False,
    }
    body.update(overrides)
    return body


def _hw_with_gpus(gpus: list[GpuDeviceInfo]) -> HardwareProfile:
    return HardwareProfile(
        cpu_logical_cores=12,
        total_memory_mb=32768,
        gpus=gpus,
        probed_at=datetime.now(timezone.utc),
    )


# ---------- 1. ABC 契约与插件注册 ----------

def test_mock_adapters_inherit_1a_abc_interfaces() -> None:
    m_text = MockTextModelAdapter(MockTextParams(purpose="generic", seed=7))
    m_img = MockImageGenerationAdapter(MockImageParams(width=128, height=128, seed=7))
    d_text = DisabledTextModelAdapter("deepseek")
    assert isinstance(m_text, TextModelAdapter)
    assert isinstance(d_text, TextModelAdapter)
    assert isinstance(m_img, ImageGenerationAdapter)
    assert not isinstance(m_text, MultimodalAdapter)


def test_adapter_switch_config_unchanged_defaults_and_writeonly() -> None:
    cfg = AdapterSwitchConfig()
    assert cfg.enabled is False and cfg.api_key == "" and cfg.provider == ""
    schema = AdapterSwitchConfig.model_json_schema()
    assert schema["properties"]["api_key"].get("writeOnly") is True
    with pytest.raises(ValidationError):
        AdapterSwitchConfig(unexpected_field=123)


def test_default_plugin_categories_unchanged_eight_items() -> None:
    assert len(DEFAULT_PLUGIN_CATEGORIES) == 8
    assert "ai_adapter" in DEFAULT_PLUGIN_CATEGORIES
    assert "tts_adapter" in DEFAULT_PLUGIN_CATEGORIES and "alignment_adapter" in DEFAULT_PLUGIN_CATEGORIES


def test_model_registry_registers_strict_plugins_with_semver() -> None:
    reg = build_model_plugin_registry()
    infos = list_model_plugin_infos(reg)
    assert len(infos) == len(PLUGIN_SPECS) == 9
    ai_list = reg.list_plugins("ai_adapter")
    assert len(ai_list) == 9
    for info in ai_list:
        assert info.category == "ai_adapter" and info.plugin_version == "1.0.0" and info.api_version == "1.0.0"
        reg_obj = reg.get("ai_adapter", info.name)
        assert issubclass(reg_obj.params_model, BaseSchema)
        assert reg_obj.params_model.model_config.get("extra") == "forbid"
        created = reg.create("ai_adapter", info.name, {})
        assert isinstance(created, (TextModelAdapter, ImageGenerationAdapter))


def test_registry_rejects_non_strict_params_and_version_mismatch() -> None:
    # 直接构造非 extra='forbid' 模型绕过 BaseSchema 默认，由 registry 拒绝
    from pydantic import ConfigDict

    class RealLoose(BaseSchema):
        model_config = ConfigDict(extra="allow")

    reg = build_model_plugin_registry()
    with pytest.raises(DomainError) as e1:
        reg.register(PluginRegistration("ai_adapter", "custom.loose", "1.0.0", "1.0.0", RealLoose, lambda p: p))
    assert e1.value.code == "PLUGIN_PARAMS_NOT_STRICT"
    with pytest.raises(DomainError) as e2:
        reg.register(PluginRegistration("ai_adapter", "mock.dsl_text", "1.0.0", "1.0.0", MockTextParams, lambda p: p))
    assert e2.value.code == "PLUGIN_DUPLICATE"
    with pytest.raises(DomainError) as e3:
        reg.register(PluginRegistration("ai_adapter", "custom.v2", "1.0.0", "2.0.0", MockTextParams, lambda p: p))
    assert e3.value.code == "PLUGIN_API_VERSION_MISMATCH"


# ---------- 2. Mock 与禁用守卫行为 ----------

def test_mock_text_direct_guard_and_determinism() -> None:
    m = MockTextModelAdapter(MockTextParams(purpose="generic", seed=99))
    with pytest.raises(DomainError) as e:
        m.generate("你好", AdapterSwitchConfig(enabled=False))
    assert e.value.code == "MODEL_NOT_ENABLED"
    out1 = m.generate("你好", AdapterSwitchConfig(enabled=True))
    out2 = m.generate("你好", AdapterSwitchConfig(enabled=True))
    assert out1 == out2 and "Mock" in out1 and "未调用" in out1


def test_mock_image_direct_guard_and_determinism_png_bytes() -> None:
    a = MockImageGenerationAdapter(MockImageParams(width=128, height=128, seed=5))
    b = MockImageGenerationAdapter(MockImageParams(width=128, height=128, seed=5))
    with pytest.raises(DomainError) as e:
        a.generate_image("森林少女", AdapterSwitchConfig(enabled=False))
    assert e.value.code == "MODEL_NOT_ENABLED"
    u1 = a.generate_image("森林少女", AdapterSwitchConfig(enabled=True))
    u2 = b.generate_image("森林少女", AdapterSwitchConfig(enabled=True))
    assert u1 == u2 and u1.startswith("data:image/png;base64,")


# ---------- 3. 机器级 API、密钥安全与落盘隔离 ----------

def test_overview_defaults_all_disabled_and_hardware_summary(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r = client.get("/api/v1/model-adapters/overview")
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["profiles"]) == 9
        assert all(p["enabled"] is False and p["has_api_key"] is False for p in body["profiles"])
        assert body["hardware_summary"]["cpu_logical_cores"] >= 1
        assert len(body["plugins"]) == 9
        # 默认读取不落盘创建密钥文件
        assert not (tmp_path / "dvds_home" / "secrets" / "model_api_keys.json").exists()


def test_mock_text_api_requires_enable_then_returns_deterministic_text(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r0 = client.post("/api/v1/model-adapters/text-generate", json={"profile_key": "text.mock_general", "prompt": "你好世界"})
        assert r0.status_code == 503 and r0.json()["error"]["code"] == "MODEL_NOT_ENABLED"
        put = client.put("/api/v1/model-adapters/profiles/text.mock_general", json=_put_body({"enabled": True, "model_name": "mock-text-v1"}))
        assert put.status_code == 200, put.text
        assert put.json()["enabled"] is True and put.json()["plugin_name"] == "mock.general_text"
        r1 = client.post("/api/v1/model-adapters/text-generate", json={"profile_key": "text.mock_general", "prompt": "你好世界", "seed": 11})
        r2 = client.post("/api/v1/model-adapters/text-generate", json={"profile_key": "text.mock_general", "prompt": "你好世界", "seed": 11})
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["mock"] is True and "Mock 模拟" in b1["notice"] and b1["text"] == r2.json()["text"]
        assert b1["device_used"] == "cpu" and len(b1["prompt_sha256"]) == 64


def test_mock_image_api_pure_memory_persisted_false_and_deterministic(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r0 = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.mock", "prompt": "测试图"})
        assert r0.status_code == 503 and r0.json()["error"]["code"] == "MODEL_NOT_ENABLED"
        put = client.put("/api/v1/model-adapters/profiles/image.mock", json=_put_body({"enabled": True, "model_name": "mock-image-v1"}))
        assert put.status_code == 200, put.text
        before_files = set(p for p in tmp_path.rglob("*") if p.is_file())
        r1 = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.mock", "prompt": "蓝色方块", "width": 128, "height": 192, "seed": 7})
        r2 = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.mock", "prompt": "蓝色方块", "width": 128, "height": 192, "seed": 7})
        r3 = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.mock", "prompt": "红色方块", "width": 128, "height": 192, "seed": 7})
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["mock"] is True and b1["persisted"] is False and b1["width"] == 128 and b1["height"] == 192
        assert b1["image_sha256"] == r2.json()["image_sha256"]
        assert b1["image_sha256"] != r3.json()["image_sha256"]
        raw = __import__("base64").b64decode(b1["image_data_uri"].split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as im:
            assert im.size == (128, 192) and im.format == "PNG"
        after_files = set(p for p in tmp_path.rglob("*") if p.is_file())
        png_files = [p for p in (after_files - before_files) if p.suffix.lower() == ".png"]
        assert png_files == [], f"Mock 生图不应在磁盘产生任何 PNG 文件：{png_files}"


def test_image_request_dimension_multiple_of_64_validation(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.mock", "prompt": "x", "width": 100, "height": 100})
        assert r.status_code == 422


def test_dpapi_roundtrip_and_secret_lifecycle_and_binary_scan(tmp_path: Path) -> None:
    assert is_dpapi_supported() is True
    enc = encrypt_secret(SECRET_1)
    assert SECRET_1 not in enc and decrypt_secret(enc) == SECRET_1
    assert decrypt_secret(encrypt_secret(SECRET_1)) == SECRET_1

    _cfg, client = _client(tmp_path)
    home = tmp_path / "dvds_home"
    with client:
        # 1) 设置密钥 + 启用外部桩
        r1 = client.put(
            "/api/v1/model-adapters/profiles/text.deepseek",
            json=_put_body({"enabled": True, "model_name": "deepseek-chat", "base_url": "https://api.deepseek.com"}, api_key=SECRET_1),
        )
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["has_api_key"] is True and b1["api_key_source"] == "dpapi_store"
        assert b1["api_key_masked"] == "****5b4a" and SECRET_1 not in r1.text
        assert "api_key" not in b1

        # 2) 落盘全文件字节扫描：DVDS_HOME 任何文件（app.db/wal/json/logs）不得含明文密钥
        for f in home.rglob("*"):
            if f.is_file():
                data = f.read_bytes()
                assert SECRET_1.encode("utf-8") not in data, f"密钥明文泄漏到磁盘文件：{f}"
        sec_json = json.loads((home / "secrets" / "model_api_keys.json").read_text(encoding="utf-8"))
        assert decrypt_secret(sec_json["text.deepseek"]["ciphertext_b64"]) == SECRET_1

        # 3) api_key=None 不修改已存密钥
        r2 = client.put("/api/v1/model-adapters/profiles/text.deepseek", json=_put_body(b1, timeout_sec=99))
        assert r2.status_code == 200 and r2.json()["timeout_sec"] == 99 and r2.json()["api_key_masked"] == "****5b4a"

        # 4) 覆盖密钥
        r3 = client.put("/api/v1/model-adapters/profiles/text.deepseek", json=_put_body(b1, api_key=SECRET_2))
        assert r3.status_code == 200 and r3.json()["api_key_masked"] == "****5566" and SECRET_2 not in r3.text
        assert SECRET_1.encode("utf-8") not in (home / "secrets" / "model_api_keys.json").read_bytes()

        # 5) 显式清除密钥（clear_api_key=True）
        r4 = client.put("/api/v1/model-adapters/profiles/text.deepseek", json=_put_body(b1, clear_api_key=True))
        assert r4.status_code == 200 and r4.json()["has_api_key"] is False and r4.json()["api_key_source"] == "none"
        assert not (home / "secrets" / "model_api_keys.json").exists()

        # 6) 空字符串也清除密钥
        client.put("/api/v1/model-adapters/profiles/text.deepseek", json=_put_body(b1, api_key=SECRET_2))
        r5 = client.put("/api/v1/model-adapters/profiles/text.deepseek", json=_put_body(b1, api_key=""))
        assert r5.status_code == 200 and r5.json()["has_api_key"] is False


def test_external_stub_rejects_even_when_enabled_with_base_url_and_key(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        put = client.put(
            "/api/v1/model-adapters/profiles/text.deepseek",
            json=_put_body({"enabled": True, "model_name": "deepseek-reasoner", "base_url": "https://api.deepseek.com/v1"}, api_key=SECRET_1),
        )
        assert put.status_code == 200 and put.json()["enabled"] is True
        r = client.post("/api/v1/model-adapters/text-generate", json={"profile_key": "text.deepseek", "prompt": "请写一段剧本"})
        assert r.status_code == 503 and r.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED"
        assert SECRET_1 not in r.text and "network_contacted" in r.text
        # 外部图像桩同样 503
        r_img = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.sdxl", "prompt": "castle"})
        assert r_img.status_code == 503 and r_img.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED"
        r_flux = client.post("/api/v1/model-adapters/image-generate", json={"profile_key": "image.flux", "prompt": "castle"})
        assert r_flux.status_code == 503 and r_flux.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED"


def test_direct_disabled_stub_raises_even_enabled_true() -> None:
    d = DisabledTextModelAdapter("openai_compatible")
    for enabled in (False, True):
        with pytest.raises(DomainError) as e:
            d.generate("hi", AdapterSwitchConfig(enabled=enabled, api_key=SECRET_1, base_url="https://example.invalid"))
        assert e.value.code == "MODEL_FEATURE_NOT_CONFIGURED" and SECRET_1 not in str(e.value.details)


def test_unknown_profile_key_and_plugin_capability_mismatch(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r1 = client.put("/api/v1/model-adapters/profiles/text.unknown", json=_put_body({"enabled": False, "model_name": "x"}))
        assert r1.status_code == 404 and r1.json()["error"]["code"] == "MODEL_PROFILE_UNKNOWN"
        r2 = client.put(
            "/api/v1/model-adapters/profiles/text.mock_general",
            json=_put_body({"enabled": True, "model_name": "x"}, plugin_name="mock.image"),
        )
        assert r2.status_code == 422 and r2.json()["error"]["code"] == "MODEL_CAPABILITY_MISMATCH"


def test_base_url_userinfo_or_query_secret_rejected(tmp_path: Path) -> None:
    for bad_url in (
        "https://user:pass@api.example.com/v1",
        "https://api.example.com/v1?api_key=123456",
        "ftp://api.example.com/v1",
        "not-a-url",
    ):
        with pytest.raises(ValidationError):
            ModelAdapterProfilePutRequest.model_validate(_put_body({"enabled": True, "model_name": "m"}, base_url=bad_url))
    _cfg, client = _client(tmp_path)
    with client:
        r = client.put("/api/v1/model-adapters/profiles/text.deepseek", json=_put_body({"enabled": True, "model_name": "m"}, base_url="https://u:p@api.example.com"))
        assert r.status_code == 422


def test_env_var_secret_source_and_never_returned_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DVDS_TEST_MODEL_KEY", SECRET_1)
    _cfg, client = _client(tmp_path)
    with client:
        r = client.put(
            "/api/v1/model-adapters/profiles/text.openai",
            json=_put_body({"enabled": True, "model_name": "custom"}, api_key_env_var="DVDS_TEST_MODEL_KEY"),
        )
        assert r.status_code == 200
        b = r.json()
        assert b["has_api_key"] is True and b["api_key_source"] == "env_var" and b["api_key_masked"] == "****5b4a"
        assert SECRET_1 not in r.text
    with pytest.raises(ValidationError):
        ModelAdapterProfilePutRequest.model_validate(_put_body({"enabled": False, "model_name": "m"}, api_key_env_var="bad-lower-env"))


def test_non_windows_platform_secret_store_rejected_without_plaintext_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.core.dpapi.os.name", "posix")
    assert is_dpapi_supported() is False
    with pytest.raises(DomainError) as e:
        encrypt_secret(SECRET_1)
    assert e.value.code == "MODEL_SECRET_STORE_UNSUPPORTED"
    assert not (tmp_path / "secrets").exists()


def test_corrupted_dpapi_cipher_fails_cleanly_without_leaking() -> None:
    with pytest.raises(DomainError) as e:
        decrypt_secret("bm90LXZhbGlkLWNpcGhlcg==")
    assert e.value.code == "MODEL_SECRET_DECRYPT_FAILED"
    assert e.value.details == {}


def test_config_persisted_in_app_db_kv_and_survives_service_restart(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home_restart"), enable_file_logging=False)
    appdb1 = AppDbService(cfg)
    prof_in = ModelAdapterProfilePutRequest.model_validate(_put_body({"enabled": True, "model_name": "mock-text-x", "seed": 123}, api_key=SECRET_1))
    pub = mcs.put_profile(appdb1, "text.mock_general", prof_in, get_hardware_profile_local(), get_model_plugin_registry())
    assert pub.seed == 123
    # 新 AppDbService 实例（模拟重启）
    appdb2 = AppDbService(AppConfig(dvds_home=str(tmp_path / "home_restart"), enable_file_logging=False))
    assert appdb2.db_path == appdb1.db_path
    prof_loaded = mcs.get_profile(appdb2, "text.mock_general")
    assert prof_loaded.enabled is True and prof_loaded.seed == 123 and prof_loaded.model_name == "mock-text-x"
    raw_kv = appdb2.get_model_adapter_profiles()
    assert json.dumps(raw_kv, ensure_ascii=False).find(SECRET_1) == -1


def get_hardware_profile_local() -> HardwareProfile:
    from app.services.system_service import get_hardware_profile

    return get_hardware_profile()


def test_local_self_test_never_contacts_network(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r1 = client.post("/api/v1/model-adapters/profiles/text.mock_general/test")
        r2 = client.post("/api/v1/model-adapters/profiles/text.deepseek/test")
        assert r1.status_code == 200 and r1.json()["checked_locally"] is True and r1.json()["network_contacted"] is False
        assert r2.status_code == 200 and r2.json()["network_contacted"] is False and "未接入" in r2.json()["message"]


# ---------- 4. 设备与显存预算解析 ----------

def test_resolve_device_cpu_and_cuda_budget_fallback() -> None:
    hw_nvidia = _hw_with_gpus([
        GpuDeviceInfo(name="NVIDIA GeForce RTX 4090", adapter_vendor="NVIDIA", dedicated_memory_mb=24564, is_virtual_adapter=False),
        GpuDeviceInfo(name="Intel(R) UHD Graphics 630", adapter_vendor="Intel Corporation", dedicated_memory_mb=1024, is_virtual_adapter=False),
    ])
    p_cpu = ModelAdapterProfile.model_validate({"profile_key": "text.mock_general", "capability": "text_model", "plugin_name": "mock.general_text", "provider": "mock_local", "model_name": "m", "device": "cpu"})
    assert mcs.resolve_device(p_cpu, hw_nvidia)[0] == "cpu"

    p_cuda = ModelAdapterProfile.model_validate({"profile_key": "text.mock_general", "capability": "text_model", "plugin_name": "mock.general_text", "provider": "mock_local", "model_name": "m", "device": "cuda", "vram_budget_mb": 4096, "allow_cpu_fallback": True})
    res = mcs.resolve_device(p_cuda, hw_nvidia)
    assert res[0] == "cuda" and res[1] is False


def test_resolve_device_gt730_vram_shortfall_fallback_and_strict_reject() -> None:
    # 本机 GT 730 2GB 场景：预算 8192MB 不够
    hw_730 = _hw_with_gpus([
        GpuDeviceInfo(name="NVIDIA GeForce GT 730", adapter_vendor="NVIDIA", dedicated_memory_mb=2048, is_virtual_adapter=False),
        GpuDeviceInfo(name="Intel(R) UHD Graphics 630", adapter_vendor="Intel Corporation", dedicated_memory_mb=1024, is_virtual_adapter=False),
    ])
    p = ModelAdapterProfile.model_validate({"profile_key": "text.mock_general", "capability": "text_model", "plugin_name": "mock.general_text", "provider": "mock_local", "model_name": "m", "device": "cuda", "vram_budget_mb": 8192, "allow_cpu_fallback": True})
    res = mcs.resolve_device(p, hw_730)
    assert res[0] == "cpu" and res[1] is True and "回退 CPU" in res[2]
    p_strict = p.model_copy(update={"allow_cpu_fallback": False})
    with pytest.raises(DomainError) as e:
        mcs.resolve_device(p_strict, hw_730)
    assert e.value.code == "MODEL_DEVICE_UNAVAILABLE"


def test_resolve_device_no_nvidia_and_virtual_gpu_excluded() -> None:
    hw_intel_only = _hw_with_gpus([
        GpuDeviceInfo(name="Intel(R) UHD Graphics 630", adapter_vendor="Intel Corporation", dedicated_memory_mb=1024),
        GpuDeviceInfo(name="NVIDIA GeForce GTX 1050 (Virtual Display)", adapter_vendor="NVIDIA", dedicated_memory_mb=4096, is_virtual_adapter=True),
    ])
    p = ModelAdapterProfile.model_validate({"profile_key": "text.mock_general", "capability": "text_model", "plugin_name": "mock.general_text", "provider": "mock_local", "model_name": "m", "device": "auto", "vram_budget_mb": 2048, "allow_cpu_fallback": True})
    assert mcs.resolve_device(p, hw_intel_only)[1] is True


def test_device_fallback_flag_reflected_in_text_generation_response(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        # 本机无论何种 GPU，把 budget 设为上限 131072MB 均必超 → 回退 cpu
        client.put(
            "/api/v1/model-adapters/profiles/text.mock_general",
            json=_put_body({"enabled": True, "model_name": "mock-text-v1", "device": "cuda", "vram_budget_mb": 131072, "allow_cpu_fallback": True}),
        )
        r = client.post("/api/v1/model-adapters/text-generate", json={"profile_key": "text.mock_general", "prompt": "设备测试"})
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["planned_device"] == "cpu" and b["device_used"] == "cpu" and b["device_fallback"] is True


# ---------- 5. 日志脱敏、静态 AST 审计与阶段 5 零回归 ----------

def test_redact_secrets_and_service_logs_do_not_leak_key(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _cfg, client = _client(tmp_path)
    assert redact_secrets(f"failed with key {SECRET_1}", [SECRET_1]) == "failed with key ***REDACTED***"
    with client, caplog.at_level(logging.DEBUG):
        r = client.put(
            "/api/v1/model-adapters/profiles/text.deepseek",
            json=_put_body({"enabled": True, "model_name": "deepseek-chat", "base_url": "https://api.deepseek.com"}, api_key=SECRET_1),
        )
        assert r.status_code == 200
        r2 = client.post("/api/v1/model-adapters/text-generate", json={"profile_key": "text.deepseek", "prompt": "hello"})
        assert r2.status_code == 503
    assert SECRET_1 not in caplog.text


def test_ast_audit_no_network_or_subprocess_in_model_adapter_modules() -> None:
    targets = [
        "backend/app/adapters/model/__init__.py",
        "backend/app/adapters/model/common.py",
        "backend/app/adapters/model/mock_adapters.py",
        "backend/app/adapters/model/disabled_stubs.py",
        "backend/app/adapters/model/registry_factory.py",
        "backend/app/services/model_config_service.py",
        "backend/app/api/v1/model_adapters.py",
        "backend/app/core/dpapi.py",
        "backend/app/schemas/model_adapter.py",
    ]
    forbidden_import_roots = {"socket", "httpx", "requests", "aiohttp", "subprocess", "urllib3"}
    for rel in targets:
        tree = ast.parse((ROOT_DIR / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_import_roots, f"{rel} 禁止导入网络/子进程模块 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden_import_roots, f"{rel} 禁止导入 {node.module}"
                if root == "urllib":
                    for alias in node.names:
                        assert alias.name != "request", f"{rel} 禁止导入 urllib.request"
            elif isinstance(node, ast.Call):
                fn = node.func
                fname = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id in ("subprocess", "os", "urllib"):
                    assert fname not in ("run", "Popen", "system", "popen", "urlopen"), f"{rel} 禁止调用 {fn.value.id}.{fname}"
                assert fname not in ("urlopen", "create_connection"), f"{rel} 禁止调用 {fname}"
        assert "urllib.request" not in (ROOT_DIR / rel).read_text(encoding="utf-8")


def test_stage5_tts_alignment_endpoints_still_503_unconfigured(tmp_path: Path) -> None:
    _cfg, client = _client(tmp_path)
    with client:
        r = client.get("/api/v1/audio-adapters")
        assert r.status_code == 200 and r.json()["status_message"] == "模型功能尚未配置"
        r_tts = client.post("/api/v1/audio-adapters/tts", json={"text": "测试"})
        assert r_tts.status_code == 503 and r_tts.json()["error"]["code"] == "MODEL_FEATURE_NOT_CONFIGURED"


def test_model_api_schema_registered_in_contracts_and_extra_forbid() -> None:
    import json as _json

    schema_dir = ROOT_DIR / "contracts" / "schemas"
    for name in ("ModelAdapterProfile", "ModelAdapterProfilePublic", "ModelAdapterProfilePutRequest", "ImageGenerationResponse"):
        data = _json.loads((schema_dir / f"{name}.json").read_text(encoding="utf-8"))
        assert data["additionalProperties"] is False
    put_schema = _json.loads((schema_dir / "ModelAdapterProfilePutRequest.json").read_text(encoding="utf-8"))
    assert put_schema["properties"]["api_key"]["writeOnly"] is True
    assert "api_key" not in put_schema.get("required", [])
