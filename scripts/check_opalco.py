"""Opt-in live comparison. Read only. No Home Assistant instance or file output."""

import asyncio
import logging
import os
import sys
import warnings
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from getpass import GetPassWarning, getpass
from math import fsum, isclose
from zoneinfo import ZoneInfo

from custom_components.smarthub.api import Aggregation, SmartHubAPI
from custom_components.smarthub.exceptions import (
    SmartHubAuthenticationError,
    SmartHubConfigError,
    SmartHubConnectionError,
    SmartHubDataError,
)

ZONE = ZoneInfo("America/Los_Angeles")
HOST = "opalco.smarthub.coop"


def credentials():
    """No command-line secrets, echoed input, files or fallback to other accounts."""
    names = ("OPALCO_EMAIL", "OPALCO_PASSWORD", "OPALCO_ACCOUNT_ID", "OPALCO_TOTP")
    if any(k in os.environ for k in names):
        values = [os.environ.get(k, "") for k in names]
    elif sys.stdin.isatty():
        values = [
            getpass(k + (" (optional seed)" if k == names[-1] else "") + "> ")
            for k in names
        ]
    else:
        raise SmartHubConfigError
    if not all(values[:3]) or not values[2].isascii() or not values[2].isdigit():
        raise SmartHubConfigError
    return values


async def compare(api, now):
    """Compare published local days only. Never display meter data or identifiers."""
    locations = await api.get_service_locations()
    if len(locations) != 1:
        raise SmartHubConfigError
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=3)
    hourly = await api.get_energy_data(locations[0], Aggregation.HOURLY, start, end)
    daily = await api.get_energy_data(locations[0], Aggregation.DAILY, start, end)
    groups = defaultdict(list)
    for point in hourly["USAGE"]:
        groups[point["reading_time"].date()].append(point["consumption"])
    totals = {p["reading_time"].date(): p["consumption"] for p in daily["USAGE"]}
    common = groups.keys() & totals.keys()
    matching = sum(
        isclose(fsum(groups[day]), totals[day], abs_tol=0.005, rel_tol=0)
        for day in common
    )
    last = hourly["USAGE"][-1]["reading_time"].astimezone(UTC)
    age = (now.astimezone(UTC) - last - timedelta(hours=1)) // timedelta(hours=1)
    print(f"Complete local days in common {len(common)}. Within 0.005 kWh {matching}.")
    print(f"Age of last complete hourly day at check time {age} h.")
    print(
        "Explicit matched USD series present."
        if daily.get("COST_USD")
        else "No verified USD series."
    )
    if groups.keys() != totals.keys():
        print("The two reports cover different days.")
    if not common or matching != len(common) or groups.keys() != totals.keys():
        return 1
    return 0


async def run():
    email, password, account, seed = credentials()
    api = SmartHubAPI(email, password, account, ZONE.key, seed, HOST)
    try:
        return await compare(api, datetime.now(ZONE))
    finally:
        await api.close()


def main():
    """Keep failures generic even if a remote exception contains private text."""
    warnings.simplefilter("error", GetPassWarning)
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(run())
    except SmartHubAuthenticationError:
        print("Authorization denied. Check login and MFA privately.")
    except SmartHubConfigError:
        print("Supply credentials securely and select one active electricity location.")
    except SmartHubConnectionError:
        print("OPALCO could not be reached or returned an HTTP error.")
    except SmartHubDataError:
        print("Report unavailable or inconsistent. No conclusion.")
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - no private tracebacks
        print("Comparison did not complete.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
