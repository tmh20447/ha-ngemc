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
    ACCOUNT_HISTORY_PATH,
    BASE_URL,
    BILL_HISTORY_API,
    DAILY_USAGE_API,
    INTERVAL_CHECK_API,
    INTERVAL_DATA_API,
    LOGIN_PATH,
    USAGE_HISTORY_PATH,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

_INPUT_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_ATTR_RE = re.compile(r"""(\w[\w:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


class NgemcError(Exception):
    """Base error for the NGEMC client."""


class NgemcAuthError(NgemcError):
    """Raised when authentication fails (bad credentials or login changed)."""


class NgemcInvalidCredentials(NgemcAuthError):
    """Raised when the portal rejects the username or password."""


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
class Bill:
    """One bill from the portal's Billing History."""

    billing_date: date
    read_date: date
    kwh: float
    amount: float
    bill_type: str

    @property
    def rate(self) -> float | None:
        """Effective all-in price per kWh (fees and taxes included)."""
        return self.amount / self.kwh if self.kwh > 0 and self.amount > 0 else None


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
    submit_value: str = ""
    submit_is_primary: bool = False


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


def _origin(url: str) -> str:
    """Return ``scheme://host`` for ``url`` (used for the Origin header)."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _build_login_form(page_html: str, action_url: str) -> _Form:
    """Collect every hidden field and locate the username/password/submit controls."""
    form = _Form(action=action_url)
    for attrs in _parse_inputs(page_html):
        name = attrs.get("name")
        if not name:
            continue
        itype = (attrs.get("type") or "text").lower()
        ident = (attrs.get("id") or name).lower()

        # Carry every hidden/state field verbatim. Submit buttons are handled
        # separately below: a browser posts only the *one* button it clicked,
        # so blindly forwarding all of them (e.g. the MFA/secondary buttons)
        # makes DNN run the wrong handler and the login silently no-ops.
        if itype == "hidden" or name.startswith("__"):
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

        if itype == "submit":
            name_l = name.lower()
            value = attrs.get("value", "")
            if name_l.endswith("mfalogin") or name_l.endswith("button1"):
                # MFA / secondary submit buttons: never use for the password step.
                pass
            elif (name_l.endswith("btnlogin") or ident.endswith("cmdlogin")):
                if not form.submit_is_primary:
                    form.submit_field = name
                    form.submit_value = value
                    form.submit_is_primary = True
            elif not form.submit_field and (
                "login" in (value.lower() + ident) or "sign in" in value.lower()
            ):
                form.submit_field = name
                form.submit_value = value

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
        # Last few raw daily records, kept for the diagnostics download.
        self.last_daily_items: list[dict] = []

    @property
    def _headers(self) -> dict[str, str]:
        return {"User-Agent": USER_AGENT}

    async def async_login(self) -> None:
        """Perform the DNN forms login, populating the session cookie jar."""
        login_url = BASE_URL + LOGIN_PATH
        origin = _origin(BASE_URL)
        # Start every login from a clean slate. A leftover (possibly expired)
        # DNN session makes the portal bounce the POST back to the login page,
        # which looks exactly like rejected credentials. This client always
        # owns a private cookie jar, so clearing it touches nothing else.
        self._session.cookie_jar.clear()
        self._logged_in = False
        try:
            # Prime the DNN session so the login page issues the ASP.NET
            # session + antiforgery cookies the POST is validated against.
            async with self._session.get(
                BASE_URL + "/", headers=self._headers, allow_redirects=True
            ):
                pass
            async with self._session.get(
                login_url, headers=self._headers, allow_redirects=True
            ) as resp:
                page = await resp.text()
                action = str(resp.url)
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Could not reach the NGEMC portal: {err}") from err

        form = _build_login_form(page, action)
        if not form.username_field or not form.password_field:
            raise NgemcAuthError(
                "Could not locate the login form on the NGEMC portal "
                "(the site layout may have changed)."
            )

        data = dict(form.fields)
        data[form.username_field] = self._username
        data[form.password_field] = self._password
        data["__EVENTTARGET"] = ""
        data["__EVENTARGUMENT"] = ""
        if form.submit_field:
            data[form.submit_field] = form.submit_value or "Sign In"

        headers = {
            **self._headers,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": login_url,
            "Origin": origin,
        }
        try:
            async with self._session.post(
                form.action, data=data, headers=headers, allow_redirects=True
            ) as resp:
                await resp.text()
                final_url = str(resp.url)
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Login request failed: {err}") from err

        # A successful DNN login redirects away from the login page. Rejected
        # credentials re-render the login page at the same URL, so "still on
        # the login page" is the reliable failure signal — the portal keeps us
        # authenticated via the ASP.NET session, not a named auth cookie.
        login_marker = LOGIN_PATH.strip("/").lower()
        if login_marker and login_marker in final_url.lower():
            raise NgemcInvalidCredentials("Incorrect username or password.")
        self._logged_in = True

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

    async def async_get_bills(self) -> list[Bill]:
        """Read Billing History, oldest first.

        The Account History page fills its table from
        ``AccountHistoryController.aspx/GetAccountHistory``; the identifiers that call
        needs (key, mbrSep, param422, isPPM) are JavaScript variables on that page.
        """
        if not self._logged_in:
            await self.async_login()
        try:
            async with self._session.get(
                BASE_URL + ACCOUNT_HISTORY_PATH, headers=self._headers, allow_redirects=True
            ) as resp:
                page = await resp.text()
        except aiohttp.ClientError as err:
            raise NgemcApiError(f"Could not load the billing history page: {err}") from err

        def js_var(name: str) -> str:
            match = re.search(rf"var\s+{name}\s*=\s*'([^']*)'", page)
            return match.group(1) if match else ""

        key, mbr_sep = js_var("key"), js_var("mbrSep")
        if not key or not mbr_sep:
            raise NgemcApiError("Could not read the billing history identifiers (portal changed?).")
        payload = {
            "key": key,
            "mbrSep": mbr_sep,
            "date": "",
            "from": "pageLoad",
            "param422": js_var("param422"),
            "isPPM": js_var("isPPM") or "0",
        }
        data = await self._post_json(BILL_HISTORY_API, payload)
        body = (data or {}).get("d")
        if isinstance(body, str):
            import json  # local import keeps module import light

            try:
                body = json.loads(body)
            except ValueError:
                body = {}
        items = (((body or {}).get("BillHistory") or {}).get("HistoryItems")) or []
        return parse_bill_items(items)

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
        self.last_daily_items = list(items[-3:])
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


def parse_bill_items(items: list[dict]) -> list[Bill]:
    """Turn the history API's bill items into bills, oldest first."""
    bills: list[Bill] = []
    for item in items:
        b_date = _parse_date(item.get("BillingDate"))
        r_date = _parse_date(item.get("MeterReadDate"))
        kwh = _to_float(item.get("TotalKwh") or item.get("NetKWH"))
        amount = _to_float(str(item.get("Balance") or "").replace("$", ""))
        if b_date is None or r_date is None or kwh is None or amount is None:
            continue
        bills.append(Bill(b_date, r_date, kwh, amount, str(item.get("BillType") or "").upper()))
    bills.sort(key=lambda b: (b.read_date, b.billing_date))
    return bills


def parse_bills(page_html: str) -> list[Bill]:
    """Parse the Billing History table into bills, oldest first."""
    bills: list[Bill] = []
    seen: set[tuple] = set()
    for row in _ROW_RE.findall(page_html):
        cells = [
            html.unescape(_TAG_RE.sub(" ", c)).replace("\xa0", " ").strip()
            for c in _CELL_RE.findall(row)
        ]
        cells = [" ".join(c.split()) for c in cells]
        # Find the run: billing date, due date, read date, kWh, type, $amount
        for i in range(len(cells) - 5):
            billing, _due, read, kwh, btype, amount = cells[i : i + 6]
            b_date, r_date = _parse_date(billing), _parse_date(read)
            if b_date is None or r_date is None or _parse_date(_due) is None:
                continue
            if not amount.lstrip("-").startswith("$"):
                continue
            kwh_val = _to_float(kwh)
            amt_val = _to_float(amount.replace("$", ""))
            if kwh_val is None or amt_val is None:
                continue
            key = (b_date, r_date, kwh_val, amt_val)
            if key not in seen:
                seen.add(key)
                bills.append(Bill(b_date, r_date, kwh_val, amt_val, btype.upper()))
            break
    bills.sort(key=lambda b: (b.read_date, b.billing_date))
    return bills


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
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S"):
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
