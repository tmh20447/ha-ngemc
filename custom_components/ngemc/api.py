"""Client for the North Georgia EMC member self-service portal.

The portal (https://billing.ngemc.com/onlineportal) is a DotNetNuke (DNN) /
SEDC based site. There is no public API, so this client logs in with the
member's own credentials the same way a browser does and then calls the
``MeterUsage`` module's JSON endpoints that the Usage History page uses:

* ``MeterData.aspx/GetDailyUsageData``   -> daily kWh (+ cumulative reading)
* ``MeterData.aspx/CheckIntervalUsageDataAvailability``
* ``MeterData.aspx/GetIntervalData``     -> hourly/interval kWh (AMI meters)

Everything here runs against the member's *own* account only.
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import aiohttp

from .const import (
    BASE_URL,
    DAILY_USAGE_API,
    INTERVAL_CHECK_API,
    INTERVAL_DATA_API,
    LOGIN_PATH,
    USAGE_HISTORY_PATH,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

_INPUT_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""(\w[\w:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


class NgemcError(Exception):
    """Base error for the NGEMC client."""


class NgemcAuthError(NgemcError):
    """Raised when authentication fails (bad credentials or login changed)."""


class NgemcApiError(NgemcError):
    """Raised when a data request fails."""


@dataclass
class AccountInfo:
    """Identifiers the usage endpoints need, discovered after login."""

    keymbr: str
    member_sep: str
    meter: str = ""
    name: str = ""
    service_address: str = ""


@dataclass
class DailyUsage:
    """One day of usage."""

    day: date
    kwh: float
    end_reading: float | None = None
    generation_kwh: float = 0.0


@dataclass
class IntervalUsage:
    """One interval (typically hourly) of usage."""

    start: datetime
    kwh: float


@dataclass
class _Form:
    action: str
    fields: dict[str, str] = field(default_factory=dict)
    username_field: str = ""
    password_field: str = ""
    submit_field: str = ""


def _parse_inputs(page_html: str) -> list[dict[str, str]]:
    """Return every <input> as a dict of its attributes (values unescaped)."""
    out: list[dict[str, str]] = []
    for tag in _INPUT_RE.findall(page_html):
        attrs: dict[str, str] = {}
        for match in _ATTR_RE.finditer(tag):
            key = match.group(1).lower()
            val = match.group(2) if match.group(2) is not None else match.group(3)
            attrs[key] = html.unescape(val or "")
        out.append(attrs)
    return out


def _find_hidden_by_suffix(page_html: str, suffix: str) -> str | None:
    """Return the value of a hidden input whose id/name ends with ``suffix``."""
    for attrs in _parse_inputs(page_html):
        ident = attrs.get("id", "") or attrs.get("name", "")
        if ident.lower().endswith(suffix.lower()):
            return attrs.get("value", "")
    return None


def _build_login_form(page_html: str, action_url: str) -> _Form:
    """Collect every hidden field and locate the username/password/submit controls."""
    form = _Form(action=action_url)
    for attrs in _parse_inputs(page_html):
        name = attrs.get("name")
        if not name:
            continue
        itype = (attrs.get("type") or "text").lower()
        ident = (attrs.get("id") or name).lower()

        if itype in ("hidden", "submit") or name.startswith("__"):
            form.fields[name] = attrs.get("value", "")

        if itype == "password" and not form.password_field:
            form.password_field = name
        elif ident.endswith("txtpassword") and not form.password_field:
            form.password_field = name

        if ident.endswith("txtusername") and not form.username_field:
            form.username_field = name
        elif (
            itype in ("text", "email")
            and not form.username_field
            and ("user" in ident or "email" in ident or "login" in ident)
        ):
            form.username_field = name

        if ident.endswith("cmdlogin") or (
            itype == "submit" and "login" in (attrs.get("value", "").lower() + ident)
        ):
            form.submit_field = name

    return form


class NgemcClient:
    """Minimal async client for the NGEMC member portal."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._logged_in = False

    @property
    def _headers(self) -> dict[str, str]:
        return {"User-Agent": USER_AGENT}

    async def async_login(self) -> None:
        """Perform the DNN forms login, populating the session cookie jar."""
        login_url = BASE_URL + LOGIN_PATH
        try:
            # Establish an ASP.NET/DNN session cookie before the login post.
            async with self._session.get(
                BASE_URL + "/", headers=self._headers, allow_redirects=True
            ) as pre:
                await pre.read()
            async with self._session.get(
                login_url, headers=self._headers, allow_redirects=True
            ) as resp:
                page = await resp.text()
                action = str(resp.url)
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Could not reach the NGEMC portal: {err}") from err

        form = _build_login_form(page, action)
        _LOGGER.warning(
            "NGEMC login GET: hidden=%d user_field=%s pass_field=%s cookies=%s",
            len(form.fields),
            bool(form.username_field),
            bool(form.password_field),
            sorted(c.key for c in self._session.cookie_jar),
        )
        if not form.username_field or not form.password_field:
            raise NgemcAuthError(
                "Could not locate the login form on the NGEMC portal "
                "(the site layout may have changed)."
            )

        data = dict(form.fields)
        data[form.username_field] = self._username
        data[form.password_field] = self._password
        # The portal submits login as a plain form post: empty __EVENTTARGET,
        # plaintext credentials. Match that exactly.
        data["__EVENTTARGET"] = ""
        data["__EVENTARGUMENT"] = ""

        headers = {
            **self._headers,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": BASE_URL + LOGIN_PATH,
            "Origin": "https://billing.ngemc.com",
        }
        try:
            async with self._session.post(
                form.action, data=data, headers=headers, allow_redirects=True
            ) as resp:
                body = await resp.text()
                final_url = str(resp.url).lower()
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Login request failed: {err}") from err

        _LOGGER.warning(
            "NGEMC login POST: final=%s auth_cookie=%s cookies=%s body_len=%d",
            final_url,
            self._has_auth_cookie(),
            sorted(c.key for c in self._session.cookie_jar),
            len(body),
        )
        # On success the portal redirects away from the login page.
        if "customer-login" in final_url and not self._has_auth_cookie():
            raise NgemcAuthError(
                f"Login did not succeed (final={final_url})."
            )
        self._logged_in = True

    def _has_auth_cookie(self) -> bool:
        for cookie in self._session.cookie_jar:
            if cookie.key.upper().startswith(".ASPXAUTH") or cookie.key.startswith(
                ".DOTNETNUKE"
            ):
                return True
        return False

    async def async_get_account_info(self) -> AccountInfo:
        """Read the account identifiers the usage endpoints require."""
        if not self._logged_in:
            await self.async_login()
        url = BASE_URL + USAGE_HISTORY_PATH
        try:
            async with self._session.get(
                url, headers=self._headers, allow_redirects=True
            ) as resp:
                page = await resp.text()
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Could not load the usage page: {err}") from err

        keymbr = _find_hidden_by_suffix(page, "hdnkeymbr")
        member_sep = _find_hidden_by_suffix(page, "hdnmbrsep")
        if not keymbr or not member_sep:
            raise NgemcApiError(
                "Could not read account identifiers from the usage page "
                "(not logged in, or the portal changed)."
            )
        return AccountInfo(
            keymbr=keymbr,
            member_sep=member_sep,
            meter=_find_hidden_by_suffix(page, "hdnmeter") or "",
            name=_find_hidden_by_suffix(page, "hdnname") or "",
            service_address=_find_hidden_by_suffix(page, "hdnsvcaddr") or "",
        )

    async def _post_json(self, path: str, payload: dict) -> dict:
        headers = {
            **self._headers,
            "Content-Type": "application/json; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        }
        try:
            async with self._session.post(
                BASE_URL + path, json=payload, headers=headers
            ) as resp:
                if resp.status == 401 or resp.status == 403:
                    raise NgemcAuthError("Session expired.")
                text = await resp.text()
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Request to {path} failed: {err}") from err

        # ASP.NET page methods sometimes answer an auth problem with an HTML
        # login page instead of JSON.
        if text.lstrip().startswith("<"):
            raise NgemcAuthError("Session expired (portal returned HTML, not JSON).")
        import json  # local import keeps module import light

        try:
            return json.loads(text)
        except ValueError as err:
            raise NgemcApiError(f"Unexpected response from {path}: {err}") from err

    async def async_get_daily_usage(
        self,
        account: AccountInfo,
        start: date,
        end: date,
    ) -> list[DailyUsage]:
        """Return daily usage between ``start`` and ``end`` (inclusive)."""
        if not self._logged_in:
            await self.async_login()
        payload = {
            "keymbr": account.keymbr,
            "MemberSep": account.member_sep,
            "StartDate": start.strftime("%m/%d/%Y"),
            "EndDate": end.strftime("%m/%d/%Y"),
            "IsEnergy": "false",
            "IsPPM": "false",
            "IsCostEnable": "3",
        }
        data = await self._post_json(DAILY_USAGE_API, payload)
        items = ((data or {}).get("d") or {}).get("Items") or []
        results: list[DailyUsage] = []
        for item in items:
            day = _parse_date(item.get("DAILYTIMESTAMP") or item.get("DAILYTIMESTAMPFORMAT"))
            if day is None:
                continue
            kwh = _to_float(item.get("USEDFROMGRID") or item.get("TOTALENERGY"))
            if kwh is None:
                continue
            results.append(
                DailyUsage(
                    day=day,
                    kwh=kwh,
                    end_reading=_to_float(item.get("ENDREADING")),
                    generation_kwh=_to_float(item.get("TOTALGENERATION")) or 0.0,
                )
            )
        results.sort(key=lambda d: d.day)
        return results

    async def async_interval_available(self, account: AccountInfo) -> bool:
        """Return True when the meter exposes interval (hourly) data."""
        try:
            data = await self._post_json(
                INTERVAL_CHECK_API,
                {"keymbr": account.keymbr, "MemberSep": account.member_sep,
                 "meter": account.meter},
            )
        except NgemcError:
            return False
        result = (data or {}).get("d")
        return bool(result) and str(result).lower() not in ("false", "0", "none", "")

    async def async_get_interval_usage(
        self,
        account: AccountInfo,
        start: date,
        end: date,
    ) -> list[IntervalUsage]:
        """Return interval (hourly) usage, when the meter supports it."""
        if not self._logged_in:
            await self.async_login()
        payload = {
            "keymbr": account.keymbr,
            "MemberSep": account.member_sep,
            "meter": account.meter,
            "StartDate": start.strftime("%m/%d/%Y"),
            "EndDate": end.strftime("%m/%d/%Y"),
            "IntervalType": "H",
            "IsEnergy": "false",
            "IsPPM": "false",
            "IsCostEnable": "3",
        }
        data = await self._post_json(INTERVAL_DATA_API, payload)
        items = ((data or {}).get("d") or {}).get("Items") or []
        results: list[IntervalUsage] = []
        for item in items:
            ts = _parse_datetime(
                item.get("INTERVALTIMESTAMP")
                or item.get("HOURTIMESTAMP")
                or item.get("DAILYTIMESTAMP")
            )
            kwh = _to_float(item.get("USEDFROMGRID") or item.get("TOTALENERGY"))
            if ts is None or kwh is None:
                continue
            results.append(IntervalUsage(start=ts, kwh=kwh))
        results.sort(key=lambda i: i.start)
        return results


def _to_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _parse_date(value: object) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_datetime(value: object) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in (
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%m/%d/%Y",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
