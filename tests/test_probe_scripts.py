"""Argument parsing for the live probe scripts."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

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


def test_plug_probe_loads_without_homewizard_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HOMEWIZARD_EMAIL", raising=False)
    monkeypatch.delenv("HOMEWIZARD_PASSWORD", raising=False)
    monkeypatch.setenv("ANKER_PLUG_HOST", "192.168.1.50")
    monkeypatch.setenv("ANKER_PLUG_PORT", "502")
    monkeypatch.setenv("ANKER_PLUG_DEVICE_ID", "1")
    module = load_script("test_plug.py")
    seen: dict[str, object] = {}

    def fake_probe(host: str, port: int, device_id: int, **kwargs: object) -> int:
        seen["host"] = host
        seen["port"] = port
        seen["device_id"] = device_id
        seen["write"] = kwargs.get("write")
        return 0

    module.main_probe = fake_probe
    module.setup_logging = lambda: None
    assert module.main([]) == 0
    assert seen == {
        "host": "192.168.1.50",
        "port": 502,
        "device_id": 1,
        "write": None,
    }


def test_plug_probe_is_read_only_unless_write_is_passed() -> None:
    module = load_script("test_plug.py")
    args = module.build_parser().parse_args([])
    assert args.write is None
    assert args.function_code == "auto"
    written = module.build_parser().parse_args(["--write", "off"])
    assert written.write == "off"
