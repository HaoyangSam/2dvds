"""阶段 5 音频纯解析内核：WAV 精确 PCM 元数据与波形、MP3 逐帧扫描时长元数据（不访问 DB/外部进程）。"""
from __future__ import annotations

import io
import struct
import wave
import warnings
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.core.errors import DomainError

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import audioop as _audioop  # Python 3.11 标准库 C 级 PCM 极值扫描

MIME_WAV = "audio/wav"
MIME_MP3 = "audio/mpeg"

# MPEG 码率表（kbps），索引 0 为 free（不支持），15 非法
_BITRATE_V1_L1 = (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 0)
_BITRATE_V1_L2 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0)
_BITRATE_V1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_BITRATE_V2_L1 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 0)
_BITRATE_V2_L23 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)

_SR_V1 = (44100, 48000, 32000)
_SR_V2 = (22050, 24000, 16000)
_SR_V25 = (11025, 12000, 8000)


@dataclass(frozen=True)
class AudioInspection:
    fmt: str
    mime_type: str
    duration_us: int
    duration_num: int
    duration_den: int
    total_samples: int  # 采样帧数（per-channel sample frames）
    sample_rate: int
    channels: int
    bit_rate: int | None
    waveform_peaks: list[float] | None


WavInspection = AudioInspection
Mp3Inspection = AudioInspection


def duration_us_from_samples(sample_count: int, sample_rate: int) -> tuple[int, int, int]:
    """返回 (整数四舍五入微秒, 精确分子 num, 精确分母 den)。"""
    if sample_count <= 0 or sample_rate <= 0:
        raise ValueError("sample_count 与 sample_rate 必须为正整数")
    frac = Fraction(sample_count * 1_000_000, sample_rate)
    us = (frac.numerator * 2 + frac.denominator) // (2 * frac.denominator)
    return us, frac.numerator, frac.denominator


def _pcm_waveform_peaks(raw: bytes, nframes: int, sampwidth: int, channels: int, buckets: int) -> list[float]:
    if buckets <= 0:
        raise ValueError("buckets 必须为正整数")
    nb = min(buckets, nframes)
    frame_bytes = sampwidth * channels
    peaks: list[float] = []
    if sampwidth == 1:
        # 8-bit WAV 为 unsigned PCM，静音基准 128
        for b in range(nb):
            f0 = (b * nframes) // nb
            f1 = ((b + 1) * nframes) // nb
            seg = raw[f0 : f1] if frame_bytes == 1 else raw[f0 * frame_bytes : f1 * frame_bytes]
            mx = max((abs(x - 128) for x in seg), default=0)
            peaks.append(round(mx / 128.0, 6))
    else:
        full_scale = float(1 << (8 * sampwidth - 1))
        for b in range(nb):
            f0 = (b * nframes) // nb
            f1 = ((b + 1) * nframes) // nb
            seg = raw[f0 * frame_bytes : f1 * frame_bytes]
            mx = _audioop.max(seg, sampwidth) if seg else 0
            peaks.append(round(min(1.0, mx / full_scale), 6))
    return peaks


def inspect_wav_bytes(data: bytes, waveform_buckets: int = 128) -> WavInspection:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise DomainError(
            "AUDIO_FORMAT_MISMATCH",
            "文件扩展名为 .wav 但内容不是有效的 RIFF/WAVE 头",
            source="audio_inspect",
        )
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            if wf.getcomptype() != "NONE":
                raise DomainError(
                    "AUDIO_FORMAT_UNSUPPORTED",
                    f"仅支持未压缩 PCM WAV（当前 comptype={wf.getcomptype()!r}）",
                    source="audio_inspect",
                )
            channels = int(wf.getnchannels())
            sampwidth = int(wf.getsampwidth())
            sample_rate = int(wf.getframerate())
            nframes = int(wf.getnframes())
            if channels <= 0 or sample_rate <= 0:
                raise DomainError("AUDIO_FILE_CORRUPT", "WAV 声道数或采样率非法", source="audio_inspect")
            if sampwidth not in (1, 2, 3, 4):
                raise DomainError(
                    "AUDIO_FORMAT_UNSUPPORTED",
                    f"不支持的 PCM 采样字节宽度：{sampwidth}（仅支持 8/16/24/32-bit）",
                    source="audio_inspect",
                )
            if nframes <= 0:
                raise DomainError("AUDIO_FILE_CORRUPT", "WAV 不包含任何有效音频采样帧", source="audio_inspect")
            raw = wf.readframes(nframes)
    except DomainError:
        raise
    except wave.Error as exc:
        msg = str(exc)
        if "unknown format" in msg or "format" in msg.lower() and "pcm" in msg.lower():
            raise DomainError("AUDIO_FORMAT_UNSUPPORTED", f"WAV 非 PCM 编码不受支持：{msg}", source="audio_inspect") from exc
        raise DomainError("AUDIO_FILE_CORRUPT", f"WAV 结构损坏或不完整：{msg}", source="audio_inspect") from exc
    except (struct.error, EOFError, IndexError, ValueError):
        raise DomainError("AUDIO_FILE_CORRUPT", "WAV 头或数据块截断", source="audio_inspect") from None

    expected_bytes = nframes * channels * sampwidth
    if len(raw) < expected_bytes:
        raise DomainError(
            "AUDIO_FILE_CORRUPT",
            f"WAV 数据块被截断：声明需要 {expected_bytes} 字节 PCM，实际仅读到 {len(raw)} 字节",
            source="audio_inspect",
        )

    dur_us, num, den = duration_us_from_samples(nframes, sample_rate)
    peaks = _pcm_waveform_peaks(raw, nframes, sampwidth, channels, waveform_buckets) if waveform_buckets > 0 else None
    return AudioInspection(
        fmt="wav",
        mime_type=MIME_WAV,
        duration_us=dur_us,
        duration_num=num,
        duration_den=den,
        total_samples=nframes,
        sample_rate=sample_rate,
        channels=channels,
        bit_rate=sample_rate * channels * sampwidth * 8,
        waveform_peaks=peaks,
    )


def _parse_mp3_header(data: bytes, pos: int, end: int) -> tuple[int, int, int, int, int, int, int, int, int, int]:
    """解析单个 MPEG 音频帧头，返回 (ver_id, layer_id, br_idx, sr_idx, pad, mode, bitrate_bps, sr, spf, frame_len)。

    失败抛 DomainError（区分自由码率不支持与帧头损坏）。
    """
    if pos < 0 or pos + 4 > end:
        raise DomainError("AUDIO_FILE_CORRUPT", f"MP3 帧头在偏移 {pos} 处被截断（剩余不足 4 字节）", source="audio_inspect")
    hdr = int.from_bytes(data[pos : pos + 4], "big")
    if (hdr >> 21) & 0x7FF != 0x7FF:
        raise DomainError("AUDIO_FILE_CORRUPT", f"MP3 在偏移 {pos} 处缺少同步字（11 位 1）", source="audio_inspect")
    ver_id = (hdr >> 19) & 3
    layer_id = (hdr >> 17) & 3
    br_idx = (hdr >> 12) & 0xF
    sr_idx = (hdr >> 10) & 3
    pad = (hdr >> 9) & 1
    mode = (hdr >> 6) & 3
    if ver_id == 1 or layer_id == 0:
        raise DomainError("AUDIO_FORMAT_UNSUPPORTED", f"MP3 帧头版本或层保留值非法（ver={ver_id}, layer={layer_id}）", source="audio_inspect")
    if br_idx == 0:
        raise DomainError("AUDIO_FORMAT_UNSUPPORTED", "不支持 free-format（自由码率索引为 0）的 MP3 流", source="audio_inspect")
    if br_idx == 15 or sr_idx == 3:
        raise DomainError("AUDIO_FILE_CORRUPT", f"MP3 帧头码率或采样率索引非法（br={br_idx}, sr={sr_idx}）", source="audio_inspect")

    if ver_id == 3:  # MPEG1
        sr_table = _SR_V1
        if layer_id == 3:
            br_table, spf, slot = _BITRATE_V1_L1, 384, 4
        elif layer_id == 2:
            br_table, spf, slot = _BITRATE_V1_L2, 1152, 1
        else:
            br_table, spf, slot = _BITRATE_V1_L3, 1152, 1
    else:  # MPEG2 或 MPEG2.5
        sr_table = _SR_V2 if ver_id == 2 else _SR_V25
        if layer_id == 3:
            br_table, spf, slot = _BITRATE_V2_L1, 384, 4
        elif layer_id == 2:
            br_table, spf, slot = _BITRATE_V2_L23, 1152, 1
        else:
            br_table, spf, slot = _BITRATE_V2_L23, 576, 1

    sample_rate = sr_table[sr_idx]
    bitrate_bps = br_table[br_idx] * 1000
    if layer_id == 3:  # Layer I
        frame_len = ((12 * bitrate_bps) // sample_rate + pad) * slot
    else:
        frame_len = (spf // 8 * bitrate_bps) // sample_rate + pad
    if frame_len < 4:
        raise DomainError("AUDIO_FILE_CORRUPT", f"MP3 帧长计算异常（{frame_len} 字节）", source="audio_inspect")
    return ver_id, layer_id, br_idx, sr_idx, pad, mode, bitrate_bps, sample_rate, spf, frame_len


def _mp3_id3v2_end(data: bytes, end: int) -> int:
    if end >= 10 and data[:3] == b"ID3":
        ver_major = data[3]
        flags = data[5]
        size_bytes = (data[6], data[7], data[8], data[9])
        if any(b >= 0x80 for b in size_bytes) or ver_major not in (2, 3, 4):
            raise DomainError("AUDIO_FILE_CORRUPT", "MP3 文件 ID3v2 标签头非法", source="audio_inspect")
        tag_size = (size_bytes[0] << 21) | (size_bytes[1] << 14) | (size_bytes[2] << 7) | size_bytes[3]
        footer = 10 if (ver_major == 4 and (flags & 0x10)) else 0
        pos = 10 + tag_size + footer
        if pos > end:
            raise DomainError("AUDIO_FILE_CORRUPT", "MP3 文件 ID3v2 标签大小超出文件实际长度（截断）", source="audio_inspect")
        return pos
    return 0


def inspect_mp3_bytes(data: bytes) -> Mp3Inspection:
    # 去除尾部 ID3v1（固定 128 字节，以 TAG 开头）
    end = len(data)
    if end >= 128 and data[-128:-125] == b"TAG":
        end -= 128
    pos = _mp3_id3v2_end(data, end)
    start_pos = pos
    if pos + 4 > end or data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
        raise DomainError(
            "AUDIO_FORMAT_MISMATCH",
            "文件扩展名为 .mp3 但起始位置未找到有效 MPEG 音频帧同步头",
            source="audio_inspect",
        )

    ver0, layer0, _bi0, _si0, _pd0, mode0, _br0, sr0, spf0, fl0 = _parse_mp3_header(data, pos, end)
    if pos + fl0 > end:
        raise DomainError(
            "AUDIO_FILE_CORRUPT",
            f"MP3 首帧被截断：需要 {fl0} 字节，实际可用 {end - pos} 字节",
            source="audio_inspect",
        )

    # 逐帧扫描（同时兼容 VBR 不同帧码率/padding，采样率/版本/层/声道模式必须与首帧一致）
    # 首帧为 Xing/Info 头帧时同样是完整音频流内帧，逐帧扫描避免不同编码器 Xing 计数是否含首帧的歧义。
    channels = 1 if mode0 == 3 else 2
    frames = 0
    cur = pos
    while cur < end:
        if cur + 4 > end:
            raise DomainError("AUDIO_FILE_CORRUPT", f"MP3 末尾残留不足一帧的碎片字节（{end - cur} 字节）", source="audio_inspect")
        # 快速预检同步字后再做完整表解析
        if data[cur] != 0xFF or (data[cur + 1] & 0xE0) != 0xE0:
            raise DomainError("AUDIO_FILE_CORRUPT", f"MP3 在帧偏移 {cur} 处帧边界失步或混入非音频数据", source="audio_inspect")
        _v, _l, _bi, _si, _pd, m, _br, sr, _spf, fl = _parse_mp3_header(data, cur, end)
        if sr != sr0 or m != mode0 or _v != ver0 or _l != layer0:
            raise DomainError(
                "AUDIO_FILE_CORRUPT",
                f"MP3 帧参数在流中途发生不一致变化（偏移 {cur}）",
                source="audio_inspect",
            )
        cur += fl
        if cur > end:
            raise DomainError(
                "AUDIO_FILE_CORRUPT",
                f"MP3 最后一帧被截断（需要 {fl} 字节，仅余 {end - (cur - fl)} 字节）",
                source="audio_inspect",
            )
        frames += 1

    if frames <= 0:
        raise DomainError("AUDIO_FILE_CORRUPT", "MP3 未包含任何完整音频帧", source="audio_inspect")
    total_samples = frames * spf0
    dur_us, num, den = duration_us_from_samples(total_samples, sr0)
    br_frac = Fraction((end - start_pos) * 8 * sr0, total_samples)
    avg_bit_rate = (br_frac.numerator * 2 + br_frac.denominator) // (2 * br_frac.denominator)
    return AudioInspection(
        fmt="mp3",
        mime_type=MIME_MP3,
        duration_us=dur_us,
        duration_num=num,
        duration_den=den,
        total_samples=total_samples,
        sample_rate=sr0,
        channels=channels,
        bit_rate=int(avg_bit_rate),
        waveform_peaks=None,  # MP3 波形由前端浏览器 Web Audio 解码真实 PCM 后生成，后端绝不伪造
    )


def normalize_audio_extension(filename: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in (".wav", ".mp3"):
        raise DomainError(
            "AUDIO_EXTENSION_UNSUPPORTED",
            f"音频导入当前仅支持 .wav 与 .mp3，不支持扩展名 {ext or '(无扩展名)'}",
            source="audio_inspect",
        )
    return ext


def inspect_audio_bytes(data: bytes, filename: str, waveform_buckets: int = 128) -> AudioInspection:
    ext = normalize_audio_extension(filename)
    if not data:
        raise DomainError("AUDIO_FILE_CORRUPT", "上传的音频文件为空", source="audio_inspect")
    if ext == ".wav":
        return inspect_wav_bytes(data, waveform_buckets=waveform_buckets)
    return inspect_mp3_bytes(data)
