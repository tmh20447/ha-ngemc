"""Constants for the North Georgia EMC integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "ngemc"

# User-facing name
NAME = "North Georgia EMC"

# Config entry keys
CONF_USERNAME = "username"
CONF_PASSWORD = "password"  # noqa: S105 - key name, not a secret
CONF_ACCOUNT = "account"  # MemberSep, e.g. "575080-001"
CONF_KEYMBR = "keymbr"
CONF_METER = "meter"
CONF_SERVICE_ADDRESS = "service_address"

# Cost statistic: version of the calculation. Bumping it rebuilds the whole series once.
COST_VERSION = 3  # 3 = billed rate per bill period, bills from the history API (v0.1.9)
# Assumed length of the oldest bill's period when no earlier read date is known.
FIRST_BILL_PERIOD_DAYS = 31

# Options
CONF_PRICE = "price_per_kwh"
# Fallback price for days no bill covers (before your first bill).
# NGEMC Residential (RS) energy charge 8.518c + monthly fuel cost (~2.52c, Sept 2026)
DEFAULT_PRICE = 0.1104
CONF_MONTHLY_FEE = "monthly_fee"
# NGEMC Residential monthly Grid Support Fee (fixed charge on every bill).
DEFAULT_MONTHLY_FEE = 26.56

# The NGEMC member self-service portal (SEDC / DNN based)
BASE_URL = "https://billing.ngemc.com/onlineportal"
LOGIN_PATH = "/Customer-Login"
USAGE_HISTORY_PATH = "/My-Account/Usage-History"
ACCOUNT_HISTORY_PATH = "/My-Account/Account-History"
BILL_HISTORY_API = "/DesktopModules/PortalApi/Api/AccountHistoryController.aspx/GetAccountHistory"
DAILY_USAGE_API = "/DesktopModules/MeterUsage/API/MeterData.aspx/GetDailyUsageData"
INTERVAL_CHECK_API = (
    "/DesktopModules/MeterUsage/API/MeterData.aspx/CheckIntervalUsageDataAvailability"
)
INTERVAL_DATA_API = "/DesktopModules/MeterUsage/API/MeterData.aspx/GetIntervalData"

# A desktop browser UA keeps the DNN portal happy.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# NGEMC publishes usage on roughly a one-day delay, so a frequent poll is wasteful.
UPDATE_INTERVAL = timedelta(hours=6)

# How many days of history to backfill on first run.
INITIAL_BACKFILL_DAYS = 730  # the portal itself offers up to "2 Years"

# The initial 2-year backfill runs in the background in small chunks so setup
# never blocks (which would trip HA's startup watchdog) and memory stays flat.
BACKFILL_CHUNK_DAYS = 30       # import history this many days per request
BACKFILL_CHUNK_PAUSE = 2.0     # seconds to yield between chunks
# Normal (post-backfill) refreshes only pull the most recent days.
RECENT_SYNC_DAYS = 21

# Statistic id prefixes (external statistics live under "<domain>:<...>")
STAT_ID_PREFIX = f"{DOMAIN}:"
