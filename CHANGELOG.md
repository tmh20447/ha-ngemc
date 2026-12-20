# Changelog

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
