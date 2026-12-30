"""阶段 7 纯 Python MP4 ISO-BMFF box 解析入口（纯文件字节解析，无 subprocess / 网络 / SQLite）。

`parse_mp4` 只读取文件字节解析 `mvhd`/`tkhd`/`hdlr`/`stsd` 得到时长、分辨率与编码 fourcc；
全片解码自检由调用方在核验层另行调用（不在本纯解析模块内）。
"""
from __future__ import annotations

from app.services.mp4_inspect import Mp4Box, Mp4Info, parse_mp4, sha256_file

__all__ = ["Mp4Box", "Mp4Info", "parse_mp4", "sha256_file"]
