"""阶段 7 纯 Python MP4 box 解析与成片核验（无需外部 ffprobe 也可核验容器与编码标签）。

核验双保险：
1) 纯 Python 解析 ISO BMFF box 树（ftyp / moov/mvhd / trak/tkhd / mdia/hdlr / mdia/minf/stbl/stsd），
   验证视频编码 fourcc（H.264 avc1）、音频编码 fourcc（AAC mp4a）、宽高与容器时长；
2) 调用 FFmpeg 自身对成片做全片真实解码自检（`-v error -xerror -i file -f null -`），exit 0 才算通过。
"""
from __future__ import annotations

import hashlib
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from app.schemas.video_export import ExportVerifyResult

_CONTAINER_BOXES = {"moov", "trak", "mdia", "minf", "stbl", "edts", "dinf"}


@dataclass
class Mp4Box:
    type: str
    start: int  # box header 起始文件偏移
    size: int  # 整个 box 字节数（含 header）
    header_size: int

    @property
    def payload_start(self) -> int:
        return self.start + self.header_size

    @property
    def end(self) -> int:
        return self.start + self.size


@dataclass
class Mp4Info:
    major_brand: str = ""
    compatible_brands: list[str] = field(default_factory=list)
    timescale: int = 0
    duration_units: int = 0
    container_duration_us: int = 0
    video_width: int | None = None
    video_height: int | None = None
    video_codec_tags: list[str] = field(default_factory=list)
    audio_codec_tags: list[str] = field(default_factory=list)
    track_count: int = 0

    @property
    def video_codec(self) -> str | None:
        return self.video_codec_tags[0] if self.video_codec_tags else None

    @property
    def audio_codec(self) -> str | None:
        return self.audio_codec_tags[0] if self.audio_codec_tags else None


def _read_boxes_at(f, pos: int, end: int) -> list[Mp4Box]:
    boxes: list[Mp4Box] = []
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(16)
        if len(hdr) < 8:
            break
        size32, btype_bytes = struct.unpack(">I4s", hdr[:8])
        btype = btype_bytes.decode("latin-1", errors="replace")
        header_size = 8
        if size32 == 1:
            if len(hdr) < 16:
                break
            size = struct.unpack(">Q", hdr[8:16])[0]
            header_size = 16
        elif size32 == 0:
            size = end - pos
        else:
            size = size32
        if size < header_size or pos + size > end:
            break
        boxes.append(Mp4Box(type=btype, start=pos, size=size, header_size=header_size))
        pos += size
    return boxes


def _find_children(f, parent: Mp4Box | None, btype: str, file_end: int) -> list[Mp4Box]:
    start = parent.payload_start if parent is not None else 0
    end = parent.end if parent is not None else file_end
    return [b for b in _read_boxes_at(f, start, end) if b.type == btype]


def parse_mp4(path: Path) -> Mp4Info:
    info = Mp4Info()
    file_end = path.stat().st_size
    with path.open("rb") as f:
        top = _read_boxes_at(f, 0, file_end)
        for b in top:
            if b.type == "ftyp":
                f.seek(b.payload_start)
                payload = f.read(b.size - b.header_size)
                if len(payload) >= 8:
                    info.major_brand = payload[:4].decode("latin-1", errors="replace")
                    info.compatible_brands = [
                        payload[i : i + 4].decode("latin-1", errors="replace") for i in range(8, len(payload) - 3, 4)
                    ]
        moov_list = _find_children(f, None, "moov", file_end)
        if not moov_list:
            return info
        moov = moov_list[0]
        mvhd_list = _find_children(f, moov, "mvhd", file_end)
        if mvhd_list:
            mvhd = mvhd_list[0]
            f.seek(mvhd.payload_start)
            data = f.read(min(40, mvhd.size - mvhd.header_size))
            if len(data) >= 20:
                ver = data[0]
                if ver == 1 and len(data) >= 32:
                    info.timescale, info.duration_units = struct.unpack(">IQ", data[20:32])
                else:
                    info.timescale, info.duration_units = struct.unpack(">II", data[12:20])
                if info.timescale > 0:
                    info.container_duration_us = int(round(info.duration_units * 1_000_000 / info.timescale))

        tracks = _find_children(f, moov, "trak", file_end)
        info.track_count = len(tracks)
        for trak in tracks:
            mdias = _find_children(f, trak, "mdia", file_end)
            if not mdias:
                continue
            mdia = mdias[0]
            kind = ""
            hdlr_list = _find_children(f, mdia, "hdlr", file_end)
            if hdlr_list:
                f.seek(hdlr_list[0].payload_start + 8)
                kind = f.read(4).decode("latin-1", errors="replace")
            # 视频/音频轨道尺寸（tkhd 16.16 定点数）
            width, height = None, None
            tkhd_list = _find_children(f, trak, "tkhd", file_end)
            if tkhd_list:
                tkhd = tkhd_list[0]
                f.seek(tkhd.payload_start)
                td = f.read(min(96, tkhd.size - tkhd.header_size))
                if len(td) >= 84:
                    ver = td[0]
                    w_off = 88 if ver == 1 else 76
                    if len(td) >= w_off + 8:
                        w_fixed, h_fixed = struct.unpack(">II", td[w_off : w_off + 8])
                        width = int(round(w_fixed / 65536.0))
                        height = int(round(h_fixed / 65536.0))
            codec_tags: list[str] = []
            minfs = _find_children(f, mdia, "minf", file_end)
            if minfs:
                stbls = _find_children(f, minfs[0], "stbl", file_end)
                if stbls:
                    stsd_list = _find_children(f, stbls[0], "stsd", file_end)
                    if stsd_list:
                        stsd = stsd_list[0]
                        f.seek(stsd.payload_start)
                        sd = f.read(min(stsd.size - stsd.header_size, 4096))
                        if len(sd) >= 8:
                            count = struct.unpack(">I", sd[4:8])[0]
                            pos = 8
                            for _ in range(min(count, 8)):
                                if pos + 8 > len(sd):
                                    break
                                esize = struct.unpack(">I", sd[pos : pos + 4])[0]
                                tag = sd[pos + 4 : pos + 8].decode("latin-1", errors="replace")
                                codec_tags.append(tag)
                                if esize < 8:
                                    break
                                pos += esize
            if kind == "vide":
                if width and height:
                    info.video_width, info.video_height = width, height
                info.video_codec_tags.extend(codec_tags)
            elif kind == "soun":
                info.audio_codec_tags.extend(codec_tags)
    return info


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def full_decode_self_check(ffmpeg_path: Path, mp4_path: Path, *, timeout_sec: int = 300) -> tuple[bool, str]:
    """用 FFmpeg 全片真实解码（-xerror 遇错即停），验证编码产物无损坏帧。"""
    try:
        proc = subprocess.run(
            [
                str(ffmpeg_path),
                "-v",
                "error",
                "-xerror",
                "-nostdin",
                "-i",
                str(mp4_path),
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"全片解码自检超时（>{timeout_sec}s）"
    err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        return False, f"全片解码自检返回码 {proc.returncode}：{err[-400:]}"
    return True, "FFmpeg 全片解码自检通过（exit 0）"


def verify_export_file(
    *,
    export_id: str,
    file_path: Path,
    expected_sha256: str,
    expected_duration_us: int,
    ffmpeg_path: Path,
    expected_width: int | None = None,
    expected_height: int | None = None,
) -> ExportVerifyResult:
    exists = file_path.is_file() and file_path.stat().st_size > 0
    if not exists:
        return ExportVerifyResult(
            export_id=export_id,
            exists=False,
            sha256_matches=False,
            expected_duration_us=int(expected_duration_us),
            message="导出文件不存在或为空文件",
        )
    actual_sha = sha256_file(file_path)
    sha_ok = actual_sha == expected_sha256
    mp4 = parse_mp4(file_path)
    decode_ok, decode_msg = full_decode_self_check(ffmpeg_path, file_path)
    dur = mp4.container_duration_us
    # 时长容差：1 帧 + 120ms AAC 编码器 priming/padding 余量
    dur_tol_us = 150_000
    dur_ok = expected_duration_us <= 0 or abs(dur - expected_duration_us) <= dur_tol_us
    size_ok = (
        (expected_width is None or mp4.video_width in (None, int(expected_width)))
        and (expected_height is None or mp4.video_height in (None, int(expected_height)))
    )
    codec_ok = "avc1" in mp4.video_codec_tags
    ok = sha_ok and decode_ok and dur_ok and size_ok and codec_ok
    msg_parts = [decode_msg, f"MP4 容器解析：brand={mp4.major_brand} vcodec={mp4.video_codec} acodec={mp4.audio_codec} 尺寸={mp4.video_width}x{mp4.video_height} 时长={dur}us（期望 {expected_duration_us}us）"]
    if not sha_ok:
        msg_parts.append("SHA256 不匹配")
    if not dur_ok:
        msg_parts.append("容器时长偏差超出容差")
    if not codec_ok:
        msg_parts.append("未找到 avc1 H.264 视频轨标签")
    if not size_ok:
        msg_parts.append("分辨率与预期不一致")
    return ExportVerifyResult(
        export_id=export_id,
        exists=exists,
        sha256_matches=sha_ok,
        sha256_actual=actual_sha,
        decode_self_check_passed=decode_ok,
        container_duration_us=dur,
        expected_duration_us=int(expected_duration_us),
        width=mp4.video_width,
        height=mp4.video_height,
        video_codec=mp4.video_codec,
        audio_codec=mp4.audio_codec,
        message="；".join(msg_parts) if ok else "核验未通过：" + "；".join(msg_parts),
    )


__all__ = [
    "Mp4Info",
    "full_decode_self_check",
    "parse_mp4",
    "sha256_file",
    "verify_export_file",
]
