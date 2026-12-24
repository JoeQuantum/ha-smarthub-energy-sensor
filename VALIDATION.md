# SmartHub 2.3.0rc2 validation

**Decision on December 24, 2026 UTC** — continue isolated testing. Hold production deployment pending a comparison with the SmartHub display and observation across a real publication delay. This review started from [0e5a855](https://github.com/JoeQuantum/ha-smarthub-energy-sensor/commit/0e5a855b7ee2886e39ad85b7494526fb7cd28c68). No utility credentials or customer reports are included in the tests or build.

## Findings in priority order

| Risk | Candidate behavior | Remaining limit |
| --- | --- | --- |
| Missing fall interval | Split OPALCO hourly requests at the second Pacific 1 a.m. Validate both reports and require the same forward register. Preserve both values even if they are equal. | Other OPALCO register layouts require validation. An invalid split blocks that hourly window. Existing history outside the overlap is unchanged. |
| Incorrect cumulative history | A timestamp alone could confirm a failed correction. The importer now verifies every affected state and sum, skips unchanged windows, checks saved units and compares the anchor with the preceding row. | The check cannot establish the integrity of an entire legacy database. External statistics writes are separate operations. Review prior corruption offline. |
| Incorrect register, location or currency | Reject contradictory nested scope or units, unmapped series, missing directions, a missing previously recorded return register, and conflicting legacy account entries. Ignore inactive services and isolate the selected account before parsing locations. | A provider can omit identifying fields. A signed net reading at daily resolution can differ from summed hourly import and export. No automatic migration for ambiguous IDs. |
| Delayed reports and restarts | Do not request history before a lone first saved day during recovery. Show the actual last committed hour after a later window fails. Expire the monthly summary at utility month rollover. | The first requested day must be available. Shorten initial history on an empty series if the service is new. Corrections older than the moving overlap require separate review. |
| Session handling | Reauthenticate once on a protected 401. Avoid reusing a TOTP window across setup and validation. Use isolated cookie jars with HA-managed connections. Do not log failed responses. | Actual provider MFA, bearer lifetime and error semantics require a live test. Credentials remain sensitive in HA storage. |
| Packaging and reproducibility | HACS requires an issue tracker. The manifest now supplies one. Pin the HA test helper and its compatible Bluetooth dependency. Test the extracted ZIP against real Recorder and Energy APIs. | The HACS manifest schemas and layout were checked locally. Installation from a published HACS release remains untested. |

## Offline evidence

The original 73 tests passed on HA 2026.10.0 and 2026.10.4 after pinning `habluetooth==7.1.2` from HA's Bluetooth manifest. Version 10.0.1 removed a helper the pytest fixture patches. The beta ZIP passed the original smoke checks on 2026.10.0, 2026.10.4, 2026.11.1 and 2026.12.3. Python was 3.14.10. PyPI listed 2026.12.3 as the stable HA release at validation time.

| Candidate check | Result |
| --- | --- |
| Pytest on HA 2026.10.0 and 2026.10.4 | 136 passed on each, including 16 standalone probe tests and 16 cases covering the OPALCO split and its boundaries. Helper versions 0.13.371 and 0.13.375 respectively. |
| Release script | All five tests passed. The isolated promotion input check accepts only numeric alpha tags. No release workflow was dispatched. |
| Packaged component on HA 2026.10.0, 2026.11.1 and 2026.12.3 | Each passed setup via the user form, polling, state checks, delayed recovery, replay, correction, two HA boots, bearer renewal, reauthentication and unload. |
| Recorder and Energy | SQLite persisted across boots. Hourly changes matched the synthetic local intervals. Daily changes matched both resolutions. HA's grid source schema and Energy preferences validator accepted the hourly statistic. No ambiguous cost statistic was written. |
| Rendered dashboard | In a separate loopback-only Core 2026.12.3 trial with frontend 20261125.7, Chromium displayed 24 hourly bars and the expected synthetic 33 kWh for the prior Pacific day. The grid total counted that source once. |
| Metadata and build | HA 2026.12.3 hassfest reported zero invalid integrations. HACS integration, category and repository manifest schemas passed. Ruff passed for the component and scripts. Rebuilding the allowlisted ZIP produced the same SHA-256. |

The synthetic Pacific-time smoke run started with 48 hours over two days and 66 kWh. An unchanged replay preserved them. A late day and a 2 kWh correction yielded 72 hours, three days and 101 kWh. The second boot checked persisted statistics **before** polling again. Separate tests cover 23-hour and 25-hour days, daily corrections at both DST changes, a dropped correction with unchanged endpoints and a seven-day catch-up. The synthetic service replaces the HTTP exchange. The smoke test does not exercise provider TLS, the browser UI or a physical meter.

Run the [development commands](README.md#development) for the pinned suite. To repeat the current stable smoke check, use another clean Python 3.14 environment in the repository root.

```sh
python -m pip install homeassistant==2026.12.3 pyotp==2.9.0 pytest-socket==0.8.1
python scripts/build.py
python scripts/smoke_test.py dist/smarthub-2.3.0rc2.zip
```

The smoke script disables network sockets except local Unix sockets and removes the temporary configuration after the run. To check the other versions, substitute the corresponding HA pin in a new environment. The pytest helper pins an older Core, so the packaged smoke test uses HA directly.

## Live OPALCO results

The authenticated tests used SmartHub's Usage Explorer API. The test harness supplied credentials in memory, routed HTTPS through the Cloud proxy with certificate verification enabled and used a temporary, private HA configuration and SQLite database. It removed both after testing. No production instance participated.

| Check | Evidence and limits |
| --- | --- |
| Time alignment | The hourly and daily labels matched local time encoded as UTC milliseconds. Grouping at Pacific midnight agreed better with the daily reports than shifting by one or eight hours in either direction. A current-day request showed a publication lag. |
| Daily comparison | Each resolution retained its original values. Some sums exceeded the probe's strict 0.005 kWh threshold. The sampled differences stayed within 0.05 kWh. Independently rounding intervals and daily totals to hundredths could account for this. The provider's rounding method remains unconfirmed. The probe still flags these differences. |
| Clock changes | The spring report skipped the missing hour. During fall, a single request returned only 24 labels on a 25-hour day. Its shortfall exceeded the possible error from rounding to hundredths. Adjacent requests ending and starting at the second 1 a.m. recovered both readings. RC2 verified 73 distinct UTC hours over the three-day fall window, with no interpolated values. |
| Packaged RC2 | Core 2026.12.3 used the extracted ZIP for account validation, setup, hourly, daily and monthly reports, sensors, Energy validation and unload. Recorder states, changes and cumulative sums matched the inputs. The second boot checked persisted statistics before polling. Replay left the rows unchanged. |
| Recovery and authentication | Feeding an initial subset and then the complete fall report into separate disposable statistics verified catch-up and replay. A 401 injected locally before sending a read triggered a fresh live sign-in and a successful report. No invalid token was sent to force rejection. Natural expiry, corrections and a delayed day becoming available still need observation. |
| Currency | Both COST reports used an energy unit and lacked an explicit currency. No USD statistic was imported. |

The browser test used synthetic data. The live comparison did not inspect the signed-in SmartHub browser charts. Before deployment, confirm interval boundaries there, reconcile the differences and observe scheduled recovery through a publication cycle. Never add both hourly and daily consumption to Energy.

## Live OPALCO acceptance checklist

1. Use an isolated machine, the test environment above and a private terminal. Run `python -m scripts.check_opalco --prompt` from this checkout. Append `--use-env-proxy` if a trusted HTTPS proxy is required. This flag stops before prompting if no HTTPS proxy applies. The hidden prompts ignore existing credential variables. Leave the optional TOTP seed blank unless the account already uses supported authenticator MFA. For unattended tests, omit `--prompt` and provide protected runtime bindings named `OPALCO_EMAIL`, `OPALCO_PASSWORD`, `OPALCO_ACCOUNT_ID` and optionally `OPALCO_TOTP`. The client requires actual runtime values for form encoding, account matching and optional code generation. Network-only placeholders cannot supply all these inputs. Never put secrets in command arguments, shell history, source files, issues or chat.
2. The check uses the fork's client against the fixed OPALCO tenant, reads one active electric location and requests three preceding Pacific calendar days. It prints counts, age of the last complete day and whether an explicitly denominated daily USD series passed validation. Exit 0 means matching import series identifiers, consistent return register presence, identical coverage and daily import differences within 0.005 kWh. Exit 1 flags differences to examine, including independent rounding or delayed publication. Exit 2 means no conclusion. The check writes no utility data to disk and does not connect to HA.
3. Install the [candidate in disposable HA](README.md#install-in-a-disposable-instance). Compare several complete days with the portal's date-selected usage, including individual nonzero hours near midnight. Confirm whether each label marks interval start or end. Compare changes in cumulative sums, never the sum of cumulative values. Match the same dates, meter and direction. Unbilled usage may cover a different period.
4. Check the first and last hours in Pacific time and verify both DST transitions if provider history is available. A repeated local hour must map to two distinct UTC hours. A shifted profile, unexplained difference or missing interval blocks deployment.
5. Observe at least one late day through publication. Compare a second poll, a test restart and subsequent scheduled sign-in. Check the stale sensor, latest saved hour and sync flag. Verify corrections when naturally available. Never force a credential failure or change utility settings to exercise a test.
6. Inspect the rendered Energy graph after restart. Verify that it uses only the hourly consumption statistic and the correct local date. Keep logs, screenshots and history private. Record only redacted pass or fail results. Follow the [rollback instructions](README.md#roll-back) if any history diverges.

### Troubleshooting the private comparison

- **No request sent** means local input validation failed. Check for missing fields, repeated runtime bindings, network placeholders and pasted line breaks. Use hidden terminal prompts if necessary.
- **Sign-in could not be confirmed** means the client could not establish authorization. An HTTP 200 alone does not prove a successful sign-in. Check the supplied credentials and the portal's usual verification method privately before trying again. Avoid repeated attempts.
- **Could not select one supported active electricity location** means the configured account and service metadata need review. Do not switch to an arbitrary account or pick the first location.
- **Could not match the reported registers** means the hourly and daily reports cannot be compared safely. Verify the meter selection in the portal even if the totals look similar.

## Cost decision

A COST block labeled KWH is insufficient evidence of dollars. Keep OPALCO cost tracking off. An explicitly matched daily USD series still needs reconciliation against the same billing period to establish which charges it includes.

HA 2026.12.3 [rejects fixed or entity prices for an external energy statistic](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/components/energy/data.py). A tariff estimate would need a separate, clearly labeled cost statistic linked through `stat_cost`. No rate or cost estimate is enabled.

### OPALCO residential tariff assessment

The following rates apply to standard residential Tariff R only. A forward meter alone does not establish the customer's rate class. See OPALCO's [2026 tariffs](https://www.opalco.com/wp-content/uploads/2026/03/2026-Tariffs-2.pdf) on pages 4, 17 and 18 and [2027 tariffs](https://www.opalco.com/wp-content/uploads/2026/12/2027-Tariffs.pdf) on pages 4, 16 and 17.

| Effective date | Service access per full billing period | Block 1 per kWh | Block 2 per kWh | Block 3 per kWh | Energy Assistance per kWh |
| --- | ---: | ---: | ---: | ---: | ---: |
| January 1, 2026 | $67.58 | $0.1395 | $0.1586 | $0.1831 | $0.00099 |
| January 1, 2027 | $76.14 | $0.1447 | $0.1650 | $0.1910 | $0.00150 |

For May through September billing periods, the first block covers 2,000 kWh. For October through April it covers 4,000 kWh. The next 1,000 kWh falls in block 2, then block 3 applies. The utility defines seasons by billing period. Confirm actual meter-read boundaries and tariff transitions before assigning hourly costs.

For a hypothetical 3,500 kWh in a 2026 summer billing period, the base energy calculation is 2,000 × $0.1395 + 1,000 × $0.1586 + 500 × $0.1831 = **$529.15**. In a 2026 winter billing period all 3,500 kWh fit in the first block, or **$488.25**. Both figures exclude access, assistance and other bill items.

A separate energy-only estimate is feasible with a confirmed tariff and a complete billing period. Calculate each interval's cost as the difference between the tiered charges before and after adding its kWh. Recompute through the end of that billing period if an earlier reading changes because later usage can move between blocks. Never reset at calendar midnight on the first of the month unless it is the actual billing boundary.

A full bill also depends on the monthly Energy Charge Adjustment, which may be a surcharge or credit and cannot be derived from an individual meter. Verify fixed charges, applicable riders, taxes and credits separately. Confirm the class, rate changes, any proration and multiple final bills privately before enabling an estimate. Do not use Tariff R for time-of-use, distributed generation or commercial service without verifying the applicable schedule.

## Release boundary

Do not use the inherited alpha release workflows for this candidate. One targets master and promotion accepts only alpha tags. A tag push can publish a release. This candidate is built locally without a tag. The fork preserves the upstream history keys and carries no automatic database migration.
