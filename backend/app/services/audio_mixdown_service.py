"""阶段 7 纯 Python 音频解码与混音模块（不依赖外部音频混音服务）。

- WAV（PCM 8/16/24/32-bit 整型）：标准库 wave + 纯 Python 采样解包；
- MP3 及非 PCM WAV：用项目配置的 FFmpeg 仅做「解码」输出源采样率 s16le PCM（混音与包络仍纯 Python 完成）；
- 采样级截断严格按 AudioClip.source_offset_sample / sample_count（源采样率单位），重采样到项目目标采样率后纯 Python 叠加，
  支持片段音量、镜头淡入淡出包络与限幅，输出标准 PCM s16le WAV 供 FFmpeg AAC 编码混流。
"""
from __future__ import annotations

import re
import subprocess
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path


@dataclass
class DecodedPcm:
    sample_rate: int
    channels: int
    samples: array  # array('f') 交错多声道，范围约 [-1.0, 1.0]

    @property
    def frame_count(self) -> int:
        return len(self.samples) // max(1, self.channels)


@dataclass
class MixClipSpec:
    """一段已解码源 PCM 到整片时间轴的混音指令。"""

    pcm: DecodedPcm
    start_us: int
    duration_us: int
    source_offset_sample: int = 0
    sample_count: int | None = None  # 源采样率下的帧数；None 表示到片段末尾
    volume: float = 1.0
    muted: bool = False
    fade_in_us: int = 0
    fade_out_us: int = 0


def decode_wav_pure_python(path: Path) -> DecodedPcm:
    """用标准库 wave 解码 PCM WAV 为 float32 数组；非 PCM 压缩 WAV 抛 wave.Error 由调用方回退。"""
    with wave.open(str(path), "rb") as wf:
        sr = int(wf.getframerate())
        ch = int(wf.getnchannels())
        sw = int(wf.getsampwidth())
        nframes = int(wf.getnframes())
        raw = wf.readframes(nframes)
    out = array("f", [0.0]) * (nframes * ch)
    if sw == 1:
        for i in range(len(out)):
            out[i] = (raw[i] - 128) / 128.0
    elif sw == 2:
        shorts = array("h")
        shorts.frombytes(raw)
        for i in range(len(out)):
            out[i] = shorts[i] / 32768.0
    elif sw == 3:
        for i in range(len(out)):
            j = i * 3
            b0, b1, b2 = raw[j], raw[j + 1], raw[j + 2]
            v = b0 | (b1 << 8) | (b2 << 16)
            if v & 0x800000:
                v -= 0x1000000
            out[i] = v / 8388608.0
    elif sw == 4:
        ints = array("i")
        ints.frombytes(raw)
        for i in range(len(out)):
            out[i] = max(-1.0, ints[i] / 2147483648.0)
    else:
        raise wave.Error(f"不支持的 WAV 采样宽度 sampwidth={sw}")
    return DecodedPcm(sample_rate=sr, channels=ch, samples=out)


def _probe_audio_format_via_ffmpeg(ffmpeg_path: Path, path: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [str(ffmpeg_path), "-hide_banner", "-nostdin", "-i", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    text = (proc.stderr or b"").decode("utf-8", errors="replace")
    m = re.search(r"Stream #\d+:\d+[^\n]*Audio:[^\n]*?(\d+)\s+Hz", text)
    sr = int(m.group(1)) if m else 48000
    line = m.group(0) if m else ""
    ch = 1 if re.search(r"\bmono\b", line, re.I) else 2
    return sr, ch


def decode_audio_via_ffmpeg(ffmpeg_path: Path, path: Path) -> DecodedPcm:
    """用 FFmpeg 把 MP3/AAC 等压缩音频解码为源采样率 s16le PCM，再转 float32。"""
    src_sr, src_ch = _probe_audio_format_via_ffmpeg(ffmpeg_path, path)
    proc = subprocess.run(
        [
            str(ffmpeg_path),
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            str(src_ch),
            "-ar",
            str(src_sr),
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"FFmpeg 解码音频失败（exit {proc.returncode}）：{(proc.stderr or b'').decode('utf-8', errors='replace')[-300:]}")
    shorts = array("h")
    shorts.frombytes(proc.stdout)
    out = array("f", [0.0]) * len(shorts)
    for i, s in enumerate(shorts):
        out[i] = s / 32768.0
    return DecodedPcm(sample_rate=src_sr, channels=src_ch, samples=out)


def decode_audio_file(path: Path, *, ffmpeg_path: Path | None = None) -> DecodedPcm:
    """优先纯 Python 解码 WAV；非 WAV 或压缩 WAV 回退 FFmpeg 解码（需 ffmpeg_path）。"""
    if path.suffix.lower() == ".wav":
        try:
            return decode_wav_pure_python(path)
        except (wave.Error, EOFError):
            pass
    if ffmpeg_path is None:
        raise ValueError(f"非 WAV 音频或压缩 WAV 需要 FFmpeg 解码：{path}")
    return decode_audio_via_ffmpeg(ffmpeg_path, path)


def resample_and_convert_channels(pcm: DecodedPcm, target_sr: int, target_ch: int) -> array:
    """线性插值重采样 + 声道映射（mono↔stereo），纯 Python 实现。"""
    target_sr = max(1, int(target_sr))
    target_ch = max(1, int(target_ch))
    n_src_frames = pcm.frame_count
    if n_src_frames <= 0:
        return array("f")
    if pcm.sample_rate == target_sr and pcm.channels == target_ch:
        # 同采样率同声道直通：与原线性插值公式 frac=0 时 v0 + (v1-v0)*0.0 逐位等价，省去逐样本 Python 循环
        return array("f", pcm.samples)
    n_out_frames = max(1, int(round(n_src_frames * target_sr / pcm.sample_rate)))
    out = array("f", [0.0]) * (n_out_frames * target_ch)
    src = pcm.samples
    src_ch = max(1, pcm.channels)
    ratio = float(pcm.sample_rate) / float(target_sr)
    for i in range(n_out_frames):
        pos = i * ratio
        idx0 = min(n_src_frames - 1, int(pos))
        idx1 = min(n_src_frames - 1, idx0 + 1)
        frac = pos - idx0
        base0, base1 = idx0 * src_ch, idx1 * src_ch
        for c in range(target_ch):
            if src_ch == 1:
                v0, v1 = src[base0], src[base1]
            elif c < src_ch:
                v0, v1 = src[base0 + c], src[base1 + c]
            else:
                # 多声道转立体声第 2 声道（如 5.1）：取可用声道均值
                v0 = sum(src[base0 + k] for k in range(src_ch)) / src_ch
                v1 = sum(src[base1 + k] for k in range(src_ch)) / src_ch
            out[i * target_ch + c] = v0 + (v1 - v0) * frac
    return out


def mix_clips_to_s16le(
    clips: list[MixClipSpec],
    *,
    target_sample_rate: int,
    target_channels: int,
    total_duration_us: int,
) -> tuple[bytes, int]:
    """把全部片段叠加混音到长度精确为 total_duration_us 的立体声/单声道缓冲，返回 (s16le_bytes, 实际帧数)。"""
    sr = int(target_sample_rate)
    ch = int(target_channels)
    total_frames = max(0, int(round(int(total_duration_us) * sr / 1_000_000)))
    mix = array("f", [0.0]) * (total_frames * ch)
    for clip in clips:
        if clip.muted or clip.volume <= 0.0 or clip.duration_us <= 0 or total_frames <= 0:
            continue
        start_sample_out = int(round(int(clip.start_us) * sr / 1_000_000))
        if start_sample_out >= total_frames:
            continue
        # 源帧区间：按源采样率精确截取 [offset, offset + count)
        src_total = clip.pcm.frame_count
        src_off = max(0, int(clip.source_offset_sample))
        avail_src_frames = max(0, src_total - src_off)
        want_src_frames = avail_src_frames if clip.sample_count is None else min(avail_src_frames, max(0, int(clip.sample_count)))
        dur_src_frames = min(want_src_frames, int(round(int(clip.duration_us) * clip.pcm.sample_rate / 1_000_000)))
        if dur_src_frames <= 0:
            continue
        seg_pcm = DecodedPcm(
            sample_rate=clip.pcm.sample_rate,
            channels=clip.pcm.channels,
            samples=array("f", clip.pcm.samples[src_off * clip.pcm.channels : (src_off + dur_src_frames) * clip.pcm.channels]),
        )
        seg = resample_and_convert_channels(seg_pcm, sr, ch)
        seg_frames = len(seg) // ch
        out_count = min(seg_frames, total_frames - start_sample_out)
        fade_in_samples = max(0, int(round(int(clip.fade_in_us) * sr / 1_000_000)))
        fade_out_samples = max(0, int(round(int(clip.fade_out_us) * sr / 1_000_000)))
        vol = float(clip.volume)
        # 稳态区间（无淡入淡出重叠部分）：用列表推导 zip 块加法一次性累加，
        # 与逐帧 `mix[dst] += seg[src] * vol` 保持完全相同的浮点求值表达式与片段累加顺序。
        steady_end = out_count - fade_out_samples
        if fade_in_samples == 0 and steady_end >= out_count:
            # 全程无淡入淡出（最常见路径）
            n_seg = out_count
            if n_seg > 0:
                seg_slice = seg[: n_seg * ch]
                cur_chunk = mix[start_sample_out * ch : (start_sample_out + n_seg) * ch]
                if vol == 1.0:
                    mix[start_sample_out * ch : (start_sample_out + n_seg) * ch] = array("f", [a + b for a, b in zip(cur_chunk, seg_slice)])
                else:
                    mix[start_sample_out * ch : (start_sample_out + n_seg) * ch] = array("f", [a + b * vol for a, b in zip(cur_chunk, seg_slice)])
            continue

        if fade_in_samples + fade_out_samples <= out_count:
            # 稳态中段 [fade_in_samples, out_count - fade_out_samples)
            fs0 = fade_in_samples
            fs1 = max(fs0, out_count - fade_out_samples)
            if fs1 > fs0:
                d0 = (start_sample_out + fs0) * ch
                d1 = (start_sample_out + fs1) * ch
                seg_slice = seg[fs0 * ch : fs1 * ch]
                if vol == 1.0:
                    mix[d0:d1] = array("f", [a + b for a, b in zip(mix[d0:d1], seg_slice)])
                else:
                    mix[d0:d1] = array("f", [a + b * vol for a, b in zip(mix[d0:d1], seg_slice)])
            frame_iter = list(range(0, fade_in_samples)) + list(range(fs1, out_count))
        else:
            frame_iter = range(out_count)

        for f in frame_iter:
            gain = vol
            if fade_in_samples > 0 and f < fade_in_samples:
                gain *= f / float(fade_in_samples)
            remain = out_count - 1 - f
            if fade_out_samples > 0 and remain < fade_out_samples:
                gain *= max(0.0, remain / float(fade_out_samples))
            src_base = f * ch
            dst_base = (start_sample_out + f) * ch
            for c in range(ch):
                mix[dst_base + c] += seg[src_base + c] * gain

    # 同时按片段声明时间计算实际占用音频长度（用于审计报告）
    audio_end_us = max((min(int(total_duration_us), int(c.start_us) + int(c.duration_us)) for c in clips if not c.muted), default=0)
    # 防削波限幅并一次性构造 packed s16le 数组（删除原先多余的空循环）
    shorts = array("h", [int(round((-1.0 if v < -1.0 else (1.0 if v > 1.0 else v)) * 32767.0)) for v in mix])
    import sys

    if sys.byteorder != "little":
        shorts.byteswap()
    return shorts.tobytes(), audio_end_us


def write_s16le_wav(path: Path, pcm_bytes: bytes, sample_rate: int, channels: int) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(int(channels))
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm_bytes)


__all__ = [
    "DecodedPcm",
    "MixClipSpec",
    "decode_audio_file",
    "decode_audio_via_ffmpeg",
    "decode_wav_pure_python",
    "mix_clips_to_s16le",
    "resample_and_convert_channels",
    "write_s16le_wav",
]
