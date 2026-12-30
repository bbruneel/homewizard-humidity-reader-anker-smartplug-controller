"""Argument parsing for the live probe scripts."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_humidity_probe_defaults() -> None:
    module = load_script("test_humidity.py")
    args = module.build_parser().parse_args([])
    assert args.timeout == 30


def test_plug_probe_is_read_only_unless_write_is_passed() -> None:
    module = load_script("test_plug.py")
    args = module.build_parser().parse_args([])
    assert args.write is None
    assert args.function_code == "auto"
    written = module.build_parser().parse_args(["--write", "off"])
    assert written.write == "off"
