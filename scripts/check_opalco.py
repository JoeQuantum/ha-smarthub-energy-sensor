"""Opt-in live comparison. Read only. No Home Assistant instance or file output."""

import argparse
import asyncio
import logging
import os
import sys
import warnings
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from getpass import GetPassWarning, getpass
from math import fsum, isclose
from urllib.request import getproxies, proxy_bypass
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


class ProbeClient(SmartHubAPI):
    """Use a trusted HTTPS proxy only for the standalone test when requested."""

    proxy: str | None = None

    async def _send(self, method, path, **kwargs):
        return await super()._send(method, path, proxy=self.proxy, **kwargs)


def credentials(*, prompt=False):
    """No command-line secrets, echoed input, files or fallback to other accounts."""
    names = ("OPALCO_EMAIL", "OPALCO_PASSWORD", "OPALCO_ACCOUNT_ID", "OPALCO_TOTP")
    if not prompt and any(k in os.environ for k in names):
        values = [os.environ.get(k, "") for k in names]
    elif sys.stdin.isatty():
        values = [
            getpass(k + (" (optional seed)" if k == names[-1] else "") + "> ")
            for k in names
        ]
    else:
        raise SmartHubConfigError
    if (
        not all(values[:3])
        or "@" not in values[0]
        or not values[2].isascii()
        or not values[2].isdigit()
    ):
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


async def run(*, prompt=False, use_env_proxy=False):
    proxy = None
    if use_env_proxy:
        # Avoid implicit .netrc authentication. Never silently bypass the proxy.
        proxy = getproxies().get("https")
        if not proxy or proxy_bypass(HOST):
            raise SmartHubConnectionError
    email, password, account, seed = credentials(prompt=prompt)
    api = ProbeClient(email, password, account, ZONE.key, seed, HOST)
    api.proxy = proxy
    try:
        return await compare(api, datetime.now(ZONE))
    finally:
        await api.close()


def main():
    """Keep failures generic even if a remote exception contains private text."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prompt",
        action="store_true",
        help="Ignore credential variables and prompt privately in a terminal.",
    )
    parser.add_argument(
        "--use-env-proxy",
        action="store_true",
        help="Require the configured HTTPS proxy for this test.",
    )
    args = parser.parse_args()
    warnings.simplefilter("error", GetPassWarning)
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(run(prompt=args.prompt, use_env_proxy=args.use_env_proxy))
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
