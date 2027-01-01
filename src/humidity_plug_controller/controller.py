"""Humidity policy and the long-running plug control loop.

The policy decides from a humidity sample, the current switch, and the
minimum on and off times. The daemon acts when a new humidity reading
arrives and on a periodic stale check. It does not poll the meter.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Protocol

from loguru import logger

from humidity_plug_controller.anker_plug import (
    PlugProbeError,
    PlugStatus,
    SmartPlugClient,
)
from humidity_plug_controller.config import Settings
from humidity_plug_controller.homewizard_thm import (
    CloudDevice,
    HomeWizardAuthError,
    HomeWizardCloudError,
    HomeWizardThmClient,
    MeterSnapshot,
    select_meter,
)

STALE_CHECK_SECONDS = 60.0
RETRY_DELAY_SECONDS = 15.0
AUTH_RETRY_DELAY_SECONDS = 3600.0
# A rise this large between readings can match post-charge cooldown.
TEMPERATURE_JUMP_C = 2.0


class PlugPort(Protocol):
    """Plug operations used by the controller."""

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def read_status(self) -> PlugStatus: ...

    async def set_switch(self, turn_on: bool) -> bool: ...


class HumidityPort(Protocol):
    """Humidity operations used by the controller."""

    async def list_meters(self) -> list[CloudDevice]: ...

    async def follow(
        self,
        device_id: str,
        on_update: Callable[[MeterSnapshot], None] | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class SwitchDecision:
    """One policy result. `turn_on` is None when the plug should stay put."""

    turn_on: bool | None
    reason: str


def desired_switch(settings: Settings, humidity_pct: float, switch_on: bool) -> bool:
    """Return the humidity target, keeping the current state inside the band."""
    if settings.control_mode == "high_humidity":
        if humidity_pct >= settings.humidity_on_pct:
            return True
        if humidity_pct <= settings.humidity_off_pct:
            return False
        return switch_on
    if humidity_pct <= settings.humidity_on_pct:
        return True
    if humidity_pct >= settings.humidity_off_pct:
        return False
    return switch_on


def min_time_blocks(
    settings: Settings,
    *,
    switch_on: bool,
    want_on: bool,
    now: float,
    state_changed_at: float | None,
) -> bool:
    """Return True when a switch would break the minimum on or off time."""
    if want_on == switch_on or state_changed_at is None:
        return False
    elapsed = now - state_changed_at
    if switch_on and not want_on:
        return elapsed < settings.min_on_seconds
    if not switch_on and want_on:
        return elapsed < settings.min_off_seconds
    return False


def decide_switch(
    settings: Settings,
    *,
    humidity_pct: float | None,
    switch_on: bool,
    now: float,
    state_changed_at: float | None,
    stale: bool,
) -> SwitchDecision:
    """Choose hold, on, or off for one humidity sample or stale check."""
    if stale or humidity_pct is None:
        if settings.stale_action == "hold":
            return SwitchDecision(None, "humidity stale or missing, holding plug")
        if not switch_on:
            return SwitchDecision(None, "humidity stale or missing, plug already off")
        # Stale data must not leave a load running on a guess. This fail-safe
        # is allowed to turn the plug off before the minimum on time.
        return SwitchDecision(False, "humidity stale or missing, turning plug off")

    want_on = desired_switch(settings, humidity_pct, switch_on)
    if want_on == switch_on:
        return SwitchDecision(None, "humidity inside the hold band or already matched")
    if min_time_blocks(
        settings,
        switch_on=switch_on,
        want_on=want_on,
        now=now,
        state_changed_at=state_changed_at,
    ):
        limit = settings.min_on_seconds if switch_on else settings.min_off_seconds
        return SwitchDecision(
            None, f"minimum switch time of {limit} seconds has not elapsed"
        )
    return SwitchDecision(want_on, "humidity crossed the control threshold")


class HumidityController:
    """Apply humidity policy to one plug."""

    def __init__(
        self,
        settings: Settings,
        plug: PlugPort,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.plug = plug
        self._monotonic = monotonic
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.switch_on: bool | None = None
        self.state_changed_at: float | None = None
        self.last_humidity_at: datetime | None = None
        self.started_at: datetime | None = None
        self.last_temperature_c: float | None = None
        self.override_pending = False
        self._pending: tuple[float | None, bool, bool] | None = None
        self._stale_logged = False
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        """Connect and record the plug state before humidity control starts."""
        await self.plug.connect()
        status = await self.plug.read_status()
        self.switch_on = status.switch_on
        self.state_changed_at = None
        self.started_at = self._wall_clock()
        logger.info(
            "Plug ready, switch {}, power {:.1f} W",
            "on" if status.switch_on else "off",
            status.power_w,
        )

    async def close(self) -> None:
        await self.plug.close()

    def humidity_is_stale(self) -> bool:
        """Return True when no usable humidity reading is inside the stale window."""
        reference = self.last_humidity_at or self.started_at
        if reference is None:
            return False
        age = (self._wall_clock() - reference).total_seconds()
        return age >= self.settings.stale_after_seconds

    async def handle_snapshot(self, snapshot: MeterSnapshot) -> None:
        """Log one meter reading and act when it carries a new humidity value."""
        async with self._lock:
            self._log_reading(snapshot)
            if snapshot.humidity_invalid:
                logger.warning(
                    "Ignoring invalid humidity reading and keeping the last good value"
                )
                return
            if snapshot.humidity_pct is not None and not snapshot.measurement_update:
                logger.info(
                    "Ignoring cloud update that repeated the last meter reading"
                )
                return
            if snapshot.humidity_pct is None:
                if self.last_humidity_at is not None:
                    logger.info(
                        "Humidity missing from this update, keeping the last good reading"
                    )
                    return
                await self._remember_and_apply(
                    humidity_pct=None, stale=True, honor_override=False
                )
                return
            self.last_humidity_at = snapshot.received_at
            self._stale_logged = False
            await self._remember_and_apply(
                humidity_pct=snapshot.humidity_pct,
                stale=False,
                honor_override=True,
            )

    async def check_stale(self) -> None:
        """Apply the stale action, or retry a decision the plug could not take."""
        async with self._lock:
            if self.humidity_is_stale():
                if not self._stale_logged:
                    logger.warning(
                        "Humidity reading is stale after {} seconds",
                        self.settings.stale_after_seconds,
                    )
                    self._stale_logged = True
                await self._remember_and_apply(
                    humidity_pct=None, stale=True, honor_override=False
                )
                return
            if self._pending is not None:
                humidity_pct, stale, honor_override = self._pending
                logger.info("Retrying a plug decision that did not finish")
                await self._remember_and_apply(
                    humidity_pct=humidity_pct,
                    stale=stale,
                    honor_override=honor_override,
                )

    async def _remember_and_apply(
        self,
        *,
        humidity_pct: float | None,
        stale: bool,
        honor_override: bool,
    ) -> None:
        self._pending = (humidity_pct, stale, honor_override)
        if await self._apply(
            humidity_pct=humidity_pct,
            stale=stale,
            honor_override=honor_override,
        ):
            self._pending = None

    def _log_reading(self, snapshot: MeterSnapshot) -> None:
        temperature = (
            "unknown"
            if snapshot.temperature_c is None
            else f"{snapshot.temperature_c:.1f} C"
        )
        humidity = (
            "unknown"
            if snapshot.humidity_pct is None
            else f"{snapshot.humidity_pct:.1f} %"
        )
        logger.info(
            "Humidity update: temperature {}, humidity {}, battery {}, online {}",
            temperature,
            humidity,
            snapshot.battery or "unknown",
            snapshot.online,
        )
        if (
            snapshot.temperature_c is not None
            and self.last_temperature_c is not None
            and snapshot.temperature_c - self.last_temperature_c >= TEMPERATURE_JUMP_C
        ):
            logger.warning(
                "Temperature rose by {:.1f} C. This can happen during "
                "post-charge cooldown. Humidity control continues.",
                snapshot.temperature_c - self.last_temperature_c,
            )
        if snapshot.temperature_c is not None:
            self.last_temperature_c = snapshot.temperature_c

    async def _apply(
        self,
        *,
        humidity_pct: float | None,
        stale: bool,
        honor_override: bool,
    ) -> bool:
        try:
            status = await self.plug.read_status()
        except PlugProbeError as exc:
            logger.error("Could not read plug before a control decision: {}", exc)
            return False

        observed = status.switch_on
        if self.switch_on is not None and observed != self.switch_on:
            logger.warning(
                "Plug switch changed outside this service: expected {}, found {}",
                "on" if self.switch_on else "off",
                "on" if observed else "off",
            )
            self.switch_on = observed
            self.state_changed_at = self._monotonic()
            if honor_override and not self.settings.force_control:
                self.override_pending = True
                logger.warning(
                    "Waiting for the next humidity update before forcing a command"
                )
                return True

        self.switch_on = observed
        if self.override_pending and honor_override:
            self.override_pending = False

        decision = decide_switch(
            self.settings,
            humidity_pct=humidity_pct,
            switch_on=observed,
            now=self._monotonic(),
            state_changed_at=self.state_changed_at,
            stale=stale,
        )
        if decision.turn_on is None:
            logger.info(
                "Holding plug {}: {}", "on" if observed else "off", decision.reason
            )
            return True
        return await self._write(decision)

    async def _write(self, decision: SwitchDecision) -> bool:
        assert decision.turn_on is not None
        target = "on" if decision.turn_on else "off"
        if getattr(self.plug, "dry_run", False):
            logger.info(
                "Dry run: would set plug {} ({})",
                target,
                decision.reason,
            )
            simulate = getattr(self.plug, "simulate_switch", None)
            if callable(simulate):
                simulate(decision.turn_on)
            self.switch_on = decision.turn_on
            self.state_changed_at = self._monotonic()
            return True
        try:
            confirmed = await self.plug.set_switch(decision.turn_on)
        except PlugProbeError as exc:
            logger.error("Plug write to {} was not confirmed: {}", target, exc)
            return False
        if confirmed != decision.turn_on:
            logger.error("Plug write to {} returned an unexpected confirmation", target)
            return False
        self.switch_on = confirmed
        self.state_changed_at = self._monotonic()
        logger.info("Plug switch set to {}: {}", target, decision.reason)
        try:
            status = await self.plug.read_status()
        except PlugProbeError as exc:
            logger.warning("Plug switched, but the follow-up read failed: {}", exc)
            return True
        logger.info(
            "Plug after write: switch {}, power {:.1f} W",
            "on" if status.switch_on else "off",
            status.power_w,
        )
        return True


async def run_controller(
    settings: Settings,
    *,
    humidity_client: HumidityPort | None = None,
    plug: PlugPort | None = None,
    stop_event: asyncio.Event | None = None,
    stale_check_seconds: float = STALE_CHECK_SECONDS,
    retry_delay_seconds: float = RETRY_DELAY_SECONDS,
    auth_retry_delay_seconds: float = AUTH_RETRY_DELAY_SECONDS,
    dry_run: bool = False,
) -> None:
    """Keep humidity control running until stopped."""
    stop = stop_event or asyncio.Event()
    client: HumidityPort = humidity_client or HomeWizardThmClient(
        settings.homewizard_email, settings.homewizard_password
    )
    plug_client: PlugPort = plug or SmartPlugClient(
        settings.anker_plug_host,
        settings.anker_plug_port,
        settings.anker_plug_device_id,
    )
    if dry_run:
        logger.info("Dry run enabled. Plug writes are disabled.")
        plug_client = DryRunPlug(plug_client)
    controller = HumidityController(settings, plug_client)
    updates: asyncio.Queue[MeterSnapshot] = asyncio.Queue()

    def on_update(snapshot: MeterSnapshot) -> None:
        updates.put_nowait(snapshot)

    owned_client = client if humidity_client is None else None
    try:
        if isinstance(owned_client, HomeWizardThmClient):
            await owned_client.__aenter__()
        while not stop.is_set():
            try:
                await controller.start()
                break
            except PlugProbeError as exc:
                logger.error("Plug startup failed: {}", exc)
                await controller.close()
                await _wait_or_stop(stop, retry_delay_seconds)
        if stop.is_set():
            return

        stale_task = asyncio.create_task(
            _stale_loop(controller, stop, stale_check_seconds)
        )
        try:
            await _run_subscription_loop(
                client,
                controller,
                settings,
                updates,
                on_update,
                stop,
                retry_delay_seconds,
                auth_retry_delay_seconds,
            )
        finally:
            stale_task.cancel()
            try:
                await stale_task
            except asyncio.CancelledError:
                pass
    finally:
        await controller.close()
        if isinstance(owned_client, HomeWizardThmClient):
            await owned_client.__aexit__(None, None, None)


async def _run_subscription_loop(
    client: HumidityPort,
    controller: HumidityController,
    settings: Settings,
    updates: asyncio.Queue[MeterSnapshot],
    on_update: Callable[[MeterSnapshot], None],
    stop: asyncio.Event,
    retry_delay_seconds: float,
    auth_retry_delay_seconds: float,
) -> None:
    """Discover the meter and follow it until stopped."""
    while not stop.is_set():
        try:
            meters = await client.list_meters()
            selected = select_meter(meters, settings.homewizard_device_id)
        except HomeWizardAuthError as exc:
            logger.error(
                "HomeWizard login was rejected. Fix HOMEWIZARD_EMAIL and "
                "HOMEWIZARD_PASSWORD. Retrying in {:.0f} seconds: {}",
                auth_retry_delay_seconds,
                exc,
            )
            await _wait_or_stop(stop, auth_retry_delay_seconds)
            continue
        except HomeWizardCloudError as exc:
            logger.error("Humidity meter discovery failed: {}", exc)
            await _wait_or_stop(stop, retry_delay_seconds)
            continue

        logger.info("Controlling plug from humidity meter {}", selected.device_id)
        follow_task = asyncio.create_task(
            client.follow(selected.device_id, on_update, stop)
        )
        auth_failed = False
        try:
            await _control_loop(controller, updates, stop, follow_task)
        finally:
            if not follow_task.done():
                follow_task.cancel()
            try:
                await follow_task
            except asyncio.CancelledError:
                pass
            except HomeWizardAuthError as exc:
                auth_failed = True
                logger.error(
                    "HomeWizard login was rejected. Fix HOMEWIZARD_EMAIL and "
                    "HOMEWIZARD_PASSWORD. Retrying in {:.0f} seconds: {}",
                    auth_retry_delay_seconds,
                    exc,
                )
            except Exception as exc:
                logger.error("Humidity subscription stopped: {}", exc)
        if not stop.is_set():
            delay = auth_retry_delay_seconds if auth_failed else retry_delay_seconds
            await _wait_or_stop(stop, delay)


async def _stale_loop(
    controller: HumidityController,
    stop: asyncio.Event,
    stale_check_seconds: float,
) -> None:
    """Keep stale handling running even while the cloud subscription is down."""
    while not stop.is_set():
        await _wait_or_stop(stop, stale_check_seconds)
        if stop.is_set():
            return
        await controller.check_stale()


async def _control_loop(
    controller: HumidityController,
    updates: asyncio.Queue[MeterSnapshot],
    stop: asyncio.Event,
    follow_task: asyncio.Task[None],
) -> None:
    while True:
        if not updates.empty():
            await controller.handle_snapshot(updates.get_nowait())
            continue
        if stop.is_set() or follow_task.done():
            return
        try:
            snapshot = await asyncio.wait_for(updates.get(), timeout=1.0)
        except TimeoutError:
            continue
        await controller.handle_snapshot(snapshot)


async def _wait_or_stop(stop: asyncio.Event, delay: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=delay)
    except TimeoutError:
        return


class DryRunPlug:
    """Read the real plug, but never write the switch."""

    dry_run = True

    def __init__(self, inner: PlugPort) -> None:
        self._inner = inner
        self._simulated_switch: bool | None = None

    def simulate_switch(self, turn_on: bool) -> None:
        """Remember the rehearsed switch without writing the real plug."""
        self._simulated_switch = turn_on

    async def connect(self) -> None:
        await self._inner.connect()

    async def close(self) -> None:
        await self._inner.close()

    async def read_status(self) -> PlugStatus:
        status = await self._inner.read_status()
        if self._simulated_switch is None:
            self._simulated_switch = status.switch_on
            return status
        return replace(status, switch_on=self._simulated_switch)

    async def set_switch(self, turn_on: bool) -> bool:
        raise PlugProbeError("Dry run must not write the plug switch")
