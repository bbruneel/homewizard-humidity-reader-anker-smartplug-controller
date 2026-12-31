"""Offline tests for the phase-2 humidity probe client."""

from __future__ import annotations

from datetime import datetime, timezone

import aiohttp
import pytest
from aiohttp import web

from humidity_plug_controller.homewizard_thm import (
    CloudDevice,
    HomeWizardAuthError,
    HomeWizardCloudError,
    HomeWizardThmClient,
    format_humidity_report,
    select_meter,
    snapshot_from_message,
)

METER = CloudDevice("meter-1", "Hall", "Home")
OTHER = CloudDevice("meter-2", "Attic", "Home")


def test_select_meter_uses_configured_id() -> None:
    assert select_meter([METER, OTHER], "meter-2") == OTHER


def test_select_meter_uses_the_only_meter() -> None:
    assert select_meter([METER], None) == METER


def test_select_meter_fails_when_several_exist() -> None:
    with pytest.raises(HomeWizardCloudError, match="HOMEWIZARD_DEVICE_ID"):
        select_meter([METER, OTHER], None)


def test_select_meter_fails_when_none_exist() -> None:
    with pytest.raises(HomeWizardCloudError, match="No Temperature Humidity Meter"):
        select_meter([], None)


def test_snapshot_reads_cloud_fields() -> None:
    received = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    snapshot = snapshot_from_message(
        "meter-1",
        {
            "device": "meter-1",
            "online": False,
            "state": {
                "active_temperature_ext_c": 19.5,
                "active_humidity_pct": 61,
                "battery": "medium",
            },
        },
        received_at=received,
    )
    assert snapshot is not None
    assert snapshot.temperature_c == 19.5
    assert snapshot.humidity_pct == 61.0
    assert snapshot.battery == "medium"
    assert snapshot.online is False
    assert snapshot.received_at == received


def test_snapshot_ignores_messages_without_readings() -> None:
    assert snapshot_from_message("meter-1", {"device": "meter-1", "state": {}}) is None


def test_format_humidity_report_omits_credentials() -> None:
    received = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    snapshot = snapshot_from_message(
        "meter-1",
        {
            "online": True,
            "state": {
                "active_temperature_ext_c": 20.0,
                "active_humidity_pct": 55.0,
                "battery": "high",
            },
        },
        received_at=received,
    )
    assert snapshot is not None
    report = format_humidity_report([METER], METER, snapshot)
    assert "Temperature: 20.0 C" in report
    assert "Humidity: 55.0 %" in report
    assert "Battery: high" in report
    assert "Last update: 2026-12-30T12:00:00+00:00" in report
    assert "password" not in report.lower()
    assert "token" not in report.lower()


async def _start_cloud(
    *,
    login_status: int = 200,
    meters: list[dict[str, str]] | None = None,
) -> tuple[web.AppRunner, str]:
    devices = meters or [
        {"device_id": "meter-1", "name": "Hall", "type": "thermohygrometer"}
    ]

    async def auth(request: web.Request) -> web.Response:
        header = request.headers.get("Authorization", "")
        if login_status != 200 or not header.startswith("Basic "):
            return web.json_response({"error": "no"}, status=login_status or 401)
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def locations(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != "Bearer test-token":
            return web.json_response({"error": "no"}, status=401)
        return web.json_response(
            [{"name": "Home", "devices": devices + [{"type": "p1", "device_id": "p1"}]}]
        )

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                assert payload.get("token") == "test-token"
                assert payload.get("source") == "nl.homewizard.android.energy"
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                await socket.send_json(
                    {
                        "type": "thermohygrometer",
                        "device": payload["device"],
                        "online": True,
                        "state": {
                            "active_temperature_ext_c": 21.2,
                            "active_humidity_pct": 58.0,
                            "battery": "medium",
                        },
                    }
                )
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/locations", locations)
    app.router.add_get("/ws", websocket)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


@pytest.fixture
async def cloud_server() -> aiohttp.ClientSession:
    runner, base = await _start_cloud()
    session = aiohttp.ClientSession()
    session.base = base  # type: ignore[attr-defined]
    try:
        yield session
    finally:
        await session.close()
        await runner.cleanup()


async def test_probe_client_reads_one_snapshot(
    cloud_server: aiohttp.ClientSession,
) -> None:
    base = cloud_server.base  # type: ignore[attr-defined]
    async with HomeWizardThmClient(
        "user@example.com",
        "secret",
        session=cloud_server,
        auth_url=f"{base}/auth",
        locations_url=f"{base}/locations",
        ws_url=f"{base.replace('http', 'ws')}/ws",
    ) as client:
        meters = await client.list_meters()
        assert [meter.device_id for meter in meters] == ["meter-1"]
        snapshot = await client.read_snapshot("meter-1", timeout=5)
    assert snapshot.temperature_c == 21.2
    assert snapshot.humidity_pct == 58.0
    assert snapshot.battery == "medium"
    assert snapshot.online is True


async def test_login_rejection_is_an_auth_error() -> None:
    runner, base = await _start_cloud(login_status=401)
    session = aiohttp.ClientSession()
    try:
        async with HomeWizardThmClient(
            "user@example.com",
            "wrong",
            session=session,
            auth_url=f"{base}/auth",
            locations_url=f"{base}/locations",
            ws_url=f"{base.replace('http', 'ws')}/ws",
        ) as client:
            with pytest.raises(HomeWizardAuthError, match="login rejected"):
                await client.authenticate()
    finally:
        await session.close()
        await runner.cleanup()
