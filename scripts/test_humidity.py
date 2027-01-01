"""Live HomeWizard humidity probe. This script does not switch the plug.

Usage, from the project root after filling in .env:

    uv run python scripts/test_humidity.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from humidity_plug_controller.config import (  # noqa: E402
    ConfigError,
    load_project_env,
    load_settings,
)
from humidity_plug_controller.homewizard_thm import (  # noqa: E402
    DEFAULT_SNAPSHOT_TIMEOUT,
    main_probe,
)
from humidity_plug_controller.logging_config import setup_logging  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sign in to the HomeWizard cloud and print one meter reading."
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_SNAPSHOT_TIMEOUT,
        help="Seconds to wait for the first cloud reading.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_project_env(str(ROOT / ".env"))
    setup_logging()
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return main_probe(
        settings.homewizard_email,
        settings.homewizard_password,
        settings.homewizard_device_id,
        timeout=args.timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
