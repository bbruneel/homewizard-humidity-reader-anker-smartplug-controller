"""Unofficial HomeWizard cloud access for the Temperature Humidity Meter.

Phase 2 uses this for a one-shot live probe: sign in, list meters, and read
one state snapshot. The long-running WebSocket client belongs to phase 3.
"""

from __future__ import annotations

import asyncio
import sys
import time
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
        return float(value)
    except (TypeError, ValueError):
        return None


def snapshot_from_message(
    device_id: str, message: dict[str, Any], received_at: datetime | None = None
) -> MeterSnapshot | None:
    """Build a snapshot from a full cloud device message."""
    state = message.get("state")
    if not isinstance(state, dict):
        return None
    temperature = _as_float(state.get(KEY_TEMPERATURE))
    humidity = _as_float(state.get(KEY_HUMIDITY))
    if temperature is None and humidity is None:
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
    )


class HomeWizardThmClient:
    """Minimal cloud client for the phase-2 humidity probe."""

    def __init__(
        self,
        email: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
        *,
        auth_url: str = AUTH_URL,
        locations_url: str = LOCATIONS_URL,
        ws_url: str = MAIN_WS_URL,
    ) -> None:
        self._email = email
        self._password = password
        self._session = session
        self._owns_session = session is None
        self._auth_url = auth_url
        self._locations_url = locations_url
        self._ws_url = ws_url
        self._token: str | None = None
        self._message_id = 0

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
        self._token = str(token)
        logger.info("HomeWizard cloud login succeeded")

    async def list_meters(self) -> list[CloudDevice]:
        """Return Temperature Humidity Meters from every location."""
        if not self._token:
            await self.authenticate()
        session = self._session_or_raise()
        try:
            async with session.get(
                self._locations_url,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                if response.status in (401, 403):
                    raise HomeWizardAuthError(
                        f"HomeWizard locations rejected (HTTP {response.status})"
                    )
                if response.status != 200:
                    raise HomeWizardCloudError(
                        f"HomeWizard locations failed (HTTP {response.status})"
                    )
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise HomeWizardCloudError(
                f"HomeWizard locations request failed: {exc}"
            ) from exc

        if not isinstance(payload, list):
            raise HomeWizardCloudError("Unexpected HomeWizard locations response")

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

    async def read_snapshot(
        self, device_id: str, timeout: float = DEFAULT_SNAPSHOT_TIMEOUT
    ) -> MeterSnapshot:
        """Subscribe once and return the first usable meter snapshot."""
        if not self._token:
            await self.authenticate()
        session = self._session_or_raise()
        deadline = time.monotonic() + timeout
        try:
            async with session.ws_connect(self._ws_url, heartbeat=30) as socket:
                await self._hello(socket, deadline)
                await socket.send_json(
                    {
                        "type": "subscribe_device",
                        "device": device_id,
                        "message_id": self._next_id(),
                    }
                )
                while time.monotonic() < deadline:
                    remaining = max(deadline - time.monotonic(), 0.1)
                    message = await socket.receive(timeout=remaining)
                    if message.type != aiohttp.WSMsgType.TEXT:
                        if message.type in (
                            aiohttp.WSMsgType.CLOSE,
                            aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.ERROR,
                        ):
                            raise HomeWizardCloudError(
                                "HomeWizard WebSocket closed before a reading arrived"
                            )
                        continue
                    try:
                        payload = message.json()
                    except ValueError:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if payload.get("type") == "error":
                        raise HomeWizardCloudError(
                            f"HomeWizard WebSocket error: {payload.get('message')}"
                        )
                    if payload.get("type") in ("response", "json_patch"):
                        continue
                    if payload.get("device") != device_id:
                        continue
                    snapshot = snapshot_from_message(device_id, payload)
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

    async def _hello(
        self, socket: aiohttp.ClientWebSocketResponse, deadline: float
    ) -> None:
        await socket.send_json(
            {
                "type": "hello",
                "message_id": self._next_id(),
                "token": self._token,
                **HELLO_IDENTITY,
            }
        )
        while time.monotonic() < deadline:
            remaining = max(deadline - time.monotonic(), 0.1)
            message = await socket.receive(timeout=remaining)
            if message.type != aiohttp.WSMsgType.TEXT:
                raise HomeWizardCloudError("HomeWizard WebSocket hello failed")
            payload = message.json()
            if not isinstance(payload, dict):
                continue
            if payload.get("type") == "response" and payload.get("status") == 200:
                return
            if payload.get("type") in ("response", "error"):
                raise HomeWizardAuthError("HomeWizard WebSocket login was rejected")
        raise HomeWizardCloudError("HomeWizard WebSocket hello timed out")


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
