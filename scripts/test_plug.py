"""Live Anker Smart Plug Gen 2 probe.

The default run reads the YAML register map and prints model, firmware,
switch status, power, and the other decoded measurements.
A switch write happens only when --write is passed. After a write, the
probe reads the plug again and prints previous and new values for the
switch, power, voltage, current, energy, and temperature.

Usage, from the project root. HomeWizard credentials are not required:

    uv run python scripts/test_plug.py
    uv run python scripts/test_plug.py --write off
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from humidity_plug_controller.anker_plug import main_probe  # noqa: E402
from humidity_plug_controller.config import (  # noqa: E402
    ConfigError,
    load_plug_settings,
    load_project_env,
)
from humidity_plug_controller.logging_config import setup_logging  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Connect to the Anker plug and print identity and switch status."
    )
    parser.add_argument(
        "--write",
        choices=("on", "off"),
        help=(
            "Write the plug switch, confirm register 30029, then print "
            "previous and new readings. Off by default."
        ),
    )
    parser.add_argument(
        "--function-code",
        choices=("auto", "input", "holding"),
        default="auto",
        help="Register type to read. auto tries input registers, then holding.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_project_env(str(ROOT / ".env"))
    setup_logging()
    try:
        settings = load_plug_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return main_probe(
        settings.host,
        settings.port,
        settings.device_id,
        write=args.write,
        function_code=args.function_code,
    )


if __name__ == "__main__":
    raise SystemExit(main())
