"""Smart Plug Gen 2 Modbus client.

The YAML file is a static register map. Live switch state is read from the
plug and kept in memory. The client reads status and writes on/off. The
controller uses this client for automatic writes. A manual live write still
happens only when the probe script is called with --write.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml
from loguru import logger
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

DEVICE_MAP_PATH = Path(__file__).resolve().parent / "devices" / "smart_plug_gen2.yaml"
DEFAULT_TIMEOUT = 10.0
CONFIRM_TIMEOUT = 5.0
CONFIRM_INTERVAL = 0.5
FUNCTION_CODES = ("auto", "input", "holding")
SERIAL_KEY = "device_sn"


class PlugProbeError(Exception):
    """The plug client could not read or confirm the device."""


@dataclass(frozen=True)
class Quantity:
    """One decoded register from the static plug map."""

    key: str
    address: int
    data_type: str
    count: int
    gain: float
    version_gate: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class PlugMap:
    """Static Smart Plug Gen 2 register map."""

    batch_ranges: tuple[tuple[int, int], ...]
    read: dict[str, Quantity]
    switch_write_address: int
    switch_on_value: int
    switch_off_value: int
    serial_key: str
    product_names: dict[str, str]

    def quantity(self, key: str) -> Quantity:
        try:
            return self.read[key]
        except KeyError as exc:
            raise PlugProbeError(f"Plug map is missing {key}") from exc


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
    hardware: str = ""
    voltage_v: float = 0.0
    current_a: float = 0.0
    energy_kwh: float = 0.0
    temperature_c: float | None = None


class ModbusTransport(Protocol):
    """Minimal Modbus operations used by the plug client."""

    async def connect(self) -> bool: ...

    async def close(self) -> None: ...

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]: ...

    async def write_register(self, address: int, value: int) -> None: ...


def _parse_batch_range(value: object) -> tuple[int, int]:
    if not isinstance(value, str) or "-" not in value:
        raise PlugProbeError(f"Invalid batch read range: {value!r}")
    start_text, end_text = value.split("-", 1)
    try:
        start = int(start_text)
        end = int(end_text)
    except ValueError as exc:
        raise PlugProbeError(f"Invalid batch read range: {value!r}") from exc
    if end < start:
        raise PlugProbeError(f"Invalid batch read range: {value!r}")
    return start, end


def _parse_version_gate(raw: object) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    gates = raw if isinstance(raw, list) else [raw]
    parsed: list[tuple[str, str]] = []
    for gate in gates:
        if not isinstance(gate, dict):
            raise PlugProbeError("Plug map version gate is invalid")
        entity = gate.get("entity")
        minimum = gate.get("min_version")
        if not isinstance(entity, str) or not isinstance(minimum, str):
            raise PlugProbeError("Plug map version gate is invalid")
        parsed.append((entity, minimum))
    return tuple(parsed)


def _quantity_from_config(key: str, config: object) -> Quantity:
    if not isinstance(config, dict):
        raise PlugProbeError(f"Plug map quantity {key} is invalid")
    try:
        address = int(config["address"])
        data_type = str(config["data_type"])
        count = int(config.get("count", 1))
        gain = float(config.get("gain", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise PlugProbeError(f"Plug map quantity {key} is invalid") from exc
    if count < 1:
        raise PlugProbeError(f"Plug map quantity {key} has an invalid count")
    return Quantity(
        key=key,
        address=address,
        data_type=data_type,
        count=count,
        gain=gain,
        version_gate=_parse_version_gate(config.get("version_gate")),
    )


def _load_map_document(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise PlugProbeError(f"Unable to load plug map {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PlugProbeError("Plug map must be a YAML mapping")
    return raw


def _product_info(raw: dict[str, Any]) -> tuple[dict[str, str], str]:
    product_info = raw.get("product_info")
    product_names: dict[str, str] = {}
    serial_key = SERIAL_KEY
    if isinstance(product_info, dict):
        mapping = product_info.get("product_code_mapping")
        if isinstance(mapping, dict):
            product_names = {str(key): str(value) for key, value in mapping.items()}
        configured_serial = product_info.get("sn_register_key")
        if isinstance(configured_serial, str) and configured_serial:
            serial_key = configured_serial
    return product_names, serial_key


def _switch_config(raw: dict[str, Any]) -> tuple[int, int, int]:
    write_raw = raw.get("write_quantities")
    if not isinstance(write_raw, dict):
        raise PlugProbeError("Plug map is missing write_quantities")
    switches = write_raw.get("enumeration_selection")
    if not isinstance(switches, dict) or "power_switch" not in switches:
        raise PlugProbeError("Plug map is missing power_switch")
    switch_config = switches["power_switch"]
    if not isinstance(switch_config, dict):
        raise PlugProbeError("Plug map power_switch is invalid")
    options = switch_config.get("options")
    if not isinstance(options, dict):
        raise PlugProbeError("Plug map power_switch is missing options")
    try:
        switch_write_address = int(switch_config["address"])
        off_value = next(
            int(key) for key, label in options.items() if label == "disabled"
        )
        on_value = next(
            int(key) for key, label in options.items() if label == "enabled"
        )
    except (KeyError, StopIteration, TypeError, ValueError) as exc:
        raise PlugProbeError("Plug map power_switch options are invalid") from exc
    return switch_write_address, on_value, off_value


REQUIRED_QUANTITIES = (
    "device_model",
    "firmware_version",
    "hardware_version",
    "real_time_power",
    "voltage",
    "current",
    "cumulative_energy",
    "temperature",
    "switch_status",
)


def load_plug_map(path: Path | None = None) -> PlugMap:
    """Load the static Smart Plug Gen 2 register map."""
    raw = _load_map_document(path or DEVICE_MAP_PATH)
    ranges_raw = raw.get("batch_read_ranges")
    if not isinstance(ranges_raw, list) or not ranges_raw:
        raise PlugProbeError("Plug map is missing batch_read_ranges")
    read_raw = raw.get("read_quantities")
    if not isinstance(read_raw, dict):
        raise PlugProbeError("Plug map is missing read_quantities")

    product_names, serial_key = _product_info(raw)
    switch_write_address, on_value, off_value = _switch_config(raw)
    quantities = {
        str(key): _quantity_from_config(str(key), config)
        for key, config in read_raw.items()
    }
    plug_map = PlugMap(
        batch_ranges=tuple(_parse_batch_range(item) for item in ranges_raw),
        read=quantities,
        switch_write_address=switch_write_address,
        switch_on_value=on_value,
        switch_off_value=off_value,
        serial_key=serial_key,
        product_names=product_names,
    )
    for required in REQUIRED_QUANTITIES:
        plug_map.quantity(required)
    return plug_map


PLUG_MAP = load_plug_map()
MODEL_REGISTER = PLUG_MAP.quantity("device_model").address
MODEL_COUNT = PLUG_MAP.quantity("device_model").count
FIRMWARE_REGISTER = PLUG_MAP.quantity("firmware_version").address
FIRMWARE_COUNT = PLUG_MAP.quantity("firmware_version").count
HARDWARE_REGISTER = PLUG_MAP.quantity("hardware_version").address
HARDWARE_COUNT = PLUG_MAP.quantity("hardware_version").count
SWITCH_STATUS_REGISTER = PLUG_MAP.quantity("switch_status").address
POWER_REGISTER = PLUG_MAP.quantity("real_time_power").address
POWER_GAIN = PLUG_MAP.quantity("real_time_power").gain
SWITCH_WRITE_REGISTER = PLUG_MAP.switch_write_address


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


def decode_int16(registers: list[int]) -> int:
    raw = decode_uint16(registers)
    return raw if raw < 0x8000 else raw - 0x10000


def decode_uint32(registers: list[int]) -> int:
    if len(registers) < 2:
        raise PlugProbeError("UINT32 register read returned insufficient data")
    high = registers[0] & 0xFFFF
    low = registers[1] & 0xFFFF
    return (high << 16) | low


def _slice_quantity(image: dict[int, int], quantity: Quantity) -> list[int]:
    values: list[int] = []
    for offset in range(quantity.count):
        address = quantity.address + offset
        if address not in image:
            raise PlugProbeError(f"Register image is missing {address}")
        values.append(image[address])
    return values


def decode_quantity(quantity: Quantity, registers: list[int]) -> Any:
    """Decode one quantity and apply its gain."""
    if quantity.data_type == "STRING":
        return decode_string(registers)
    if quantity.data_type == "UINT16":
        value: int | float = decode_uint16(registers)
    elif quantity.data_type == "INT16":
        value = decode_int16(registers)
    elif quantity.data_type == "UINT32":
        value = decode_uint32(registers)
    else:
        raise PlugProbeError(f"Unsupported data type {quantity.data_type}")
    if quantity.gain not in (0, 1):
        return value / quantity.gain
    return value


def _normalize_version(version: str) -> str:
    return version.strip().lstrip("vV")


def _version_tuple(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in _normalize_version(version).split("."))
    except ValueError:
        return (0,)


def version_at_least(version: str, minimum: str) -> bool:
    """Return True when version is greater than or equal to minimum."""
    current = _version_tuple(version)
    threshold = _version_tuple(minimum)
    width = max(len(current), len(threshold))
    current = current + (0,) * (width - len(current))
    threshold = threshold + (0,) * (width - len(threshold))
    return current >= threshold


def _gate_allows(quantity: Quantity, decoded: dict[str, Any]) -> bool:
    for entity, minimum in quantity.version_gate:
        raw = decoded.get(entity, "")
        if not isinstance(raw, str) or not raw.strip():
            return False
        if not version_at_least(raw, minimum):
            return False
    return True


def decode_register_image(
    image: dict[int, int], plug_map: PlugMap | None = None
) -> dict[str, Any]:
    """Decode fixture or live registers. Serial numbers are omitted."""
    active_map = plug_map or PLUG_MAP
    decoded: dict[str, Any] = {}
    pending: list[Quantity] = []
    for quantity in active_map.read.values():
        if quantity.key == active_map.serial_key:
            continue
        if quantity.version_gate:
            pending.append(quantity)
            continue
        decoded[quantity.key] = decode_quantity(
            quantity, _slice_quantity(image, quantity)
        )
    for quantity in pending:
        if not _gate_allows(quantity, decoded):
            decoded[quantity.key] = None
            continue
        decoded[quantity.key] = decode_quantity(
            quantity, _slice_quantity(image, quantity)
        )
    model = decoded.get("device_model")
    if not isinstance(model, str) or not model:
        raise PlugProbeError("Register image returned an empty model string")
    switch_raw = decoded.get("switch_status")
    if switch_raw not in (0, 1):
        raise PlugProbeError(f"Unexpected switch status {switch_raw}")
    # A reachable plug is mains powered, so firmware and line voltage must be
    # present. A zero-filled status block otherwise looks like switch off.
    firmware = decoded.get("firmware_version")
    if not isinstance(firmware, str) or not firmware.strip():
        raise PlugProbeError("Register image returned an empty firmware string")
    voltage = decoded.get("voltage")
    if not isinstance(voltage, (int, float)) or float(voltage) <= 0:
        raise PlugProbeError("Register image returned no line voltage")
    return decoded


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


def _status_from_decoded(
    decoded: dict[str, Any],
    *,
    host: str,
    port: int,
    device_id: int,
    function_code: str,
) -> PlugStatus:
    temperature = decoded.get("temperature")
    return PlugStatus(
        host=host,
        port=port,
        device_id=device_id,
        function_code=function_code,
        model=str(decoded["device_model"]),
        firmware=str(decoded.get("firmware_version") or ""),
        hardware=str(decoded.get("hardware_version") or ""),
        switch_on=decoded["switch_status"] == 1,
        power_w=float(decoded["real_time_power"]),
        voltage_v=float(decoded["voltage"]),
        current_a=float(decoded["current"]),
        energy_kwh=float(decoded["cumulative_energy"]),
        temperature_c=None if temperature is None else float(temperature),
    )


class SmartPlugClient:
    """Read plug status and write the power switch from the YAML map."""

    def __init__(
        self,
        host: str,
        port: int,
        device_id: int,
        *,
        function_code: str = "auto",
        transport: ModbusTransport | None = None,
        plug_map: PlugMap | None = None,
    ) -> None:
        _candidates(function_code)
        self.host = host
        self.port = port
        self.device_id = device_id
        self.function_code = function_code
        self.plug_map = plug_map or PLUG_MAP
        self.transport: ModbusTransport = transport or PymodbusTransport(
            host, port, device_id
        )
        self.active_function_code: str | None = None

    async def connect(self) -> None:
        if not await self.transport.connect():
            raise PlugProbeError(f"Unable to connect to Modbus {self.host}:{self.port}")

    async def close(self) -> None:
        await self.transport.close()

    def _status_batch_ranges(self) -> tuple[tuple[int, int], ...]:
        """Return batch ranges with the serial-number slice removed."""
        serial = self.plug_map.read.get(self.plug_map.serial_key)
        if serial is None:
            return self.plug_map.batch_ranges
        serial_start = serial.address
        serial_end = serial.address + serial.count - 1
        ranges: list[tuple[int, int]] = []
        for start, end in self.plug_map.batch_ranges:
            if serial_end < start or serial_start > end:
                ranges.append((start, end))
                continue
            if start < serial_start:
                ranges.append((start, serial_start - 1))
            if serial_end < end:
                ranges.append((serial_end + 1, end))
        return tuple(ranges)

    async def _read_batch(self, function_code: str) -> dict[int, int]:
        image: dict[int, int] = {}
        for start, end in self._status_batch_ranges():
            count = end - start + 1
            values = await self.transport.read_registers(start, count, function_code)
            for offset, value in enumerate(values):
                image[start + offset] = value
        return image

    async def _read_quantities(self, function_code: str) -> dict[int, int]:
        image: dict[int, int] = {}
        for quantity in self.plug_map.read.values():
            if quantity.key == self.plug_map.serial_key:
                continue
            values = await self.transport.read_registers(
                quantity.address, quantity.count, function_code
            )
            for offset, value in enumerate(values):
                image[quantity.address + offset] = value
        return image

    async def _read_decoded(self, function_code: str) -> dict[str, Any]:
        """Read one function code, falling back when a batch response is unusable."""
        try:
            return decode_register_image(
                await self._read_batch(function_code), self.plug_map
            )
        except PlugProbeError as batch_exc:
            # A successful Modbus response can still be unusable: empty model,
            # empty firmware, or no line voltage. Retry the mapped quantities
            # individually before trying the other register type. The phase 2
            # live probe already confirmed those individual reads.
            logger.info(
                "Plug batch read with {} registers was unusable, "
                "trying individual reads: {}",
                function_code,
                batch_exc,
            )
            try:
                return decode_register_image(
                    await self._read_quantities(function_code), self.plug_map
                )
            except PlugProbeError as individual_exc:
                raise PlugProbeError(
                    f"{batch_exc}; {individual_exc}"
                ) from individual_exc

    async def read_status(self) -> PlugStatus:
        """Read and decode the current plug status."""
        errors: list[str] = []
        for candidate in _candidates(self.function_code):
            try:
                decoded = await self._read_decoded(candidate)
            except PlugProbeError as exc:
                errors.append(str(exc))
                continue
            self.active_function_code = candidate
            logger.debug("Plug read succeeded with {} registers", candidate)
            return _status_from_decoded(
                decoded,
                host=self.host,
                port=self.port,
                device_id=self.device_id,
                function_code=candidate,
            )
        detail = "; ".join(errors) or "no function code succeeded"
        raise PlugProbeError(f"Could not read plug status: {detail}")

    async def set_switch(self, turn_on: bool) -> bool:
        """Write the power switch and confirm the status register."""
        if self.active_function_code is None:
            await self.read_status()
        function_code = self.active_function_code or "input"
        return await write_plug_switch(
            self.transport,
            turn_on=turn_on,
            function_code=function_code,
            plug_map=self.plug_map,
        )


async def write_plug_switch(
    transport: ModbusTransport,
    turn_on: bool,
    function_code: str,
    plug_map: PlugMap | None = None,
) -> bool:
    """Write the power switch and confirm the status register."""
    active_map = plug_map or PLUG_MAP
    expected = active_map.switch_on_value if turn_on else active_map.switch_off_value
    status_quantity = active_map.quantity("switch_status")
    await transport.write_register(active_map.switch_write_address, expected)
    deadline = asyncio.get_running_loop().time() + CONFIRM_TIMEOUT
    last_status: int | None = None
    while asyncio.get_running_loop().time() < deadline:
        last_status = decode_uint16(
            await transport.read_registers(
                status_quantity.address, status_quantity.count, function_code
            )
        )
        if last_status == expected:
            return last_status == active_map.switch_on_value
        await asyncio.sleep(CONFIRM_INTERVAL)
    raise PlugProbeError(
        "Plug write was not confirmed by register "
        f"{status_quantity.address}: expected {expected}, got {last_status}"
    )


def _switch_text(switch_on: bool) -> str:
    return "on" if switch_on else "off"


def _temperature_text(temperature_c: float | None) -> str:
    if temperature_c is None:
        return "unavailable"
    return f"{temperature_c:.1f} C"


def format_plug_report(status: PlugStatus, previous: PlugStatus | None = None) -> str:
    """Render the live plug probe result. Serial numbers are omitted."""
    model = status.model or "unknown"
    product_name = PLUG_MAP.product_names.get(status.model)
    if product_name:
        model = f"{status.model} ({product_name})"
    lines = [
        f"Plug: {status.host}:{status.port} device_id={status.device_id}",
        f"Function code: {status.function_code}",
        f"Model: {model}",
        f"Firmware: {status.firmware or 'unknown'}",
        f"Hardware: {status.hardware or 'unknown'}",
    ]
    if previous is None:
        lines.extend(
            [
                f"Switch: {_switch_text(status.switch_on)}",
                f"Power: {status.power_w:.1f} W",
                f"Voltage: {status.voltage_v:.1f} V",
                f"Current: {status.current_a:.2f} A",
                f"Energy: {status.energy_kwh:.3f} kWh",
                f"Temperature: {_temperature_text(status.temperature_c)}",
            ]
        )
        return "\n".join(lines)

    # A write can change the switch and the live measurements. Print both
    # readings so the report does not keep showing the state from before
    # the command.
    lines.extend(
        [
            f"Previous switch: {_switch_text(previous.switch_on)}",
            f"New switch: {_switch_text(status.switch_on)}",
            f"Previous power: {previous.power_w:.1f} W",
            f"New power: {status.power_w:.1f} W",
            f"Previous voltage: {previous.voltage_v:.1f} V",
            f"New voltage: {status.voltage_v:.1f} V",
            f"Previous current: {previous.current_a:.2f} A",
            f"New current: {status.current_a:.2f} A",
            f"Previous energy: {previous.energy_kwh:.3f} kWh",
            f"New energy: {status.energy_kwh:.3f} kWh",
            f"Previous temperature: {_temperature_text(previous.temperature_c)}",
            f"New temperature: {_temperature_text(status.temperature_c)}",
        ]
    )
    return "\n".join(lines)


async def probe_plug(
    host: str,
    port: int,
    device_id: int,
    *,
    write: str | None = None,
    function_code: str = "auto",
    transport: ModbusTransport | None = None,
) -> tuple[PlugStatus, bool | None, PlugStatus | None]:
    """Read the plug and optionally write the switch when requested."""
    if write is not None and write not in ("on", "off"):
        raise PlugProbeError("write must be 'on' or 'off'")
    client = SmartPlugClient(
        host,
        port,
        device_id,
        function_code=function_code,
        transport=transport,
    )
    try:
        await client.connect()
        previous = await client.read_status()
        if write is None:
            return previous, None, None
        confirmed = await client.set_switch(write == "on")
        status = await client.read_status()
        if status.switch_on != confirmed:
            raise PlugProbeError(
                "Plug status after write does not match the confirmed switch"
            )
        return status, confirmed, previous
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
        status, _confirmed, previous = asyncio.run(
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
    print(format_plug_report(status, previous))
    return 0
