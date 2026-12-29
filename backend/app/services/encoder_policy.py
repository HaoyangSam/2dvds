"""视频编码器选择与中途中断回退纯函数（第 7 阶段编码器调用前的决策层；不执行任何外部命令）。"""
from __future__ import annotations

from app.schemas.management import EncoderProbeResult, EncoderSelectionDecision, VideoEncoderName
from app.schemas.system import HardwareAccelerationSettings

_HW_PRIORITY: tuple[VideoEncoderName, ...] = ("h264_nvenc", "h264_qsv", "h264_amf")


def _probe_map(probes: list[EncoderProbeResult]) -> dict[VideoEncoderName, EncoderProbeResult]:
    return {p.encoder: p for p in probes}


def _usable(p: EncoderProbeResult | None) -> bool:
    return p is not None and p.listed_in_ffmpeg and p.one_frame_self_check_passed


def select_video_encoder(settings: HardwareAccelerationSettings, probes: list[EncoderProbeResult]) -> EncoderSelectionDecision:
    """按 HardwareAccelerationSettings 与 Mock/实测探测结果选择编码器；固定 yuv420p + BT.709。"""
    pm = _probe_map(probes)
    if settings.video_encoder_mode == "cpu":
        return EncoderSelectionDecision(
            selected_encoder="libx264",
            used_fallback=False,
            reason="用户设置 video_encoder_mode=cpu，使用 CPU 软编 libx264",
            hardware_settings_used=settings,
        )

    pref = settings.preferred_encoder
    if pref != "auto":
        if pref == "libx264":
            return EncoderSelectionDecision(
                selected_encoder="libx264",
                used_fallback=False,
                reason="用户显式偏好 libx264",
                hardware_settings_used=settings,
            )
        if _usable(pm.get(pref)):
            return EncoderSelectionDecision(
                selected_encoder=pref,
                used_fallback=False,
                reason=f"指定编码器 {pref} 存在且 1 帧试编码自检通过",
                hardware_settings_used=settings,
            )
        return EncoderSelectionDecision(
            selected_encoder="libx264",
            used_fallback=True,
            reason=f"指定编码器 {pref} 未通过自检（列表存在与试编码结果不满足），自动回退 libx264",
            hardware_settings_used=settings,
        )

    # auto 模式：nvenc → qsv → amf → libx264（按自检通过判定，不按显卡名盲信）
    for enc in _HW_PRIORITY:
        if _usable(pm.get(enc)):
            return EncoderSelectionDecision(
                selected_encoder=enc,
                used_fallback=False,
                reason=f"auto 优先级命中：{enc} 列表存在且 1 帧试编码自检通过",
                hardware_settings_used=settings,
            )
    listed_failed = any(pm.get(enc) and pm.get(enc).listed_in_ffmpeg for enc in _HW_PRIORITY)
    reason = (
        "硬件编码器在 FFmpeg 列表中出现但 1 帧自检失败，回退 libx264"
        if listed_failed
        else "本机无可用硬件编码器（未检测到或未通过自检），使用 libx264"
    )
    return EncoderSelectionDecision(
        selected_encoder="libx264",
        used_fallback=listed_failed or settings.video_encoder_mode == "hardware",
        reason=reason,
        hardware_settings_used=settings,
    )


def fallback_after_encoder_failure(
    failed_encoder: VideoEncoderName,
    failure_reason: str,
    settings: HardwareAccelerationSettings,
) -> EncoderSelectionDecision:
    """编码中途（显存不足/远程会话冲突等）失败时，明确降级 libx264 继续任务并写明实际使用编码器。"""
    return EncoderSelectionDecision(
        selected_encoder="libx264",
        used_fallback=True,
        reason=f"编码器 {failed_encoder} 执行中途失败（{failure_reason}），已明确降级至 CPU 编码器 libx264 继续导出（导出记录将标注实际编码器）",
        hardware_settings_used=settings,
    )
