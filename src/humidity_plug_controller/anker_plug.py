"""Smart Plug Gen 2 Modbus probe helpers.

Phase 2 reads identity and switch status. Writes happen only when the probe
script is called with --write. The full YAML plug client belongs to phase 4.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Protocol

from loguru import logger
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

MODEL_REGISTER = 32768
MODEL_COUNT = 5
FIRMWARE_REGISTER = 30017
FIRMWARE_COUNT = 6
SWITCH_STATUS_REGISTER = 30029
POWER_REGISTER = 30030
POWER_GAIN = 10
SWITCH_WRITE_REGISTER = 30047
DEFAULT_TIMEOUT = 10.0
CONFIRM_TIMEOUT = 5.0
CONFIRM_INTERVAL = 0.5
FUNCTION_CODES = ("auto", "input", "holding")


class PlugProbeError(Exception):
    """The plug probe could not read or confirm the device."""


@dataclass(frozen=True)
class PlugStatus:
    """Identity and switch reading from the plug."""

    host: str
    port: int
    device_id: int
    function_code: str
    model: str
    firmware: str
    switch_on: bool
    power_w: float


class ModbusTransport(Protocol):
    """Minimal Modbus operations used by the probe."""

    async def connect(self) -> bool: ...

    async def close(self) -> None: ...

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]: ...

    async def write_register(self, address: int, value: int) -> None: ...


def decode_string(registers: list[int]) -> str:
    """Decode big-endian register bytes as a trimmed string."""
    raw = bytearray()
    for register in registers:
        raw.append((register >> 8) & 0xFF)
        raw.append(register & 0xFF)
    return raw.decode("utf-8", errors="ignore").rstrip("\x00").strip()


def decode_uint16(registers: list[int]) -> int:
    if not registers:
        raise PlugProbeError("Register read returned no data")
    return registers[0] & 0xFFFF


class PymodbusTransport:
    """pymodbus TCP transport for one plug."""

    def __init__(
        self,
        host: str,
        port: int,
        device_id: int,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.device_id = device_id
        self._client = AsyncModbusTcpClient(
            host=host,
            port=port,
            timeout=timeout,
            retries=1,
        )

    async def connect(self) -> bool:
        return bool(await self._client.connect())

    async def close(self) -> None:
        closer = getattr(self._client, "close", None)
        if closer is None:
            return
        result = closer()
        if hasattr(result, "__await__"):
            await result

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]:
        try:
            if function_code == "holding":
                result = await self._client.read_holding_registers(
                    address=address, count=count, device_id=self.device_id
                )
            else:
                result = await self._client.read_input_registers(
                    address=address, count=count, device_id=self.device_id
                )
        except (OSError, TimeoutError, ModbusException) as exc:
            raise PlugProbeError(
                f"Modbus {function_code} read at {address} failed: {exc}"
            ) from exc
        if result is None or (hasattr(result, "isError") and result.isError()):
            raise PlugProbeError(
                f"Modbus {function_code} read at {address} failed: {result}"
            )
        registers = getattr(result, "registers", None)
        if not registers or len(registers) < count:
            raise PlugProbeError(
                f"Modbus {function_code} read at {address} returned insufficient data"
            )
        return list(registers[:count])

    async def write_register(self, address: int, value: int) -> None:
        try:
            result = await self._client.write_register(
                address=address, value=value, device_id=self.device_id
            )
        except (OSError, TimeoutError, ModbusException) as exc:
            raise PlugProbeError(f"Modbus write at {address} failed: {exc}") from exc
        if result is None or (hasattr(result, "isError") and result.isError()):
            raise PlugProbeError(f"Modbus write at {address} failed: {result}")


def _candidates(function_code: str) -> tuple[str, ...]:
    if function_code not in FUNCTION_CODES:
        raise PlugProbeError(
            f"function code must be one of {', '.join(FUNCTION_CODES)}"
        )
    if function_code == "auto":
        # Official plug YAML lists unspecified ranges. The integration parser
        # treats those as input registers, so try that first, then holding.
        return ("input", "holding")
    return (function_code,)


async def _read_status(
    transport: ModbusTransport, function_code: str
) -> tuple[str, str, bool, float]:
    model = decode_string(
        await transport.read_registers(MODEL_REGISTER, MODEL_COUNT, function_code)
    )
    firmware = decode_string(
        await transport.read_registers(FIRMWARE_REGISTER, FIRMWARE_COUNT, function_code)
    )
    switch_raw = decode_uint16(
        await transport.read_registers(SWITCH_STATUS_REGISTER, 1, function_code)
    )
    power_raw = decode_uint16(
        await transport.read_registers(POWER_REGISTER, 1, function_code)
    )
    if not model:
        raise PlugProbeError(
            f"Modbus {function_code} read returned an empty model string"
        )
    return model, firmware, switch_raw == 1, power_raw / POWER_GAIN


async def _read_with_open_transport(
    transport: ModbusTransport,
    host: str,
    port: int,
    device_id: int,
    function_code: str,
) -> PlugStatus:
    errors: list[str] = []
    for candidate in _candidates(function_code):
        try:
            model, firmware, switch_on, power_w = await _read_status(
                transport, candidate
            )
        except PlugProbeError as exc:
            errors.append(str(exc))
            continue
        logger.info("Plug probe read succeeded with {} registers", candidate)
        return PlugStatus(
            host=host,
            port=port,
            device_id=device_id,
            function_code=candidate,
            model=model,
            firmware=firmware,
            switch_on=switch_on,
            power_w=power_w,
        )
    detail = "; ".join(errors) or "no function code succeeded"
    raise PlugProbeError(f"Could not read plug status: {detail}")


async def write_plug_switch(
    transport: ModbusTransport,
    turn_on: bool,
    function_code: str,
) -> bool:
    """Write the power switch and confirm the status register."""
    expected = 1 if turn_on else 0
    await transport.write_register(SWITCH_WRITE_REGISTER, expected)
    deadline = asyncio.get_running_loop().time() + CONFIRM_TIMEOUT
    last_status: int | None = None
    while asyncio.get_running_loop().time() < deadline:
        last_status = decode_uint16(
            await transport.read_registers(SWITCH_STATUS_REGISTER, 1, function_code)
        )
        if last_status == expected:
            return last_status == 1
        await asyncio.sleep(CONFIRM_INTERVAL)
    raise PlugProbeError(
        "Plug write was not confirmed by register "
        f"{SWITCH_STATUS_REGISTER}: expected {expected}, got {last_status}"
    )


def format_plug_report(status: PlugStatus, confirmed_on: bool | None = None) -> str:
    """Render the live plug probe result. Serial numbers are omitted."""
    model = status.model or "unknown"
    if model == "QNA":
        model = "QNA (Anker SOLIX Smart Plug Gen 2)"
    lines = [
        f"Plug: {status.host}:{status.port} device_id={status.device_id}",
        f"Function code: {status.function_code}",
        f"Model: {model}",
        f"Firmware: {status.firmware or 'unknown'}",
        f"Switch: {'on' if status.switch_on else 'off'}",
        f"Power: {status.power_w:.1f} W",
    ]
    if confirmed_on is not None:
        lines.append(f"Confirmed switch after write: {'on' if confirmed_on else 'off'}")
    return "\n".join(lines)


async def probe_plug(
    host: str,
    port: int,
    device_id: int,
    *,
    write: str | None = None,
    function_code: str = "auto",
    transport: ModbusTransport | None = None,
) -> tuple[PlugStatus, bool | None]:
    """Read the plug and optionally write the switch when requested."""
    if write is not None and write not in ("on", "off"):
        raise PlugProbeError("write must be 'on' or 'off'")
    client: ModbusTransport = transport or PymodbusTransport(host, port, device_id)
    try:
        if not await client.connect():
            raise PlugProbeError(f"Unable to connect to Modbus {host}:{port}")
        status = await _read_with_open_transport(
            client, host, port, device_id, function_code
        )
        confirmed: bool | None = None
        if write is not None:
            confirmed = await write_plug_switch(
                client, turn_on=write == "on", function_code=status.function_code
            )
        return status, confirmed
    finally:
        await client.close()


def main_probe(
    host: str,
    port: int,
    device_id: int,
    *,
    write: str | None = None,
    function_code: str = "auto",
) -> int:
    """Run the plug probe and print the result."""
    try:
        status, confirmed = asyncio.run(
            probe_plug(
                host,
                port,
                device_id,
                write=write,
                function_code=function_code,
            )
        )
    except PlugProbeError as exc:
        logger.error(str(exc))
        print(str(exc), file=sys.stderr)
        return 1
    print(format_plug_report(status, confirmed))
    return 0
