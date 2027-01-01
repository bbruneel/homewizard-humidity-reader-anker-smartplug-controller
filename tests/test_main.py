"""Offline tests for the controller CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from humidity_plug_controller.__main__ import main


def test_check_config_succeeds_with_valid_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOMEWIZARD_EMAIL", "user@example.com")
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", "super-secret-password")
    monkeypatch.setenv("ANKER_PLUG_HOST", "192.0.2.50")
    monkeypatch.setenv("HUMIDITY_PLUG_CONSOLE_LOGGING", "false")
    monkeypatch.setenv(
        "HUMIDITY_PLUG_LOG_FILE", str(tmp_path / "humidity-plug-controller.log")
    )

    main(["--check-config"])


def test_main_starts_the_control_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOMEWIZARD_EMAIL", "user@example.com")
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", "super-secret-password")
    monkeypatch.setenv("ANKER_PLUG_HOST", "192.0.2.50")
    monkeypatch.setenv("HUMIDITY_PLUG_CONSOLE_LOGGING", "false")
    monkeypatch.setenv(
        "HUMIDITY_PLUG_LOG_FILE", str(tmp_path / "humidity-plug-controller.log")
    )
    started: list[str] = []

    async def fake_run(settings, stop_event=None, dry_run=False) -> None:
        started.append(settings.control_mode)
        started.append(str(dry_run))

    monkeypatch.setattr("humidity_plug_controller.__main__.run_controller", fake_run)

    main([])
    assert started == ["high_humidity", "False"]


def test_dry_run_starts_without_requesting_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOMEWIZARD_EMAIL", "user@example.com")
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", "super-secret-password")
    monkeypatch.setenv("ANKER_PLUG_HOST", "192.0.2.50")
    monkeypatch.setenv("HUMIDITY_PLUG_CONSOLE_LOGGING", "false")
    monkeypatch.setenv(
        "HUMIDITY_PLUG_LOG_FILE", str(tmp_path / "humidity-plug-controller.log")
    )
    seen: list[bool] = []

    async def fake_run(settings, stop_event=None, dry_run=False) -> None:
        seen.append(dry_run)

    monkeypatch.setattr("humidity_plug_controller.__main__.run_controller", fake_run)

    main(["--dry-run"])
    assert seen == [True]


def test_check_config_rejects_example_placeholders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOMEWIZARD_EMAIL", "your_homewizard_email_here")
    monkeypatch.setenv("HOMEWIZARD_PASSWORD", "your_homewizard_password_here")
    monkeypatch.setenv("ANKER_PLUG_HOST", "your_plug_host_here")
    monkeypatch.setenv("HUMIDITY_PLUG_CONSOLE_LOGGING", "false")
    monkeypatch.setenv(
        "HUMIDITY_PLUG_LOG_FILE", str(tmp_path / "humidity-plug-controller.log")
    )

    with pytest.raises(SystemExit) as exc:
        main(["--check-config"])
    assert exc.value.code == 1
