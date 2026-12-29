"""Windows 文件路径安全与项目沙箱归属检查。"""
from __future__ import annotations

import re
from pathlib import Path

from app.core.errors import DomainError

_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    "CONIN$", "CONOUT$",
}
_ILLEGAL_SEGMENT_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def validate_windows_segment(name: str) -> str:
    if not isinstance(name, str) or not name:
        raise DomainError("PATH_SEGMENT_INVALID", "路径段不能为空", source="paths")
    if name in (".", ".."):
        raise DomainError("PATH_TRAVERSAL_FORBIDDEN", f"路径段不允许使用 {name}", source="paths")
    if name.endswith(".") or name.endswith(" "):
        raise DomainError("PATH_SEGMENT_INVALID", f"Windows 路径段不能以点或空格结尾：{name!r}", source="paths")
    if name != name.strip(" "):
        raise DomainError("PATH_SEGMENT_INVALID", f"Windows 路径段不能以空格开头：{name!r}", source="paths")
    if len(name) > 200:
        raise DomainError("PATH_SEGMENT_TOO_LONG", "单个路径段长度不能超过 200 字符", source="paths")
    if _ILLEGAL_SEGMENT_CHARS.search(name):
        raise DomainError("PATH_SEGMENT_INVALID", f"路径段包含 Windows 非法字符：{name!r}", source="paths")
    stem = name.split(".", 1)[0].upper()
    if stem in _RESERVED_NAMES:
        raise DomainError("PATH_RESERVED_NAME", f"路径段使用了 Windows 保留设备名：{name}", source="paths")
    return name


def validate_strict_relative_path(relative: str) -> str:
    if not relative or "\\" in relative or relative.startswith("/"):
        raise DomainError("PATH_RELATIVE_INVALID", "项目内相对路径必须使用正斜杠且不能是绝对路径", source="paths")
    if len(relative) >= 2 and relative[1] == ":":
        raise DomainError("PATH_RELATIVE_INVALID", "项目内相对路径不能带盘符", source="paths")
    segments = relative.split("/")
    for seg in segments:
        validate_windows_segment(seg)
    if len(relative) > 240:
        raise DomainError("PATH_TOO_LONG", "项目内相对路径过长（>240 字符），请控制目录层级深度", source="paths")
    return relative


def resolve_within_root(root: Path, relative: str | None = None) -> Path:
    """解析 root（含可选 relative）的真实路径，并验证未因 .. 或 junction/symlink 越出 root。"""
    root_resolved = root.resolve()
    target = (root_resolved / relative).resolve() if relative is not None else root_resolved
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise DomainError(
            "PATH_ESCAPE_FORBIDDEN",
            f"目标路径解析后越出了项目根目录（可能由 junction/symlink 或 .. 引起）：{target}",
            category="security",
            source="paths",
            suggestion="拒绝通过符号链接/目录联接访问项目外部路径",
        ) from exc
    return target


def ensure_new_project_directory(target_dir: Path) -> Path:
    """新建项目目标目录：不存在则创建；若存在必须为空目录，绝不覆盖已有用户文件。"""
    resolved = target_dir.resolve()
    if resolved.exists():
        if not resolved.is_dir():
            raise DomainError("PROJECT_DIR_NOT_DIRECTORY", f"目标路径不是目录：{resolved}", source="project_service")
        if any(resolved.iterdir()):
            raise DomainError(
                "PROJECT_DIR_NOT_EMPTY",
                f"目标目录非空，为避免覆盖已有文件已拒绝创建项目：{resolved}",
                source="project_service",
                suggestion="请选择空目录或尚不存在的目录",
            )
    else:
        # 校验父目录链上已存在的祖先确实是目录
        resolved.mkdir(parents=True, exist_ok=False)
    return resolved
