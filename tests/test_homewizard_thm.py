"""Offline tests for the humidity probe and long-running cloud client."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import aiohttp
import pytest
from aiohttp import web

from humidity_plug_controller.homewizard_thm import (
    CloudDevice,
    HomeWizardAuthError,
    HomeWizardCloudError,
    HomeWizardThmClient,
    apply_patch,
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


def test_snapshot_drops_humidity_outside_range() -> None:
    snapshot = snapshot_from_message(
        "meter-1",
        {
            "state": {
                "active_temperature_ext_c": 20.0,
                "active_humidity_pct": 150,
            }
        },
    )
    assert snapshot is not None
    assert snapshot.temperature_c == 20.0
    assert snapshot.humidity_pct is None
    assert snapshot.humidity_invalid is True


def test_move_patch_requires_a_full_state() -> None:
    client = HomeWizardThmClient("user@example.com", "secret")
    client.handle_message(
        "meter-1",
        {
            "device": "meter-1",
            "online": True,
            "state": {
                "active_temperature_ext_c": 21.2,
                "active_humidity_pct": 58.0,
                "battery": "medium",
            },
        },
    )
    with pytest.raises(HomeWizardCloudError, match="resubscribing"):
        client.handle_message(
            "meter-1",
            {
                "type": "json_patch",
                "device": "meter-1",
                "patch": [
                    {
                        "op": "move",
                        "from": "/state/active_humidity_pct",
                        "path": "/state/other",
                    }
                ],
            },
        )


def test_online_only_patch_is_not_a_measurement_update() -> None:
    client = HomeWizardThmClient("user@example.com", "secret")
    first = client.handle_message(
        "meter-1",
        {
            "device": "meter-1",
            "online": True,
            "state": {
                "active_temperature_ext_c": 21.2,
                "active_humidity_pct": 58.0,
                "battery": "medium",
            },
        },
    )
    repeated = client.handle_message(
        "meter-1",
        {
            "type": "json_patch",
            "device": "meter-1",
            "patch": [{"op": "replace", "path": "/online", "value": False}],
        },
    )
    changed = client.handle_message(
        "meter-1",
        {
            "type": "json_patch",
            "device": "meter-1",
            "patch": [
                {"op": "replace", "path": "/state/active_humidity_pct", "value": 58.0}
            ],
        },
    )

    assert first is not None and first.measurement_update is True
    assert repeated is not None and repeated.measurement_update is False
    assert repeated.online is False
    assert changed is not None and changed.measurement_update is True


def test_remove_patch_clears_humidity_without_marking_it_invalid() -> None:
    client = HomeWizardThmClient("user@example.com", "secret")
    client.handle_message(
        "meter-1",
        {
            "device": "meter-1",
            "online": True,
            "state": {
                "active_temperature_ext_c": 21.2,
                "active_humidity_pct": 58.0,
                "battery": "medium",
            },
        },
    )
    removed = client.handle_message(
        "meter-1",
        {
            "type": "json_patch",
            "device": "meter-1",
            "patch": [{"op": "remove", "path": "/state/active_humidity_pct"}],
        },
    )
    assert removed is not None
    assert removed.humidity_pct is None
    assert removed.humidity_invalid is False
    assert removed.temperature_c == 21.2


def test_apply_patch_updates_humidity_and_online() -> None:
    message = {
        "device": "meter-1",
        "online": True,
        "state": {"active_humidity_pct": 58.0, "active_temperature_ext_c": 21.2},
    }
    apply_patch(
        message,
        [
            {"op": "replace", "path": "/state/active_humidity_pct", "value": 66.0},
            {"op": "replace", "path": "/online", "value": False},
            {"op": "remove", "path": "/state/active_temperature_ext_c"},
        ],
    )
    assert message["state"]["active_humidity_pct"] == 66.0
    assert message["online"] is False
    assert "active_temperature_ext_c" not in message["state"]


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
            [
                {
                    "name": "Home",
                    "devices": devices + [{"type": "other", "device_id": "other-1"}],
                }
            ]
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


def _client_for(base: str, session: aiohttp.ClientSession, **kwargs: object):
    return HomeWizardThmClient(
        "user@example.com",
        "secret",
        session=session,
        auth_url=f"{base}/auth",
        locations_url=f"{base}/locations",
        ws_url=f"{base.replace('http', 'ws')}/ws",
        reconnect_delay_min=kwargs.pop("reconnect_delay_min", 0.05),
        reconnect_delay_max=kwargs.pop("reconnect_delay_max", 0.05),
        **kwargs,  # type: ignore[arg-type]
    )


async def _serve(app: web.Application) -> tuple[web.AppRunner, str]:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


async def test_follow_applies_full_state_and_json_patch() -> None:
    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                await socket.send_json(
                    {
                        "type": "thermohygrometer",
                        "device": "meter-1",
                        "online": True,
                        "state": {
                            "active_temperature_ext_c": 21.2,
                            "active_humidity_pct": 58.0,
                            "battery": "medium",
                        },
                    }
                )
                await socket.send_json(
                    {
                        "type": "json_patch",
                        "device": "meter-1",
                        "patch": [
                            {
                                "op": "replace",
                                "path": "/state/active_humidity_pct",
                                "value": 66.5,
                            }
                        ],
                    }
                )
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    updates: list[float | None] = []
    stop = asyncio.Event()

    def on_update(snapshot) -> None:
        updates.append(snapshot.humidity_pct)
        if len(updates) >= 2:
            stop.set()

    try:
        async with _client_for(base, session) as client:
            await asyncio.wait_for(client.follow("meter-1", on_update, stop), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert updates == [58.0, 66.5]


async def test_follow_reconnects_after_socket_close() -> None:
    connections = {"count": 0}

    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        connections["count"] += 1
        current = connections["count"]
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                humidity = 55.0 if current == 1 else 70.0
                await socket.send_json(
                    {
                        "type": "thermohygrometer",
                        "device": "meter-1",
                        "online": current != 1,
                        "state": {
                            "active_temperature_ext_c": 20.0,
                            "active_humidity_pct": humidity,
                            "battery": "high",
                        },
                    }
                )
                if current == 1:
                    await socket.close()
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    updates: list[float | None] = []
    stop = asyncio.Event()

    def on_update(snapshot) -> None:
        updates.append(snapshot.humidity_pct)
        if len(updates) >= 2:
            stop.set()

    try:
        async with _client_for(base, session) as client:
            await asyncio.wait_for(client.follow("meter-1", on_update, stop), timeout=5)
            assert client.latest is not None
            assert client.latest.humidity_pct == 70.0
    finally:
        await session.close()
        await runner.cleanup()

    assert updates == [55.0, 70.0]
    assert connections["count"] >= 2


async def test_follow_refreshes_an_expiring_token() -> None:
    logins = {"count": 0}

    async def auth(request: web.Request) -> web.Response:
        logins["count"] += 1
        return web.json_response(
            {"access_token": f"token-{logins['count']}", "expires_in": 1}
        )

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                await socket.send_json(
                    {
                        "type": "thermohygrometer",
                        "device": "meter-1",
                        "online": True,
                        "state": {
                            "active_temperature_ext_c": 19.0,
                            "active_humidity_pct": 60.0,
                            "battery": "medium",
                        },
                    }
                )
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    updates = {"count": 0}

    def on_update(snapshot) -> None:
        updates["count"] += 1
        if logins["count"] >= 2 and updates["count"] >= 2:
            stop.set()

    try:
        async with _client_for(base, session, token_renew_margin=0.2) as client:
            await asyncio.wait_for(client.follow("meter-1", on_update, stop), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert logins["count"] >= 2


async def test_websocket_auth_rejection_is_an_auth_error() -> None:
    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 401})
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    try:
        async with _client_for(base, session) as client:
            with pytest.raises(HomeWizardAuthError, match="rejected"):
                await client.read_snapshot("meter-1", timeout=2)
    finally:
        await session.close()
        await runner.cleanup()


async def test_follow_resubscribes_after_a_quiet_socket() -> None:
    subscribes = {"count": 0}

    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                subscribes["count"] += 1
                if subscribes["count"] >= 2:
                    await socket.send_json(
                        {
                            "type": "thermohygrometer",
                            "device": "meter-1",
                            "online": False,
                            "state": {
                                "active_temperature_ext_c": 18.4,
                                "active_humidity_pct": 61.0,
                                "battery": "medium",
                            },
                        }
                    )
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    updates: list[float | None] = []

    def on_update(snapshot) -> None:
        updates.append(snapshot.humidity_pct)
        stop.set()

    try:
        async with _client_for(base, session, idle_timeout=0.15) as client:
            await asyncio.wait_for(client.follow("meter-1", on_update, stop), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert updates == [61.0]
    assert subscribes["count"] >= 2


async def test_follow_raises_when_subscribe_auth_stays_rejected() -> None:
    state = {"subs": 0, "logins": 0}

    async def auth(request: web.Request) -> web.Response:
        state["logins"] += 1
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                state["subs"] += 1
                if state["subs"] == 1:
                    await socket.send_json(
                        {
                            "type": "thermohygrometer",
                            "device": "meter-1",
                            "online": True,
                            "state": {
                                "active_temperature_ext_c": 20.0,
                                "active_humidity_pct": 60.0,
                                "battery": "high",
                            },
                        }
                    )
                await socket.send_json({"type": "response", "status": 401})
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    try:
        async with _client_for(base, session) as client:
            with pytest.raises(HomeWizardAuthError, match="rejected"):
                await asyncio.wait_for(client.follow("meter-1"), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert state["subs"] == 2
    assert state["logins"] == 2


async def test_follow_raises_when_login_stays_rejected() -> None:
    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"error": "no"}, status=401)

    app = web.Application()
    app.router.add_get("/auth", auth)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    try:
        async with _client_for(base, session) as client:
            with pytest.raises(HomeWizardAuthError, match="login rejected"):
                await asyncio.wait_for(client.follow("meter-1"), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()


async def _quiet_meter_server(
    *,
    expires_in: float = 3600,
    logins: dict[str, int] | None = None,
    subscribes: dict[str, int] | None = None,
    send_state_on_subscribe: int | None = 1,
) -> tuple[web.AppRunner, str]:
    async def auth(request: web.Request) -> web.Response:
        if logins is not None:
            logins["count"] += 1
            token = f"token-{logins['count']}"
        else:
            token = "test-token"
        return web.json_response({"access_token": token, "expires_in": expires_in})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                if subscribes is not None:
                    subscribes["count"] += 1
                    current = subscribes["count"]
                else:
                    current = 1
                if (
                    send_state_on_subscribe is None
                    or current >= send_state_on_subscribe
                ):
                    await socket.send_json(
                        {
                            "type": "thermohygrometer",
                            "device": "meter-1",
                            "online": True,
                            "state": {
                                "active_temperature_ext_c": 20.0,
                                "active_humidity_pct": 57.0,
                                "battery": "medium",
                            },
                        }
                    )
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    return await _serve(app)


async def test_follow_refreshes_token_while_heartbeats_continue() -> None:
    logins = {"count": 0}
    runner, base = await _quiet_meter_server(expires_in=2, logins=logins)
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    updates = {"count": 0}

    def on_update(snapshot) -> None:
        updates["count"] += 1

    try:
        async with _client_for(
            base,
            session,
            heartbeat=0.15,
            poll_interval=0.05,
            token_renew_margin=0.2,
            idle_timeout=30,
        ) as client:
            task = asyncio.create_task(client.follow("meter-1", on_update, stop))
            deadline = asyncio.get_running_loop().time() + 5
            while logins["count"] < 2 or updates["count"] < 2:
                if asyncio.get_running_loop().time() >= deadline:
                    stop.set()
                    await asyncio.wait_for(task, timeout=1)
                    break
                await asyncio.sleep(0.05)
            stop.set()
            await asyncio.wait_for(task, timeout=2)
    finally:
        await session.close()
        await runner.cleanup()

    assert logins["count"] >= 2
    assert updates["count"] >= 2


async def test_follow_resubscribes_while_heartbeats_continue() -> None:
    subscribes = {"count": 0}
    runner, base = await _quiet_meter_server(
        subscribes=subscribes, send_state_on_subscribe=2
    )
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    updates: list[float | None] = []

    def on_update(snapshot) -> None:
        updates.append(snapshot.humidity_pct)
        stop.set()

    try:
        async with _client_for(
            base,
            session,
            heartbeat=0.15,
            poll_interval=0.05,
            idle_timeout=0.6,
        ) as client:
            await asyncio.wait_for(client.follow("meter-1", on_update, stop), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert updates == [57.0]
    assert subscribes["count"] >= 2


async def test_follow_stops_while_heartbeats_continue() -> None:
    runner, base = await _quiet_meter_server()
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    got = asyncio.Event()

    def on_update(snapshot) -> None:
        got.set()

    try:
        async with _client_for(
            base, session, heartbeat=0.15, poll_interval=0.05, idle_timeout=30
        ) as client:
            task = asyncio.create_task(client.follow("meter-1", on_update, stop))
            await asyncio.wait_for(got.wait(), timeout=3)
            stop.set()
            await asyncio.wait_for(task, timeout=1)
    finally:
        await session.close()
        await runner.cleanup()


async def test_follow_resets_backoff_after_a_successful_subscription() -> None:
    connections = {"count": 0}

    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        connections["count"] += 1
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                await socket.send_json(
                    {
                        "type": "thermohygrometer",
                        "device": "meter-1",
                        "online": True,
                        "state": {
                            "active_temperature_ext_c": 20.0,
                            "active_humidity_pct": 50.0,
                            "battery": "high",
                        },
                    }
                )
                await socket.close()
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    delays: list[float] = []

    try:
        async with _client_for(
            base,
            session,
            reconnect_delay_min=0.05,
            reconnect_delay_max=1.0,
        ) as client:
            original_sleep = client._sleep_or_stop

            async def record_sleep(delay: float, stop_event: asyncio.Event | None):
                delays.append(delay)
                if len(delays) >= 3:
                    stop.set()
                await original_sleep(0, stop_event)

            client._sleep_or_stop = record_sleep  # type: ignore[method-assign]
            await asyncio.wait_for(client.follow("meter-1", stop_event=stop), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert delays == [0.05, 0.05, 0.05]
    assert connections["count"] >= 3


async def test_follow_retries_auth_after_a_later_disconnect() -> None:
    connections = {"count": 0}

    async def auth(request: web.Request) -> web.Response:
        return web.json_response({"access_token": "test-token", "expires_in": 3600})

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        connections["count"] += 1
        current = connections["count"]
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            if payload.get("type") == "hello":
                if current in (1, 3):
                    await socket.send_json({"type": "response", "status": 401})
                else:
                    await socket.send_json({"type": "response", "status": 200})
            elif payload.get("type") == "subscribe_device":
                await socket.send_json(
                    {
                        "type": "thermohygrometer",
                        "device": "meter-1",
                        "online": True,
                        "state": {
                            "active_temperature_ext_c": 20.0,
                            "active_humidity_pct": 52.0 + current,
                            "battery": "medium",
                        },
                    }
                )
                await socket.close()
        return socket

    app = web.Application()
    app.router.add_get("/auth", auth)
    app.router.add_get("/ws", websocket)
    runner, base = await _serve(app)
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    updates: list[float | None] = []

    def on_update(snapshot) -> None:
        updates.append(snapshot.humidity_pct)
        if len(updates) >= 2:
            stop.set()

    try:
        async with _client_for(base, session) as client:
            await asyncio.wait_for(client.follow("meter-1", on_update, stop), timeout=5)
    finally:
        await session.close()
        await runner.cleanup()

    assert updates == [54.0, 56.0]
    assert connections["count"] >= 4
