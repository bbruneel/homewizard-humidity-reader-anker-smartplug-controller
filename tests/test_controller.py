"""Offline tests for humidity policy and the controller loop."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from humidity_plug_controller.anker_plug import PlugProbeError, PlugStatus
from humidity_plug_controller.config import Settings, load_settings
from humidity_plug_controller.controller import (
    DryRunPlug,
    HumidityController,
    decide_switch,
    desired_switch,
    run_controller,
)
from humidity_plug_controller.homewizard_thm import (
    CloudDevice,
    HomeWizardAuthError,
    HomeWizardCloudError,
    MeterSnapshot,
)


def _settings(**overrides: str) -> Settings:
    values = {
        "HOMEWIZARD_EMAIL": "user@example.com",
        "HOMEWIZARD_PASSWORD": "super-secret-password",
        "ANKER_PLUG_HOST": "192.0.2.50",
        "MIN_ON_SECONDS": "900",
        "MIN_OFF_SECONDS": "900",
    }
    values.update(overrides)
    return load_settings(values, load_env_file=False)


def _status(switch_on: bool) -> PlugStatus:
    return PlugStatus(
        host="192.168.1.50",
        port=502,
        device_id=1,
        function_code="input",
        model="QNA",
        firmware="0.0.8.4",
        switch_on=switch_on,
        power_w=12.5 if switch_on else 0.3,
        voltage_v=230.0,
    )


class FakePlug:
    def __init__(self, switch_on: bool = False) -> None:
        self.switch_on = switch_on
        self.writes: list[bool] = []
        self.connected = False
        self.fail_write = False
        self.fail_read = False

    async def connect(self) -> None:
        self.connected = True

    async def close(self) -> None:
        self.connected = False

    async def read_status(self) -> PlugStatus:
        if self.fail_read:
            raise PlugProbeError("plug read failed")
        return _status(self.switch_on)

    async def set_switch(self, turn_on: bool) -> bool:
        self.writes.append(turn_on)
        if self.fail_write:
            raise PlugProbeError("write not confirmed")
        self.switch_on = turn_on
        return turn_on


class Clock:
    def __init__(self) -> None:
        self.mono = 1_000.0
        self.wall = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall = self.wall + timedelta(seconds=seconds)


def _snapshot(
    clock: Clock,
    humidity: float | None,
    temperature: float | None = 21.0,
    *,
    measurement_update: bool = True,
    humidity_invalid: bool = False,
) -> MeterSnapshot:
    return MeterSnapshot(
        device_id="meter-1",
        temperature_c=temperature,
        humidity_pct=humidity,
        battery="medium",
        online=False,
        received_at=clock.wall,
        measurement_update=measurement_update,
        humidity_invalid=humidity_invalid,
    )


async def _started(
    plug: FakePlug, clock: Clock, settings: Settings | None = None
) -> HumidityController:
    controller = HumidityController(
        settings or _settings(),
        plug,
        monotonic=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    await controller.start()
    return controller


def test_high_humidity_turns_on_at_threshold_and_off_at_lower_threshold() -> None:
    settings = _settings()
    assert desired_switch(settings, 65.0, False) is True
    assert desired_switch(settings, 55.0, True) is False
    assert desired_switch(settings, 60.0, True) is True
    assert desired_switch(settings, 60.0, False) is False


def test_low_humidity_inverts_the_thresholds() -> None:
    settings = _settings(
        CONTROL_MODE="low_humidity",
        HUMIDITY_ON_PCT="40",
        HUMIDITY_OFF_PCT="50",
    )
    assert desired_switch(settings, 40.0, False) is True
    assert desired_switch(settings, 50.0, True) is False
    assert desired_switch(settings, 45.0, True) is True
    assert desired_switch(settings, 45.0, False) is False


def test_minimum_on_time_blocks_an_early_off() -> None:
    decision = decide_switch(
        _settings(),
        humidity_pct=50.0,
        switch_on=True,
        now=100.0,
        state_changed_at=50.0,
        stale=False,
    )
    assert decision.turn_on is None
    assert "minimum switch time" in decision.reason


def test_stale_off_ignores_minimum_on_time() -> None:
    decision = decide_switch(
        _settings(),
        humidity_pct=None,
        switch_on=True,
        now=100.0,
        state_changed_at=50.0,
        stale=True,
    )
    assert decision.turn_on is False


def test_stale_hold_keeps_the_plug() -> None:
    decision = decide_switch(
        _settings(STALE_ACTION="hold"),
        humidity_pct=70.0,
        switch_on=True,
        now=100.0,
        state_changed_at=0.0,
        stale=True,
    )
    assert decision.turn_on is None


@pytest.mark.asyncio
async def test_high_humidity_sample_turns_the_plug_on() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock)

    await controller.handle_snapshot(_snapshot(clock, 66.0))

    assert plug.writes == [True]
    assert plug.switch_on is True


@pytest.mark.asyncio
async def test_hold_band_does_not_switch() -> None:
    plug = FakePlug(switch_on=True)
    clock = Clock()
    controller = await _started(plug, clock)

    await controller.handle_snapshot(_snapshot(clock, 60.0))

    assert plug.writes == []
    assert plug.switch_on is True


@pytest.mark.asyncio
async def test_minimum_off_time_blocks_an_early_on() -> None:
    plug = FakePlug(switch_on=True)
    clock = Clock()
    controller = await _started(plug, clock)
    await controller.handle_snapshot(_snapshot(clock, 50.0))
    assert plug.writes == [False]

    clock.advance(60)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [False]

    clock.advance(900)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [False, True]


@pytest.mark.asyncio
async def test_missing_humidity_turns_the_plug_off() -> None:
    plug = FakePlug(switch_on=True)
    clock = Clock()
    controller = await _started(plug, clock)

    await controller.handle_snapshot(_snapshot(clock, None))

    assert plug.writes == [False]


@pytest.mark.asyncio
async def test_invalid_humidity_keeps_the_last_good_reading() -> None:
    plug = FakePlug(switch_on=True)
    clock = Clock()
    controller = await _started(plug, clock)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.switch_on is True

    await controller.handle_snapshot(_snapshot(clock, None, humidity_invalid=True))

    assert plug.writes == []
    assert plug.switch_on is True
    assert controller.last_humidity_at == clock.wall


@pytest.mark.asyncio
async def test_missing_humidity_after_a_good_reading_waits_for_stale() -> None:
    plug = FakePlug(switch_on=True)
    clock = Clock()
    controller = await _started(plug, clock)
    await controller.handle_snapshot(_snapshot(clock, 70.0))

    await controller.handle_snapshot(_snapshot(clock, None))

    assert plug.writes == []
    assert plug.switch_on is True


@pytest.mark.asyncio
async def test_stale_check_turns_the_plug_off() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.switch_on is True

    clock.advance(10_800)
    await controller.check_stale()

    assert plug.writes == [True, False]


@pytest.mark.asyncio
async def test_manual_override_waits_for_the_next_humidity_update() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [True]

    plug.switch_on = False
    clock.advance(30)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [True]

    clock.advance(900)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [True, True]


@pytest.mark.asyncio
async def test_force_control_reasserts_after_a_manual_change() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock, _settings(FORCE_CONTROL="true"))
    await controller.handle_snapshot(_snapshot(clock, 70.0))

    plug.switch_on = False
    clock.advance(30)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [True]

    clock.advance(900)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [True, True]


@pytest.mark.asyncio
async def test_unconfirmed_write_does_not_stop_later_updates() -> None:
    plug = FakePlug(switch_on=False)
    plug.fail_write = True
    clock = Clock()
    controller = await _started(plug, clock)

    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.switch_on is False

    plug.fail_write = False
    clock.advance(10)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == [True, True]
    assert plug.switch_on is True


@pytest.mark.asyncio
async def test_temperature_jump_does_not_change_humidity_control() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock)

    await controller.handle_snapshot(_snapshot(clock, 60.0, temperature=20.0))
    clock.advance(60)
    await controller.handle_snapshot(_snapshot(clock, 60.0, temperature=23.0))

    assert plug.writes == []


class FakeHumidity:
    def __init__(self, snapshots: list[MeterSnapshot], stop: asyncio.Event) -> None:
        self.snapshots = snapshots
        self.stop = stop

    async def list_meters(self) -> list[CloudDevice]:
        return [CloudDevice("meter-1", "Hall", "Home")]

    async def follow(self, device_id, on_update=None, stop_event=None) -> None:
        assert device_id == "meter-1"
        for snapshot in self.snapshots:
            if on_update is not None:
                on_update(snapshot)
            await asyncio.sleep(0)
        self.stop.set()
        if stop_event is not None:
            await stop_event.wait()


@pytest.mark.asyncio
async def test_daemon_acts_on_fake_humidity_and_stops() -> None:
    plug = FakePlug(switch_on=False)
    stop = asyncio.Event()
    clock = Clock()
    humidity = FakeHumidity([_snapshot(clock, 70.0)], stop)

    await run_controller(
        _settings(),
        humidity_client=humidity,
        plug=plug,
        stop_event=stop,
        stale_check_seconds=60,
    )

    assert plug.writes == [True]
    assert plug.connected is False


@pytest.mark.asyncio
async def test_failed_plug_read_is_retried_without_a_new_reading() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock)
    plug.fail_read = True

    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == []

    plug.fail_read = False
    await controller.check_stale()

    assert plug.writes == [True]
    assert plug.switch_on is True


@pytest.mark.asyncio
async def test_repeated_reading_does_not_refresh_the_stale_timer() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = await _started(plug, clock)
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.switch_on is True

    clock.advance(10_800)
    await controller.handle_snapshot(_snapshot(clock, 70.0, measurement_update=False))
    await controller.check_stale()

    assert plug.writes == [True, False]


@pytest.mark.asyncio
async def test_stale_action_runs_while_cloud_discovery_fails() -> None:
    plug = FakePlug(switch_on=True)
    stop = asyncio.Event()

    class DownCloud:
        async def list_meters(self) -> list[CloudDevice]:
            raise HomeWizardCloudError("cloud unavailable")

        async def follow(self, device_id, on_update=None, stop_event=None) -> None:
            raise AssertionError("discovery should not reach follow")

    task = asyncio.create_task(
        run_controller(
            _settings(STALE_AFTER_SECONDS="1"),
            humidity_client=DownCloud(),
            plug=plug,
            stop_event=stop,
            stale_check_seconds=0.05,
            retry_delay_seconds=0.05,
        )
    )
    deadline = asyncio.get_running_loop().time() + 2
    while plug.switch_on and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert plug.writes == [False]
    assert plug.switch_on is False


@pytest.mark.asyncio
async def test_auth_rejection_uses_the_long_retry() -> None:
    plug = FakePlug(switch_on=True)
    stop = asyncio.Event()
    attempts = {"count": 0}

    class RejectedLogin:
        async def list_meters(self) -> list[CloudDevice]:
            attempts["count"] += 1
            raise HomeWizardAuthError("login rejected")

        async def follow(self, device_id, on_update=None, stop_event=None) -> None:
            raise AssertionError("auth failure should not reach follow")

    task = asyncio.create_task(
        run_controller(
            _settings(),
            humidity_client=RejectedLogin(),
            plug=plug,
            stop_event=stop,
            stale_check_seconds=60,
            retry_delay_seconds=0.01,
            auth_retry_delay_seconds=0.25,
        )
    )
    deadline = asyncio.get_running_loop().time() + 1
    while attempts["count"] < 1 and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert attempts["count"] == 1
    await asyncio.sleep(0.08)
    assert attempts["count"] == 1
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert attempts["count"] == 1


@pytest.mark.asyncio
async def test_dry_run_logs_and_does_not_write() -> None:
    plug = FakePlug(switch_on=False)
    clock = Clock()
    controller = HumidityController(
        _settings(),
        DryRunPlug(plug),
        monotonic=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    await controller.start()
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    await controller.handle_snapshot(_snapshot(clock, 70.0))
    assert plug.writes == []
    assert plug.switch_on is False
    status = await controller.plug.read_status()
    assert status.switch_on is True
