"""Entry point for running humidity_plug_controller as a module."""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys

from loguru import logger

from humidity_plug_controller import __version__
from humidity_plug_controller.config import (
    ConfigError,
    Settings,
    load_project_env,
    load_settings,
)
from humidity_plug_controller.controller import run_controller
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
        help=(
            "Load and validate configuration, then exit. "
            "Does not contact the meter or the plug."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Follow humidity and log intended plug actions. "
            "Do not write the plug switch."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"humidity-plug-controller {__version__}",
    )
    return parser


async def _run_daemon(settings: Settings, *, dry_run: bool = False) -> None:
    """Run the controller until SIGINT or SIGTERM."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    if dry_run:
        logger.info("Starting humidity plug controller in dry-run mode")
    else:
        logger.info("Starting humidity plug controller")
    await run_controller(settings, stop_event=stop, dry_run=dry_run)
    logger.info("Humidity plug controller stopped")


def main(argv: list[str] | None = None) -> None:
    """Validate configuration and run the humidity control loop."""
    parser = build_parser()
    args = parser.parse_args(argv)

    load_project_env()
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
        logger.info(
            "Configuration check passed. "
            "This check does not contact the meter or the plug."
        )
        return

    asyncio.run(_run_daemon(settings, dry_run=args.dry_run))


if __name__ == "__main__":
    main(sys.argv[1:])
