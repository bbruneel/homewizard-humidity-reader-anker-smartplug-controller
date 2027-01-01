"""Offline tests for the Smart Plug Gen 2 client. No live Modbus writes."""

from __future__ import annotations

import pytest

from humidity_plug_controller.anker_plug import (
    DEVICE_MAP_PATH,
    FIRMWARE_COUNT,
    FIRMWARE_REGISTER,
    HARDWARE_COUNT,
    HARDWARE_REGISTER,
    MODEL_COUNT,
    MODEL_REGISTER,
    PLUG_MAP,
    POWER_REGISTER,
    SWITCH_STATUS_REGISTER,
    SWITCH_WRITE_REGISTER,
    PlugProbeError,
    decode_register_image,
    decode_string,
    decode_uint32,
    format_plug_report,
    load_plug_map,
    probe_plug,
    version_at_least,
)

SERIAL_REGISTER = PLUG_MAP.quantity("device_sn").address
SERIAL_COUNT = PLUG_MAP.quantity("device_sn").count
VOLTAGE_REGISTER = PLUG_MAP.quantity("voltage").address
CURRENT_REGISTER = PLUG_MAP.quantity("current").address
ENERGY_REGISTER = PLUG_MAP.quantity("cumulative_energy").address
TEMPERATURE_REGISTER = PLUG_MAP.quantity("temperature").address
FIXTURE_SERIAL = "FIXTURESERIAL"


def encode_string(value: str, count: int) -> list[int]:
    raw = value.encode("utf-8").ljust(count * 2, b"\x00")
    registers: list[int] = []
    for index in range(0, len(raw), 2):
        registers.append((raw[index] << 8) | raw[index + 1])
    return registers


def fixture_image(
    *,
    firmware: str = "0.0.8.4",
    hardware: str = "0.0.1.0",
    switch: int = 0,
    temperature_raw: int = 215,
) -> dict[int, int]:
    image: dict[int, int] = {}

    def place(address: int, values: list[int]) -> None:
        for offset, value in enumerate(values):
            image[address + offset] = value

    place(MODEL_REGISTER, encode_string("QNA", MODEL_COUNT))
    place(SERIAL_REGISTER, encode_string(FIXTURE_SERIAL, SERIAL_COUNT))
    place(FIRMWARE_REGISTER, encode_string(firmware, FIRMWARE_COUNT))
    place(HARDWARE_REGISTER, encode_string(hardware, HARDWARE_COUNT))
    place(SWITCH_STATUS_REGISTER, [switch])
    place(POWER_REGISTER, [125])
    place(VOLTAGE_REGISTER, [2301])
    place(CURRENT_REGISTER, [45])
    place(ENERGY_REGISTER, [1, 0])
    place(TEMPERATURE_REGISTER, [temperature_raw])
    return image


class FakePlug:
    def __init__(
        self,
        *,
        fail_input: bool = False,
        empty_input: bool = False,
        fail_batch: bool = False,
        firmware: str = "0.0.8.4",
        hardware: str = "0.0.1.0",
    ) -> None:
        self.fail_input = fail_input
        self.empty_input = empty_input
        self.fail_batch = fail_batch
        self.switch = 0
        self.writes: list[tuple[int, int]] = []
        self.reads: list[tuple[int, int, str]] = []
        self.closed = False
        self.image = fixture_image(firmware=firmware, hardware=hardware)

    async def connect(self) -> bool:
        return True

    async def close(self) -> None:
        self.closed = True

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]:
        self.reads.append((address, count, function_code))
        if self.fail_input and function_code == "input":
            raise PlugProbeError("input registers unavailable")
        if self.empty_input and function_code == "input":
            return [0] * count
        if self.fail_batch and count >= 10:
            raise PlugProbeError("batch read unavailable")
        return [self.image.get(address + offset, 0) for offset in range(count)]

    async def write_register(self, address: int, value: int) -> None:
        self.writes.append((address, value))
        if address == SWITCH_WRITE_REGISTER:
            self.switch = value
            self.image[SWITCH_STATUS_REGISTER] = value


def test_plug_map_matches_official_addresses() -> None:
    plug_map = load_plug_map()
    assert plug_map.batch_ranges == ((30000, 30037), (32768, 32772))
    assert plug_map.quantity("device_model").address == 32768
    assert plug_map.quantity("switch_status").address == 30029
    assert plug_map.switch_write_address == 30047
    assert plug_map.quantity("real_time_power").gain == 10
    assert plug_map.quantity("cumulative_energy").count == 2
    map_text = DEVICE_MAP_PATH.read_text(encoding="utf-8")
    assert "Copyright (c) 2026 Anker Innovations" in map_text
    assert "static translation table" in map_text


def test_decode_string_trims_padding() -> None:
    assert decode_string(encode_string("QNA", 5)) == "QNA"


def test_decode_uint32_uses_high_word_first() -> None:
    assert decode_uint32([1, 0]) == 65536


def test_decode_fixture_registers_applies_gains_and_omits_serial() -> None:
    decoded = decode_register_image(fixture_image())
    assert decoded["device_model"] == "QNA"
    assert decoded["firmware_version"] == "0.0.8.4"
    assert decoded["switch_status"] == 0
    assert decoded["real_time_power"] == 12.5
    assert decoded["voltage"] == 230.1
    assert decoded["current"] == 0.45
    assert decoded["cumulative_energy"] == 65.536
    assert decoded["temperature"] == 21.5
    assert "device_sn" not in decoded
    assert FIXTURE_SERIAL not in str(decoded)


def test_decode_negative_temperature() -> None:
    decoded = decode_register_image(fixture_image(temperature_raw=0xFF9C))
    assert decoded["temperature"] == -10.0


def test_temperature_hidden_when_firmware_is_below_gate() -> None:
    decoded = decode_register_image(fixture_image(firmware="0.0.6.9"))
    assert decoded["temperature"] is None
    assert decoded["real_time_power"] == 12.5


def test_decode_rejects_blank_status_block() -> None:
    image = fixture_image()
    for address in range(30000, 30038):
        image[address] = 0
    with pytest.raises(PlugProbeError, match="empty firmware|no line voltage"):
        decode_register_image(image)


def test_version_gate_accepts_leading_v() -> None:
    assert version_at_least("v0.0.1.0", "0.0.0.1")
    assert not version_at_least("0.0.6.9", "0.0.7.0")


async def test_default_probe_reads_and_does_not_write() -> None:
    plug = FakePlug()
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, transport=plug
    )
    assert confirmed is None
    assert previous is None
    assert plug.writes == []
    assert status.function_code == "input"
    assert status.model == "QNA"
    assert status.firmware == "0.0.8.4"
    assert status.switch_on is False
    assert status.power_w == 12.5
    assert status.voltage_v == 230.1
    assert status.current_a == 0.45
    assert status.energy_kwh == 65.536
    assert status.temperature_c == 21.5
    assert plug.closed is True
    report = format_plug_report(status)
    assert "Smart Plug Gen 2" in report
    assert "Switch: off" in report
    assert "Previous switch:" not in report
    assert "serial" not in report.lower()
    assert FIXTURE_SERIAL not in report
    assert plug.reads[0][0] == 30000
    assert all(
        not (address <= SERIAL_REGISTER < address + count)
        for address, count, _code in plug.reads
    )


class EmptyBatchIndividualOk(FakePlug):
    """Batch ranges return zeros, but individual quantity reads are valid."""

    def __init__(self) -> None:
        super().__init__()
        # Model batch and the later individual model read use the same
        # address and count, so only the first batch pass returns zeros.
        self._blank_batches = {(30000, 5), (30017, 21), (32768, 5)}

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]:
        self.reads.append((address, count, function_code))
        batch_key = (address, count)
        if function_code == "input" and batch_key in self._blank_batches:
            self._blank_batches.remove(batch_key)
            return [0] * count
        if function_code == "holding":
            raise PlugProbeError("holding unavailable")
        return [self.image.get(address + offset, 0) for offset in range(count)]


class BlankStatusBatchIndividualOk(FakePlug):
    """Status batch is blank while the model batch and individual reads work."""

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]:
        self.reads.append((address, count, function_code))
        if function_code == "input" and (address, count) == (30017, 21):
            return [0] * count
        if function_code == "holding":
            raise PlugProbeError("holding unavailable")
        return [self.image.get(address + offset, 0) for offset in range(count)]


class BlankStatusEverywhere(FakePlug):
    """Status registers stay blank even when read individually."""

    async def read_registers(
        self, address: int, count: int, function_code: str
    ) -> list[int]:
        self.reads.append((address, count, function_code))
        if address == MODEL_REGISTER:
            return [
                self.image.get(MODEL_REGISTER + offset, 0) for offset in range(count)
            ]
        return [0] * count


async def test_unusable_batch_falls_back_to_individual_reads() -> None:
    plug = EmptyBatchIndividualOk()
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, transport=plug
    )
    assert confirmed is None
    assert status.function_code == "input"
    assert status.model == "QNA"
    assert status.firmware == "0.0.8.4"
    assert status.voltage_v == 230.1
    assert plug.writes == []
    assert (FIRMWARE_REGISTER, FIRMWARE_COUNT, "input") in plug.reads
    assert all(code != "holding" for _addr, _count, code in plug.reads)


async def test_blank_status_batch_falls_back_to_individual_reads() -> None:
    plug = BlankStatusBatchIndividualOk()
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, transport=plug
    )
    assert confirmed is None
    assert status.function_code == "input"
    assert status.model == "QNA"
    assert status.power_w == 12.5
    assert status.voltage_v == 230.1
    assert plug.writes == []
    assert (POWER_REGISTER, 1, "input") in plug.reads


async def test_blank_status_is_rejected_after_individual_reads() -> None:
    plug = BlankStatusEverywhere()
    with pytest.raises(
        PlugProbeError, match="blank status|empty firmware|no line voltage"
    ):
        await probe_plug("192.168.1.50", 502, 1, transport=plug)
    assert plug.writes == []


async def test_batch_failure_falls_back_to_individual_reads() -> None:
    plug = FakePlug(fail_batch=True)
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, transport=plug
    )
    assert confirmed is None
    assert status.model == "QNA"
    assert status.power_w == 12.5
    assert plug.writes == []
    assert all(address != SERIAL_REGISTER for address, _count, _code in plug.reads)


async def test_auto_falls_back_to_holding_registers() -> None:
    plug = FakePlug(fail_input=True)
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, transport=plug
    )
    assert confirmed is None
    assert status.function_code == "holding"
    assert plug.writes == []


async def test_auto_rejects_empty_model_and_tries_holding() -> None:
    plug = FakePlug(empty_input=True)
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, transport=plug
    )
    assert confirmed is None
    assert status.function_code == "holding"
    assert status.model == "QNA"
    assert plug.writes == []


async def test_forced_function_code_rejects_empty_model() -> None:
    plug = FakePlug(empty_input=True)
    with pytest.raises(PlugProbeError, match="empty model"):
        await probe_plug(
            "192.168.1.50",
            502,
            1,
            function_code="input",
            transport=plug,
        )
    assert plug.writes == []


async def test_write_happens_only_when_requested() -> None:
    plug = FakePlug()
    status, confirmed, previous = await probe_plug(
        "192.168.1.50", 502, 1, write="on", transport=plug
    )
    assert previous is not None
    assert previous.switch_on is False
    assert status.switch_on is True
    assert confirmed is True
    assert plug.writes == [(SWITCH_WRITE_REGISTER, 1)]
    report = format_plug_report(status, previous)
    assert "Previous switch: off" in report
    assert "New switch: on" in report
    assert "Previous power: 12.5 W" in report
    assert "New power: 12.5 W" in report
    assert "Previous voltage: 230.1 V" in report
    assert "New voltage: 230.1 V" in report
    assert "Previous current: 0.45 A" in report
    assert "New current: 0.45 A" in report
    assert "Previous temperature: 21.5 C" in report
    assert "New temperature: 21.5 C" in report
    assert "Switch: off" not in report
    assert "Confirmed switch after write" not in report


async def test_unconfirmed_write_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    plug = FakePlug()

    async def write_without_confirm(address: int, value: int) -> None:
        plug.writes.append((address, value))

    plug.write_register = write_without_confirm  # type: ignore[method-assign]
    monkeypatch.setattr("humidity_plug_controller.anker_plug.CONFIRM_TIMEOUT", 0.01)
    monkeypatch.setattr("humidity_plug_controller.anker_plug.CONFIRM_INTERVAL", 0.01)
    with pytest.raises(PlugProbeError, match="not confirmed"):
        await probe_plug("192.168.1.50", 502, 1, write="on", transport=plug)
    assert plug.writes == [(SWITCH_WRITE_REGISTER, 1)]
