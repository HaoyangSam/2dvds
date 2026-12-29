"""配置、路径安全、junction 越界防护、原子写补偿与日志脱敏测试。"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

import pytest

from app.core.atomic_io import read_json_file, write_json_atomic
from app.core.config import AppConfig, default_dvds_home, load_config_from_env
from app.core.errors import DomainError
from app.core.logging import read_jsonl_logs, redact_sensitive, request_id_var, setup_logging
from app.core.paths import (
    ensure_new_project_directory,
    resolve_within_root,
    validate_strict_relative_path,
    validate_windows_segment,
)


def test_config_env_override_isolated_from_real_user_home() -> None:
    env = {"LOCALAPPDATA": r"C:\FakeLocalAppData"}
    assert default_dvds_home(env) == Path(r"C:\FakeLocalAppData") / "2dvds"
    cfg_default = load_config_from_env(env)
    assert cfg_default.home_path == Path(r"C:\FakeLocalAppData") / "2dvds"
    cfg_override = load_config_from_env({"DVDS_HOME": r"D:\CustomData\dvds", "LOCALAPPDATA": r"C:\Fake"})
    assert cfg_override.home_path == Path(r"D:\CustomData\dvds")
    # 以上均为纯字符串计算，未触碰任何真实目录


def test_windows_segment_rules() -> None:
    bad = ["CON", "con.txt", "PRN", "AUX", "NUL", "COM1", "com3.png", "LPT9.dat", "foo.", "foo ", " foo", "a:b", "a?b", "a|b", "..", "."]
    for name in bad:
        with pytest.raises(DomainError):
            validate_windows_segment(name)
    assert validate_windows_segment("assets") == "assets"
    assert validate_windows_segment("角色_1") == "角色_1"

    for rel in ["../x.png", "a/../b", "assets//a.png", "CON/a.png", "assets/dir./a.png", "a\\b.png", "/abs.png", "C:/a.png"]:
        with pytest.raises(DomainError):
            validate_strict_relative_path(rel)
    assert validate_strict_relative_path("assets/fonts/my_font_v1.ttf") == "assets/fonts/my_font_v1.ttf"


def test_real_ntfs_junction_escape_blocked_and_cleanly_removed(tmp_path: Path) -> None:
    project_root = tmp_path / "project_root"
    outside_dir = tmp_path / "outside_user_data"
    project_root.mkdir()
    outside_dir.mkdir()
    secret_file = outside_dir / "user_secret.txt"
    secret_file.write_text("DO NOT TOUCH", encoding="utf-8")

    link = project_root / "junction_to_outside"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside_dir)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"mklink /J 失败：{result.stdout} {result.stderr}"

    try:
        with pytest.raises(DomainError) as exc:
            resolve_within_root(project_root, "junction_to_outside/user_secret.txt")
        assert exc.value.code == "PATH_ESCAPE_FORBIDDEN"

        safe_resolved = resolve_within_root(project_root, "assets/images/a.png")
        assert safe_resolved.is_relative_to(project_root.resolve())
    finally:
        # 只移除 junction 本身（os.rmdir 对 NTFS 目录联接只删链接不删目标）
        os.rmdir(str(link))

    assert not link.exists()
    assert secret_file.read_text(encoding="utf-8") == "DO NOT TOUCH"


def test_nonempty_directory_protected(tmp_path: Path) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    sentinel = target / "keep_me.txt"
    sentinel.write_text("user data", encoding="utf-8")
    with pytest.raises(DomainError) as exc:
        ensure_new_project_directory(target)
    assert exc.value.code == "PROJECT_DIR_NOT_EMPTY"
    assert sentinel.read_text(encoding="utf-8") == "user data"


def test_atomic_json_write_and_failure_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    write_json_atomic(target, {"version": 1, "中文": "你好"})
    assert read_json_file(target)["中文"] == "你好"
    original_bytes = target.read_bytes()

    import app.core.atomic_io as aio

    def fail_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(aio.os, "replace", fail_replace)
    with pytest.raises(OSError):
        write_json_atomic(target, {"version": 2})

    assert target.read_bytes() == original_bytes, "原子替换失败时原文件被修改"
    leftovers = list(tmp_path.glob("*.tmp")) + list(tmp_path.glob(".*.tmp"))
    assert leftovers == [], f"临时文件未清理干净：{leftovers}"


def test_import_and_create_app_have_zero_filesystem_side_effects(tmp_path: Path) -> None:
    import subprocess
    import sys

    fake_localappdata = tmp_path / "fake_localappdata"
    env = dict(os.environ)
    env.pop("DVDS_HOME", None)
    env["LOCALAPPDATA"] = str(fake_localappdata)
    backend_dir = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(backend_dir)
    result = subprocess.run(
        [sys.executable, "-c", "import app.main; app.main.create_app()"],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not (fake_localappdata / "2dvds").exists(), "import/create_app 不得在默认 LOCALAPPDATA 下创建任何目录"


def test_json_logging_redacts_secrets_and_propagates_request_id(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    logger = setup_logging(log_dir, level="INFO")
    setup_logging(log_dir, level="INFO")  # 重复调用不重复挂载

    token = request_id_var.set("req_unit_test_001")
    try:
        logger.info(
            "测试脱敏日志",
            extra={"api_key": "sk-SECRET-123456", "profile": {"token": "tok-9999", "safe": "ok"}},
        )
    finally:
        request_id_var.reset(token)
    for handler in logger.handlers:
        handler.flush()

    log_file = log_dir / "dvds.log.jsonl"
    raw = log_file.read_text(encoding="utf-8")
    assert "sk-SECRET-123456" not in raw
    assert "tok-9999" not in raw
    assert "REDACTED" in raw

    entries = read_jsonl_logs(log_file)
    matching = [e for e in entries if e["message"] == "测试脱敏日志"]
    assert len(matching) == 1, "重复挂载 handler 导致日志重复写入"
    assert matching[0]["request_id"] == "req_unit_test_001"
    assert redact_sensitive("plain", "password") == "[REDACTED]"
