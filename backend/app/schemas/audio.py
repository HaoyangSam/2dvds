"""阶段 5 音频轨、音频片段、音频元数据与 TTS/强制对齐接口预留 Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .api import ApiWarning
from .base import BaseSchema, ID_PATTERN
from .character import COMMAND_ID_PATTERN
from .persistence import ProjectSnapshotHeader

VisemeLiteralNote = "8 种基础视素与 LipSyncParams.viseme 一致：A E I O U MBP FV REST"


class AudioClip(BaseSchema):
    """音频轨中一个已持久化的音频片段实例（钉住素材不可变版本，采样裁剪事实数据）。"""

    clip_instance_id: str = Field(pattern=ID_PATTERN)
    scene_id: str = Field(pattern=ID_PATTERN)
    asset_id: str = Field(pattern=ID_PATTERN)
    asset_revision: int = Field(ge=1)
    track_lane: int = Field(default=0, ge=0, le=15)
    start_us: int = Field(ge=0)
    duration_us: int = Field(gt=0)
    source_offset_sample: int = Field(default=0, ge=0)
    sample_rate: int = Field(gt=0)
    sample_count: int = Field(gt=0)
    volume: float = Field(default=1.0, ge=0.0, le=2.0)
    muted: bool = False
    label: str = Field(default="", max_length=200)


class AudioClipInput(BaseSchema):
    """音频轨保存输入：clip_instance_id 省略时由服务端生成，duration_us 由服务端按采样数精确重算。"""

    clip_instance_id: str | None = Field(default=None, pattern=ID_PATTERN)
    asset_id: str = Field(pattern=ID_PATTERN)
    asset_revision: int = Field(ge=1)
    track_lane: int = Field(default=0, ge=0, le=15)
    start_us: int = Field(ge=0)
    duration_us: int | None = Field(default=None, gt=0)
    source_offset_sample: int = Field(default=0, ge=0)
    sample_rate: int = Field(gt=0)
    sample_count: int = Field(gt=0)
    volume: float = Field(default=1.0, ge=0.0, le=2.0)
    muted: bool = False
    label: str = Field(default="", max_length=200)


class AudioTrackView(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    exists: bool
    revision: int = Field(ge=0)
    clips: list[AudioClip] = Field(default_factory=list)
    duration_hint_us: int = Field(default=0, ge=0)
    updated_at: datetime | None = None
    idempotent_replay: bool = False


class SaveAudioTrackRequest(BaseSchema):
    base_revision: int = Field(ge=0)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    clips: list[AudioClipInput] = Field(default_factory=list, max_length=5000)
    on_remove_anchor: Literal["reject", "unanchor_to_absolute"] = "reject"

    @field_validator("clips")
    @classmethod
    def check_unique_input_clip_ids(cls, value: list[AudioClipInput]) -> list[AudioClipInput]:
        ids = [c.clip_instance_id for c in value if c.clip_instance_id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("音频片段 clip_instance_id 不能重复")
        return value


class SaveAudioTrackResult(BaseSchema):
    committed: bool
    snapshot_synced: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    track: AudioTrackView
    warnings: list[ApiWarning] = Field(default_factory=list)


class AudioTrackSnapshotData(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    clips: list[AudioClip] = Field(default_factory=list, max_length=5000)


class AudioTrackSnapshotFile(BaseSchema):
    """scenes/<scene_id>.audio.json 信封；序列化使用 by_alias=True 输出 _snapshot。"""

    snapshot_info: ProjectSnapshotHeader = Field(alias="_snapshot")
    data: AudioTrackSnapshotData

    model_config = {
        **BaseSchema.model_config,
        "populate_by_name": True,
    }


class AudioTrackSnapshotStatusResponse(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    relative_path: str = ""
    db_revision: int = Field(ge=0)
    snapshot_revision: int | None = Field(default=None, ge=1)
    file_revision: int | None = Field(default=None, ge=1)
    status: Literal["pending_export", "synced", "export_failed"]
    content_sha256: str | None = None
    last_error: str | None = None


class AudioMetaView(BaseSchema):
    """钉住素材版本的真实音频元数据（WAV 后端 PCM 波形；MP3 波形由浏览器解码 PCM 生成）。"""

    asset_id: str = Field(pattern=ID_PATTERN)
    asset_revision: int = Field(ge=1)
    format: Literal["wav", "mp3"]
    mime_type: str
    duration_us: int = Field(gt=0)
    duration_num: int = Field(gt=0)
    duration_den: int = Field(gt=0)
    total_samples: int = Field(gt=0)
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    bit_rate: int | None = Field(default=None, gt=0)
    waveform_peaks: list[float] | None = None
    waveform_source: Literal["backend_pcm", "browser_decode"]


# ---- TTS 与强制对齐：只建立接口契约，不实际调用模型 ----


class TTSRequest(BaseSchema):
    text: str = Field(min_length=1, max_length=20000)
    voice: str = Field(default="default", min_length=1, max_length=100)
    language: str = Field(default="zh", min_length=1, max_length=32)
    sample_rate: Literal[44100, 48000] = 48000
    audio_format: Literal["wav"] = "wav"
    speed: float = Field(default=1.0, gt=0.0, le=4.0)


class TTSResponse(BaseSchema):
    audio_relative_path: str | None = None
    sample_rate: Literal[44100, 48000] = 48000
    channels: Literal[1, 2] = 2
    duration_us: int | None = Field(default=None, ge=0)
    mock: bool = False
    message: str = ""


class AlignmentRequest(BaseSchema):
    audio_asset_id: str = Field(pattern=ID_PATTERN)
    text: str = Field(min_length=1, max_length=20000)
    language: str = Field(default="zh", min_length=1, max_length=32)


class AlignmentItem(BaseSchema):
    token: str = Field(min_length=1, max_length=200)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)

    @model_validator(mode="after")
    def check_positive_interval(self) -> AlignmentItem:
        if self.end_us <= self.start_us:
            raise ValueError("对齐片段必须满足 0 <= start_us < end_us")
        return self


class AlignmentResponse(BaseSchema):
    items: list[AlignmentItem] = Field(default_factory=list)
    mock: bool = False
    message: str = ""

    @model_validator(mode="after")
    def check_non_overlapping_order(self) -> AlignmentResponse:
        for i in range(1, len(self.items)):
            if self.items[i].start_us < self.items[i - 1].end_us:
                raise ValueError("强制对齐返回的 token 区间必须按时间升序且不重叠")
        return self


class AudioAdapterConfig(BaseSchema):
    """适配器启用配置：默认关闭；device 默认 cpu，可选 cuda/auto 但阶段 5 不执行推理。"""

    enabled: bool = False
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    provider: str = Field(min_length=1, max_length=64)
    model_dir: str | None = None


class AudioAdapterInfo(BaseSchema):
    kind: Literal["tts", "alignment"]
    adapter_name: str
    enabled: bool = False
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    status_message: str
    interface_methods: list[str] = Field(default_factory=list)
    notes: str = ""


class AudioAdaptersStatusResponse(BaseSchema):
    adapters: list[AudioAdapterInfo]
    status_message: str = "模型功能尚未配置"


def audio_snapshot_relative_path(scene_id: str) -> str:
    return f"scenes/{scene_id}.audio.json"
