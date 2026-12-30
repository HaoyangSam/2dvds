"""阶段 7 视频制作 Schema：分镜串联、FFmpeg 机器配置与真实自检、导出预检与任务账本。"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.base import BaseSchema, ID_PATTERN, new_id
from app.schemas.character import COMMAND_ID_PATTERN
from app.schemas.management import EncoderProbeResult, EncoderSelectionDecision
from app.schemas.api import ApiWarning

VideoEncoderMode = Literal["auto", "cpu", "hardware"]


class StoryboardShot(BaseSchema):
    """分镜单个镜头：引用一个场景及其局部裁剪区间，按列表顺序串联成整片。"""

    shot_id: str = Field(default_factory=lambda: new_id("sht"), pattern=ID_PATTERN)
    scene_id: str = Field(pattern=ID_PATTERN)
    scene_timeline_revision: int = Field(default=1, ge=1)
    trim_start_us: int = Field(default=0, ge=0)
    duration_us: int = Field(gt=0)
    fade_in_us: int = Field(default=0, ge=0)
    fade_out_us: int = Field(default=0, ge=0)
    label: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def check_fades(self) -> "StoryboardShot":
        if self.fade_in_us + self.fade_out_us > self.duration_us:
            raise ValueError("淡入与淡出时长之和不能超过镜头时长 duration_us")
        return self


class StoryboardView(BaseSchema):
    exists: bool = False
    shots: list[StoryboardShot] = Field(default_factory=list, max_length=500)
    revision: int = Field(default=0, ge=0)
    total_duration_us: int = Field(default=0, ge=0)
    total_frames: int = Field(default=0, ge=0)
    updated_at: datetime | None = None
    idempotent_replay: bool = False


class SaveStoryboardRequest(BaseSchema):
    base_revision: int = Field(ge=0)
    command_id: str = Field(pattern=COMMAND_ID_PATTERN)
    shots: list[StoryboardShot] = Field(default_factory=list, max_length=500)


class SaveStoryboardResult(BaseSchema):
    committed: bool
    idempotent_replay: bool = False
    revision: int = Field(ge=1)
    storyboard: StoryboardView
    warnings: list[ApiWarning] = Field(default_factory=list)


class FfmpegMachineConfig(BaseSchema):
    ffmpeg_path: str | None = Field(default=None, max_length=1024)

    @field_validator("ffmpeg_path")
    @classmethod
    def normalize_path(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            return None
        if "\x00" in s or "\n" in s or "\r" in s:
            raise ValueError("ffmpeg_path 不能包含空字符或换行符")
        return s


class FfmpegCandidateItem(BaseSchema):
    path: str
    source: str


class FfmpegCandidatesResponse(BaseSchema):
    candidates: list[FfmpegCandidateItem] = Field(default_factory=list)


class FfmpegProbeRequest(BaseSchema):
    ffmpeg_path: str | None = Field(default=None, max_length=1024)
    video_encoder_mode: VideoEncoderMode | None = None
    preferred_encoder: Literal["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_amf"] | None = None

    @field_validator("ffmpeg_path")
    @classmethod
    def check_ff_path(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            return None
        if "\x00" in s or "\n" in s or "\r" in s:
            raise ValueError("ffmpeg_path 含非法控制字符")
        return s


class FfmpegCapabilityReport(BaseSchema):
    ffmpeg_path: str
    version_line: str
    encoders_listed: list[str] = Field(default_factory=list)
    decoders_listed: list[str] = Field(default_factory=list)
    aac_listed: bool = False
    mp3_decoder_listed: bool = False
    ffprobe_path: str | None = None
    probes: list[EncoderProbeResult] = Field(default_factory=list)
    selection: EncoderSelectionDecision
    probed_duration_ms: float = Field(ge=0)
    notes: list[str] = Field(default_factory=list)


class ExportOptions(BaseSchema):
    output_dir: str = Field(min_length=1, max_length=900)
    filename: str = Field(min_length=1, max_length=120)
    width: int | None = Field(default=None, gt=0, le=3840)
    height: int | None = Field(default=None, gt=0, le=2160)
    crf: int = Field(default=23, ge=0, le=51)
    include_audio: bool = True
    burn_subtitles: bool = True
    overwrite_existing: bool = False
    video_encoder_mode: VideoEncoderMode | None = None
    preferred_encoder: Literal["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_amf"] | None = None

    @field_validator("width", "height")
    @classmethod
    def check_even_dim(cls, v: int | None) -> int | None:
        if v is not None and v % 2 != 0:
            raise ValueError("导出视频宽度与高度必须为偶数（H.264 yuv420p 要求）")
        return v

    @field_validator("output_dir")
    @classmethod
    def check_out_dir_basic(cls, v: str) -> str:
        if "\x00" in v or "\n" in v or "\r" in v:
            raise ValueError("output_dir 包含非法控制字符")
        if not Path(v).is_absolute():
            raise ValueError("output_dir 必须是绝对路径")
        return v

    @field_validator("filename")
    @classmethod
    def check_filename_chars(cls, v: str) -> str:
        s = v.strip()
        if not s or s in {".", ".."}:
            raise ValueError("filename 不能为空或点目录")
        if "/" in s or "\\" in s or "\x00" in s or "\n" in s or "\r" in s or ":" in s:
            raise ValueError("filename 只能填写文件名，不能包含路径分隔符或冒号")
        stem = s[:-4] if s.lower().endswith(".mp4") else s
        if not re.fullmatch(r"[\w\u4e00-\u9fff][\w\u4e00-\u9fff.\- ()（）]{0,119}", stem):
            raise ValueError("文件名主干仅允许中英文、数字、下划线、连字符、点、空格和括号，且不能以点开头")
        return s


class ExportShotPlan(BaseSchema):
    shot_id: str = Field(pattern=ID_PATTERN)
    scene_id: str = Field(pattern=ID_PATTERN)
    scene_timeline_revision: int = Field(ge=1)
    order_index: int = Field(ge=0)
    global_start_us: int = Field(ge=0)
    global_end_us: int = Field(ge=0)
    duration_us: int = Field(gt=0)
    trim_start_us: int = Field(ge=0)
    frame_count: int = Field(ge=0)


class ExportPreflightIssue(BaseSchema):
    code: str
    severity: Literal["error", "warning"]
    message: str
    shot_id: str | None = None
    scene_id: str | None = None


class ExportEncoderSummary(BaseSchema):
    ffmpeg_path: str = ""
    ffmpeg_version: str = ""
    selected_encoder: str = "libx264"
    used_fallback: bool = False
    listed_hardware_encoders: list[str] = Field(default_factory=list)
    self_check_passed_encoders: list[str] = Field(default_factory=list)


class ExportPreflightReport(BaseSchema):
    can_export: bool
    issues: list[ExportPreflightIssue] = Field(default_factory=list)
    shot_plans: list[ExportShotPlan] = Field(default_factory=list)
    total_duration_us: int = Field(default=0, ge=0)
    total_frames: int = Field(default=0, ge=0)
    width: int = Field(default=1920, gt=0)
    height: int = Field(default=1080, gt=0)
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)
    audio_sample_rate: int = Field(default=48000, gt=0)
    audio_channels: int = Field(default=2, ge=1, le=2)
    estimated_video_bytes_uncompressed_per_frame: int = Field(default=0, ge=0)
    free_disk_bytes: int | None = None
    suggested_output_dir: str = ""
    encoder_summary: ExportEncoderSummary = Field(default_factory=ExportEncoderSummary)


class ExportAttemptRecord(BaseSchema):
    encoder: str
    returncode: int
    note: str = Field(default="", max_length=2000)


class SceneRevisionEntry(BaseSchema):
    scene_id: str = Field(pattern=ID_PATTERN)
    revision: int = Field(ge=0)


class ExportSourceFingerprint(BaseSchema):
    storyboard_revision: int = Field(ge=0)
    scene_timeline_revisions: list[SceneRevisionEntry] = Field(default_factory=list)
    audio_track_revisions: list[SceneRevisionEntry] = Field(default_factory=list)
    total_frames: int = Field(ge=0)
    total_duration_us: int = Field(ge=0)


ExportJobStatus = Literal["pending", "running", "succeeded", "failed", "cancelled"]


class ExportJobView(BaseSchema):
    export_id: str = Field(pattern=ID_PATTERN)
    status: ExportJobStatus
    output_path: str
    output_dir: str
    filename: str
    file_sha256: str | None = None
    file_size_bytes: int | None = Field(default=None, ge=0)
    selected_encoder: str | None = None
    used_fallback: bool = False
    decision_reason: str = ""
    requested_options: ExportOptions
    source_fingerprint: ExportSourceFingerprint
    total_frames: int = Field(default=0, ge=0)
    encoded_frames: int = Field(default=0, ge=0)
    video_duration_us: int = Field(default=0, ge=0)
    audio_duration_us: int = Field(default=0, ge=0)
    container_duration_us: int = Field(default=0, ge=0)
    error_code: str | None = None
    error_message: str = ""
    attempts: list[ExportAttemptRecord] = Field(default_factory=list)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ExportJobListResponse(BaseSchema):
    items: list[ExportJobView] = Field(default_factory=list)
    total: int = Field(default=0, ge=0)


class ExportVerifyResult(BaseSchema):
    export_id: str = Field(pattern=ID_PATTERN)
    exists: bool
    sha256_matches: bool
    sha256_actual: str | None = None
    decode_self_check_passed: bool = False
    container_duration_us: int | None = None
    expected_duration_us: int = Field(ge=0)
    width: int | None = None
    height: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    message: str = ""
