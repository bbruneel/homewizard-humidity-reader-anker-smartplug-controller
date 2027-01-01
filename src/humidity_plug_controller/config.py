"""Load and validate controller settings from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from dotenv import load_dotenv

CONTROL_MODES = ("high_humidity", "low_humidity")
STALE_ACTIONS = ("off", "hold")
TRUE_VALUES = ("true", "1", "yes", "on")
FALSE_VALUES = ("false", "0", "no", "off")

PLACEHOLDER_EMAIL = "your_homewizard_email_here"
PLACEHOLDER_PASSWORD = "your_homewizard_password_here"
PLACEHOLDER_PLUG_HOST = "your_plug_host_here"
DEFAULT_PLUG_PORT = 502
DEFAULT_PLUG_DEVICE_ID = 1
MIN_PLUG_PORT = 1
MAX_PLUG_PORT = 65535
MIN_PLUG_DEVICE_ID = 1
MAX_PLUG_DEVICE_ID = 247
DEFAULT_CONTROL_MODE = "high_humidity"
DEFAULT_HUMIDITY_ON_PCT = 65.0
DEFAULT_HUMIDITY_OFF_PCT = 55.0
DEFAULT_MIN_ON_SECONDS = 900
DEFAULT_MIN_OFF_SECONDS = 900
DEFAULT_STALE_AFTER_SECONDS = 10800
DEFAULT_STALE_ACTION = "off"
DEFAULT_FORCE_CONTROL = False


class ConfigError(ValueError):
    """Invalid or missing configuration."""


def _env(environ: Mapping[str, str], name: str, default: str | None = None) -> str:
    value = environ.get(name)
    if value is None or value.strip() == "":
        if default is not None:
            return default
        raise ConfigError(f"Missing required environment variable: {name}")
    return value.strip()


def _optional_env(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _parse_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = _env(environ, name, default=str(default))
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _parse_float(environ: Mapping[str, str], name: str, default: float) -> float:
    raw = _env(environ, name, default=str(default))
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def parse_bool_text(raw: str, name: str) -> bool:
    """Parse a boolean environment value."""
    normalized = raw.strip().lower()
    if normalized in TRUE_VALUES:
        return True
    if normalized in FALSE_VALUES:
        return False
    raise ConfigError(f"{name} must be a boolean, got {raw!r}")


def _parse_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _env(environ, name, default="true" if default else "false")
    return parse_bool_text(raw, name)


def _require_range(name: str, value: float, minimum: float, maximum: float) -> None:
    if not minimum <= value <= maximum:
        raise ConfigError(
            f"{name} must be between {minimum} and {maximum}, got {value}"
        )


def _require_non_negative(name: str, value: int) -> None:
    if value < 0:
        raise ConfigError(f"{name} must be >= 0, got {value}")


def _require_positive(name: str, value: int) -> None:
    if value <= 0:
        raise ConfigError(f"{name} must be > 0, got {value}")


def _reject_placeholder(name: str, value: str, placeholder: str) -> str:
    if value == placeholder:
        raise ConfigError(
            f"{name} is still the env.example placeholder. "
            "Replace it with the real value."
        )
    return value


@dataclass(frozen=True)
class PlugSettings:
    """Modbus address of the Smart Plug Gen 2."""

    host: str
    port: int
    device_id: int


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings. Secrets are omitted from repr."""

    homewizard_email: str
    homewizard_password: str
    homewizard_device_id: str | None
    anker_plug_host: str
    anker_plug_port: int
    anker_plug_device_id: int
    control_mode: str
    humidity_on_pct: float
    humidity_off_pct: float
    min_on_seconds: int
    min_off_seconds: int
    stale_after_seconds: int
    stale_action: str
    force_control: bool

    def __repr__(self) -> str:
        return (
            "Settings("
            f"homewizard_email={self.homewizard_email!r}, "
            "homewizard_password='[REDACTED]', "
            f"homewizard_device_id={self.homewizard_device_id!r}, "
            f"anker_plug_host={self.anker_plug_host!r}, "
            f"anker_plug_port={self.anker_plug_port!r}, "
            f"anker_plug_device_id={self.anker_plug_device_id!r}, "
            f"control_mode={self.control_mode!r}, "
            f"humidity_on_pct={self.humidity_on_pct!r}, "
            f"humidity_off_pct={self.humidity_off_pct!r}, "
            f"min_on_seconds={self.min_on_seconds!r}, "
            f"min_off_seconds={self.min_off_seconds!r}, "
            f"stale_after_seconds={self.stale_after_seconds!r}, "
            f"stale_action={self.stale_action!r}, "
            f"force_control={self.force_control!r})"
        )


def load_project_env(env_file: str | None = None) -> None:
    """Load `.env` without overriding values already in the process."""
    if env_file:
        load_dotenv(env_file, override=False)
        return
    load_dotenv(override=False)


def _environ(
    environ: Mapping[str, str] | None, *, load_env_file: bool
) -> Mapping[str, str]:
    if load_env_file:
        load_project_env()
    return os.environ if environ is None else environ


def load_plug_settings(
    environ: Mapping[str, str] | None = None,
    *,
    load_env_file: bool = True,
) -> PlugSettings:
    """Load only the plug Modbus address. HomeWizard credentials are not required."""
    values = _environ(environ, load_env_file=load_env_file)
    plug_port = _parse_int(values, "ANKER_PLUG_PORT", DEFAULT_PLUG_PORT)
    plug_device_id = _parse_int(values, "ANKER_PLUG_DEVICE_ID", DEFAULT_PLUG_DEVICE_ID)
    _require_range("ANKER_PLUG_PORT", plug_port, MIN_PLUG_PORT, MAX_PLUG_PORT)
    _require_range(
        "ANKER_PLUG_DEVICE_ID",
        plug_device_id,
        MIN_PLUG_DEVICE_ID,
        MAX_PLUG_DEVICE_ID,
    )
    host = _reject_placeholder(
        "ANKER_PLUG_HOST",
        _env(values, "ANKER_PLUG_HOST"),
        PLACEHOLDER_PLUG_HOST,
    )
    return PlugSettings(host=host, port=plug_port, device_id=plug_device_id)


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    load_env_file: bool = True,
) -> Settings:
    """Load settings from a mapping, optionally after reading `.env`."""
    values = _environ(environ, load_env_file=load_env_file)

    control_mode = _env(values, "CONTROL_MODE", default=DEFAULT_CONTROL_MODE)
    if control_mode not in CONTROL_MODES:
        raise ConfigError(
            f"CONTROL_MODE must be one of {', '.join(CONTROL_MODES)}, got {control_mode!r}"
        )

    stale_action = _env(values, "STALE_ACTION", default=DEFAULT_STALE_ACTION)
    if stale_action not in STALE_ACTIONS:
        raise ConfigError(
            f"STALE_ACTION must be one of {', '.join(STALE_ACTIONS)}, got {stale_action!r}"
        )

    humidity_on_pct = _parse_float(values, "HUMIDITY_ON_PCT", DEFAULT_HUMIDITY_ON_PCT)
    humidity_off_pct = _parse_float(
        values, "HUMIDITY_OFF_PCT", DEFAULT_HUMIDITY_OFF_PCT
    )
    _require_range("HUMIDITY_ON_PCT", humidity_on_pct, 0, 100)
    _require_range("HUMIDITY_OFF_PCT", humidity_off_pct, 0, 100)

    if control_mode == "high_humidity" and humidity_on_pct <= humidity_off_pct:
        raise ConfigError(
            "HUMIDITY_ON_PCT must be greater than HUMIDITY_OFF_PCT in high_humidity mode"
        )
    if control_mode == "low_humidity" and humidity_on_pct >= humidity_off_pct:
        raise ConfigError(
            "HUMIDITY_ON_PCT must be less than HUMIDITY_OFF_PCT in low_humidity mode"
        )

    plug = load_plug_settings(values, load_env_file=False)
    min_on_seconds = _parse_int(values, "MIN_ON_SECONDS", DEFAULT_MIN_ON_SECONDS)
    min_off_seconds = _parse_int(values, "MIN_OFF_SECONDS", DEFAULT_MIN_OFF_SECONDS)
    stale_after_seconds = _parse_int(
        values, "STALE_AFTER_SECONDS", DEFAULT_STALE_AFTER_SECONDS
    )
    _require_non_negative("MIN_ON_SECONDS", min_on_seconds)
    _require_non_negative("MIN_OFF_SECONDS", min_off_seconds)
    _require_positive("STALE_AFTER_SECONDS", stale_after_seconds)

    email = _reject_placeholder(
        "HOMEWIZARD_EMAIL", _env(values, "HOMEWIZARD_EMAIL"), PLACEHOLDER_EMAIL
    )
    password = _reject_placeholder(
        "HOMEWIZARD_PASSWORD",
        _env(values, "HOMEWIZARD_PASSWORD"),
        PLACEHOLDER_PASSWORD,
    )

    return Settings(
        homewizard_email=email,
        homewizard_password=password,
        homewizard_device_id=_optional_env(values, "HOMEWIZARD_DEVICE_ID"),
        anker_plug_host=plug.host,
        anker_plug_port=plug.port,
        anker_plug_device_id=plug.device_id,
        control_mode=control_mode,
        humidity_on_pct=humidity_on_pct,
        humidity_off_pct=humidity_off_pct,
        min_on_seconds=min_on_seconds,
        min_off_seconds=min_off_seconds,
        stale_after_seconds=stale_after_seconds,
        stale_action=stale_action,
        force_control=_parse_bool(values, "FORCE_CONTROL", DEFAULT_FORCE_CONTROL),
    )
