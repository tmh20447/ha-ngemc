# Changelog

## v0.2.3 — Mask the password field

### Changed
- The portal password in the setup and reauthentication forms now uses a password field, so it's hidden as you type and treated as a secret. No functional change.

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed.

## v0.2.2 — Fix the latest day stuck at 0 kWh

### Fixed
- **The newest day could be stored as 0 kWh and never corrected.** The portal lists the latest day as 0 until it's posted, and the integration only ever added days after the newest one it had stored, so that 0 stayed in the Energy dashboard for good. Refreshes now rewrite every day they fetch (from the start of your current bill period), so a day stored early is corrected once the portal posts it, and trailing 0 kWh days are left out until they're posted. "Last day usage" now shows the latest posted day instead of 0.

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed. The stuck day is fixed on the first refresh after updating.

## v0.2.1 — Bill to date

### Added
- **Bill to date** sensor: an estimate of your next bill so far. It is the monthly fixed fee (NGEMC's Grid Support Fee, $26.56 by default) plus the kWh you've used since your last meter read, priced at your last bill's energy rate with the fee taken out. Attributes show the period start, number of days, energy rate and fee.
- **Usage this billing period** sensor: kWh since your last bill's meter read.
- **Monthly fixed fee** setting under **Configure**, in case the fee changes.
- Diagnostics now show whether your meter offers hourly data (`hourly_available`). Hourly usage in the Energy dashboard will come in a later version for meters that have it.

### Fixed
- After the history import, a refresh only re-read the last 21 days but rewrote cost from the start of the newest bill period, so days in between were skipped and the cost total could step backwards. Refreshes now read from the start of the newest bill period.

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed.

## v0.2.0 — Import history in the background

### Fixed
- Setup no longer blocks while two years of history are imported. The import now runs in the background in 30-day chunks, so Home Assistant's startup watchdog can't restart core in a loop on a busy system.

## v0.1.9 — Fix reading your bills

### Fixed
- **v0.1.8 couldn't find any bills, so cost still used the fallback price and the Last bill / Electricity rate sensors showed "unknown".** The Billing History table isn't in the page's HTML; the portal fills it in afterwards from a separate request. The integration now reads that request (`AccountHistoryController.aspx/GetAccountHistory`) directly.
- The one-time recalculation of your cost history now only counts as done once real bills were used. Updating to this version runs it again, so past months line up with your bills.

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed.

## v0.1.8 — Cost from your actual bills

### Changed
- **The cost statistic now comes from your NGEMC bills, not a set price.** The integration reads Billing History from the member portal and prices each day at the all-in rate of the bill that covers it (bill amount ÷ bill kWh), so each month adds up to what you were actually charged, fees and taxes included. Days since your latest bill are estimated at that bill's rate and recalculated when the next bill posts.
- The price under **Configure** is now only a fallback for days no bill covers (for example, usage from before your first bill).
- On the first refresh after updating, the whole cost history is recalculated this way.

### Added
- **Last bill** sensor (amount, with billing date and kWh as attributes) and **Electricity rate** sensor (the last bill's all-in $/kWh).

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed; the Energy dashboard keeps using the same cost statistic.

## v0.1.7 — Diagnostics download

### Added
- **Download diagnostics.** The integration's menu now has **Download diagnostics**. It includes the integration's settings and the last few raw daily records from the NGEMC portal, with your username, password, account, meter and address redacted. Attach it when reporting a problem; it also shows which fields (such as billed cost) the portal returns for your account.

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed.

## v0.1.6 — Fix the price setting

### Fixed
- **Configure failed with "Config flow could not be loaded: 400: Bad Request".** The price field used a step of 0.00001, below the minimum Home Assistant's number selector accepts (0.001), so the options form couldn't load. It now accepts a price to any precision.

### Upgrading
Update through HACS and restart Home Assistant. No other changes; your cost history is kept.

## v0.1.5 — Energy cost tracking

### Added
- **Cost statistic for the Energy dashboard.** Alongside `NGEMC energy …`, the integration now imports `NGEMC energy cost …` (daily kWh × your price). Pick it under the grid connection's **Cost tracking → Use an entity tracking the total costs**. On first run after updating, it backfills cost for your full usage history.
- **Price option.** **Configure** on the integration sets the price per kWh. Default $0.1104 (NGEMC RS energy charge 8.518¢ + ~2.52¢ monthly fuel cost). A new price applies to days imported after you save it.
- **Re-login prompt.** If NGEMC rejects your password, Home Assistant now shows a repair asking you to sign in again, instead of failing silently in the log.

### Fixed
- Declares its dependency on Home Assistant's recorder, which the hassfest validator requires.

### Upgrading
Update through HACS and restart Home Assistant, then add the cost statistic to your Energy dashboard grid connection.

## v0.1.4 — Fix Energy statistics import on current Home Assistant

### Fixed
- **Usage never reached the Energy dashboard ("Statistics metadata must specify mean_type").** Current Home Assistant releases require `mean_type` and `unit_class` on imported statistics and no longer accept the old `has_mean` flag. The integration now sends both, so your daily kWh history imports.

### Changed
- Minimum Home Assistant version raised to 2025.11.0, the first release that supports these statistics fields.

### Upgrading
Update through HACS and restart Home Assistant. The first refresh after the update backfills up to two years of daily usage.

## v0.1.3 — Fix setup crash, add icon

### Fixed
- **Setup crashed with `NameError: name 'session' is not defined`.** v0.1.2 renamed the updater's HTTP session but left one reference under the old name, so the integration failed before it could sign in. That reference now points at the private session.

### Added
- **Integration icon.** A bundled icon (`custom_components/ngemc/brand/`) now shows in Home Assistant's integration list, in HACS and on GitHub.

### Upgrading
Update through HACS and restart Home Assistant. No setup changes are needed.

## v0.1.2 — Fix setup sign-in failure

### Fixed
- **Setup failing with "Incorrect username or password" right after a successful sign-in.** The config flow and the background updater shared Home Assistant's global HTTP session, so the flow's portal cookies were still there when the updater signed in again. The NGEMC portal sent that second sign-in back to the login page, which the integration read as bad credentials.

### Changed
- The integration now uses its own private HTTP session and cookie jar. It no longer touches cookies that belong to other integrations.
- Each sign-in starts from a clean cookie jar, so an expired portal session can't block a fresh login.
- The session is closed when the integration unloads or fails to set up.

### Upgrading
Update through HACS and restart Home Assistant. Your existing entry and credentials are kept, so you don't need to set it up again.

## v0.1.1 — Login fix
- Login now sends the portal's real Sign In button and detects success by the redirect away from the login page.
- Earlier work in this release: uses the `/Customer-Login` page, primes the portal session before signing in, sends Referer/Origin headers, and adds diagnostic logging.

## v0.1.0 — Initial release
- Signs in to the NGEMC member portal and imports daily kWh usage as external statistics for the Energy dashboard.
