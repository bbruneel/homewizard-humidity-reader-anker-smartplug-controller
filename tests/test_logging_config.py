"""Tests for secret-safe logging helpers."""

from __future__ import annotations

from pathlib import Path

import pytest
from loguru import logger

from humidity_plug_controller import logging_config


def test_mask_secret_redacts_short_and_long_values() -> None:
    assert logging_config.mask_secret("") == ""
    assert logging_config.mask_secret("abcd") == "[REDACTED]"
    assert logging_config.mask_secret("abcdefgh") == "ab...gh"


def test_mask_token_handles_bearer_and_raw_values() -> None:
    bearer = "Bearer abcdefghijklmnopqrstuvwxyz"
    masked = logging_config.mask_token(bearer)
    assert masked.startswith("Bearer ")
    assert "abcdefghijklmnopqrstuvwxyz" not in masked
    assert "..." in masked

    raw = "0123456789abcdef0123456789abcdef"
    assert "0123456789abcdef0123456789abcdef" not in logging_config.mask_token(raw)


def test_redact_secrets_replaces_env_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", "LIVEPASSWORD123")

    text = "login failed for password LIVEPASSWORD123"
    redacted = logging_config.redact_secrets(text)
    assert "LIVEPASSWORD123" not in redacted
    assert "[REDACTED]" in redacted


def test_redact_secrets_matches_password_and_token_patterns() -> None:
    text = (
        "HOMEWIZARD_PASSWORD=plainsecret "
        "{'password': 'othersecret'} "
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz "
        "access_token=tok_abcdefghijklmnopqrstuvwxyz"
    )
    redacted = logging_config.redact_secrets(text, secrets=())
    assert "plainsecret" not in redacted
    assert "othersecret" not in redacted
    assert "abcdefghijklmnopqrstuvwxyz" not in redacted
    assert "[REDACTED]" in redacted or "..." in redacted


def test_setup_logging_scrubs_password_from_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", "SCRUBMEPASSWORD001")
    monkeypatch.setenv("HUMIDITY_PLUG_CONSOLE_LOGGING", "false")
    monkeypatch.setenv("HUMIDITY_PLUG_LOG_LEVEL", "INFO")

    log_file = tmp_path / "humidity-plug-controller.log"
    logging_config.setup_logging(log_file=log_file, log_level="INFO")

    logger.info("oops HOMEWIZARD_PASSWORD=SCRUBMEPASSWORD001")
    logger.complete()

    contents = log_file.read_text()
    assert "SCRUBMEPASSWORD001" not in contents
    assert "[REDACTED]" in contents


def test_logger_exception_does_not_dump_password_locals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "EXPOSEPASSWORDSHOULDNOTAPPEAR"
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", secret)
    monkeypatch.setenv("HUMIDITY_PLUG_CONSOLE_LOGGING", "false")

    log_file = tmp_path / "humidity-plug-controller-exc.log"
    logging_config.setup_logging(log_file=log_file, log_level="INFO")

    config = {"password": secret, "email": "user@example.com"}

    def boom() -> None:
        raise ValueError("simulated failure")

    try:
        boom()
    except ValueError:
        _ = config
        logger.exception("Humidity controller failed")

    logger.complete()
    contents = log_file.read_text()
    assert "Humidity controller failed" in contents
    assert secret not in contents
    assert "└" not in contents
    assert "│" not in contents
