# SmartHub electricity for Home Assistant

**2.3.0rc2 is an unpublished candidate for isolated testing.** [Development branch](https://github.com/JoeQuantum/ha-smarthub-energy-sensor/tree/feature/validated-imports) · [Upstream project](https://github.com/gagata/ha-smarthub-energy-sensor) · [Validation and deployment checklist](VALIDATION.md)

This custom integration reads electricity use from the unofficial NISC SmartHub web service. Use the **hourly kWh statistic** for grid consumption in Home Assistant Energy. Publication can lag by a day or more. The importer waits for complete local days. The packaged candidate passed a read-only OPALCO trial in disposable Home Assistant. Review [the live results and remaining checks](VALIDATION.md#live-opalco-results) before considering production.

## Install in a disposable instance

Use Home Assistant 2026.10.0 or later with Recorder enabled and a separate database. The fork and upstream share the `smarthub` domain and historical IDs. Install only one copy. Keep production config, automations and integrations out of the test instance.

1. Extract the verified `smarthub-2.3.0rc2.zip` or [download the development branch](https://github.com/JoeQuantum/ha-smarthub-energy-sensor/archive/refs/heads/feature/validated-imports.zip). Copy the complete `custom_components/smarthub` directory into the test configuration. Confirm the path ends in `config/custom_components/smarthub/manifest.json` and its version is `2.3.0rc2`. Restart the test instance.
2. In **Settings → Devices & services → Add integration**, select **SmartHub Coop Energy**. Enter the login email, password, numeric account number, exact utility hostname and utility time zone. For OPALCO use `opalco.smarthub.coop` and `America/Los_Angeles`. For authenticator accounts the optional TOTP field takes the seed, never a short-lived code.
3. Wait for a complete report. Look under **Developer tools → Statistics** for `smarthub:smarthub_energy_sensor_<account>_<location>`. Compare complete days and individual local hours against the portal. In **Energy → Electricity grid**, select just that hourly series for consumption. Leave cost tracking off for OPALCO. Choose a published day in Energy. Today's graph can be empty even after a successful import.
4. After another poll and a test restart, verify the same dates and totals. Follow [the validation checklist](VALIDATION.md) before considering a deployment.

**HACS** can use this repository as a custom **Integration**. The candidate is on a feature branch. Installing the default branch will fetch different code. Until an approved release tag exists, use the manual method above. Once tagged, add `https://github.com/JoeQuantum/ha-smarthub-energy-sensor` in **HACS → Custom repositories**, show prereleases if needed, select the exact approved version and verify the manifest before restarting. HACS uses the component directory in the repository. The manual ZIP includes that directory and the license.

## What you get

| Output per active service location | Use |
| --- | --- |
| Hourly usage and optional return, kWh | External statistics for Energy. Return uses `smarthub:smarthub_energy_return_sensor_<account>_<location>`. |
| Daily usage and optional return, kWh | Independent SmartHub report for comparison. Daily IDs include `_daily` before the account. Adding both resolutions to a total would count energy twice. |
| Daily cost, USD | Optional external statistic `smarthub:smarthub_cost_usd_sensor_daily_<account>_<location>`. Requires explicit USD with consistent labels and matching dates. No tariff is inferred. |
| Monthly usage | Latest same-month summary. It can differ from the billing period. It expires at the next utility month and has no cumulative state class. |
| Latest hourly interval | Start of the last saved hour. The attribute `last_sync_had_errors` flags a failed report in the latest completed batch. |
| Usage data stale | Problem sensor measured from the end of the last saved hour. Rechecked every 15 minutes. No automatic notifications. |

### Settings

| Setting | Default | Range and behavior |
| --- | --- | --- |
| Poll interval | 360 minutes | 15 to 1440 minutes. Polling faster cannot make the utility publish sooner. |
| Initial history | 7 days | 2 to 90 days for empty histories. Existing series resume from Recorder. A large backlog takes several polls. |
| Stale threshold | 54 hours | 2 to 168 hours. Allows one day of lag, a complete day and one default poll interval. |

Use **Reconfigure** to change credentials or settings. Re-enter the seed if still needed. The account, tenant and utility zone stay fixed to protect historical data. New setups default to HA local time. Older entries without a zone retain GMT. HA's display zone controls daily chart boundaries, so align it with the utility in the test instance.

## Limits and privacy

- HTTPS requests are limited to a single tenant under `smarthub.coop`, with redirects disabled. The client signs in and reads service locations and reports. It performs no account updates or payments. A protected request receiving 401 can renew once. A denied login, repeated 401 or 403 requires reauthentication.
- HA stores credentials and any authenticator seed in the config entry. Protect its configuration and backups. Local statistic IDs include the account and location. Never post those IDs, raw responses, tokens, histories, debug dumps or portal captures.
- One account per entry. Legacy IDs omit the tenant. Duplicate account numbers block setup even across tenants. Never reuse an existing history for another utility. Supported location IDs contain lowercase ASCII letters and digits.
- A forward or total register, optionally with a return or reverse register, or one signed net stream is supported. A complete directional pair takes precedence over net. Ambiguous mappings and missing previously recorded return registers stop the affected import. Net-only reports cannot recover simultaneous import and export within one interval.
- The client interprets meter labels as local wall time encoded as UTC milliseconds. A utility supplying absolute UTC instants may be incompatible. Repeated fall-back hours must both be present in order. Gaps, missing units and incomplete data can delay imports.
- OPALCO can collapse both occurrences of 1 a.m. into one label in a single fall report. With `America/Los_Angeles`, RC2 splits the hourly request at the second 1 a.m. and validates the two responses together. This path supports a single forward register. It never estimates a missing hour from the daily total. An earlier installation with a gap outside the overlap needs separate review.
- The importer revisits two local days, checks the boundary with older history and confirms saved intervals. Each refresh allows up to three windows per resolution per location. Older corrections and corrupt historical sums need separate review. Writes across series are not atomic. Large logins poll sequentially.
- If reports stop, check portal availability, the latest interval, sync errors and HA reauthentication notices. A valid zero day is allowed. Missing consumption is never replaced with zeros.

## Roll back

Before an upgrade, retain the previous component and a tested, consistent backup of the HA configuration and Recorder database, including any external database. Record your Energy source selections. Disable the integration to stop further imports. Restore the previous component directory as a unit and restart the test instance. If entries, statistics or Energy preferences need reversal, restore the matching configuration and database together. Restoring a database also rolls back unrelated changes since the backup. Removing the integration alone leaves external statistics behind. For a disposable trial, discard the test instance and its separate database.

## Development

Use a fresh Python 3.14 environment. The test helper pins HA 2026.10.4. The separate smoke test also runs on 2026.10.0, 2026.11.1 and 2026.12.3.

```sh
python -m pip install -r requirements-test.txt
python -m pytest --disable-socket --allow-unix-socket tests
python .github/scripts/test_bump_version.py
python scripts/build.py
python scripts/smoke_test.py dist/smarthub-2.3.0rc2.zip
```

The allowlisted build checks Python, JSON, English translations and archive contents. [Validation notes](VALIDATION.md) cover the offline environments, optional live check and cost assessment. See also [the upstream review](UPSTREAM_REVIEW.md).
