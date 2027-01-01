"""Unofficial HomeWizard cloud client for the Temperature Humidity Meter.

The phase 2 probe uses a one-shot snapshot. The long-running client keeps the
WebSocket open, applies full state messages and JSON patches, refreshes the
access token, and reconnects with backoff. A quiet socket is normal.
"""

from __future__ import annotations

import asyncio
import copy
import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import aiohttp
from loguru import logger

DEVICE_TYPE = "thermohygrometer"
AUTH_URL = "https://api.homewizardeasyonline.com/v1/auth/account/token?include=account"
LOCATIONS_URL = "https://homes.api.homewizard.com/locations"
MAIN_WS_URL = "wss://energy-app-ws.homewizard.com/ws/"

# The cloud WebSocket accepts the Android energy-app identity used by
# community HomeWizard clients. A mismatched identity is rejected.
HELLO_IDENTITY = {
    "compatibility": 5,
    "os": "android",
    "source": "nl.homewizard.android.energy",
    "version": (
        "nl.homewizard.android.energy/1.25.9(124) Dalvik/2.1.0 "
        "(Linux; U; Android 12; sdk_gphone64_x86_64 Build/SE1A.220826.008)"
    ),
}

KEY_TEMPERATURE = "active_temperature_ext_c"
KEY_HUMIDITY = "active_humidity_pct"
KEY_BATTERY = "battery"
REQUEST_TIMEOUT = 30
DEFAULT_SNAPSHOT_TIMEOUT = 30
DEFAULT_TOKEN_LIFETIME = 3600.0
TOKEN_RENEW_MARGIN = 300.0
RECONNECT_DELAY_MIN = 5.0
RECONNECT_DELAY_MAX = 300.0
# The meter uploads about once an hour. Silence shorter than this is normal.
WS_IDLE_TIMEOUT = 2 * 60 * 60
WS_HEARTBEAT = 30.0
# aiohttp restarts receive timeouts when a heartbeat ping or pong arrives.
# Poll in short slices and decide idle time, token refresh, and stop from the clock.
WS_POLL_INTERVAL = 1.0

UpdateCallback = Callable[["MeterSnapshot"], None]


class HomeWizardCloudError(Exception):
    """Cloud request failed."""


class HomeWizardAuthError(HomeWizardCloudError):
    """HomeWizard rejected the account credentials or token."""


@dataclass(frozen=True)
class CloudDevice:
    """A Temperature Humidity Meter discovered in the account."""

    device_id: str
    name: str
    location_name: str


@dataclass(frozen=True)
class MeterSnapshot:
    """One humidity-meter reading from the cloud."""

    device_id: str
    temperature_c: float | None
    humidity_pct: float | None
    battery: str | None
    online: bool | None
    received_at: datetime
    measurement_update: bool = True
    humidity_invalid: bool = False


def select_meter(devices: list[CloudDevice], device_id: str | None) -> CloudDevice:
    """Choose one meter, or fail with the discovered device list."""
    if device_id:
        for device in devices:
            if device.device_id == device_id:
                return device
        known = ", ".join(device.device_id for device in devices) or "(none)"
        raise HomeWizardCloudError(
            f"HOMEWIZARD_DEVICE_ID {device_id!r} was not found. Meters: {known}"
        )
    if len(devices) == 1:
        return devices[0]
    if not devices:
        raise HomeWizardCloudError(
            "No Temperature Humidity Meter found on this HomeWizard account"
        )
    listing = "; ".join(
        f"{device.device_id} ({device.name}, {device.location_name})"
        for device in devices
    )
    raise HomeWizardCloudError(
        "Several Temperature Humidity Meters found. "
        f"Set HOMEWIZARD_DEVICE_ID. Meters: {listing}"
    )


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _as_humidity(value: Any) -> float | None:
    number = _as_float(value)
    if number is None or number < 0 or number > 100:
        return None
    return number


MEASUREMENT_KEYS = (KEY_TEMPERATURE, KEY_HUMIDITY, KEY_BATTERY)


def _measurement_values(message: dict[str, Any] | None) -> tuple[Any, Any, Any]:
    if not message or not isinstance(message.get("state"), dict):
        return (None, None, None)
    state = message["state"]
    battery = state.get(KEY_BATTERY)
    return (
        _as_float(state.get(KEY_TEMPERATURE)),
        _as_humidity(state.get(KEY_HUMIDITY)),
        None if battery is None else str(battery),
    )


def patch_touches_measurement(patch: list[Any]) -> bool:
    """Return True when a JSON patch writes humidity, temperature, or battery."""
    for operation in patch:
        if not isinstance(operation, dict):
            continue
        leaf = str(operation.get("path", "")).rstrip("/").split("/")[-1]
        if leaf in MEASUREMENT_KEYS:
            return True
    return False


def snapshot_from_message(
    device_id: str,
    message: dict[str, Any],
    received_at: datetime | None = None,
    measurement_update: bool = True,
) -> MeterSnapshot | None:
    """Build a snapshot from a full cloud device message."""
    state = message.get("state")
    if not isinstance(state, dict):
        return None
    temperature = _as_float(state.get(KEY_TEMPERATURE))
    humidity = _as_humidity(state.get(KEY_HUMIDITY))
    raw_humidity = state.get(KEY_HUMIDITY)
    humidity_invalid = raw_humidity is not None and humidity is None
    if humidity_invalid:
        logger.warning("Ignoring humidity reading outside 0-100 or not a finite number")
    if temperature is None and humidity is None and raw_humidity is None:
        return None
    battery = state.get(KEY_BATTERY)
    online = message.get("online")
    if not isinstance(online, bool):
        online = state.get("online")
    return MeterSnapshot(
        device_id=device_id,
        temperature_c=temperature,
        humidity_pct=humidity,
        battery=None if battery is None else str(battery),
        online=online if isinstance(online, bool) else None,
        received_at=received_at or datetime.now(timezone.utc),
        measurement_update=measurement_update,
        humidity_invalid=humidity_invalid,
    )


def patch_needs_full_state(patch: list[Any]) -> bool:
    """Return True when a patch uses move or copy and needs a fresh snapshot."""
    for operation in patch:
        if isinstance(operation, dict) and operation.get("op") in ("move", "copy"):
            return True
    return False


def _patch_parts(message: dict[str, Any], path: object) -> list[str]:
    parts = [
        part.replace("~1", "/").replace("~0", "~")
        for part in str(path).split("/")
        if part
    ]
    if parts and parts[0] not in message and isinstance(message.get("state"), dict):
        return ["state", *parts]
    return parts


def _patch_parent(message: dict[str, Any], parts: list[str]) -> dict[str, Any] | None:
    target: Any = message
    for part in parts[:-1]:
        if isinstance(target, dict):
            target = target.setdefault(part, {})
        else:
            return None
    return target if isinstance(target, dict) else None


def apply_patch(message: dict[str, Any], patch: list[Any]) -> None:
    """Apply JSON Patch replace, add, and remove operations to stored state."""
    for operation in patch:
        if not isinstance(operation, dict):
            continue
        op = operation.get("op")
        if op not in ("replace", "add", "remove"):
            continue
        parts = _patch_parts(message, operation.get("path", ""))
        if not parts:
            continue
        target = _patch_parent(message, parts)
        if target is None:
            continue
        if op == "remove":
            target.pop(parts[-1], None)
            continue
        target[parts[-1]] = operation.get("value")


class HomeWizardThmClient:
    """Cloud client for the Temperature Humidity Meter."""

    def __init__(
        self,
        email: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
        *,
        auth_url: str = AUTH_URL,
        locations_url: str = LOCATIONS_URL,
        ws_url: str = MAIN_WS_URL,
        reconnect_delay_min: float = RECONNECT_DELAY_MIN,
        reconnect_delay_max: float = RECONNECT_DELAY_MAX,
        idle_timeout: float = WS_IDLE_TIMEOUT,
        token_renew_margin: float = TOKEN_RENEW_MARGIN,
        heartbeat: float | None = WS_HEARTBEAT,
        poll_interval: float = WS_POLL_INTERVAL,
    ) -> None:
        self._email = email
        self._password = password
        self._session = session
        self._owns_session = session is None
        self._auth_url = auth_url
        self._locations_url = locations_url
        self._ws_url = ws_url
        self._reconnect_delay_min = reconnect_delay_min
        self._reconnect_delay_max = reconnect_delay_max
        self._idle_timeout = idle_timeout
        self._token_renew_margin = token_renew_margin
        self._heartbeat = heartbeat
        self._poll_interval = poll_interval
        self._subscription_established = False
        self._subscription_healthy = False
        self._token: str | None = None
        self._token_deadline = 0.0
        self._message_id = 0
        self._messages: dict[str, dict[str, Any]] = {}
        self.latest: MeterSnapshot | None = None

    async def __aenter__(self) -> HomeWizardThmClient:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    def _session_or_raise(self) -> aiohttp.ClientSession:
        if self._session is None:
            raise HomeWizardCloudError("Cloud session is not open")
        return self._session

    def _next_id(self) -> int:
        self._message_id += 1
        return self._message_id

    def _token_needs_refresh(self) -> bool:
        if not self._token:
            return True
        return time.monotonic() >= self._token_deadline

    async def authenticate(self) -> None:
        """Exchange the account email and password for an access token."""
        session = self._session_or_raise()
        try:
            async with session.get(
                self._auth_url,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": aiohttp.encode_basic_auth(
                        self._email, self._password
                    ),
                },
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                if response.status in (400, 401, 403):
                    raise HomeWizardAuthError(
                        f"HomeWizard login rejected (HTTP {response.status})"
                    )
                if response.status != 200:
                    raise HomeWizardCloudError(
                        f"HomeWizard login failed (HTTP {response.status})"
                    )
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise HomeWizardCloudError(
                f"HomeWizard login request failed: {exc}"
            ) from exc

        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not token:
            raise HomeWizardAuthError("HomeWizard login returned no access token")
        expires_in = DEFAULT_TOKEN_LIFETIME
        if isinstance(payload, dict) and payload.get("expires_in") is not None:
            try:
                expires_in = float(payload["expires_in"])
            except (TypeError, ValueError):
                expires_in = DEFAULT_TOKEN_LIFETIME
        margin = min(self._token_renew_margin, max(expires_in / 2, 1.0))
        self._token = str(token)
        self._token_deadline = time.monotonic() + max(expires_in - margin, 1.0)
        logger.info("HomeWizard cloud login succeeded")

    async def ensure_token(self) -> str:
        """Return a usable access token, refreshing it before it expires."""
        if self._token_needs_refresh():
            await self.authenticate()
        if not self._token:
            raise HomeWizardAuthError("HomeWizard login returned no access token")
        return self._token

    async def list_meters(self) -> list[CloudDevice]:
        """Return Temperature Humidity Meters from every location."""
        payload = await self._get_locations()
        meters: list[CloudDevice] = []
        for location in payload:
            if not isinstance(location, dict):
                continue
            location_name = str(location.get("name") or "")
            for raw in location.get("devices") or []:
                if not isinstance(raw, dict):
                    continue
                if raw.get("type") != DEVICE_TYPE:
                    continue
                device_id = raw.get("device_id")
                if not device_id:
                    continue
                meters.append(
                    CloudDevice(
                        device_id=str(device_id),
                        name=str(raw.get("name") or "Temperature Humidity Meter"),
                        location_name=location_name,
                    )
                )
        return meters

    async def _get_locations(self) -> list[Any]:
        session = self._session_or_raise()
        token = await self.ensure_token()
        status, payload = await self._locations_request(session, token)
        if status in (401, 403):
            self._token = None
            token = await self.ensure_token()
            status, payload = await self._locations_request(session, token)
        if status in (401, 403):
            raise HomeWizardAuthError(f"HomeWizard locations rejected (HTTP {status})")
        if status != 200:
            raise HomeWizardCloudError(f"HomeWizard locations failed (HTTP {status})")
        if not isinstance(payload, list):
            raise HomeWizardCloudError("Unexpected HomeWizard locations response")
        return payload

    async def _locations_request(
        self, session: aiohttp.ClientSession, token: str
    ) -> tuple[int, Any]:
        try:
            async with session.get(
                self._locations_url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                payload: Any = None
                if response.status == 200:
                    payload = await response.json(content_type=None)
                return response.status, payload
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise HomeWizardCloudError(
                f"HomeWizard locations request failed: {exc}"
            ) from exc

    def handle_message(
        self, device_id: str, payload: dict[str, Any]
    ) -> MeterSnapshot | None:
        """Update stored state from one cloud message and return a snapshot."""
        if payload.get("device") != device_id:
            return None
        previous = self._messages.get(device_id)
        if payload.get("type") == "json_patch":
            if previous is None:
                return None
            patch = payload.get("patch") or []
            if patch_needs_full_state(patch):
                raise HomeWizardCloudError(
                    "Unsupported JSON Patch operation, resubscribing for full state"
                )
            apply_patch(previous, patch)
            message = previous
            # An online-only patch repeats the stored humidity. That is not a
            # new meter reading, so the controller must not treat it as one.
            measurement_update = patch_touches_measurement(patch)
        elif isinstance(payload.get("state"), dict):
            message = copy.deepcopy(payload)
            self._messages[device_id] = message
            measurement_update = previous is None or _measurement_values(
                message
            ) != _measurement_values(previous)
        else:
            return None
        snapshot = snapshot_from_message(
            device_id, message, measurement_update=measurement_update
        )
        if snapshot is None:
            return None
        self.latest = snapshot
        return snapshot

    async def read_snapshot(
        self, device_id: str, timeout: float = DEFAULT_SNAPSHOT_TIMEOUT
    ) -> MeterSnapshot:
        """Subscribe once and return the first usable meter snapshot."""
        session = self._session_or_raise()
        deadline = time.monotonic() + timeout
        try:
            async with session.ws_connect(
                self._ws_url, heartbeat=self._heartbeat
            ) as socket:
                await self._hello(socket, deadline)
                await self._subscribe(socket, device_id)
                while time.monotonic() < deadline:
                    try:
                        payload = await self._receive_before(socket, deadline)
                    except TimeoutError:
                        break
                    if payload is None:
                        continue
                    snapshot = self.handle_message(device_id, payload)
                    if snapshot is not None:
                        return snapshot
        except TimeoutError as exc:
            raise HomeWizardCloudError(
                f"No humidity reading arrived within {timeout:.0f} seconds"
            ) from exc
        except aiohttp.ClientError as exc:
            raise HomeWizardCloudError(f"HomeWizard WebSocket failed: {exc}") from exc
        raise HomeWizardCloudError(
            f"No humidity reading arrived within {timeout:.0f} seconds"
        )

    async def follow(
        self,
        device_id: str,
        on_update: UpdateCallback | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Keep the meter subscription open until cancelled or stopped."""
        delay = self._reconnect_delay_min
        auth_refreshed = False
        while stop_event is None or not stop_event.is_set():
            self._subscription_established = False
            self._subscription_healthy = False
            try:
                await self._follow_once(device_id, on_update, stop_event)
                delay = self._reconnect_delay_min
                auth_refreshed = False
            except asyncio.CancelledError:
                raise
            except HomeWizardAuthError:
                if self._subscription_healthy:
                    # A session that delivered data gets one fresh sign-in.
                    auth_refreshed = False
                if auth_refreshed:
                    raise
                logger.warning("HomeWizard token rejected, signing in again")
                self._token = None
                auth_refreshed = True
            except (HomeWizardCloudError, aiohttp.ClientError, TimeoutError) as exc:
                if self._subscription_healthy:
                    auth_refreshed = False
                logger.warning("HomeWizard connection lost: {}", exc)
            delay, auth_refreshed, should_stop = await self._after_follow_attempt(
                delay, auth_refreshed, stop_event
            )
            if should_stop:
                return

    async def _after_follow_attempt(
        self,
        delay: float,
        auth_refreshed: bool,
        stop_event: asyncio.Event | None,
    ) -> tuple[float, bool, bool]:
        if self._subscription_established:
            # A session that subscribed and later dropped starts backoff over.
            delay = self._reconnect_delay_min
        if stop_event is not None and stop_event.is_set():
            return delay, auth_refreshed, True
        logger.info("Reconnecting to HomeWizard in {:.0f} seconds", delay)
        await self._sleep_or_stop(delay, stop_event)
        if not self._subscription_established:
            delay = min(delay * 2, self._reconnect_delay_max)
        return delay, auth_refreshed, False

    async def _follow_once(
        self,
        device_id: str,
        on_update: UpdateCallback | None,
        stop_event: asyncio.Event | None,
    ) -> None:
        session = self._session_or_raise()
        await self.ensure_token()
        deadline = time.monotonic() + REQUEST_TIMEOUT
        async with session.ws_connect(
            self._ws_url, heartbeat=self._heartbeat
        ) as socket:
            await self._hello(socket, deadline)
            await self._subscribe(socket, device_id)
            self._subscription_established = True
            logger.info("Subscribed to humidity meter {}", device_id)
            last_cloud_message = time.monotonic()
            while stop_event is None or not stop_event.is_set():
                if self._token_needs_refresh():
                    logger.info("HomeWizard token is due for refresh, reconnecting")
                    return
                now = time.monotonic()
                if now - last_cloud_message >= self._idle_timeout:
                    logger.info("Humidity socket quiet, subscribing again")
                    await self._subscribe(socket, device_id)
                    last_cloud_message = time.monotonic()
                    continue
                wait_until = min(
                    self._token_deadline,
                    last_cloud_message + self._idle_timeout,
                )
                try:
                    payload = await self._receive_before(socket, wait_until)
                except TimeoutError:
                    continue
                if payload is None:
                    continue
                last_cloud_message = time.monotonic()
                self._subscription_healthy = True
                snapshot = self.handle_message(device_id, payload)
                if snapshot is not None and on_update is not None:
                    on_update(snapshot)

    async def _subscribe(
        self, socket: aiohttp.ClientWebSocketResponse, device_id: str
    ) -> None:
        await socket.send_json(
            {
                "type": "subscribe_device",
                "device": device_id,
                "message_id": self._next_id(),
            }
        )

    async def _receive_before(
        self, socket: aiohttp.ClientWebSocketResponse, deadline: float
    ) -> dict[str, Any] | None:
        """Wait for one cloud payload without trusting a single long timeout.

        Heartbeat frames keep aiohttp receive timeouts from expiring, so each
        wait is capped by the poll interval and the caller rechecks the clock.
        """
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        timeout = min(self._poll_interval, remaining)
        return await self._receive_payload(socket, max(timeout, 0.05))

    async def _receive_payload(
        self, socket: aiohttp.ClientWebSocketResponse, timeout: float
    ) -> dict[str, Any] | None:
        message = await socket.receive(timeout=timeout)
        if message.type != aiohttp.WSMsgType.TEXT:
            if message.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.ERROR,
            ):
                raise HomeWizardCloudError("HomeWizard WebSocket closed")
            return None
        try:
            payload = message.json()
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("type") == "error":
            detail = str(payload.get("message") or "")
            if "uthenticat" in detail:
                self._token = None
                raise HomeWizardAuthError("HomeWizard WebSocket login was rejected")
            raise HomeWizardCloudError(f"HomeWizard WebSocket error: {detail}")
        if payload.get("type") == "response" and payload.get("status") in (401, 403):
            self._token = None
            raise HomeWizardAuthError("HomeWizard WebSocket subscription was rejected")
        return payload

    async def _hello(
        self, socket: aiohttp.ClientWebSocketResponse, deadline: float
    ) -> None:
        token = await self.ensure_token()
        await socket.send_json(
            {
                "type": "hello",
                "message_id": self._next_id(),
                "token": token,
                **HELLO_IDENTITY,
            }
        )
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            timeout = min(self._poll_interval, max(remaining, 0.05))
            try:
                message = await socket.receive(timeout=timeout)
            except TimeoutError:
                continue
            if message.type != aiohttp.WSMsgType.TEXT:
                raise HomeWizardCloudError("HomeWizard WebSocket hello failed")
            try:
                payload = message.json()
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("type") == "response" and payload.get("status") == 200:
                return
            if payload.get("type") in ("response", "error"):
                self._token = None
                raise HomeWizardAuthError("HomeWizard WebSocket login was rejected")
        raise HomeWizardCloudError("HomeWizard WebSocket hello timed out")

    async def _sleep_or_stop(
        self, delay: float, stop_event: asyncio.Event | None
    ) -> None:
        if stop_event is None:
            await asyncio.sleep(delay)
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except TimeoutError:
            return


async def probe_humidity(
    email: str,
    password: str,
    device_id: str | None,
    timeout: float = DEFAULT_SNAPSHOT_TIMEOUT,
) -> tuple[list[CloudDevice], CloudDevice, MeterSnapshot]:
    """Sign in, select a meter, and read one snapshot."""
    async with HomeWizardThmClient(email, password) as client:
        meters = await client.list_meters()
        selected = select_meter(meters, device_id)
        snapshot = await client.read_snapshot(selected.device_id, timeout=timeout)
        return meters, selected, snapshot


def format_humidity_report(
    meters: list[CloudDevice], selected: CloudDevice, snapshot: MeterSnapshot
) -> str:
    """Render the live humidity probe result."""
    lines = ["HomeWizard Temperature Humidity Meters:"]
    for meter in meters:
        marker = "*" if meter.device_id == selected.device_id else " "
        lines.append(
            f"{marker} {meter.device_id}  {meter.name}  location={meter.location_name}"
        )
    temperature = (
        "unknown"
        if snapshot.temperature_c is None
        else f"{snapshot.temperature_c:.1f} C"
    )
    humidity = (
        "unknown" if snapshot.humidity_pct is None else f"{snapshot.humidity_pct:.1f} %"
    )
    online = "unknown" if snapshot.online is None else str(snapshot.online).lower()
    lines.extend(
        [
            "",
            f"Selected meter: {selected.device_id}",
            f"Temperature: {temperature}",
            f"Humidity: {humidity}",
            f"Battery: {snapshot.battery or 'unknown'}",
            f"Online: {online}",
            f"Last update: {snapshot.received_at.isoformat()}",
        ]
    )
    return "\n".join(lines)


def main_probe(
    email: str,
    password: str,
    device_id: str | None,
    timeout: float = DEFAULT_SNAPSHOT_TIMEOUT,
) -> int:
    """Run the humidity probe and print the result."""
    try:
        meters, selected, snapshot = asyncio.run(
            probe_humidity(email, password, device_id, timeout=timeout)
        )
    except HomeWizardCloudError as exc:
        logger.error(str(exc))
        print(str(exc), file=sys.stderr)
        return 1
    print(format_humidity_report(meters, selected, snapshot))
    return 0
