"""阶段 5 TTS 与强制对齐接口预留 REST API：只返回禁用状态，任何调用一律 503 明确拒绝，零推理/零子进程/零网络。"""
from __future__ import annotations

from fastapi import APIRouter

from app.core.audio_adapters import (
    MODEL_NOT_CONFIGURED_MESSAGE,
    DisabledAlignmentAdapter,
    DisabledTTSAdapter,
    default_alignment_config,
    default_tts_config,
)
from app.schemas.audio import (
    AlignmentRequest,
    AlignmentResponse,
    AudioAdapterConfig,
    AudioAdaptersStatusResponse,
    AudioAdapterInfo,
    TTSRequest,
    TTSResponse,
)

router = APIRouter()

# 运行时内存配置引用（默认 enabled=False、device='cpu'）；即便后续或测试改为 enabled=True，
# 阶段 5 未接入任何真实模型执行器，Disabled*Adapter 仍无条件抛 MODEL_FEATURE_NOT_CONFIGURED(503)。
_tts_runtime_config: AudioAdapterConfig = default_tts_config()
_alignment_runtime_config: AudioAdapterConfig = default_alignment_config()


@router.get("/api/v1/audio-adapters", response_model=AudioAdaptersStatusResponse)
def api_list_audio_adapters() -> AudioAdaptersStatusResponse:
    return AudioAdaptersStatusResponse(
        adapters=[
            AudioAdapterInfo(
                kind="tts",
                adapter_name=f"{_tts_runtime_config.provider} (接口预留)",
                enabled=False,
                device=_tts_runtime_config.device,
                status_message=f"{MODEL_NOT_CONFIGURED_MESSAGE}（接口预留，默认关闭）",
                interface_methods=["generate_audio"],
                notes="仅定义 TTSAdapter 接口与请求/响应 Schema；未下载权重、未接入推理进程、未调用在线 API。",
            ),
            AudioAdapterInfo(
                kind="alignment",
                adapter_name=f"{_alignment_runtime_config.provider} (接口预留)",
                enabled=False,
                device=_alignment_runtime_config.device,
                status_message=f"{MODEL_NOT_CONFIGURED_MESSAGE}（接口预留，默认关闭）",
                interface_methods=["align"],
                notes="仅定义 AlignmentAdapter 接口与请求/响应 Schema；未安装或启动 WhisperX 等外部工具。",
            ),
        ],
        status_message=MODEL_NOT_CONFIGURED_MESSAGE,
    )


@router.post("/api/v1/audio-adapters/tts", response_model=TTSResponse)
def api_tts_generate(req: TTSRequest) -> TTSResponse:
    adapter = DisabledTTSAdapter(_tts_runtime_config)
    return adapter.generate_audio(req)


@router.post("/api/v1/audio-adapters/alignment", response_model=AlignmentResponse)
def api_alignment_align(req: AlignmentRequest) -> AlignmentResponse:
    adapter = DisabledAlignmentAdapter(_alignment_runtime_config)
    return adapter.align(req)
