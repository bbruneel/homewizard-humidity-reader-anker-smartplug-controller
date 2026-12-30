"""Logging configuration using loguru.

Configures structured logging with rotation, compression, and retention.
- Log level can be controlled via HUMIDITY_PLUG_LOG_LEVEL.
- Log file path can be controlled via HUMIDITY_PLUG_LOG_FILE.
- Console logging can be controlled via HUMIDITY_PLUG_CONSOLE_LOGGING.

Exception diagnostics (variable values) are disabled so passwords and tokens
never appear in logged tracebacks. Message text is also scrubbed for known
secret env values and common credential patterns.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

load_dotenv(override=False)

DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVEL_ENV_VAR = "HUMIDITY_PLUG_LOG_LEVEL"
LOG_FILE_ENV_VAR = "HUMIDITY_PLUG_LOG_FILE"
CONSOLE_LOGGING_ENV_VAR = "HUMIDITY_PLUG_CONSOLE_LOGGING"
DEFAULT_LOG_FILE = "/var/log/humidity-plug-controller/humidity-plug-controller.log"
FALLBACK_LOG_FILE = (
    Path.home()
    / ".local"
    / "log"
    / "humidity-plug-controller"
    / "humidity-plug-controller.log"
)
LOG_RETENTION_DAYS = 30
DEFAULT_CONSOLE_LOGGING = "false"
TRUE_VALUES = ("true", "1", "yes", "on")

SENSITIVE_ENV_VARS = ("HOMEWIZARD_PASSWORD",)

_PASSWORD_ASSIGN_RE = re.compile(
    r"((?:HOMEWIZARD_PASSWORD|password)\s*[:=]\s*)(\S+)",
    re.IGNORECASE,
)
_PASSWORD_DICT_RE = re.compile(
    r"(['\"](?:homewizard_)?password['\"]\s*:\s*['\"])([^'\"]+)(['\"])",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)(\S+)", re.IGNORECASE)
_TOKEN_ASSIGN_RE = re.compile(
    r"((?:access_token|token)\s*[:=]\s*['\"]?)([A-Za-z0-9._\-+=/]+)",
    re.IGNORECASE,
)

_REDACTED = "[REDACTED]"


def _env_or_default(name: str, default: str) -> str:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def mask_secret(
    secret: str, *, visible_prefix: int = 2, visible_suffix: int = 2
) -> str:
    """Mask a short secret for intentional debug use."""
    if not secret:
        return ""
    if len(secret) <= visible_prefix + visible_suffix + 1:
        return _REDACTED
    return f"{secret[:visible_prefix]}...{secret[-visible_suffix:]}"


def mask_token(token: str) -> str:
    """Mask a bearer or access token for safe logging."""
    if not token:
        return ""

    raw = token.strip()
    prefix = ""
    if raw.lower().startswith("bearer "):
        prefix = "Bearer "
        raw = raw[7:].strip()

    if len(raw) <= 14:
        if len(raw) > 4:
            return f"{prefix}{raw[:2]}...{raw[-2:]}"
        return f"{prefix}{_REDACTED}" if prefix else _REDACTED

    return f"{prefix}{raw[:10]}...{raw[-4:]}"


def _secrets_from_env() -> tuple[str, ...]:
    """Collect non-empty sensitive env values to scrub from log text."""
    secrets: list[str] = []
    for name in SENSITIVE_ENV_VARS:
        value = os.getenv(name)
        if value is None:
            continue
        stripped = value.strip()
        if stripped:
            secrets.append(stripped)
    secrets.sort(key=len, reverse=True)
    return tuple(secrets)


def redact_secrets(text: str, secrets: tuple[str, ...] | None = None) -> str:
    """Redact passwords, tokens, and related patterns from log text."""
    if not text:
        return text

    if secrets is None:
        secrets = _secrets_from_env()

    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, _REDACTED)

    redacted = _PASSWORD_DICT_RE.sub(rf"\1{_REDACTED}\3", redacted)
    redacted = _PASSWORD_ASSIGN_RE.sub(rf"\1{_REDACTED}", redacted)
    redacted = _BEARER_RE.sub(lambda match: mask_token(match.group(0)), redacted)
    redacted = _TOKEN_ASSIGN_RE.sub(
        lambda match: f"{match.group(1)}{mask_token(match.group(2))}",
        redacted,
    )
    return redacted


def _scrub_record(record: dict) -> bool:
    """Loguru filter: scrub secrets from the message before it is written."""
    record["message"] = redact_secrets(str(record["message"]))
    return True


def get_log_level() -> str:
    """Get log level from environment variable or return default."""
    level = _env_or_default(LOG_LEVEL_ENV_VAR, DEFAULT_LOG_LEVEL).upper()
    valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    if level not in valid_levels:
        logger.warning(
            f"Invalid log level '{level}', defaulting to {DEFAULT_LOG_LEVEL}"
        )
        return DEFAULT_LOG_LEVEL
    return level


def setup_logging(
    log_file: str | Path | None = None, log_level: str | None = None
) -> Path:
    """Configure loguru logger with file rotation, compression, and retention."""
    logger.remove()

    if log_file is None:
        log_file = _env_or_default(LOG_FILE_ENV_VAR, DEFAULT_LOG_FILE)
    log_file_path = Path(log_file)
    level = log_level or get_log_level()

    try:
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        fallback_path = FALLBACK_LOG_FILE
        fallback_path.parent.mkdir(parents=True, exist_ok=True)
        print(
            f"Warning: Permission denied creating log directory at {log_file_path.parent}. "
            f"Using fallback location: {fallback_path}",
            file=sys.stderr,
        )
        log_file_path = fallback_path

    log_format = (
        "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | "
        "{name}:{function}:{line} - {message}"
    )

    common_handler_kwargs = {
        "format": log_format,
        "level": level,
        "filter": _scrub_record,
        "backtrace": True,
        "diagnose": False,
    }

    logger.add(
        log_file_path,
        rotation="00:00",
        retention=f"{LOG_RETENTION_DAYS} days",
        compression="gz",
        enqueue=True,
        **common_handler_kwargs,
    )

    console_logging = _env_or_default(
        CONSOLE_LOGGING_ENV_VAR, DEFAULT_CONSOLE_LOGGING
    ).lower()
    if console_logging in TRUE_VALUES:
        logger.add(
            lambda msg: print(msg, end=""),
            colorize=True,
            **common_handler_kwargs,
        )

    logger.info(f"Logging initialized: level={level}, file={log_file_path}")
    return log_file_path
