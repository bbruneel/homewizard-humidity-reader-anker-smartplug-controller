# AGENTS.md

Guidance for coding agents working in this repository.

## What this project is

A long-running Python service that:

1. Reads a **HomeWizard Temperature Humidity Meter** through the **unofficial HomeWizard cloud**.
2. Switches an **Anker SOLIX Smart Plug Gen 2** over **local Modbus TCP** from those humidity readings.

Follow [PLAN.md](PLAN.md). This is **not** the P1 meter reader and **not** an EnergyID uploader.

Sibling projects for layout, logging, and Pi deploy style:

- [APsystems-EZ1-energyid.eu](https://github.com/bbruneel/APsystems-EZ1-energyid.eu)
- [Anker-Solarbank-Max-EnergyID.eu](https://github.com/bbruneel/Anker-Solarbank-Max-EnergyID.eu)

Those siblings are one-shot EnergyID jobs. **This process must stay running.** Humidity arrives by cloud push.

## Co-installation defaults (avoid clashes)

Use humidity-plug-specific names so this can run beside the EnergyID apps on one Linux host:

- CLI command: `humidity-plug-controller`
- Install dir: `/var/lib/humidity-plug-controller`
- Log file: `/var/log/humidity-plug-controller/humidity-plug-controller.log`
- systemd: `humidity-plug-controller.service` (long-running, no timer)
- Service user: `humidity-plug`
- Deploy guide: [DEPLOYMENT.md](DEPLOYMENT.md)
- With `HUMIDITY_PLUG_CONSOLE_LOGGING=false`, read controller logs from the log file. The journal does not contain those lines.
- Create the install venv from the system `python3`. Do not let a root `uv venv` link to `/root/.local/share/uv/python`.
- Install the venv from `uv.lock` with `uv sync --frozen --no-dev` when `uv` is available.
- `ANKER_PLUG_HOST` is required. Reject the `env.example` placeholders for email, password, and `your_plug_host_here`.

Never reuse `energyid-monitor` or `energyid-solarbank-monitor` paths, CLI names, or units.

## Do not add

- Home Assistant as a dependency
- P1 meter, gas, water, electricity, or EnergyID code
- Anker cloud / MQTT plug control
- Copied GPL Homey sources or unlicensed Home Assistant integration files
- Secrets, `.env`, passwords, tokens, live home IPs, or serial numbers in git
- Automatic plug writes from unit tests

## Architecture

```
scripts/test_humidity.py         live cloud probe
scripts/test_plug.py             live Modbus probe; writes only with --write
scripts/deploy.sh                Linux install; does not start the service
src/humidity_plug_controller/
  __main__.py                    python -m humidity_plug_controller
  config.py
  homewizard_thm.py              unofficial cloud client, patches, refresh, reconnect
  anker_plug.py                  Smart Plug Gen 2 Modbus client + switch writes
  controller.py                  hysteresis / stale / min runtime policy
  logging_config.py
  devices/smart_plug_gen2.yaml   static register map, not live plug state
```

## Humidity facts

- Device: HomeWizard Temperature Humidity Meter (`HWE-TMP`), cloud type `thermohygrometer`
- No official local API. Battery powered. Independent of the P1 meter.
- Measures every 5 minutes; uploads about hourly, or immediately on ~1 °C or ~5 percentage-point humidity change
- Fields: `active_temperature_ext_c`, `active_humidity_pct`, `battery` (text level)
- `online: false` between uploads is normal; keep last values
- The cloud socket uses a heartbeat. aiohttp restarts `receive()` timeouts when a ping or pong arrives, so a quiet meter must not be detected with one long receive timeout. Token refresh, idle resubscribe, and stop checks use elapsed time. Heartbeat frames are not meter updates
- After a subscription succeeds, reconnect backoff starts over. A later auth rejection gets a fresh sign-in attempt
- References: [antecransberg/homewizard-thm-cloud](https://github.com/antecransberg/homewizard-thm-cloud) for device behaviour, [MauroDruwel/homewizard-cloud](https://github.com/MauroDruwel/homewizard-cloud) for library shape. Reimplement; do not vendor either project.

## Plug facts

From [anker-charging/ha-anker-solix-official](https://github.com/anker-charging/ha-anker-solix-official) Smart Plug Gen 2 YAML:

- Modbus TCP port **502**, device id **1**
- Enable Modbus TCP in the Anker app; firmware with local Modbus required
- Status read register `30029` (`1` on, `0` off)
- Switch write register `30047` (`1` on, `0` off)
- Confirm writes by reading `30029` afterwards
- A write probe rereads the plug and prints previous and new switch, power, voltage, current, energy, and temperature
- Verify function codes on the live plug before relying on them. Unspecified official batch ranges default to input registers; the plug client tries input, then holding, and the probe prints which one answered
- A batch read that fails or returns an unusable block falls back to individual quantity reads on the same register type before the other register type is tried
- A usable plug reading needs a model, firmware, and line voltage. A zero-filled status block is not a real switch-off reading
- The register map includes `device_sn`. Do not print, log, or commit a serial number
- Temperature register `30037` is used only when hardware is at least `0.0.0.1` and firmware is at least `0.0.7.0`
- UINT32 energy uses the first register as the high word
- The Solarbank sibling client is read-only; this project must add writes
- One Modbus client at a time

## Default control policy

- `CONTROL_MODE=high_humidity`: on at >= 65%, off at <= 55%
- `CONTROL_MODE=low_humidity`: inverted humidifier mode
- Stale readings: default `STALE_ACTION=off`
- Minimum on/off time: 15 minutes
- Act on new humidity updates, plus a stale check
- Keep the stale check running while cloud discovery is failing
- Retry a plug decision on the stale-check timer when the plug read or write confirmation fails
- Do not treat an online-only cloud patch, or a repeated state with the same humidity, temperature, and battery, as a new humidity reading
- Ignore invalid humidity and keep the last good reading until the stale timer expires
- Temperature is logged; it is not part of the first control loop

## Commands

```bash
uv sync --extra dev
uv run pytest
uv run black .
uv run isort .
uv run black --check .
uv run isort --check-only .
uv run flake8 . --max-complexity=10 --max-line-length=127 --exclude=.venv,venv,__pycache__,.eggs,*.egg,dist,build

# Validate configuration only. Does not contact the meter or the plug.
HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller --check-config

# Rehearse decisions without writing the plug.
# HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller --dry-run

# Phase 5: keep the control loop running. This writes the plug.
# HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller

# Live probes (phase 2)
uv run python scripts/test_humidity.py
uv run python scripts/test_plug.py  # plug address only; no HomeWizard login
# Optional plug write, only after the read probe succeeds:
uv run python scripts/test_plug.py --write off

# Phase 3 humidity client lives in homewizard_thm.py.
# Unit tests use a fake cloud only.

# Phase 4 plug client loads devices/smart_plug_gen2.yaml.
# Unit tests decode fixture registers only. A manual live switch write stays behind:
# uv run python scripts/test_plug.py --write off

# Phase 5 controller tests use fake humidity samples and a fake plug.
# Do not start the daemon from unit tests against a live plug.

# Phase 6 Linux install. The script does not start the service.
# ./scripts/deploy.sh
```

Python: **3.11+**. Package manager: **uv**.

## Conventions

- `src/` layout, `env.example`, `loguru`, typed functions, small modules
- Never log HomeWizard passwords or access tokens
- Unit tests use fakes; do not call the real cloud or plug
- When registers or policy defaults change, update YAML, tests, README, PLAN.md, and this file
- This repository uses Git SHA-256 object IDs (64 hex characters). Keep `actions/checkout@v7` or newer. Use `git clone`, or `git init --object-format=sha256`; a plain `git init` cannot fetch this remote.
