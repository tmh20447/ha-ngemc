"""Data update coordinator for North Georgia EMC."""

from __future__ import annotations

import asyncio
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
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import (
    AccountInfo,
    Bill,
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
    CONF_MONTHLY_FEE,
    DEFAULT_MONTHLY_FEE,
    CONF_SERVICE_ADDRESS,
    CONF_USERNAME,
    DOMAIN,
    COST_VERSION,
    BACKFILL_CHUNK_DAYS,
    BACKFILL_CHUNK_PAUSE,
    FIRST_BILL_PERIOD_DAYS,
    INITIAL_BACKFILL_DAYS,
    RECENT_SYNC_DAYS,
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
        self._store: Store[dict] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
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
        # Guards the one-time history import so it never runs twice at once.
        self._backfilling = False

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
    def monthly_fee(self) -> float:
        return float(self.entry.options.get(CONF_MONTHLY_FEE, DEFAULT_MONTHLY_FEE))

    @property
    def _name_suffix(self) -> str:
        addr = self.account.service_address
        return f" {addr}" if addr else ""

    async def _async_update_data(self) -> dict:
        """Regular (fast) refresh.

        The heavy two-year history import is NOT done here — it runs once in a
        background task (see :meth:`_async_backfill`). Doing it inline would block
        config-entry setup long enough for HA's startup watchdog to kill core,
        which on a memory-tight box turns into a boot loop. This path only logs in,
        reads the account/bills, and (once the backfill is complete) appends the
        most recent days.
        """
        bills: list[Bill] = []
        usage: list[DailyUsage] = []
        try:
            await self.client.async_login()
            # Refresh account identifiers in case the meter changed.
            try:
                self.account = await self.client.async_get_account_info()
            except NgemcApiError:
                pass  # keep the stored identifiers
            try:
                bills = await self.client.async_get_bills()
            except NgemcApiError as err:
                _LOGGER.warning("Could not read NGEMC billing history: %s", err)

            stored = await self._store.async_load() or {}
            done = bool(stored.get("backfill_done")) and (
                stored.get("cost_version") == COST_VERSION
            )
            today = dt_util.now().date()

            if done:
                # Append only the most recent days onto the existing series.
                resume = await self._statistics_start_date()
                start = max(resume, today - timedelta(days=RECENT_SYNC_DAYS))
                # The cost rewrite starts at the newest bill period, so fetch from
                # there too; otherwise days in that window are skipped and the
                # cost running sum steps backwards. Also covers Bill to date.
                cost_start = self._cost_window_start(bills)
                if cost_start is not None:
                    start = min(start, cost_start)
                usage = await self.client.async_get_daily_usage(
                    self.account, start, today - timedelta(days=1)
                )
                # The portal lists the latest day as 0 kWh until it is posted;
                # leave such trailing days out so they're picked up later.
                while usage and usage[-1].kwh == 0:
                    usage.pop()
                if usage:
                    await self._async_insert_series(
                        self._statistic_id,
                        usage,
                        lambda day: day.kwh,
                        name=f"NGEMC energy{self._name_suffix}",
                        unit=UnitOfEnergy.KILO_WATT_HOUR,
                        unit_class=EnergyConverter.UNIT_CLASS,
                    )
                    await self._async_rebuild_cost(
                        usage, bills, self._cost_window_start(bills)
                    )
            elif not self._backfilling:
                # Kick off the one-time deep history import in the background so
                # this refresh (and setup) returns immediately.
                self.entry.async_create_background_task(
                    self.hass, self._async_backfill(), "ngemc_history_backfill"
                )
            # Probe only: report whether the meter offers hourly data.
            try:
                hourly_available = await self.client.async_interval_available(
                    self.account
                )
            except Exception:  # noqa: BLE001 - never fail the update over a probe
                hourly_available = None
        except NgemcInvalidCredentials as err:
            # The portal rejected the password: ask the user to sign in again.
            raise ConfigEntryAuthFailed(str(err)) from err
        except NgemcAuthError as err:
            raise UpdateFailed(f"Authentication failed: {err}") from err
        except NgemcApiError as err:
            raise UpdateFailed(str(err)) from err

        latest = usage[-1] if usage else None
        rated = [b for b in bills if b.rate]
        last_bill = rated[-1] if rated else None
        cycle = self._current_cycle(usage, last_bill)
        return {
            **cycle,
            "hourly_available": hourly_available,
            "monthly_fee": self.monthly_fee,
            "last_day": latest.day if latest else None,
            "last_day_kwh": latest.kwh if latest else None,
            "last_reading": latest.end_reading if latest else None,
            "days_available": len(usage),
            "statistic_id": self._statistic_id,
            "cost_statistic_id": self._cost_statistic_id,
            "price_per_kwh": self.price,
            "service_address": self.account.service_address,
            "last_bill_amount": last_bill.amount if last_bill else None,
            "last_bill_kwh": last_bill.kwh if last_bill else None,
            "last_bill_date": last_bill.billing_date if last_bill else None,
            "last_bill_rate": round(last_bill.rate, 5) if last_bill else None,
            "bills_found": len(rated),
            "backfill_complete": done,
        }

    # ---- current billing cycle ----------------------------------------------

    def _current_cycle(self, usage: list[DailyUsage], last_bill: Bill | None) -> dict:
        """Usage and estimated bill since the newest bill's meter read.

        Estimate = monthly fee + cycle kWh x energy rate, where the energy rate is
        the last bill with the fixed fee taken out: (amount - fee) / kWh.
        Only available once the history backfill is done (usage is empty before).
        """
        empty = {"cycle_kwh": None, "bill_to_date": None}
        if last_bill is None or not last_bill.kwh or not usage:
            return empty
        if usage[0].day > last_bill.read_date + timedelta(days=1):
            return empty  # fetched window doesn't reach back to the period start
        days = [d for d in usage if d.day > last_bill.read_date]
        cycle_kwh = round(sum(d.kwh for d in days), 3)
        fee = self.monthly_fee
        energy_rate = (last_bill.amount - fee) / last_bill.kwh
        if energy_rate <= 0:
            energy_rate = last_bill.rate or self.price
        return {
            "cycle_kwh": cycle_kwh,
            "bill_to_date": round(fee + cycle_kwh * energy_rate, 2),
            "cycle_start": last_bill.read_date + timedelta(days=1),
            "cycle_days": len(days),
            "cycle_energy_rate": round(energy_rate, 5),
        }

    # ---- one-time history backfill (background, chunked) ----------------------

    async def _async_backfill(self) -> None:
        """Import up to two years of history in small chunks, in the background.

        Chunking + a short pause between chunks keeps peak memory and event-loop
        time tiny, and running it off the setup path means a slow/failed import
        can never take HA core down. Running sums are carried in-memory across
        chunks (recorder writes are async, so get_last_statistics can't be used
        mid-run)."""
        if self._backfilling:
            return
        self._backfilling = True
        try:
            await self.client.async_login()
            try:
                self.account = await self.client.async_get_account_info()
            except NgemcApiError:
                pass
            bills: list[Bill] = []
            try:
                bills = await self.client.async_get_bills()
            except NgemcApiError:
                pass

            today = dt_util.now().date()
            end = today - timedelta(days=1)
            chunk_start = today - timedelta(days=INITIAL_BACKFILL_DAYS)
            energy_sum = 0.0
            cost_sum = 0.0
            wrote_any = False

            while chunk_start <= end:
                chunk_end = min(
                    chunk_start + timedelta(days=BACKFILL_CHUNK_DAYS - 1), end
                )
                try:
                    usage = await self.client.async_get_daily_usage(
                        self.account, chunk_start, chunk_end
                    )
                except NgemcApiError as err:
                    _LOGGER.warning(
                        "NGEMC backfill %s..%s failed, skipping: %s",
                        chunk_start,
                        chunk_end,
                        err,
                    )
                    usage = []
                if usage:
                    energy_sum = self._write_chunk(
                        self._statistic_id,
                        usage,
                        lambda day: day.kwh,
                        energy_sum,
                        name=f"NGEMC energy{self._name_suffix}",
                        unit=UnitOfEnergy.KILO_WATT_HOUR,
                        unit_class=EnergyConverter.UNIT_CLASS,
                    )
                    cost_sum = self._write_chunk(
                        self._cost_statistic_id,
                        usage,
                        lambda day: round(day.kwh * self._rate_for(day.day, bills), 4),
                        cost_sum,
                        name=f"NGEMC energy cost{self._name_suffix}",
                        unit=self.hass.config.currency,
                        unit_class=None,
                    )
                    wrote_any = True
                chunk_start = chunk_end + timedelta(days=1)
                await asyncio.sleep(BACKFILL_CHUNK_PAUSE)

            if wrote_any:
                await self._store.async_save(
                    {"backfill_done": True, "cost_version": COST_VERSION}
                )
                _LOGGER.info("NGEMC history backfill complete")
                await self.async_request_refresh()
        except NgemcInvalidCredentials:
            _LOGGER.warning("NGEMC backfill stopped: credentials were rejected")
        except Exception as err:  # noqa: BLE001 - a background task must not propagate
            _LOGGER.warning("NGEMC history backfill did not finish: %s", err)
        finally:
            self._backfilling = False

    def _write_chunk(
        self,
        stat_id: str,
        usage: list[DailyUsage],
        value: Callable[[DailyUsage], float],
        running_sum: float,
        *,
        name: str,
        unit: str,
        unit_class: str | None,
    ) -> float:
        """Write one chunk of daily points, continuing ``running_sum``."""
        points: list[StatisticData] = []
        for day in usage:
            start = dt_util.start_of_local_day(
                datetime(day.day.year, day.day.month, day.day.day)
            )
            amount = value(day)
            running_sum += amount
            points.append(StatisticData(start=start, state=amount, sum=running_sum))
        if points:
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
        return running_sum

    # ---- cost from billing history -------------------------------------------

    @staticmethod
    def _cost_window_start(bills: list[Bill]) -> date | None:
        """First day of the newest billed period: everything from here is recomputed.

        Days after the newest bill are estimates at that bill's rate; when the next
        bill posts they fall inside its period and get recomputed with the real rate.
        """
        rated = [b for b in bills if b.rate]
        if not rated:
            return None
        newest = rated[-1]
        older = [b for b in bills if b.read_date < newest.read_date]
        if older:
            return older[-1].read_date + timedelta(days=1)
        return newest.read_date - timedelta(days=FIRST_BILL_PERIOD_DAYS)

    def _rate_for(self, day: date, bills: list[Bill]) -> float:
        """All-in $/kWh for a day: the rate of the bill whose period covers it."""
        fallback = self.price
        if not bills:
            return fallback
        first = bills[0]
        if first.rate:
            period_start = first.read_date - timedelta(days=FIRST_BILL_PERIOD_DAYS)
        else:
            period_start = first.read_date  # e.g. a NEW READING row: service started here
        if day <= period_start:
            return fallback
        for bill in bills:
            if day <= bill.read_date:
                return bill.rate or fallback
        rated = [b for b in bills if b.rate]
        return rated[-1].rate if rated else fallback  # not billed yet: estimate

    async def _async_rebuild_cost(
        self, usage: list[DailyUsage], bills: list[Bill], window_start: date | None
    ) -> None:
        """Write the cost statistic from billed rates.

        window_start=None rebuilds the whole series; otherwise days from window_start
        on are rewritten, continuing the running sum from the day before it.
        """
        stat_id = self._cost_statistic_id
        running = 0.0
        if window_start is not None:
            boundary = dt_util.start_of_local_day(
                datetime(window_start.year, window_start.month, window_start.day)
            )
            rows = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                boundary - timedelta(days=45),
                boundary,
                {stat_id},
                "hour",
                None,
                {"sum"},
            )
            prior = rows.get(stat_id) or []
            if prior:
                running = float(prior[-1].get("sum") or 0.0)
            else:
                window_start = None  # nothing to continue from: rebuild all
        points: list[StatisticData] = []
        for day in usage:
            if window_start is not None and day.day < window_start:
                continue
            start = dt_util.start_of_local_day(
                datetime(day.day.year, day.day.month, day.day.day)
            )
            amount = round(day.kwh * self._rate_for(day.day, bills), 4)
            running += amount
            points.append(StatisticData(start=start, state=amount, sum=running))
        if not points:
            return
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"NGEMC energy cost{self._name_suffix}",
            source=DOMAIN,
            statistic_id=stat_id,
            unit_class=None,
            unit_of_measurement=self.hass.config.currency,
        )
        async_add_external_statistics(self.hass, metadata, points)
        _LOGGER.debug("Wrote %d NGEMC cost points from %s", len(points), points[0]["start"])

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
        """Resume after the newest stored energy statistic, else backfill."""
        last_start, _ = await self._last_statistic(self._statistic_id)
        if last_start is None:
            return dt_util.now().date() - timedelta(days=INITIAL_BACKFILL_DAYS)
        return dt_util.as_local(dt_util.utc_from_timestamp(last_start)).date()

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
        if not usage:
            return
        # Rewrite every fetched day (not only days after the newest stored one), so a
        # day first stored early or incomplete is corrected once the portal posts it.
        # The running sum continues from the last point before the first fetched day.
        first = dt_util.start_of_local_day(
            datetime(usage[0].day.year, usage[0].day.month, usage[0].day.day)
        )
        rows = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            first - timedelta(days=45),
            first,
            {stat_id},
            "hour",
            None,
            {"sum"},
        )
        prior = rows.get(stat_id) or []
        if prior:
            running_sum = float(prior[-1].get("sum") or 0.0)
        else:
            last_start_ts, _ = await self._last_statistic(stat_id)
            if last_start_ts is not None and last_start_ts >= first.timestamp():
                # Stored data overlaps but nothing precedes it within reach: don't
                # rewrite (it would restart the sum); fall back to appending only.
                last_start_ts, running_sum = await self._last_statistic(stat_id)
                usage = [
                    d for d in usage
                    if dt_util.start_of_local_day(
                        datetime(d.day.year, d.day.month, d.day.day)
                    ).timestamp() > last_start_ts
                ]
            else:
                running_sum = 0.0

        points: list[StatisticData] = []
        for day in usage:
            start = dt_util.start_of_local_day(
                datetime(day.day.year, day.day.month, day.day.day)
            )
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
