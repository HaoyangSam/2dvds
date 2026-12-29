"""阶段 5 TTS 与强制对齐接口适配器：只定义接口/配置/Mock 与禁用守卫，绝不执行模型推理或外部调用。"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.core.errors import DomainError
from app.schemas.audio import (
    AlignmentItem,
    AlignmentRequest,
    AlignmentResponse,
    AudioAdapterConfig,
    TTSRequest,
    TTSResponse,
)

MODEL_NOT_CONFIGURED_MESSAGE = "模型功能尚未配置"


@runtime_checkable
class TTSAdapter(Protocol):
    def generate_audio(self, request: TTSRequest) -> TTSResponse:
        ...


@runtime_checkable
class AlignmentAdapter(Protocol):
    def align(self, request: AlignmentRequest) -> AlignmentResponse:
        ...


def default_tts_config() -> AudioAdapterConfig:
    return AudioAdapterConfig(enabled=False, device="cpu", provider="qwen3_tts")


def default_alignment_config() -> AudioAdapterConfig:
    return AudioAdapterConfig(enabled=False, device="cpu", provider="whisperx")


class InMemoryMockTTSAdapter:
    """内存 Mock 适配器：仅供接口契约测试使用，绝不写文件或进入素材库。"""

    def generate_audio(self, request: TTSRequest) -> TTSResponse:
        req = TTSRequest.model_validate(request.model_dump(mode="json"))
        est_us = max(1, len(req.text)) * 250_000 // int(req.speed * 1000) * 1000
        return TTSResponse(
            audio_relative_path=None,
            sample_rate=req.sample_rate,
            channels=1,
            duration_us=est_us,
            mock=True,
            message=f"Mock模拟：未执行真实 TTS 推理（voice={req.voice}，字符数={len(req.text)}），未生成音频文件",
        )


class InMemoryMockAlignmentAdapter:
    """内存 Mock 适配器：返回确定性的非重叠字符区间供接口 Schema 测试。"""

    def align(self, request: AlignmentRequest) -> AlignmentResponse:
        req = AlignmentRequest.model_validate(request.model_dump(mode="json"))
        tokens = [ch for ch in req.text if not ch.isspace()]
        items = [AlignmentItem(token=t, start_us=i * 200_000, end_us=(i + 1) * 200_000) for i, t in enumerate(tokens)]
        return AlignmentResponse(items=items, mock=True, message="Mock模拟：未执行真实强制对齐，仅用于接口契约测试")


class DisabledTTSAdapter:
    """默认关闭的 TTS 禁用实现：调用即明确报错，即使配置 enabled=True 也不执行推理。"""

    def __init__(self, config: AudioAdapterConfig | None = None) -> None:
        self.config = config or default_tts_config()

    def generate_audio(self, request: TTSRequest) -> TTSResponse:
        TTSRequest.model_validate(request.model_dump(mode="json"))
        raise DomainError(
            "MODEL_FEATURE_NOT_CONFIGURED",
            f"{MODEL_NOT_CONFIGURED_MESSAGE}：TTS 配音功能为接口预留，当前未启用，也不会自动下载模型、联网或执行推理。",
            source="audio_adapters",
            suggestion="后续模型阶段完成真实适配器与用户配置授权后再启用",
            details={"adapter": "tts", "enabled_config": bool(self.config.enabled), "mock": False},
        )


class DisabledAlignmentAdapter:
    """默认关闭的强制对齐禁用实现：调用即明确报错，不启动 WhisperX 等外部程序。"""

    def __init__(self, config: AudioAdapterConfig | None = None) -> None:
        self.config = config or default_alignment_config()

    def align(self, request: AlignmentRequest) -> AlignmentResponse:
        AlignmentRequest.model_validate(request.model_dump(mode="json"))
        raise DomainError(
            "MODEL_FEATURE_NOT_CONFIGURED",
            f"{MODEL_NOT_CONFIGURED_MESSAGE}：强制对齐功能为接口预留，当前未启用，也不会自动安装 WhisperX、下载模型或执行推理。",
            source="audio_adapters",
            suggestion="后续模型阶段完成真实适配器与用户配置授权后再启用",
            details={"adapter": "alignment", "enabled_config": bool(self.config.enabled), "mock": False},
        )
