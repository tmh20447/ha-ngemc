<p align="center"><img src="icon.png" alt="North Georgia EMC" width="128"></p>

# North Georgia EMC for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

A custom [Home Assistant](https://www.home-assistant.io/) integration that pulls your
**North Georgia EMC (NGEMC)** electricity usage into Home Assistant and feeds it to the
**Energy dashboard** — no extra hardware required.

NGEMC isn't supported by the built-in [Opower](https://www.home-assistant.io/integrations/opower/)
integration and doesn't use SmartHub, so this talks to the member self-service portal at
`billing.ngemc.com` the same way your browser does, using **your own login**.

> Not affiliated with, endorsed by, or supported by North Georgia EMC. Uses your own
> account credentials to read your own usage data.

## Features

- **Daily kWh** imported as long-term statistics → works in the **Energy dashboard**.
- **Historical backfill** on first setup (the portal offers up to ~2 years).
- **Daily cost** imported alongside it, so the Energy dashboard shows dollars, using a price you set.
- Sensors for the latest day's usage, the latest meter reading, and the last usage date.
- Resumes where it left off; re-auth flow if your password changes.
- Interval (hourly) support is scaffolded for meters that expose it (see Roadmap).

## What it can and can't do

NGEMC publishes usage on roughly a **one-day delay**, so this is **not** real-time —
yesterday's total shows up today. If you want live, per-second power, pair this with a
panel meter (Emporia Vue, Shelly EM). This integration is the zero-hardware way to get
your actual billed consumption and history into HA.

## Installation

### HACS (custom repository)

1. HACS → **⋮** → **Custom repositories**.
2. Add `https://github.com/tmh20447/ha-ngemc`, category **Integration**.
3. Install **North Georgia EMC**, then restart Home Assistant.

### Manual

Copy `custom_components/ngemc` into your Home Assistant `config/custom_components/`
directory and restart.

## Configuration

1. **Settings → Devices & Services → Add Integration → North Georgia EMC**.
2. Enter your **NGEMC member portal** username and password (the same ones you use at
   billing.ngemc.com). Credentials are stored by Home Assistant and only sent to NGEMC.
3. The integration discovers your account/meter automatically and begins backfilling.

### Add it to the Energy dashboard

1. **Settings → Dashboards → Energy → Electricity grid → Add grid connection**.
2. **Energy imported from grid**: pick the `NGEMC energy …` statistic.
3. **Cost tracking**: choose **Use an entity tracking the total costs** and pick the
   `NGEMC energy cost …` statistic.

Historical data appears after the first backfill completes (it can take a few minutes).

### Options: energy price

**Settings → Devices & Services → North Georgia EMC → Configure** sets the price per kWh
used for the cost statistic. The default is **$0.1104/kWh**: the Residential (RS) energy
charge of 8.518¢ plus a Total Monthly Fuel Cost of about 2.52¢. NGEMC publishes a new fuel
cost each month on its rate sheet, so update the price if you want the dashboard to track
your bill closely.

- A new price applies to days imported **after** you save it; past days keep their cost.
- The flat monthly Grid Support Fee ($26.56) isn't per-kWh, so it isn't included.

## How it works

The portal's Usage History page calls
`DesktopModules/MeterUsage/API/MeterData.aspx/GetDailyUsageData`, which returns daily
records containing `USEDFROMGRID` (kWh) and `ENDREADING` (cumulative meter read). This
integration logs in, reads your account identifiers from the page, calls that endpoint,
and writes the results into Home Assistant's external statistics so the Energy dashboard
can use them.

## Roadmap

- Hourly/interval statistics for AMI meters (`GetIntervalData`) — client code is present;
  enablement is pending testing against meters that return interval data.
- Use the portal's own billed cost instead of a configured price, and add peak-kW sensors
  (the portal returns both).

## Troubleshooting

- **Invalid auth**: confirm the login works at billing.ngemc.com first.
- **No data in Energy dashboard**: give the first backfill a few minutes, then check
  **Developer Tools → Statistics** for a `ngemc:` statistic.
- **Login stopped working after a portal change**: open an issue with debug logs
  (`logger` → `custom_components.ngemc: debug`). The login parser is deliberately
  adaptive, but SEDC/DNN portals do change.

## Credits

Built for the NGEMC member community. Inspired by the approach of the Home Assistant
`opower` integration.

## License

[MIT](LICENSE)
