# Deployment

This guide installs the humidity plug controller on a Raspberry Pi or another Linux host such as Ubuntu. A Pi is a good always-on machine. The process stays running. It is a long-running systemd service, not a timer.

Confirm the load attached to the plug before starting the service. The default stale action turns the plug off. A wrong load choice can leave a dehumidifier or heater in the wrong state.

## Co-installation

This service can run on the same Linux host as the EnergyID apps. Keep the paths and unit names separate.

| Resource | This project | EnergyID monitor | Solarbank EnergyID monitor |
| --- | --- | --- | --- |
| Install directory | `/var/lib/humidity-plug-controller` | `/var/lib/energyid-monitor` | `/var/lib/energyid-solarbank-monitor` |
| Log file | `/var/log/humidity-plug-controller/humidity-plug-controller.log` | `/var/log/energyid/energyid.log` | `/var/log/energyid-solarbank/energyid-solarbank.log` |
| systemd unit | `humidity-plug-controller.service` | `energyid.service` and `energyid.timer` | `energyid-solarbank.service` and `energyid-solarbank.timer` |
| CLI | `humidity-plug-controller` | `energyid-monitor` | `energyid-solarbank-monitor` |

Do not reuse an EnergyID install directory, log file, CLI name, or systemd unit.

## Prerequisites

- Linux host with Python 3.11 or newer, such as a Raspberry Pi or Ubuntu machine
- `uv`, or `python3-venv` if `uv` is not installed
- HomeWizard Temperature Humidity Meter paired in the HomeWizard app
- Anker SOLIX Smart Plug Gen 2 with Modbus TCP enabled
- The host on the same LAN as the plug, with outbound internet for the unofficial HomeWizard cloud
- sudo access for the install directories and the systemd unit

The meter uses 2.4 GHz Wi-Fi. It does not need a P1 meter, hub, or bridge.

## Automated install

From the repository root:

```bash
chmod +x scripts/deploy.sh
./scripts/deploy.sh
```

The script:

- creates `/var/lib/humidity-plug-controller`
- copies the application and installs it from `uv.lock` with `uv sync --frozen --no-dev`
- creates `.env` from `env.example` when `.env` does not already exist
- creates `/var/log/humidity-plug-controller`
- creates the `humidity-plug` system user
- installs `humidity-plug-controller.service`

It does **not** start the service. Edit the installed `.env`, run the probes, confirm the attached load, and only then enable the unit.

```bash
sudo nano /var/lib/humidity-plug-controller/.env
```

Set `HOMEWIZARD_EMAIL`, `HOMEWIZARD_PASSWORD`, and `ANKER_PLUG_HOST`. Replace the `env.example` placeholders. Set `HOMEWIZARD_DEVICE_ID` when the account has more than one Temperature Humidity Meter. Keep `CONTROL_MODE` matched to the attached load. If a password contains spaces, `#`, or quotes, wrap it in double quotes. Never commit that `.env` file.

## Manual install

Run these commands from the repository checkout. Create the `humidity-plug` user only when it does not already exist. Copy `env.example` to `.env` only when `.env` is missing, so a later reinstall keeps the filled-in credentials and plug address.

`uv` is often installed only for the login user, for example in `~/.local/bin`. Root does not search that directory, so `sudo uv` can fail with `uv: command not found`. Call the `uv` binary found in the current shell.

Create the virtual environment from the system `python3`. A root `uv venv` without `--python` links `.venv/bin/python` to `/root/.local/share/uv/python/...`. The `humidity-plug` user cannot execute that interpreter, and `sudo` then reports the venv Python as command not found.

```bash
if ! id -u humidity-plug >/dev/null 2>&1; then
  sudo useradd --system --home /var/lib/humidity-plug-controller --shell /usr/sbin/nologin humidity-plug
fi
sudo mkdir -p /var/lib/humidity-plug-controller/scripts /var/log/humidity-plug-controller
sudo cp -a src pyproject.toml uv.lock env.example README.md /var/lib/humidity-plug-controller/
sudo cp scripts/test_humidity.py scripts/test_plug.py /var/lib/humidity-plug-controller/scripts/
if command -v uv >/dev/null; then
  UV_BIN="$(command -v uv)"
  sudo "$UV_BIN" sync --frozen --no-dev --python /usr/bin/python3 --directory /var/lib/humidity-plug-controller
else
  sudo python3 -m venv /var/lib/humidity-plug-controller/.venv
  sudo /var/lib/humidity-plug-controller/.venv/bin/pip install /var/lib/humidity-plug-controller
fi
if ! sudo test -f /var/lib/humidity-plug-controller/.env; then
  sudo cp env.example /var/lib/humidity-plug-controller/.env
fi
sudo cp systemd/humidity-plug-controller.service /etc/systemd/system/
sudo chown -R humidity-plug:humidity-plug /var/lib/humidity-plug-controller /var/log/humidity-plug-controller
sudo chmod 600 /var/lib/humidity-plug-controller/.env
sudo systemctl daemon-reload
```

Edit `.env` before the first start. A reinstall should leave that file in place.

## Probes before automatic writes

Stop the service before a probe if it is already running. The plug accepts one Modbus client at a time.

```bash
cd /var/lib/humidity-plug-controller
sudo -u humidity-plug .venv/bin/python scripts/test_humidity.py
sudo -u humidity-plug .venv/bin/python scripts/test_plug.py
```

The humidity probe needs the HomeWizard account in `.env`. The plug probe needs only the plug address and does not write unless `--write` is passed. Start the service only after both probes succeed and the attached load is confirmed. From a development checkout, the same probes are:

```bash
uv run python scripts/test_humidity.py
uv run python scripts/test_plug.py
```

## systemd

The unit is long-running:

```bash
sudo systemctl enable --now humidity-plug-controller.service
sudo systemctl status humidity-plug-controller.service
tail -f /var/log/humidity-plug-controller/humidity-plug-controller.log
```

With the default `HUMIDITY_PLUG_CONSOLE_LOGGING=false`, the controller writes humidity decisions and plug actions to the log file. `journalctl -u humidity-plug-controller.service` shows unit start, stop, and process errors. It does not show those controller lines unless console logging is turned on.

The unit runs as `humidity-plug` with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, and restricted address families. It can write only the install directory and the log directory.

Stop it with:

```bash
sudo systemctl stop humidity-plug-controller.service
```

After a code update, stop the service, rerun `scripts/deploy.sh`, then start it again:

```bash
sudo systemctl stop humidity-plug-controller.service
./scripts/deploy.sh
sudo systemctl start humidity-plug-controller.service
```

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| Service starts, then logs a placeholder error | Edit `/var/lib/humidity-plug-controller/.env` and replace the sample email, password, and plug host. |
| Login rejected | Fix the HomeWizard credentials. The service retries after one hour and keeps the stale check running. |
| Plug probe fails while the service is running | Stop the unit first. The plug accepts one Modbus client at a time. |
| Journal shows only start and stop | Read `/var/log/humidity-plug-controller/humidity-plug-controller.log`. |
| Password works in a shell probe but not in systemd | Quote values that contain spaces, `#`, or quotes. |

Modbus TCP on the plug has no password. Keep the plug on the home LAN.

## Cloud risk and the later local API

Humidity readings come from the unofficial HomeWizard cloud. HomeWizard can change or block that path. The humidity client would then stop until it is updated. Plug control stays on local Modbus TCP and does not use the Anker cloud.

When HomeWizard ships a local API for this meter, replace only `homewizard_thm.py`. The controller and the plug client stay the same.

## Uninstall

```bash
sudo systemctl disable --now humidity-plug-controller.service
sudo rm /etc/systemd/system/humidity-plug-controller.service
sudo systemctl daemon-reload
sudo rm -rf /var/lib/humidity-plug-controller
sudo rm -rf /var/log/humidity-plug-controller
sudo userdel humidity-plug
```
