"""阶段 6 通用模型适配器配置、密钥脱敏视图、插件目录与生成请求/响应 Schema。"""
from __future__ import annotations

import re
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import Field, field_validator, model_validator

from .api import ApiWarning
from .base import BaseSchema, ID_PATTERN
from .character import COMMAND_ID_PATTERN
from .dsl import AnimationDslDocument, DslCompileResult, HardConflictInfo
from .timeline import TimelineEventEntity

PROFILE_KEY_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$"
PROFILE_KEY_RE = re.compile(PROFILE_KEY_PATTERN)
ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_QUERY_KEYS = {"api_key", "apikey", "key", "token", "access_token", "authorization", "auth"}


def validate_base_url_value(value: str) -> str:
    """仅做字符串 URL 解析校验（不发起任何 DNS 或网络连接）。"""
    if not value:
        return value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("base_url 仅允许 http:// 或 https:// 且必须包含主机名")
    if parts.username is not None or parts.password is not None:
        raise ValueError("base_url 禁止携带用户名或密码（userinfo）")
    for k, _v in parse_qsl(parts.query, keep_blank_values=True):
        if k.strip().lower() in _FORBIDDEN_QUERY_KEYS:
            raise ValueError(f"base_url 的 query 中禁止携带疑似密钥参数：{k}")
    return value


def validate_env_var_name(value: str) -> str:
    if value and not ENV_VAR_RE.fullmatch(value):
        raise ValueError("api_key_env_var 必须是大写字母开头的大写字母/数字/下划线环境变量名（1-64字符）")
    return value


class ModelPluginInfo(BaseSchema):
    category: Literal["ai_adapter"] = "ai_adapter"
    name: str
    plugin_version: str
    api_version: str
    runtime_kind: Literal["mock", "disabled_stub"]
    capability: Literal["text_model", "image_generation"]
    provider: str
    default_model: str
    requires_api_key: bool = False
    description: str = ""


class ModelAdapterProfile(BaseSchema):
    """机器级非密钥模型适配器配置（持久化于 DVDS_HOME/app.db，不进项目文件）。"""

    profile_key: str = Field(pattern=PROFILE_KEY_PATTERN)
    capability: Literal["text_model", "image_generation"]
    plugin_name: str = Field(min_length=1, max_length=120)
    provider: str = Field(min_length=1, max_length=80)
    enabled: bool = False
    model_name: str = Field(min_length=1, max_length=200)
    base_url: str = Field(default="", max_length=500)
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    vram_budget_mb: int = Field(default=2048, ge=256, le=131072)
    allow_cpu_fallback: bool = True
    timeout_sec: int = Field(default=60, ge=1, le=600)
    seed: int = Field(default=42, ge=0, le=2147483647)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    api_key_env_var: str = Field(default="", max_length=64)

    _check_base_url = field_validator("base_url")(validate_base_url_value)
    _check_env_var = field_validator("api_key_env_var")(validate_env_var_name)

    @field_validator("model_name")
    @classmethod
    def check_model_name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("model_name 不能为空白")
        return v


class ModelAdapterProfilePublic(ModelAdapterProfile):
    """API 对外脱敏配置视图：绝不包含密钥明文或密文。"""

    has_api_key: bool = False
    api_key_source: Literal["none", "dpapi_store", "env_var"] = "none"
    api_key_masked: str = ""
    device_resolved: Literal["cpu", "cuda"] = "cpu"
    device_fallback: bool = False
    device_note: str = ""


class ModelAdapterProfilePutRequest(BaseSchema):
    """保存机器级配置请求；api_key 仅 writeOnly，服务端绝不回显。"""

    enabled: bool = False
    model_name: str = Field(min_length=1, max_length=200)
    base_url: str = Field(default="", max_length=500)
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    vram_budget_mb: int = Field(default=2048, ge=256, le=131072)
    allow_cpu_fallback: bool = True
    timeout_sec: int = Field(default=60, ge=1, le=600)
    seed: int = Field(default=42, ge=0, le=2147483647)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    api_key_env_var: str = Field(default="", max_length=64)
    plugin_name: str | None = Field(default=None, max_length=120)
    api_key: str | None = Field(default=None, max_length=512, json_schema_extra={"writeOnly": True})
    clear_api_key: bool = False

    _check_base_url = field_validator("base_url")(validate_base_url_value)
    _check_env_var = field_validator("api_key_env_var")(validate_env_var_name)

    @field_validator("model_name")
    @classmethod
    def check_model_name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("model_name 不能为空白")
        return v

    @field_validator("api_key")
    @classmethod
    def check_api_key_chars(cls, v: str | None) -> str | None:
        if v is not None and "\n" in v:
            raise ValueError("api_key 不允许包含换行符")
        return v


class GpuSummaryItem(BaseSchema):
    name: str
    adapter_vendor: str = ""
    dedicated_memory_mb: int | None = None
    is_virtual_adapter: bool = False
    cuda_candidate: bool = False


class ModelHardwareSummary(BaseSchema):
    cpu_logical_cores: int = Field(ge=1)
    total_memory_mb: int = Field(ge=1)
    gpus: list[GpuSummaryItem] = Field(default_factory=list)
    has_nvidia_gpu: bool = False


class ModelProfileListResponse(BaseSchema):
    profiles: list[ModelAdapterProfilePublic]
    plugins: list[ModelPluginInfo]
    hardware_summary: ModelHardwareSummary
    audio_adapters_note: str = "TTS 与强制对齐沿用阶段 5 禁用接口（模型功能尚未配置），请在音频轨标签查看"
    stage_boundary: str = "阶段 6 仅实现通用适配接口、确定性 Mock 与外部禁用守卫：不调用真实外部模型，不发起网络推理"


class ModelConnectionTestResult(BaseSchema):
    profile_key: str
    ok: bool
    mock: bool
    checked_locally: bool = True
    network_contacted: bool = False
    message: str
    warnings: list[str] = Field(default_factory=list)


class TextGenerationRequest(BaseSchema):
    profile_key: str = Field(default="text.mock_general", pattern=PROFILE_KEY_PATTERN)
    prompt: str = Field(min_length=1, max_length=20000)
    seed: int | None = Field(default=None, ge=0, le=2147483647)
    max_output_chars: int = Field(default=4000, ge=16, le=32000)


class TextGenerationResponse(BaseSchema):
    text: str
    mock: bool
    provider: str
    model_name: str
    plugin_name: str
    profile_key: str
    seed: int
    device_used: Literal["cpu"] = "cpu"
    planned_device: str = "cpu"
    device_fallback: bool = False
    prompt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    elapsed_ms: float = Field(ge=0.0)
    notice: str


class ImageGenerationRequest(BaseSchema):
    profile_key: str = Field(default="image.mock", pattern=PROFILE_KEY_PATTERN)
    prompt: str = Field(min_length=1, max_length=4000)
    width: int = Field(default=256, ge=64, le=1024)
    height: int = Field(default=256, ge=64, le=1024)
    seed: int | None = Field(default=None, ge=0, le=2147483647)

    @field_validator("width", "height")
    @classmethod
    def check_multiple_of_64(cls, v: int) -> int:
        if v % 64 != 0:
            raise ValueError("width 与 height 必须为 64 的倍数（64..1024）")
        return v


class ImageGenerationResponse(BaseSchema):
    image_data_uri: str
    image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width: int
    height: int
    mock: bool
    persisted: Literal[False] = False
    provider: str
    model_name: str
    plugin_name: str
    profile_key: str
    seed: int
    device_used: Literal["cpu"] = "cpu"
    planned_device: str = "cpu"
    device_fallback: bool = False
    elapsed_ms: float = Field(ge=0.0)
    notice: str# ==================== 6-T3：AI 提案 → 本地草稿 → 手动保存原子落库生成记录 ====================


class AiNodeRefSummary(BaseSchema):
    node_id: str
    node_kind: str


class AiAudioClipRefSummary(BaseSchema):
    clip_instance_id: str
    asset_id: str
    asset_revision: int = Field(ge=1)
    start_us: int = Field(ge=0)


class AiGenerationContextSummary(BaseSchema):
    """保存事务内服务端权威重读的场景上下文快照（不相信客户端上下文）。"""

    scene_id: str
    scene_revision: int = Field(ge=0)
    fps_num: int = Field(ge=1)
    fps_den: int = Field(ge=1)
    node_refs: list[AiNodeRefSummary] = Field(default_factory=list)
    audio_clip_refs: list[AiAudioClipRefSummary] = Field(default_factory=list)


class AiGenerationOrigin(BaseSchema):
    origin_kind: Literal["ai_prompt_dsl", "manual_dsl", "mock_text_api"] = "ai_prompt_dsl"
    profile_key: str = Field(default="", max_length=80)
    plugin_name: str = Field(min_length=1, max_length=80)
    provider: str = Field(min_length=1, max_length=80)
    model_name: str = Field(min_length=1, max_length=120)
    mock: bool = True
    device_used: str = Field(default="cpu", min_length=1, max_length=32)
    seed: int = Field(default=42, ge=0, le=2147483647)
    prompt_text: str = Field(default="", max_length=20000)
    prompt_sha256: str = Field(min_length=64, max_length=64)
    dsl_document: AnimationDslDocument
    proposal_sha256: str = Field(min_length=64, max_length=64)
    candidate_event_ids: list[str] = Field(min_length=1, max_length=20000)
    context_summary: AiGenerationContextSummary | None = None


class AiGenerationRecord(BaseSchema):
    record_id: str = Field(pattern=ID_PATTERN)
    scene_id: str
    origin_kind: Literal["ai_prompt_dsl", "manual_dsl", "mock_text_api"] = "ai_prompt_dsl"
    profile_key: str = Field(default="", max_length=80)
    plugin_name: str
    provider: str
    model_name: str
    mock: bool = True
    device_used: str = "cpu"
    seed: int = Field(ge=0, le=2147483647)
    prompt_text: str = ""
    prompt_sha256: str
    dsl_document: AnimationDslDocument
    proposal_sha256: str
    applied_event_ids: list[str] = Field(min_length=1)
    context_summary: AiGenerationContextSummary
    timeline_revision_before: int = Field(ge=0)
    timeline_revision: int = Field(ge=1)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    created_at: str


class ModelGenerationMeta(BaseSchema):
    plugin_name: str
    provider: str
    model_name: str
    mock: bool = True
    device_used: str = "cpu"
    elapsed_ms: float = Field(ge=0)
    prompt_sha256: str
    notice: str


class AiTimelineProposalRequest(BaseSchema):
    prompt: str = Field(min_length=1, max_length=10000)
    profile_key: str = Field(default="text.mock_dsl", min_length=3, max_length=80)
    seed: int | None = Field(default=None, ge=0, le=2147483647)
    base_timeline_revision: int = Field(ge=0)
    anchor_audio_clip_instance_id: str | None = Field(default=None, min_length=1, max_length=128)
    merge_with_existing: bool = True


class AiTimelineProposalResponse(BaseSchema):
    proposal_sha256: str = Field(min_length=64, max_length=64)
    dsl_text: str
    document: AnimationDslDocument
    compile: DslCompileResult | None = None
    proposed_events: list[TimelineEventEntity] = Field(default_factory=list)
    base_timeline_revision: int = Field(ge=0)
    existing_event_count: int = Field(ge=0)
    projected_event_count: int = Field(ge=0)
    can_apply: bool
    conflicts: list[HardConflictInfo] = Field(default_factory=list)
    warnings: list[ApiWarning] = Field(default_factory=list)
    adapter: ModelGenerationMeta
    notice: str
    persisted: Literal[False] = False


class AiGenerationRecordListResponse(BaseSchema):
    records: list[AiGenerationRecord] = Field(default_factory=list)
    total: int = Field(ge=0)


class AiGenerationVerifyResult(BaseSchema):
    record_id: str
    proposal_hash_valid: bool
    events_present_in_saved_timeline: bool
    current_timeline_revision: int = Field(ge=0)
    record_timeline_revision: int = Field(ge=1)
    detail: str

