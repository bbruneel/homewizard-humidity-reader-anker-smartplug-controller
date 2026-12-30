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

Phase 1 is in place: Python package skeleton, configuration loading, secret-safe logging, and an offline test harness. Live probes, the cloud client, plug control, and the long-running loop come in later phases from [PLAN.md](PLAN.md).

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

Copy values from `env.example`. Never commit `.env`, passwords, or tokens.
