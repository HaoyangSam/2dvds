"""原子 JSON 文件写入与规范化内容哈希。"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any


def canonical_json_bytes(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def content_sha256_hex(data: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(data)).hexdigest()


def write_bytes_atomic(target: Path, data: bytes) -> None:
    """同目录临时文件写入 + flush/fsync + os.replace 原子替换；失败只清理本次自建临时文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def write_json_atomic(target: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    write_bytes_atomic(target, text.encode("utf-8"))


def read_json_file(target: Path) -> Any:
    return json.loads(target.read_text(encoding="utf-8"))
