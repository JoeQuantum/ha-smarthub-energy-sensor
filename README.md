# SmartHub electricity for Home Assistant

**Development build 2.3.0b1** on [feature/validated-imports](https://github.com/JoeQuantum/ha-smarthub-energy-sensor/tree/feature/validated-imports). The default branch retains [upstream](https://github.com/gagata/ha-smarthub-energy-sensor) v2.2.0. This fork uses the unofficial NISC SmartHub web service. Providers differ in report timing, units and meter layout.

Use the hourly import statistics for the Energy dashboard. The integration waits for complete days in the utility's time zone. Data can arrive a day or more after the meter recorded it.

## What you get

| Output per service location | Where to use it |
| --- | --- |
| Hourly usage and optional return in kWh | Energy dashboard grid consumption and return. These external statistics appear after the first successful import. |
| Daily usage and optional return in kWh | A separate series for daily comparisons. Adding both hourly and daily usage to a single total would double count the same energy. |
| Daily cost in USD, when verified | A separate external statistic. Requires one explicit USD series with matching daily timestamps. No tariff or delivery charge is inferred. |
| Monthly usage | A sensor for the latest SmartHub monthly summary. Its reporting period may differ from the billing cycle. It has no cumulative state class. |
| Latest hourly interval | Start time of the latest saved interval. The attribute `last_sync_had_errors` flags failed reports in the last batch. |
| Usage data stale | A problem sensor for automations. Its age is measured from the end of the last saved hour. No notifications are sent automatically. |

## Try the beta in isolation

Use a disposable Home Assistant instance with Recorder enabled. Tested with Home Assistant 2026.10.0 and Python 3.14. Upstream and this fork share the `smarthub` domain and statistic IDs. Do not install both together. A normal HACS installation of the default branch will miss this beta.

1. [Download the development branch](https://github.com/JoeQuantum/ha-smarthub-energy-sensor/archive/refs/heads/feature/validated-imports.zip). Copy only `custom_components/smarthub` into the test instance's `config/custom_components` directory. Restart that test instance.
2. In **Settings → Devices & services → Add integration**, select **SmartHub Coop Energy**. Enter the login email, password, numeric account number, and exact utility hostname such as `example.smarthub.coop`. Confirm the utility time zone. A TOTP seed is optional for supported authenticator accounts.
3. Wait for a complete report. In **Developer tools → Statistics**, look for `smarthub:smarthub_energy_sensor_<account>_<location>`. Compare at least one complete local day to the utility portal before selecting it under **Energy → Electricity grid**. Return statistics use `energy_return`. Daily variants include `_daily`.
4. Compare historical totals after a second refresh. An unchanged portal day should retain the same total. If data is missing, check the latest interval, the sync error attribute, and the portal's actual publication time.

| Setting | Default | Behavior |
| --- | --- | --- |
| Poll interval | 360 minutes | Configurable from 15 to 1440 minutes. Frequent polling cannot make the utility publish earlier. |
| Initial history | 7 days | Range 2 to 90 days. Applies to an empty series. Existing series resume from Recorder. A large backlog takes multiple polls. |
| Stale threshold | 54 hours | Range 2 to 168 hours. Allows a day of provider delay, a complete local day and one default polling interval. Rechecked every 15 minutes. |

Reconfigure to change credentials or polling options. Re-enter the TOTP seed if you still use one. The account, tenant and time zone stay fixed to avoid mixing histories. New setups default to the Home Assistant time zone. Older entries without a time zone retain GMT.

## Limits and privacy

- The client logs in and reads locations and usage. It does not perform payments or change utility settings. Login uses HTTPS with a single `*.smarthub.coop` tenant label and redirects disabled.
- Home Assistant stores credentials and any authenticator seed in the config entry. Protect backups accordingly. Local statistics contain account and service location identifiers. Remove those identifiers from screenshots and never post tokens, raw responses or browser captures.
- One account per entry. Active electric locations are discovered at setup. A second entry with the same account number is blocked because the inherited statistics do not include the tenant name.
- One unambiguous incoming register per location, with an optional outgoing register, or a signed net stream. Multiple incoming meters, other industries, alternative portals and interactive MFA challenges are outside this beta.
- A missing series, gap, partial day or ambiguous mapping can delay imports. Existing statistics are retained. The importer cannot repair previously corrupted totals or reconstruct a missing interval. Fresh entity IDs may require updating existing cards or automations. Back up the full database before considering a migration. Removing code alone will not roll back imported statistics.
- Tested with synthetic responses in an isolated Home Assistant test environment. Live authentication and end-to-end behavior vary by utility and remain unverified for this build.

## Development

In a fresh Python 3.14 environment, install the matching test dependencies and run the offline tests.

```sh
python -m pip install 'pytest-homeassistant-custom-component==0.13.375' 'pyotp==2.9.0' pytest-socket
python -m pytest --disable-socket --allow-unix-socket tests
python .github/scripts/test_bump_version.py
python scripts/build.py
python scripts/smoke_test.py dist/smarthub-2.3.0b1.zip
```

The build script validates Python and JSON, checks English translations and verifies every archived file. It writes `dist/smarthub-2.3.0b1.zip` with just the component and MIT license. [Read the upstream review and design decisions](UPSTREAM_REVIEW.md) before changing the importer.
