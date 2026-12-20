"""Data update coordinator for North Georgia EMC."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta

import aiohttp

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import (
    AccountInfo,
    DailyUsage,
    NgemcApiError,
    NgemcAuthError,
    NgemcInvalidCredentials,
    NgemcClient,
)
from .const import (
    CONF_KEYMBR,
    CONF_ACCOUNT,
    CONF_METER,
    CONF_PASSWORD,
    CONF_PRICE,
    DEFAULT_PRICE,
    CONF_SERVICE_ADDRESS,
    CONF_USERNAME,
    DOMAIN,
    INITIAL_BACKFILL_DAYS,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


class NgemcCoordinator(DataUpdateCoordinator[dict]):
    """Fetch daily usage from NGEMC and feed the Energy dashboard."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        # Private session + cookie jar: the portal is cookie-authenticated and
        # must not share (or clear) the cookies of HA's global session.
        self.session = async_create_clientsession(
            hass, auto_cleanup=False, cookie_jar=aiohttp.CookieJar()
        )
        self.client = NgemcClient(
            self.session,
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
        )
        self.account = AccountInfo(
            keymbr=entry.data[CONF_KEYMBR],
            member_sep=entry.data[CONF_ACCOUNT],
            meter=entry.data.get(CONF_METER, ""),
            service_address=entry.data.get(CONF_SERVICE_ADDRESS, ""),
        )

    async def async_close(self) -> None:
        """Close the private HTTP session."""
        if not self.session.closed:
            await self.session.close()

    @property
    def _meter_key(self) -> str:
        return (self.account.meter or self.account.member_sep.replace("-", "_")).lower()

    @property
    def _statistic_id(self) -> str:
        return f"{DOMAIN}:energy_consumption_{self._meter_key}"

    @property
    def _cost_statistic_id(self) -> str:
        return f"{DOMAIN}:energy_cost_{self._meter_key}"

    @property
    def price(self) -> float:
        return float(self.entry.options.get(CONF_PRICE, DEFAULT_PRICE))

    @property
    def _name_suffix(self) -> str:
        addr = self.account.service_address
        return f" {addr}" if addr else ""

    async def _async_update_data(self) -> dict:
        try:
            await self.client.async_login()
            # Refresh account identifiers in case the meter changed.
            try:
                self.account = await self.client.async_get_account_info()
            except NgemcApiError:
                pass  # keep the stored identifiers

            start = await self._statistics_start_date()
            today = dt_util.now().date()
            usage = await self.client.async_get_daily_usage(
                self.account, start, today - timedelta(days=1)
            )
        except NgemcInvalidCredentials as err:
            # The portal rejected the password: ask the user to sign in again.
            raise ConfigEntryAuthFailed(str(err)) from err
        except NgemcAuthError as err:
            raise UpdateFailed(f"Authentication failed: {err}") from err
        except NgemcApiError as err:
            raise UpdateFailed(str(err)) from err

        if usage:
            await self._async_insert_statistics(usage)

        latest = usage[-1] if usage else None
        return {
            "last_day": latest.day if latest else None,
            "last_day_kwh": latest.kwh if latest else None,
            "last_reading": latest.end_reading if latest else None,
            "days_available": len(usage),
            "statistic_id": self._statistic_id,
            "cost_statistic_id": self._cost_statistic_id,
            "price_per_kwh": self.price,
            "service_address": self.account.service_address,
        }

    async def _last_statistic(self, stat_id: str) -> tuple[float | None, float]:
        """Return (start timestamp, running sum) of the newest stored point."""
        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics,
            self.hass,
            1,
            stat_id,
            True,
            {"sum", "start"},
        )
        if last and last.get(stat_id):
            row = last[stat_id][0]
            return row["start"], float(row.get("sum") or 0.0)
        return None, 0.0

    async def _statistics_start_date(self) -> date:
        """Resume after the older of the two statistics, else backfill."""
        starts = [
            (await self._last_statistic(stat_id))[0]
            for stat_id in (self._statistic_id, self._cost_statistic_id)
        ]
        if any(ts is None for ts in starts):
            return dt_util.now().date() - timedelta(days=INITIAL_BACKFILL_DAYS)
        oldest = min(starts)
        return dt_util.as_local(dt_util.utc_from_timestamp(oldest)).date()

    async def _async_insert_statistics(self, usage: list[DailyUsage]) -> None:
        """Insert daily kWh and cost as external statistics for the Energy dashboard."""
        price = self.price
        await self._async_insert_series(
            self._statistic_id,
            usage,
            lambda day: day.kwh,
            name=f"NGEMC energy{self._name_suffix}",
            unit=UnitOfEnergy.KILO_WATT_HOUR,
            unit_class=EnergyConverter.UNIT_CLASS,
        )
        await self._async_insert_series(
            self._cost_statistic_id,
            usage,
            lambda day: round(day.kwh * price, 4),
            name=f"NGEMC energy cost{self._name_suffix}",
            unit=self.hass.config.currency,
            unit_class=None,
        )

    async def _async_insert_series(
        self,
        stat_id: str,
        usage: list[DailyUsage],
        value: Callable[[DailyUsage], float],
        *,
        name: str,
        unit: str,
        unit_class: str | None,
    ) -> None:
        last_start_ts, running_sum = await self._last_statistic(stat_id)

        points: list[StatisticData] = []
        for day in usage:
            start = dt_util.start_of_local_day(
                datetime(day.day.year, day.day.month, day.day.day)
            )
            if last_start_ts is not None and start.timestamp() <= last_start_ts:
                continue
            amount = value(day)
            running_sum += amount
            points.append(StatisticData(start=start, state=amount, sum=running_sum))

        if not points:
            return

        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=name,
            source=DOMAIN,
            statistic_id=stat_id,
            unit_class=unit_class,
            unit_of_measurement=unit,
        )
        async_add_external_statistics(self.hass, metadata, points)
        _LOGGER.debug("Inserted %d NGEMC statistics into %s", len(points), stat_id)
