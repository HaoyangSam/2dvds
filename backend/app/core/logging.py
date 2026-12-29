"""JSON 结构化日志与敏感信息脱敏。"""
from __future__ import annotations

import contextvars
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.errors import DomainError

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
SENSITIVE_KEYS = frozenset({"api_key", "apikey", "password", "token", "access_token", "authorization", "secret", "client_secret"})
REDACTED = "[REDACTED]"


def redact_sensitive(value: Any, key_hint: str = "") -> Any:
    if key_hint.lower() in SENSITIVE_KEYS:
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact_sensitive(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(v, key_hint) for v in value]
    if isinstance(value, str):
        lowered = key_hint.lower()
        if any(s in lowered for s in ("api_key", "token", "password", "secret", "authorization")):
            return REDACTED
    return value


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive(record.getMessage()),
            "request_id": getattr(record, "request_id", None) or request_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key not in {
                "name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module",
                "exc_info", "exc_text", "stack_info", "lineno", "funcName", "created", "msecs",
                "relativeCreated", "thread", "threadName", "processName", "process", "request_id",
            }:
                payload[f"field_{key}"] = redact_sensitive(value, key)
        if record.exc_info and record.exc_text:
            payload["exception"] = record.exc_text
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(log_dir: Path | None = None, *, level: str = "INFO") -> logging.Logger:
    """配置根 logger；重复调用幂等，不会叠加重复输出。"""
    logger = logging.getLogger("dvds")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    if not getattr(logger, "_dvds_configured", False):
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(JsonLogFormatter())
        logger.addHandler(stream_handler)
        logger._dvds_configured = True  # type: ignore[attr-defined]

    # 文件句柄只挂载一次（测试各自独立临时目录时可先关闭先前测试的文件句柄）
    existing_file = getattr(logger, "_dvds_file_path", None)
    if log_dir is not None:
        target_log = (log_dir / "dvds.log.jsonl").resolve()
        if existing_file != target_log:
            for handler in list(logger.handlers):
                if isinstance(handler, logging.FileHandler):
                    logger.removeHandler(handler)
                    handler.close()
            log_dir.mkdir(parents=True, exist_ok=True)
            from logging.handlers import RotatingFileHandler

            file_handler = RotatingFileHandler(
                target_log, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(JsonLogFormatter())
            logger.addHandler(file_handler)
            logger._dvds_file_path = target_log  # type: ignore[attr-defined]
    return logger


def read_jsonl_logs(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    lines = log_path.read_text(encoding="utf-8").splitlines()
    try:
        return [json.loads(line) for line in lines if line.strip()]
    except json.JSONDecodeError as exc:
        raise DomainError("LOG_FORMAT_INVALID", f"日志文件不是合法 JSONL：{log_path}") from exc
