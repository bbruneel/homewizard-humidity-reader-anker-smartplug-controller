# HomeWizard humidity reader and Anker smart plug controller

A Raspberry Pi Python service that reads a **HomeWizard Temperature Humidity Meter** and switches an **Anker SOLIX Smart Plug Gen 2** from those readings.

This repository is only for that humidity-to-plug loop. The HomeWizard P1 meter reader and EnergyID uploader are separate projects.

The implementation plan is in [PLAN.md](PLAN.md). Agent notes for later coding work are in [AGENTS.md](AGENTS.md).

## What this will do

- Sign in to the unofficial HomeWizard cloud, because this humidity meter has no official local API.
- Keep the latest temperature and humidity from the meter.
- Switch the Anker plug over local Modbus TCP when humidity crosses configured thresholds.

Humidity updates are slow: the meter measures every 5 minutes and usually uploads about once an hour, or sooner if temperature changes by 1 °C or humidity by about 5 percentage points. This is hourly-scale automation, not a live fan controller.

## Current status

Phase 1 through phase 5 are in place. The humidity client can log in, stay subscribed, apply cloud updates, refresh its token, and reconnect. The plug client loads the Smart Plug Gen 2 register map, reads status, and can write on or off. `python -m humidity_plug_controller` keeps the control loop running. A systemd unit is in `systemd/humidity-plug-controller.service`. Install and deploy steps stay in the later docs phase from [PLAN.md](PLAN.md).

The probes can still be run from this repository. Starting the controller enables automatic plug writes, so confirm the attached load first. Default stale action is off. The YAML file is a static register map, not a store of live plug readings.

## Setup

Python **3.11+**. Package manager: **uv**.

```bash
cp env.example .env
# fill in HOMEWIZARD_EMAIL and HOMEWIZARD_PASSWORD
uv sync --extra dev
uv run pytest
```

Check that configuration loads without starting later device phases:

```bash
HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller --check-config
```

Live probes, after Modbus TCP is enabled on the plug. The humidity probe needs the HomeWizard account in `.env`. The plug probe needs only the plug address:

```bash
uv run python scripts/test_humidity.py
uv run python scripts/test_plug.py
```

`scripts/test_humidity.py` signs in, lists Temperature Humidity Meters, and prints temperature, humidity, battery, and the time this probe received the cloud state. The cloud does not publish a separate last-update field. The humidity probe does not switch the plug.

The same cloud client can keep the subscription open. It stores the latest full meter state, applies later JSON patches, renews the access token before it expires, and reconnects if the socket drops. Silence for about an hour is normal. Heartbeat traffic keeps that socket alive and is not treated as a meter update, so the client still refreshes the token and resubscribes while the meter is quiet.

The controller turns the plug on at or above `HUMIDITY_ON_PCT` and off at or below `HUMIDITY_OFF_PCT`. Between those values it keeps the current state. `CONTROL_MODE=low_humidity` inverts that comparison. It acts when a new humidity reading arrives, and it checks for stale readings on a timer even while the cloud login or meter discovery is failing. A cloud patch that only changes `online`, or a repeated state with the same humidity, temperature, and battery, is not treated as a new reading. A stale or missing humidity reading uses `STALE_ACTION`, default `off`. If the plug cannot be read or a write is not confirmed, the controller retries that decision on the stale-check timer. Minimum on and off times default to 15 minutes. If the plug changes outside this service, the controller logs that and waits for the next humidity update before forcing a command, unless `FORCE_CONTROL=true`. Temperature is logged and is not part of the first control loop.

```bash
HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller
```

`scripts/test_plug.py` connects over Modbus, loads `devices/smart_plug_gen2.yaml`, and prints model, firmware, switch status, live power, voltage, current, energy, temperature when the firmware supports it, and the register type that answered. It tries input registers first, then holding registers, because the official plug map leaves those ranges unspecified and the Anker integration parser treats unspecified ranges as input registers. A batch read is tried first. If that request fails, or the response cannot be used, the client reads the mapped quantities one by one before trying the other register type. A usable reading needs a model, firmware, and line voltage. An empty model or a blank status block is rejected, because a zero-filled status range can otherwise look like switch off at `0.0 V`. The serial-number register stays in the map, and the client does not print or keep that value. A switch write happens only with `--write on` or `--write off`. The probe then rereads register `30029` and reads the plug again. A write run prints previous and new values for the switch, power, voltage, current, energy, and temperature, so the report shows the state before the command and the state after it. A read-only run prints the current values once. Unit tests decode fixture registers and never write a live plug.

Copy values from `env.example`. Never commit `.env`, passwords, tokens, live home IPs, or serial numbers.
