"""Offline tests for environment loading and validation."""

from __future__ import annotations

import pytest

from humidity_plug_controller.config import (
    ConfigError,
    PlugSettings,
    Settings,
    load_plug_settings,
    load_settings,
)


def _base_env(**overrides: str) -> dict[str, str]:
    values = {
        "HOMEWIZARD_EMAIL": "user@example.com",
        "HOMEWIZARD_PASSWORD": "super-secret-password",
        "ANKER_PLUG_HOST": "192.0.2.50",
    }
    values.update(overrides)
    return values


def test_load_settings_uses_plan_defaults() -> None:
    settings = load_settings(_base_env(), load_env_file=False)

    assert settings.homewizard_email == "user@example.com"
    assert settings.homewizard_password == "super-secret-password"
    assert settings.homewizard_device_id is None
    assert settings.anker_plug_host == "192.0.2.50"
    assert settings.anker_plug_port == 502
    assert settings.anker_plug_device_id == 1
    assert settings.control_mode == "high_humidity"
    assert settings.humidity_on_pct == 65
    assert settings.humidity_off_pct == 55
    assert settings.min_on_seconds == 900
    assert settings.min_off_seconds == 900
    assert settings.stale_after_seconds == 10800
    assert settings.stale_action == "off"
    assert settings.force_control is False


def test_load_settings_reads_optional_device_id_and_overrides() -> None:
    settings = load_settings(
        _base_env(
            HOMEWIZARD_DEVICE_ID="meter-1",
            CONTROL_MODE="low_humidity",
            HUMIDITY_ON_PCT="40",
            HUMIDITY_OFF_PCT="50",
            FORCE_CONTROL="true",
            STALE_ACTION="hold",
        ),
        load_env_file=False,
    )

    assert settings.homewizard_device_id == "meter-1"
    assert settings.control_mode == "low_humidity"
    assert settings.humidity_on_pct == 40
    assert settings.humidity_off_pct == 50
    assert settings.force_control is True
    assert settings.stale_action == "hold"


def test_settings_repr_redacts_password() -> None:
    settings = load_settings(_base_env(), load_env_file=False)
    rendered = repr(settings)

    assert "super-secret-password" not in rendered
    assert "[REDACTED]" in rendered
    assert isinstance(settings, Settings)


def test_plug_settings_do_not_require_homewizard_credentials() -> None:
    settings = load_plug_settings(
        {"ANKER_PLUG_HOST": "192.0.2.50"},
        load_env_file=False,
    )

    assert settings == PlugSettings(host="192.0.2.50", port=502, device_id=1)


def test_missing_password_raises() -> None:
    env = _base_env()
    del env["HOMEWIZARD_PASSWORD"]

    with pytest.raises(ConfigError, match="HOMEWIZARD_PASSWORD"):
        load_settings(env, load_env_file=False)


def test_high_humidity_requires_on_above_off() -> None:
    with pytest.raises(ConfigError, match="HUMIDITY_ON_PCT"):
        load_settings(
            _base_env(HUMIDITY_ON_PCT="50", HUMIDITY_OFF_PCT="60"),
            load_env_file=False,
        )


def test_low_humidity_requires_on_below_off() -> None:
    with pytest.raises(ConfigError, match="HUMIDITY_ON_PCT"):
        load_settings(
            _base_env(
                CONTROL_MODE="low_humidity",
                HUMIDITY_ON_PCT="60",
                HUMIDITY_OFF_PCT="40",
            ),
            load_env_file=False,
        )


def test_invalid_control_mode_raises() -> None:
    with pytest.raises(ConfigError, match="CONTROL_MODE"):
        load_settings(_base_env(CONTROL_MODE="fast"), load_env_file=False)


def test_missing_plug_host_raises() -> None:
    env = _base_env()
    del env["ANKER_PLUG_HOST"]

    with pytest.raises(ConfigError, match="ANKER_PLUG_HOST"):
        load_settings(env, load_env_file=False)
    with pytest.raises(ConfigError, match="ANKER_PLUG_HOST"):
        load_plug_settings({}, load_env_file=False)


def test_example_placeholders_are_rejected() -> None:
    with pytest.raises(ConfigError, match="HOMEWIZARD_EMAIL"):
        load_settings(
            _base_env(HOMEWIZARD_EMAIL="your_homewizard_email_here"),
            load_env_file=False,
        )
    with pytest.raises(ConfigError, match="HOMEWIZARD_PASSWORD"):
        load_settings(
            _base_env(HOMEWIZARD_PASSWORD="your_homewizard_password_here"),
            load_env_file=False,
        )
    with pytest.raises(ConfigError, match="ANKER_PLUG_HOST"):
        load_settings(
            _base_env(ANKER_PLUG_HOST="your_plug_host_here"), load_env_file=False
        )
    with pytest.raises(ConfigError, match="ANKER_PLUG_HOST"):
        load_plug_settings(
            {"ANKER_PLUG_HOST": "your_plug_host_here"}, load_env_file=False
        )


def test_real_plug_host_matching_the_old_sample_is_accepted() -> None:
    settings = load_settings(
        _base_env(ANKER_PLUG_HOST="192.168.1.50"), load_env_file=False
    )
    plug = load_plug_settings({"ANKER_PLUG_HOST": "192.168.1.50"}, load_env_file=False)

    assert settings.anker_plug_host == "192.168.1.50"
    assert plug.host == "192.168.1.50"


def test_plug_port_and_device_id_ranges() -> None:
    with pytest.raises(ConfigError, match="ANKER_PLUG_PORT"):
        load_plug_settings(
            {"ANKER_PLUG_HOST": "192.0.2.50", "ANKER_PLUG_PORT": "99999"},
            load_env_file=False,
        )
    with pytest.raises(ConfigError, match="ANKER_PLUG_DEVICE_ID"):
        load_plug_settings(
            {"ANKER_PLUG_HOST": "192.0.2.50", "ANKER_PLUG_DEVICE_ID": "0"},
            load_env_file=False,
        )
    with pytest.raises(ConfigError, match="ANKER_PLUG_DEVICE_ID"):
        load_plug_settings(
            {"ANKER_PLUG_HOST": "192.0.2.50", "ANKER_PLUG_DEVICE_ID": "248"},
            load_env_file=False,
        )
