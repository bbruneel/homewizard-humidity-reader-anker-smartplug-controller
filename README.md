# HomeWizard humidity reader and Anker smart plug controller

A long-running Linux Python service that reads a **HomeWizard Temperature Humidity Meter** and switches an **Anker SOLIX Smart Plug Gen 2** from those readings. A Raspberry Pi is a good always-on host. Ubuntu or another Linux machine on the same LAN works as well.

This repository is only for that humidity-to-plug loop.

The implementation plan is in [PLAN.md](PLAN.md). Linux install steps are in [DEPLOYMENT.md](DEPLOYMENT.md). Agent notes are in [AGENTS.md](AGENTS.md).

## First run

1. Pair the meter in the HomeWizard app.
2. Enable Modbus TCP on the plug and note its LAN address.
3. Download a [GitHub release](https://github.com/bbruneel/homewizard-humidity-reader-anker-smartplug-controller/releases) and install it with `scripts/deploy.sh`.
4. Edit the installed `.env` and replace the placeholder email, password, and plug host.
5. Run the humidity and plug probes from the install directory.
6. Confirm the load attached to the plug.
7. Rehearse with `--dry-run`, then start the controller.

## What this does

- Sign in to the unofficial HomeWizard cloud, because this humidity meter has no official local API.
- Keep the latest temperature and humidity from the meter.
- Switch the Anker plug over local Modbus TCP when humidity crosses configured thresholds.

Humidity updates are slow: the meter measures every 5 minutes and usually uploads about once an hour, or sooner if temperature changes by 1 °C or humidity by about 5 percentage points. This is hourly-scale automation, not a live fan controller.

HomeWizard can change or block the unofficial cloud. Humidity readings would then stop until the client is updated. Plug control stays on the local network and does not use the Anker cloud. When HomeWizard ships a local API for this meter, replace only `homewizard_thm.py`.

## Pairing the meter

Pair the Temperature Humidity Meter in the HomeWizard app before this service can read it. The meter uses 2.4 GHz Wi-Fi. It does not need a hub or bridge. Confirm the app shows current temperature and humidity. After charging or a firmware update, the meter can pause for up to half an hour.

Use the same HomeWizard email and password in `.env`. If the account has more than one Temperature Humidity Meter, set `HOMEWIZARD_DEVICE_ID`.

## Enable Modbus on the plug

1. Open the Anker app and select the Smart Plug Gen 2.
2. Open device settings, then Three-Party Control Settings.
3. Enable Modbus TCP and note the plug IP address.
4. Confirm the firmware supports local Modbus. Current official Home Assistant docs list Smart Plug Gen 2 from firmware `0.0.8.4`.

The plug accepts one Modbus client at a time. Stop this service before running the plug probe.

Modbus TCP on this plug has no password. Any host that can reach the plug on the LAN can read and switch it. Keep port `502` on the home network only.

## Current status

Phases 1 through 6 are in place. The humidity client can log in, stay subscribed, apply cloud updates, refresh its token, and reconnect. The plug client loads the Smart Plug Gen 2 register map, reads status, and can write on or off. `python -m humidity_plug_controller` keeps the control loop running. Install paths and the systemd unit are described in [DEPLOYMENT.md](DEPLOYMENT.md).

Starting the controller enables automatic plug writes, so confirm the attached load first. Default stale action is off. The YAML file is a static register map, not a store of live plug readings.

## Install from a release

Use a tagged [GitHub release](https://github.com/bbruneel/homewizard-humidity-reader-anker-smartplug-controller/releases) on the Linux host. The current release is [v1.0.0](https://github.com/bbruneel/homewizard-humidity-reader-anker-smartplug-controller/releases/tag/v1.0.0). GitHub publishes a source archive for that tag. Download and extract it, then run the deploy script from the extracted directory:

```bash
VERSION=v1.0.0
curl -fL -o humidity-plug-controller.tar.gz \
  "https://github.com/bbruneel/homewizard-humidity-reader-anker-smartplug-controller/archive/refs/tags/${VERSION}.tar.gz"
tar -xzf humidity-plug-controller.tar.gz
cd "homewizard-humidity-reader-anker-smartplug-controller-${VERSION#v}"
./scripts/deploy.sh
```

The deploy script installs the service and does not start it. Full install, probe, update, and uninstall steps are in [DEPLOYMENT.md](DEPLOYMENT.md).

## Development setup

Use a git checkout only when changing the code. Python **3.11+** on Linux. Package manager: **uv**. Install uv with `curl -LsSf https://astral.sh/uv/install.sh | sh` if it is not already on the machine. The host needs LAN access to the plug and outbound access to the HomeWizard cloud.

```bash
cp env.example .env
# fill in HOMEWIZARD_EMAIL, HOMEWIZARD_PASSWORD, and ANKER_PLUG_HOST
uv sync --extra dev
uv run pytest
```

`--check-config` and the probes reject the `env.example` placeholders. `ANKER_PLUG_HOST` is required. If a password contains spaces, `#`, or quotes, wrap it in double quotes so both python-dotenv and systemd read the same value.

On a laptop, turn console logging on. The default `false` writes to a log file and prints almost nothing:

```bash
HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller --check-config
```

That check loads `.env` and exits. It does not contact the meter or the plug.

## Environment variables

Copy values from `env.example`. Never commit `.env`, passwords, tokens, live home IPs, or serial numbers.

| Variable | Purpose |
| --- | --- |
| `HOMEWIZARD_EMAIL` | HomeWizard app email |
| `HOMEWIZARD_PASSWORD` | HomeWizard app password |
| `HOMEWIZARD_DEVICE_ID` | Required only when the account has more than one meter |
| `ANKER_PLUG_HOST` | Required plug LAN address |
| `ANKER_PLUG_PORT` | Modbus TCP port, default `502` |
| `ANKER_PLUG_DEVICE_ID` | Modbus device id, default `1` |
| `CONTROL_MODE` | `high_humidity` or `low_humidity` |
| `HUMIDITY_ON_PCT` | Default `65` |
| `HUMIDITY_OFF_PCT` | Default `55` |
| `MIN_ON_SECONDS` | Default `900` |
| `MIN_OFF_SECONDS` | Default `900` |
| `STALE_AFTER_SECONDS` | Default `10800` |
| `STALE_ACTION` | `off` or `hold`, default `off` |
| `FORCE_CONTROL` | Default `false` |
| `HUMIDITY_PLUG_LOG_LEVEL` | Default `INFO` |
| `HUMIDITY_PLUG_LOG_FILE` | Default `/var/log/humidity-plug-controller/humidity-plug-controller.log` |
| `HUMIDITY_PLUG_CONSOLE_LOGGING` | Default `false` |

## Probes

Live probes, after Modbus TCP is enabled on the plug. After a release install, run them from the install directory:

```bash
cd /var/lib/humidity-plug-controller
sudo -u humidity-plug .venv/bin/python scripts/test_humidity.py
sudo -u humidity-plug .venv/bin/python scripts/test_plug.py
```

The humidity probe needs the HomeWizard account in `.env`. The plug probe needs only the plug address. From a development checkout, the same probes are:

```bash
uv run python scripts/test_humidity.py
uv run python scripts/test_plug.py
```

`scripts/test_humidity.py` signs in, lists Temperature Humidity Meters, and prints temperature, humidity, battery, and the time this probe received the cloud state. The cloud does not publish a separate last-update field. The humidity probe does not switch the plug.

The same cloud client can keep the subscription open. It stores the latest full meter state, applies later JSON patches, renews the access token before it expires, and reconnects if the socket drops. Silence for about an hour is normal. Heartbeat traffic keeps that socket alive and is not treated as a meter update, so the client still refreshes the token and resubscribes while the meter is quiet.

`scripts/test_plug.py` connects over Modbus, loads `devices/smart_plug_gen2.yaml`, and prints model, firmware, switch status, live power, voltage, current, energy, temperature when the firmware supports it, and the register type that answered. It tries input registers first, then holding registers, because the official plug map leaves those ranges unspecified and the Anker integration parser treats unspecified ranges as input registers. A batch read is tried first. If that request fails, or the response cannot be used, the client reads the mapped quantities one by one before trying the other register type. A usable reading needs a model, firmware, and line voltage. An empty model or a blank status block is rejected, because a zero-filled status range can otherwise look like switch off at `0.0 V`. The serial-number register stays in the map, and the client does not print or keep that value. A switch write happens only with `--write on` or `--write off`. The probe then rereads register `30029` and reads the plug again. A write run prints previous and new values for the switch, power, voltage, current, energy, and temperature, so the report shows the state before the command and the state after it. A read-only run prints the current values once. Unit tests decode fixture registers and never write a live plug.

## Controller

The controller turns the plug on at or above `HUMIDITY_ON_PCT` and off at or below `HUMIDITY_OFF_PCT`. Between those values it keeps the current state. `CONTROL_MODE=low_humidity` inverts that comparison. It acts when a new humidity reading arrives, and it checks for stale readings on a timer even while the cloud login or meter discovery is failing. A cloud patch that only changes `online`, or a repeated state with the same humidity, temperature, and battery, is not treated as a new reading. An invalid humidity value is ignored and the last good reading is kept. A stale reading, or a missing humidity reading before any usable value has arrived, uses `STALE_ACTION`, default `off`. After a usable reading, a later update with no humidity also keeps the last good value until the stale timer expires. If the plug cannot be read or a write is not confirmed, the controller retries that decision on the stale-check timer. Minimum on and off times default to 15 minutes. If the plug changes outside this service, the controller logs that and waits for the next humidity update before forcing a command, unless `FORCE_CONTROL=true`. Temperature is logged and is not part of the first control loop.

```bash
HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller --dry-run
HUMIDITY_PLUG_CONSOLE_LOGGING=true uv run python -m humidity_plug_controller
```

`--dry-run` follows humidity and logs the intended on or off action. It does not write the plug. A rejected HomeWizard login is retried after one hour, not every few seconds.

## systemd

On a Raspberry Pi or other Linux host, install a GitHub release with `scripts/deploy.sh` as described in [DEPLOYMENT.md](DEPLOYMENT.md). The unit is `humidity-plug-controller.service`. It stays running. It is not a timer.

The install directory is `/var/lib/humidity-plug-controller`, the log file is `/var/log/humidity-plug-controller/humidity-plug-controller.log`, and the service user is `humidity-plug`. With console logging left at the default `false`, follow the controller in that log file. The journal shows unit start, stop, and process errors.

The deploy script installs the unit and does not start it. Start it only after the probes succeed and the attached load is confirmed:

```bash
sudo systemctl enable --now humidity-plug-controller.service
```

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `--check-config` says a value is still the placeholder | Replace the email, password, and plug host in `.env`. |
| Laptop run prints almost nothing | Set `HUMIDITY_PLUG_CONSOLE_LOGGING=true`, or read the log file. |
| Humidity probe fails login | Check `HOMEWIZARD_EMAIL` and `HOMEWIZARD_PASSWORD`. The service retries a rejected login after one hour. |
| Meter silent after charge or firmware update | Wait up to half an hour, then run the humidity probe again. |
| Plug probe cannot connect | Confirm Modbus TCP is enabled, the IP is correct, and no other client is using the plug. |
| systemd is active but the journal has no humidity lines | Read `/var/log/humidity-plug-controller/humidity-plug-controller.log`. |
| Password with `#` or spaces fails only under systemd | Quote the value in `.env`. |
