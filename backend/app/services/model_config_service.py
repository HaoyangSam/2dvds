"""机器级模型适配器配置、DPAPI 密钥存储、设备预算解析与适配器调用服务（零外部网络调用）。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.adapters.ai.base import ImageGenerationAdapter, TextModelAdapter
from app.adapters.model.common import DisabledModelParams, MockImageParams, MockTextParams
from app.adapters.model.registry_factory import (
    PLUGIN_SPECS,
    get_model_plugin_registry,
    list_model_plugin_infos,
)
from app.core.atomic_io import read_json_file, write_json_atomic
from app.core.dpapi import DPAPI_FORMAT_TAG, decrypt_secret, encrypt_secret, is_dpapi_supported, redact_secrets
from app.core.errors import DomainError
from app.plugins.registry import PluginRegistry
from app.schemas.api import AdapterSwitchConfig
from app.schemas.model_adapter import (
    GpuSummaryItem,
    ImageGenerationRequest,
    ImageGenerationResponse,
    ModelAdapterProfile,
    ModelAdapterProfilePublic,
    ModelAdapterProfilePutRequest,
    ModelConnectionTestResult,
    ModelHardwareSummary,
    ModelProfileListResponse,
    TextGenerationRequest,
    TextGenerationResponse,
)
from app.schemas.system import GpuDeviceInfo, HardwareProfile
from app.services.app_db_service import AppDbService

MODEL_NOT_ENABLED_NOTICE = "Mock 模拟，未调用真实模型"
MOCK_IMAGE_NOTICE = "Mock 模拟图像（纯内存 PNG 生成），未调用真实模型，不写入素材库或项目目录"

# (profile_key, plugin_name)
PROFILE_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("text.mock_dsl", "mock.dsl_text"),
    ("text.mock_general", "mock.general_text"),
    ("text.deepseek", "deepseek.text"),
    ("text.openai", "openai_compat.text"),
    ("text.kimi", "kimi.text"),
    ("text.gemini", "gemini.text"),
    ("image.mock", "mock.image"),
    ("image.sdxl", "sdxl.image"),
    ("image.flux", "flux.image"),
)
DEFAULT_PROFILE_MAP: dict[str, str] = dict(PROFILE_DEFAULTS)


def _sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def is_cuda_candidate_gpu(g: GpuDeviceInfo) -> bool:
    if g.is_virtual_adapter:
        return False
    v = (g.adapter_vendor or "").lower()
    n = (g.name or "").lower()
    if any(bad in v or bad in n for bad in ("microsoft", "vmware", "virtualbox", "remote", "basic display")):
        return False
    return ("nvidia" in v or "nvidia" in n or "geforce" in n or "rtx " in n or "gtx " in n)


def build_hardware_summary(hw: HardwareProfile) -> ModelHardwareSummary:
    items = [
        GpuSummaryItem(
            name=g.name,
            adapter_vendor=g.adapter_vendor,
            dedicated_memory_mb=g.dedicated_memory_mb,
            is_virtual_adapter=g.is_virtual_adapter,
            cuda_candidate=is_cuda_candidate_gpu(g),
        )
        for g in hw.gpus
    ]
    return ModelHardwareSummary(
        cpu_logical_cores=hw.cpu_logical_cores,
        total_memory_mb=hw.total_memory_mb,
        gpus=items,
        has_nvidia_gpu=any(i.cuda_candidate for i in items),
    )


def resolve_device(profile: ModelAdapterProfile, hw: HardwareProfile) -> tuple[str, bool, str]:
    """返回 (device_resolved, device_fallback, note)；不可回退时抛 MODEL_DEVICE_UNAVAILABLE。"""
    if profile.device == "cpu":
        return "cpu", False, "按配置固定使用 CPU"
    candidates = [g for g in hw.gpus if is_cuda_candidate_gpu(g)]
    if not candidates:
        reason = "当前机器未检测到可用的 NVIDIA/CUDA 显卡（已排除虚拟显示适配器）"
    else:
        g = max(candidates, key=lambda x: x.dedicated_memory_mb or 0)
        mem = g.dedicated_memory_mb
        if mem is not None and mem < profile.vram_budget_mb:
            reason = f"显卡 {g.name} 显存 {mem} MB 低于配置预算 {profile.vram_budget_mb} MB"
        else:
            return "cuda", False, f"设备规划选择 {g.name}（显存 {mem if mem is not None else '未知'} MB，预算 {profile.vram_budget_mb} MB）"
    if profile.allow_cpu_fallback:
        return "cpu", True, f"{reason}；allow_cpu_fallback=True，已明确回退 CPU"
    raise DomainError(
        "MODEL_DEVICE_UNAVAILABLE",
        f"模型设备要求 {profile.device} 但当前不可用：{reason}，且 allow_cpu_fallback=False",
        category="adapter",
        source="model_config_service",
        suggestion="调小 vram_budget_mb、改用 device=cpu，或开启 allow_cpu_fallback",
        details={"device": profile.device, "vram_budget_mb": profile.vram_budget_mb},
    )


def _secrets_file(dvds_home: Path) -> Path:
    return dvds_home / "secrets" / "model_api_keys.json"


def _load_secrets_map(dvds_home: Path) -> dict[str, Any]:
    p = _secrets_file(dvds_home)
    if not p.is_file():
        return {}
    data = read_json_file(p)
    if not isinstance(data, dict):
        raise DomainError("MODEL_SECRET_STORE_CORRUPT", "本地密钥存储文件格式异常，已拒绝读取与覆盖", source="model_config_service")
    return dict(data)


def _save_secrets_map(dvds_home: Path, data: dict[str, Any]) -> None:
    p = _secrets_file(dvds_home)
    if not data:
        if p.is_file():
            p.unlink()
        return
    write_json_atomic(p, data)


def default_profile_for_key(profile_key: str, registry: PluginRegistry | None = None) -> ModelAdapterProfile:
    reg = registry or get_model_plugin_registry()
    if profile_key not in DEFAULT_PROFILE_MAP:
        raise DomainError("MODEL_PROFILE_UNKNOWN", f"未知的模型配置 profile_key：{profile_key}", source="model_config_service")
    plugin_name = DEFAULT_PROFILE_MAP[profile_key]
    spec = PLUGIN_SPECS[plugin_name]
    _ = reg.get("ai_adapter", plugin_name)
    return ModelAdapterProfile(
        profile_key=profile_key,
        capability=spec.capability,
        plugin_name=plugin_name,
        provider=spec.provider,
        enabled=False,
        model_name=spec.default_model,
    )


def _load_profiles_map(app_db: AppDbService, registry: PluginRegistry) -> dict[str, ModelAdapterProfile]:
    stored = app_db.get_model_adapter_profiles()
    out: dict[str, ModelAdapterProfile] = {}
    for key, _ in PROFILE_DEFAULTS:
        raw = stored.get(key)
        if raw is None:
            out[key] = default_profile_for_key(key, registry)
        else:
            data = dict(raw)
            data["profile_key"] = key
            prof = ModelAdapterProfile.model_validate(data)
            # capability/provider 强制与绑定插件一致（防配置被篡改指向其他能力）
            spec = PLUGIN_SPECS.get(prof.plugin_name)
            if spec is None or spec.capability != prof.capability:
                out[key] = default_profile_for_key(key, registry)
            else:
                prof.provider = spec.provider
                out[key] = prof
    return out


def get_profile(app_db: AppDbService, profile_key: str, registry: PluginRegistry | None = None) -> ModelAdapterProfile:
    reg = registry or get_model_plugin_registry()
    return _load_profiles_map(app_db, reg)[profile_key] if profile_key in DEFAULT_PROFILE_MAP else (_raise_unknown(profile_key))


def _raise_unknown(profile_key: str) -> ModelAdapterProfile:
    raise DomainError("MODEL_PROFILE_UNKNOWN", f"未知的模型配置 profile_key：{profile_key}", source="model_config_service")


def resolve_api_key_material(dvds_home: Path, profile: ModelAdapterProfile) -> tuple[str, str]:
    """内部解析密钥（仅内存使用，绝不写入日志或 API 响应）。"""
    if profile.api_key_env_var:
        val = os.environ.get(profile.api_key_env_var, "")
        if val:
            return val, "env_var"
    m = _load_secrets_map(dvds_home)
    entry = m.get(profile.profile_key)
    if isinstance(entry, dict) and entry.get("ciphertext_b64"):
        plain = decrypt_secret(str(entry["ciphertext_b64"]))
        return plain, "dpapi_store"
    return "", "none"


def to_public_profile(app_db: AppDbService, profile: ModelAdapterProfile, hw: HardwareProfile) -> ModelAdapterProfilePublic:
    dvds_home = app_db.db_path.parent
    try:
        key, source = resolve_api_key_material(dvds_home, profile)
    except DomainError as exc:
        # 解密失败（如跨机器拷入 app 数据）不崩溃列表，仅提示重新配置
        key, source = "", "none"
        secret_note = f"；{exc.message}"
    else:
        secret_note = ""
    masked = ("****" + key[-4:]) if len(key) >= 4 else ("****" if key else "")
    try:
        resolved, fallback, note = resolve_device(profile, hw)
    except DomainError as exc:
        resolved, fallback, note = "cpu", False, f"设备配置不可用：{exc.message}"
    return ModelAdapterProfilePublic(
        **profile.model_dump(),
        has_api_key=bool(key),
        api_key_source=source,
        api_key_masked=masked,
        device_resolved=resolved,  # type: ignore[arg-type]
        device_fallback=fallback,
        device_note=note + secret_note,
    )


def list_profiles_public(app_db: AppDbService, hw: HardwareProfile, registry: PluginRegistry | None = None) -> list[ModelAdapterProfilePublic]:
    reg = registry or get_model_plugin_registry()
    m = _load_profiles_map(app_db, reg)
    return [to_public_profile(app_db, m[key], hw) for key, _ in PROFILE_DEFAULTS]


def build_overview(app_db: AppDbService, hw: HardwareProfile, registry: PluginRegistry | None = None) -> ModelProfileListResponse:
    reg = registry or get_model_plugin_registry()
    return ModelProfileListResponse(
        profiles=list_profiles_public(app_db, hw, reg),
        plugins=list_model_plugin_infos(reg),
        hardware_summary=build_hardware_summary(hw),
    )


def put_profile(
    app_db: AppDbService,
    profile_key: str,
    req: ModelAdapterProfilePutRequest,
    hw: HardwareProfile,
    registry: PluginRegistry | None = None,
) -> ModelAdapterProfilePublic:
    reg = registry or get_model_plugin_registry()
    existing = _load_profiles_map(app_db, reg).get(profile_key)
    if existing is None:
        raise DomainError("MODEL_PROFILE_UNKNOWN", f"未知的模型配置 profile_key：{profile_key}", source="model_config_service")
    plugin_name = req.plugin_name if req.plugin_name is not None else existing.plugin_name
    spec = PLUGIN_SPECS.get(plugin_name)
    if spec is None:
        raise DomainError("MODEL_PLUGIN_MISMATCH", f"插件 {plugin_name} 未在模型适配器注册表中注册", source="model_config_service")
    if spec.capability != existing.capability:
        raise DomainError(
            "MODEL_CAPABILITY_MISMATCH",
            f"插件 {plugin_name} 能力为 {spec.capability}，与配置 {profile_key} 的能力 {existing.capability} 不一致",
            source="model_config_service",
        )
    new_profile = ModelAdapterProfile(
        profile_key=profile_key,
        capability=existing.capability,
        plugin_name=plugin_name,
        provider=spec.provider,
        enabled=req.enabled,
        model_name=req.model_name,
        base_url=req.base_url,
        device=req.device,
        vram_budget_mb=req.vram_budget_mb,
        allow_cpu_fallback=req.allow_cpu_fallback,
        timeout_sec=req.timeout_sec,
        seed=req.seed,
        temperature=req.temperature,
        api_key_env_var=req.api_key_env_var,
    )

    dvds_home = app_db.db_path.parent
    secrets_map = _load_secrets_map(dvds_home)
    clean_key = (req.api_key or "").strip()
    # 1) 先原子更新密钥文件（如有变更），再写 app.db 配置；DPAPI 加密失败则两处都不写
    if req.clear_api_key or (req.api_key is not None and clean_key == ""):
        if profile_key in secrets_map:
            secrets_map.pop(profile_key, None)
            _save_secrets_map(dvds_home, secrets_map)
    elif clean_key:
        cipher = encrypt_secret(clean_key)
        secrets_map[profile_key] = {
            "ciphertext_b64": cipher,
            "dpapi": DPAPI_FORMAT_TAG,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_secrets_map(dvds_home, secrets_map)

    stored = app_db.get_model_adapter_profiles()
    stored[profile_key] = new_profile.model_dump(mode="json")
    app_db.save_model_adapter_profiles(stored)
    return to_public_profile(app_db, new_profile, hw)


def test_profile_local(app_db: AppDbService, profile_key: str, hw: HardwareProfile, registry: PluginRegistry | None = None) -> ModelConnectionTestResult:
    reg = registry or get_model_plugin_registry()
    prof = get_profile(app_db, profile_key, reg)
    spec = PLUGIN_SPECS[prof.plugin_name]
    _, _, note = resolve_device(prof, hw)
    warnings: list[str] = []
    if prof.device != "cpu" and "回退" in note:
        warnings.append(note)
    key, source = resolve_api_key_material(app_db.db_path.parent, prof)
    if spec.runtime_kind == "mock":
        message = (
            "Mock 适配器本地自检通过，可运行确定性模拟；未连接任何网络。"
            if prof.enabled
            else "Mock 适配器配置格式有效，但当前 enabled=False 尚未启用；本地检查未连接任何网络。"
        )
    else:
        message = (
            "外部模型接口已预留（禁用桩）：本地配置格式检查完成，未接入真实执行器，本次未连接任何网络；即使启用调用也会返回 503。"
        )
        if spec.requires_api_key and not key:
            warnings.append("尚未配置 API Key（本阶段外部接口为禁用桩，不会实际使用该密钥联网）")
    _ = source
    return ModelConnectionTestResult(
        profile_key=profile_key,
        ok=True,
        mock=(spec.runtime_kind == "mock"),
        checked_locally=True,
        network_contacted=False,
        message=message,
        warnings=warnings,
    )


def _adapter_switch_config(profile: ModelAdapterProfile) -> AdapterSwitchConfig:
    # Mock 与禁用桩均不需要真实 api_key 明文进入 config（外部桩无条件抛错）；传空字符串避免密钥进入对象 repr
    # enabled 必须如实传递 prof.enabled：未启用的 Mock 由 ensure_adapter_enabled 在适配器入口强制拦截（MODEL_NOT_ENABLED）
    return AdapterSwitchConfig(
        enabled=profile.enabled,
        provider=profile.provider,
        api_key="",
        base_url=profile.base_url,
        model=profile.model_name,
    )


def run_text_generation(app_db: AppDbService, req: TextGenerationRequest, hw: HardwareProfile, registry: PluginRegistry | None = None) -> TextGenerationResponse:
    reg = registry or get_model_plugin_registry()
    prof = get_profile(app_db, req.profile_key, reg)
    spec = PLUGIN_SPECS[prof.plugin_name]
    if spec.capability != "text_model":
        raise DomainError("MODEL_CAPABILITY_MISMATCH", f"profile {prof.profile_key} 不是文本模型配置", source="model_config_service")
    adapter = reg.create("ai_adapter", prof.plugin_name, DisabledModelParams(provider=spec.provider) if spec.runtime_kind == "disabled_stub" else MockTextParams(purpose="generic", seed=req.seed if req.seed is not None else prof.seed))
    if not isinstance(adapter, TextModelAdapter):
        raise DomainError("MODEL_PLUGIN_MISMATCH", "插件工厂未返回 TextModelAdapter 实例", source="model_config_service")
    planned, fallback, _note = resolve_device(prof, hw)
    t0 = time.perf_counter()
    raw = adapter.generate(req.prompt, _adapter_switch_config(prof))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    text = raw[: req.max_output_chars]
    return TextGenerationResponse(
        text=text,
        mock=(spec.runtime_kind == "mock"),
        provider=spec.provider,
        model_name=prof.model_name,
        plugin_name=spec.name,
        profile_key=prof.profile_key,
        seed=req.seed if req.seed is not None else prof.seed,
        device_used="cpu",
        planned_device=planned,
        device_fallback=fallback,
        prompt_sha256=_sha256_text(req.prompt),
        output_sha256=_sha256_text(text),
        elapsed_ms=round(elapsed_ms, 4),
        notice=MODEL_NOT_ENABLED_NOTICE + "（纯 CPU 内存生成）",
    )


def run_image_generation(app_db: AppDbService, req: ImageGenerationRequest, hw: HardwareProfile, registry: PluginRegistry | None = None) -> ImageGenerationResponse:
    reg = registry or get_model_plugin_registry()
    prof = get_profile(app_db, req.profile_key, reg)
    spec = PLUGIN_SPECS[prof.plugin_name]
    if spec.capability != "image_generation":
        raise DomainError("MODEL_CAPABILITY_MISMATCH", f"profile {prof.profile_key} 不是图像生成配置", source="model_config_service")
    seed = req.seed if req.seed is not None else prof.seed
    params: Any = DisabledModelParams(provider=spec.provider) if spec.runtime_kind == "disabled_stub" else MockImageParams(width=req.width, height=req.height, seed=seed)
    adapter = reg.create("ai_adapter", prof.plugin_name, params)
    if not isinstance(adapter, ImageGenerationAdapter):
        raise DomainError("MODEL_PLUGIN_MISMATCH", "插件工厂未返回 ImageGenerationAdapter 实例", source="model_config_service")
    planned, fallback, _note = resolve_device(prof, hw)
    t0 = time.perf_counter()
    data_uri = adapter.generate_image(req.prompt, _adapter_switch_config(prof))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if not data_uri.startswith("data:image/png;base64,"):
        raise DomainError("MODEL_OUTPUT_INVALID", "图像适配器返回了非预期 PNG data URI", source="model_config_service")
    png_bytes = base64.b64decode(data_uri.split(",", 1)[1], validate=True)
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise DomainError("MODEL_OUTPUT_INVALID", "图像适配器返回内容不是合法 PNG 文件头", source="model_config_service")
    return ImageGenerationResponse(
        image_data_uri=data_uri,
        image_sha256=hashlib.sha256(png_bytes).hexdigest(),
        width=req.width,
        height=req.height,
        mock=(spec.runtime_kind == "mock"),
        persisted=False,
        provider=spec.provider,
        model_name=prof.model_name,
        plugin_name=spec.name,
        profile_key=prof.profile_key,
        seed=seed,
        device_used="cpu",
        planned_device=planned,
        device_fallback=fallback,
        elapsed_ms=round(elapsed_ms, 4),
        notice=MOCK_IMAGE_NOTICE,
    )


def collect_redacted_known_secrets(dvds_home: Path) -> list[str]:
    """读取本地所有已加密密钥供 prompt 入库前脱敏兜底（仅内存，出错返回空列表）。"""
    try:
        m = _load_secrets_map(dvds_home)
        out: list[str] = []
        for entry in m.values():
            if isinstance(entry, dict) and entry.get("ciphertext_b64"):
                out.append(decrypt_secret(str(entry["ciphertext_b64"])))
        return out
    except Exception:
        return []
