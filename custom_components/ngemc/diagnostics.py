"""Diagnostics for North Georgia EMC (account details redacted)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCOUNT,
    CONF_KEYMBR,
    CONF_METER,
    CONF_PASSWORD,
    CONF_SERVICE_ADDRESS,
    CONF_USERNAME,
)

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_ACCOUNT,
    CONF_KEYMBR,
    CONF_METER,
    CONF_SERVICE_ADDRESS,
    "service_address",
    "statistic_id",
    "cost_statistic_id",
}

# Fields in the portal's daily records that identify the member or meter.
_RAW_ID_HINTS = ("MBR", "MEMBER", "KEY", "METER", "ACCOUNT", "ACCT", "ADDR", "NAME", "SERIAL", "LOCATION")


def _redact_raw(item: dict[str, Any]) -> dict[str, Any]:
    return {
        key: ("**REDACTED**" if any(h in key.upper() for h in _RAW_ID_HINTS) else value)
        for key, value in item.items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "coordinator": async_redact_data(
            {k: str(v) for k, v in (coordinator.data or {}).items()}, TO_REDACT
        ),
        "last_daily_records": [
            _redact_raw(item) for item in coordinator.client.last_daily_items
        ],
    }
