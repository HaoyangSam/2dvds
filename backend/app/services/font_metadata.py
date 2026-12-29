"""纯字体文件元数据解析（fontTools）：不做任何文件复制，不做授权结论判断。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from fontTools.ttLib import TTCollection, TTFont

MAGIC_BY_EXT: dict[str, tuple[bytes, ...]] = {
    ".ttf": (b"\x00\x01\x00\x00", b"true"),
    ".otf": (b"OTTO",),
    ".woff": (b"wOFF",),
    ".woff2": (b"wOF2",),
}

MIME_BY_EXT: dict[str, str] = {
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}

ALLOWED_IMPORT_EXTS = frozenset(MIME_BY_EXT.keys())
UNSUPPORTED_SCAN_EXTS = frozenset({".fon", ".pfb", ".pfm", ".fot"})

_FSTYPE_FLAGS: list[tuple[int, str]] = [
    (0x0002, "restricted_license_embedding"),
    (0x0004, "preview_and_print_embedding"),
    (0x0008, "editable_embedding"),
    (0x0100, "no_subsetting"),
    (0x0200, "bitmap_embedding_only"),
]

_FSTYPE_LABELS_CN = {
    "restricted_license_embedding": "受限许可嵌入（Restricted License）",
    "preview_and_print_embedding": "预览与打印嵌入（Preview & Print）",
    "editable_embedding": "可编辑嵌入（Editable）",
    "no_subsetting": "禁止子集化（No Subsetting）",
    "bitmap_embedding_only": "仅位图嵌入（Bitmap Only）",
    "installable_embedding": "可安装嵌入（Installable）",
}


@dataclass
class FontFaceMeta:
    family_name: str
    subfamily_name: str
    postscript_name: str | None
    full_name: str | None
    weight: int
    italic: bool
    face_index: int
    is_variable: bool
    wght_min: float | None
    wght_max: float | None
    font_version: str | None
    fs_type: int | None
    fs_type_flags: list[str] = field(default_factory=list)
    embedded_license_text: str | None = None
    embedded_license_url: str | None = None


def fs_type_flags(fs_type: int | None) -> list[str]:
    if fs_type is None:
        return []
    flags = [label for bit, label in _FSTYPE_FLAGS if fs_type & bit]
    has_embedding_mode = bool(fs_type & (0x0002 | 0x0004 | 0x0008))
    if not has_embedding_mode and fs_type == 0:
        return ["installable_embedding"]
    return flags


def fs_type_technical_hint(fs_type: int | None, flags: list[str] | None = None) -> str:
    """生成中文字体内嵌技术提示（严禁包含任何授权通过结论）。"""
    resolved_flags = flags if flags is not None else fs_type_flags(fs_type)
    if not resolved_flags:
        label = "未标明具体嵌入位（原始 fsType 值参考）"
    else:
        label = "、".join(_FSTYPE_LABELS_CN.get(f, f) for f in resolved_flags)
    return f"嵌入技术限制参考：{label}（fsType={fs_type}）——此字段仅为字体内嵌技术标志，不构成商业使用或再分发许可证明"


def stream_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_header4(stream: BinaryIO) -> bytes:
    pos = stream.tell()
    try:
        stream.seek(0)
        return stream.read(4)
    finally:
        stream.seek(pos)


def check_magic_for_ext(path: Path, ext: str) -> bool:
    expected = MAGIC_BY_EXT.get(ext.lower(), ())
    with open(path, "rb") as fh:
        head = fh.read(4)
    return any(head.startswith(m) for m in expected)


def num_faces_in_collection(path: Path) -> int:
    ttc = TTCollection(str(path), lazy=True)
    try:
        return len(ttc.fonts)
    finally:
        ttc.close()


def parse_font_face(path: Path, face_index: int = 0) -> FontFaceMeta:
    num = face_index if path.suffix.lower() == ".ttc" else -1
    font = TTFont(str(path), fontNumber=num, lazy=False)
    try:
        name = font["name"]
        family = name.getBestFamilyName() or name.getDebugName(1) or path.stem
        subfamily = name.getBestSubFamilyName() or name.getDebugName(2) or "Regular"
        ps_name = name.getDebugName(6) or None
        full_name = name.getDebugName(4) or family
        version_str = name.getDebugName(5) or None
        if not version_str and "head" in font:
            version_str = f"Version {font['head'].fontRevision:.3f}"

        weight = 400
        if "OS/2" in font and getattr(font["OS/2"], "usWeightClass", 0):
            weight = max(1, min(int(font["OS/2"].usWeightClass), 1000))
        italic = False
        if "head" in font and (int(font["head"].macStyle) & 0x02):
            italic = True
        if "OS/2" in font and (int(font["OS/2"].fsSelection) & 0x01):
            italic = True

        fs_type = int(font["OS/2"].fsType) if "OS/2" in font and font["OS/2"].fsType is not None else None
        is_variable = "fvar" in font
        wght_min: float | None = None
        wght_max: float | None = None
        if is_variable:
            axes = {a.axisTag: a for a in font["fvar"].axes}
            if "wght" in axes:
                wght_min = float(axes["wght"].minValue)
                wght_max = float(axes["wght"].maxValue)
            else:
                wght_min = wght_max = float(weight)

        lic_text = name.getDebugName(13)
        lic_url = name.getDebugName(14)
        return FontFaceMeta(
            family_name=str(family)[:200],
            subfamily_name=str(subfamily)[:200],
            postscript_name=(str(ps_name)[:200] if ps_name else None),
            full_name=(str(full_name)[:200] if full_name else None),
            weight=weight,
            italic=bool(italic),
            face_index=face_index,
            is_variable=is_variable,
            wght_min=wght_min,
            wght_max=wght_max,
            font_version=(str(version_str)[:100] if version_str else None),
            fs_type=fs_type,
            fs_type_flags=fs_type_flags(fs_type),
            embedded_license_text=(str(lic_text)[:4000] if lic_text else None),
            embedded_license_url=(str(lic_url)[:2048] if lic_url else None),
        )
    finally:
        # 立即释放文件句柄，避免 Windows 下后续移动/删除临时文件被占用
        font.close()
