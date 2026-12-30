"""Live Anker Smart Plug Gen 2 probe.

The default run only reads model, firmware, switch status, and power.
A switch write happens only when --write is passed.

Usage, from the project root after filling in .env:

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
from humidity_plug_controller.config import ConfigError, load_settings  # noqa: E402
from humidity_plug_controller.logging_config import setup_logging  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Connect to the Anker plug and print identity and switch status."
    )
    parser.add_argument(
        "--write",
        choices=("on", "off"),
        help="Write the plug switch, then confirm register 30029. Off by default.",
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
    setup_logging()
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return main_probe(
        settings.anker_plug_host,
        settings.anker_plug_port,
        settings.anker_plug_device_id,
        write=args.write,
        function_code=args.function_code,
    )


if __name__ == "__main__":
    raise SystemExit(main())
