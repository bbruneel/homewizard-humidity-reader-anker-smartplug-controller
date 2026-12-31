"""Entry point for running humidity_plug_controller as a module."""

from __future__ import annotations

import argparse
import sys

from loguru import logger

from humidity_plug_controller import __version__
from humidity_plug_controller.config import ConfigError, load_settings
from humidity_plug_controller.logging_config import setup_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="humidity-plug-controller",
        description=(
            "Read a HomeWizard Temperature Humidity Meter and control an "
            "Anker SOLIX Smart Plug Gen 2."
        ),
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Load and validate configuration, then exit.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"humidity-plug-controller {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """Validate configuration and report skeleton status."""
    parser = build_parser()
    args = parser.parse_args(argv)

    setup_logging()
    try:
        settings = load_settings()
    except ConfigError as exc:
        logger.error(str(exc))
        raise SystemExit(1) from exc

    logger.info(
        "Configuration loaded for control_mode={} plug={}:{}",
        settings.control_mode,
        settings.anker_plug_host,
        settings.anker_plug_port,
    )

    if args.check_config:
        logger.info("Configuration check passed")
        return

    logger.error(
        "The control loop is not implemented yet. "
        "The humidity client and plug client are available; "
        "automatic plug control comes later. "
        "See PLAN.md."
    )
    raise SystemExit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
