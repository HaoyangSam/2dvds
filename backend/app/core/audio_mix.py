"""阶段 7 纯 Python 整片混音内核入口（纯内存数学计算，无 subprocess / 网络 / SQLite 依赖）。

底层实现位于 `app.services.audio_mixdown_service.mix_clips_to_s16le`（纯 array/memoryview 数学混合、
音量缩放、淡入淡出与防削波）；外部音频文件解码与统一采样率/声道转换由服务层
（`decode_audio_file` / `decode_audio_via_ffmpeg`）在混音前完成。
本模块按锁定方案 5.3 提供 `core.audio_mix` 稳定导入路径与 AST 纯内核边界审计目标。
"""
from __future__ import annotations

from app.services.audio_mixdown_service import (
    MixClipSpec,
    mix_clips_to_s16le,
    write_s16le_wav,
)

__all__ = ["MixClipSpec", "mix_clips_to_s16le", "write_s16le_wav"]
