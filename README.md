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

The repository currently contains the plan. Code, probes, and Pi deployment come next, following [PLAN.md](PLAN.md).
