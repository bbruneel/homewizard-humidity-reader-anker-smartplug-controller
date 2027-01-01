# Project plan

A long-running Python service on a Raspberry Pi that:

1. Reads the **HomeWizard Temperature Humidity Meter**.
2. Switches an **Anker SOLIX Smart Plug Gen 2** from those readings.

This repository is only for that humidity-to-plug loop. The HomeWizard P1 meter reader and the EnergyID uploader belong in a separate project.

Operators should follow [README.md](README.md) for first run and [DEPLOYMENT.md](DEPLOYMENT.md) for the Pi install. This file is the design history.

## Goal

Keep a dehumidifier, fan, heater, or other plug load under local control from indoor temperature and humidity, without Home Assistant.

The humidity meter has no official local API, so readings come from the **unofficial HomeWizard cloud**. Plug control stays **local Modbus TCP** on the LAN. The process must stay running: humidity arrives by cloud push, and the plug must be switched when a new value arrives.

## Constraints that shape the design

| Fact | Consequence |
| --- | --- |
| The Temperature Humidity Meter (`HWE-TMP`) is battery powered and has no local API. Official docs list API v1 as not planned and API v2 as “exploring alternatives”. | There is no P1-style `/api/measurement` call and no bearer-token flow for this meter. |
| The meter measures every 5 minutes and uploads about once an hour. It uploads sooner if temperature changes by 1 °C or humidity by about 5 percentage points. | This is **slow automation**. It cannot drive a second-by-second bathroom fan. |
| Between uploads the cloud may report the meter as offline. Last known values remain valid. | Keep last temperature/humidity in memory. Treat `online: false` as normal. |
| After charging or a firmware update the meter pauses measurements for up to half an hour, and temperature can read high during cooldown. | Ignore or freeze control while readings are clearly invalid or stale. |
| The unofficial cloud can change without notice. | Isolate cloud code in one client. Do not make Home Assistant a runtime dependency. |
| The plug needs Modbus TCP enabled in the Anker app, firmware that supports it, and LAN access on port 502. | Control does not need Anker cloud login. |
| Anker devices often accept only one Modbus client at a time. | Do not share the plug with Home Assistant or another poller while this service is running. |
| The plug client in the sibling Solarbank project can **read** registers only. | This project must add a **write** path for the power switch. |

## Recommended sources

None of the existing community projects is a ready-made Python library for this meter. Build a small package in this repo, using these references:

| Source | Use it for | Do not |
| --- | --- | --- |
| [antecransberg/homewizard-thm-cloud](https://github.com/antecransberg/homewizard-thm-cloud) | Device-specific cloud client: login, meter discovery, WebSocket subscribe, temperature/humidity field names. Closest Python example. | Import it as a dependency. It is a Home Assistant integration, version `0.1.0`, with **no license file**. Reimplement the behaviour. |
| [MauroDruwel/homewizard-cloud](https://github.com/MauroDruwel/homewizard-cloud) | Library shape: MIT, Python 3.11+, reconnect, token refresh, tests. | Expect it to read this meter. It currently streams **P1 meters only**. |
| [jtebbens/com.homewizard](https://github.com/jtebbens/com.homewizard) | Behaviour notes: hourly batches, last known values, field names, battery as text such as `medium`. | Copy Homey source. That project is **GPL-3**. |
| [anker-charging/ha-anker-solix-official](https://github.com/anker-charging/ha-anker-solix-official) | Official Smart Plug Gen 2 register map and switch semantics. MIT. | Depend on Home Assistant. |
| [Anker-Solarbank-Max-EnergyID.eu](https://github.com/bbruneel/Anker-Solarbank-Max-EnergyID.eu) | Local `pymodbus` client, YAML register maps, `src/` layout, `uv`, `loguru`, `.env`, deploy style. | Copy EnergyID upload, SQLite webhook queue, or one-shot cron. |

Skip [thomluther/anker-solix-api](https://github.com/thomluther/anker-solix-api) for Gen 2 plug control. That library is unofficial cloud/MQTT and is aimed more at the older plug.

The official Home Assistant [HomeWizard integration](https://www.home-assistant.io/integrations/homewizard/) still does **not** support the Temperature Humidity Meter.

## Architecture

```
HomeWizard Temperature Humidity Meter
        |  Wi-Fi / unofficial cloud
        v
homewizard_thm.py     login, list thermohygrometer devices, keep WebSocket open
        |
        v
controller.py         hysteresis, stale-data rules, min on/off times
        |
        v
anker_plug.py         local Modbus TCP read status / write power switch
        |
        v
Anker SOLIX Smart Plug Gen 2
```

Proposed layout, matching the sibling Pi apps:

```
PLAN.md
AGENTS.md
README.md
env.example
pyproject.toml
.python-version
scripts/
  test_humidity.py          live cloud probe, no plug writes
  test_plug.py              live Modbus probe and optional switch write
  deploy.sh
src/humidity_plug_controller/
  __main__.py               python -m humidity_plug_controller
  config.py                 required env helper
  homewizard_thm.py         unofficial cloud client
  anker_plug.py             Smart Plug Gen 2 Modbus client + writes
  controller.py             humidity policy
  logging_config.py         loguru, secret masking
  devices/smart_plug_gen2.yaml  static Smart Plug Gen 2 register map
tests/
```

CLI: `humidity-plug-controller`.

Co-install on the same Pi as the EnergyID apps by using unique paths:

- Install dir: `/var/lib/humidity-plug-controller`
- Log file: `/var/log/humidity-plug-controller/humidity-plug-controller.log`
- systemd: `humidity-plug-controller.service` as a **long-running** unit, not a timer

Python **3.11+**, package manager **uv**, same as the sibling projects.

## Humidity reader

The meter works on 2.4 GHz Wi-Fi and does **not** need a P1 meter, hub, or bridge. Readings are available in the HomeWizard app. This service reads the same account through the unofficial cloud.

Client flow:

1. Sign in with the HomeWizard app email and password. Store them in `.env`, never in git or logs.
2. List locations and keep devices whose cloud type is `thermohygrometer`.
3. Open the cloud WebSocket, subscribe to the selected meter, and apply full state messages plus JSON patches.
4. Refresh the access token before it expires. Reconnect with backoff when the socket drops.
5. A quiet socket is normal. The meter can stay silent for about an hour.

State fields to keep:

| Field | Meaning |
| --- | --- |
| `active_temperature_ext_c` | Temperature in °C |
| `active_humidity_pct` | Relative humidity in % |
| `battery` | Text level such as `medium`, not a percentage |
| `online` | May be false between hourly uploads |

If more than one meter is on the account, select it with `HOMEWIZARD_DEVICE_ID`. If none is configured and exactly one meter exists, use that meter. If several exist and none is selected, fail at startup with the device list.

Mark readings **stale** if no update has arrived for a configurable window. Default: **3 hours**, so one missed hourly upload does not immediately disable control, while a dead meter or broken cloud still stops automation.

When HomeWizard later ships a local API for this meter, replace only `homewizard_thm.py`. The controller and plug client stay the same.

## Plug controller

Enable Modbus on the plug:

1. Open the Anker app, select the Smart Plug Gen 2.
2. Open device settings, then third-party / Three-Party Control Settings.
3. Enable **Modbus TCP** and note the IP address.
4. Confirm firmware supports local Modbus. Current official HA docs list Smart Plug Gen 2 from firmware **0.0.8.4**.

Local facts from the official Anker Home Assistant integration YAML for this plug:

| Item | Value |
| --- | --- |
| Protocol | Modbus TCP, port **502**, unit/device id **1** |
| Product name | Smart Plug Gen 2 (`QNA` product code) |
| Model string register | `32768` (`device_model`) |
| Switch status, read-only | register `30029`, `1` = on/connected, `0` = off |
| Power switch, write | register `30047`, `1` = on, `0` = off |
| Live power | `30030`, W, gain 10 |
| Voltage / current / energy | `30031` / `30032` / `30033` |
| Device temperature | `30037` when firmware supports it |
| Status batch read | `30000-30037` and `32768-32772` |

Status is read from `30029`. Commands are written to `30047`. After a write, read `30029` again to confirm the new state. Verify function codes against the live plug during the first probe: the sibling Solarbank client treats unspecified YAML ranges as input registers, and this plug map must be confirmed the same way Solarbank registers were confirmed.

The existing Solarbank `modbus_client.py` is the right local pattern for connect, batch read, decode, and gain. Copy that style, then add `write_register` for the switch. Do not send Solarbank operating-mode or battery commands to the plug.

`scripts/test_plug.py` should:

- connect and print model, firmware, switch status, and live power
- optionally write on/off only when `--write` is passed, then print previous and new switch, power, voltage, current, energy, and temperature
- never run writes from unit tests

## Control policy

Default policy is **dehumidifier / high-humidity**:

- Turn the plug **on** when humidity is **>= 65%**.
- Turn the plug **off** when humidity is **<= 55%**.
- Between those values, keep the current state.

This matches HomeWizard’s own indoor-climate defaults, which notify when humidity rises above 70% or drops below 30%, but uses a tighter band so a dehumidifier or fan can actually regulate. All thresholds are env-configurable.

Also support `CONTROL_MODE=low_humidity` for a humidifier: invert the on/off comparison.

Guards:

- **Stale or missing humidity:** do not switch on a guess. Apply `STALE_ACTION`, default `off` for dehumidifier mode and configurable to `hold`.
- **Minimum on time / minimum off time:** default 15 minutes, so the plug does not chatter if humidity sits on a threshold.
- **Manual override:** if the plug state changes outside this service, log it and wait until the next humidity update before forcing a new command, unless `FORCE_CONTROL=true`.
- **Temperature:** log it and use it for diagnostics. Do not make it part of the first control loop unless a later change asks for temperature thresholds.
- **Charging / cooldown:** if temperature jumps in a way that matches post-charge warmup, log a warning. Humidity control can continue; temperature-based rules should wait until later.

The controller only acts when a **new humidity value** arrives, plus a periodic stale check. It does not poll the humidity meter every few seconds.

## Configuration

`env.example` should include at least:

```bash
HOMEWIZARD_EMAIL=
HOMEWIZARD_PASSWORD=
HOMEWIZARD_DEVICE_ID=

ANKER_PLUG_HOST=192.168.1.50
ANKER_PLUG_PORT=502
ANKER_PLUG_DEVICE_ID=1

CONTROL_MODE=high_humidity
HUMIDITY_ON_PCT=65
HUMIDITY_OFF_PCT=55
MIN_ON_SECONDS=900
MIN_OFF_SECONDS=900
STALE_AFTER_SECONDS=10800
STALE_ACTION=off
FORCE_CONTROL=false

HUMIDITY_PLUG_CONSOLE_LOGGING=false
```

Never commit `.env`, passwords, tokens, live IPs from a real home, or serial numbers.

## Implementation phases

### 1. Project skeleton

- `pyproject.toml`, `.python-version` (`3.11`), `env.example`, package under `src/`
- `loguru` logging with password/token masking
- README that points here
- Offline unit-test harness

Status: implemented. Configuration loading, secret-safe logging, and offline tests are in the repository. Phases 2 through 5 build on this skeleton.

### 2. Live probes

- `scripts/test_humidity.py`: sign in, list meters, print temperature, humidity, battery, last update
- `scripts/test_plug.py`: connect over Modbus, print identity and switch status
- Confirm the chosen meter and plug on the actual LAN before writing control logic

Status: implemented. The cloud does not publish a separate last-update field, so the humidity probe prints the time it received the snapshot. The plug probe reads first and writes only with `--write`. Both live probes were confirmed on the Pi before this client work started.

### 3. Humidity client

- Reimplement the unofficial cloud login, device list, WebSocket subscribe, patch handling, token refresh, and reconnect
- Tests with recorded/fake messages: full state, JSON patch, auth failure, reconnect
- No real HomeWizard account in unit tests

Status: implemented. `homewizard_thm.py` keeps the WebSocket open, applies full state messages and JSON patches, refreshes the access token, and reconnects with backoff. Heartbeat frames keep the socket alive and do not count as meter updates, so a quiet socket still refreshes the token and resubscribes from elapsed time. Backoff resets after a successful subscription. Offline tests cover full state, JSON patch, auth failure, reconnect, token refresh, and idle resubscribe, including while heartbeats continue.

### 4. Plug client

- YAML map copied from the official Smart Plug Gen 2 register file, stored as `devices/smart_plug_gen2.yaml`
- Read status and write on/off
- Decode tests with fixture registers
- Live write test only through the probe script

Status: implemented. The map lives at `src/humidity_plug_controller/devices/smart_plug_gen2.yaml` and is a static translation table, not a store of live plug state. The client reads the official batch ranges as input registers first. If a batch read fails or returns an unusable block, it retries the mapped quantities individually, then tries holding registers. A usable reading needs a model, firmware, and line voltage, so a blank status block is not accepted as switch off. A manual live write stays on the probe `--write` path. The controller uses the same client for automatic writes. A write probe rereads the plug and prints previous and new switch, power, voltage, current, energy, and temperature. Decode tests use fixture registers. The serial-number field is in the map and is not printed or kept.

### 5. Controller and daemon

- Hysteresis, stale handling, min on/off times, confirm-after-write
- `python -m humidity_plug_controller` stays running
- systemd unit for the Pi
- Tests for policy decisions with fake humidity samples; no live devices

Status: implemented. `controller.py` applies the humidity band, minimum on and off times, stale handling, and manual-override wait. A stale off can turn the plug off before the minimum on time. The stale check keeps running while cloud discovery is failing. A decision that fails because the plug cannot be read or a write is not confirmed is retried on that timer. An online-only cloud patch, or a repeated state with the same humidity, temperature, and battery, does not count as a new humidity reading. The daemon stays running, retries a failed plug start or cloud discovery, confirms writes through the plug client, and stops on SIGINT or SIGTERM. The systemd unit is `systemd/humidity-plug-controller.service`. Policy tests use fake humidity samples and a fake plug.

### 6. Docs and deploy

- README: pairing reminder, Modbus enable steps, env vars, probe commands, systemd
- `DEPLOYMENT.md` with install paths that do not clash with `energyid-monitor` or `energyid-solarbank-monitor`
- Note the unofficial cloud risk and the later local-API swap

Status: implemented. The README covers pairing, Modbus enable, env vars, probes, and systemd. `DEPLOYMENT.md` and `scripts/deploy.sh` install to `/var/lib/humidity-plug-controller` with log directory `/var/log/humidity-plug-controller` and unit `humidity-plug-controller.service`. Those paths stay separate from `energyid-monitor` and `energyid-solarbank-monitor`. The service runs as `humidity-plug` and is not started by the deploy script. A manual reinstall keeps an existing service user and `.env`. Manual `uv` commands use the binary found in the login shell, because root often cannot see a user install of `uv`. The install virtual environment uses the system `python3`, because a root `uv venv` links to an interpreter under `/root` that `humidity-plug` cannot execute. With console logging left off, controller lines are in the log file; the journal shows unit lifecycle and process errors. The unofficial cloud risk and the later swap of `homewizard_thm.py` are documented.

## Out of scope

- HomeWizard P1 meter reading, gas, water, or electricity
- EnergyID uploads
- Home Assistant as a dependency
- Anker cloud / MQTT plug control
- Copying GPL Homey sources or unlicensed Home Assistant integration files into this repo
- Fast, second-level humidity automation
- Controlling more than one plug in the first version, unless a second plug is required later

## Risks

- HomeWizard can change or block the unofficial cloud. The humidity path then stops until the client is updated.
- The cloud path needs internet and the HomeWizard account password.
- Update delay can be about an hour, unless humidity or temperature jumps enough to force an earlier upload.
- A wrong fail-safe can leave a dehumidifier or heater running. Default stale action is therefore **off**, and the attached load must be confirmed before enabling writes on the Pi.
- Concurrent Modbus clients can make the plug refuse connections.

## First live checks on the Pi

After the probes exist:

```bash
# Humidity only
uv run python scripts/test_humidity.py

# Plug status only
uv run python scripts/test_plug.py
```

If the humidity probe prints current temperature and humidity, and the plug probe prints switch status, the two device paths are ready for the controller. Until those probes work, do not enable automatic writes.
