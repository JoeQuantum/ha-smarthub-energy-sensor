"""Recorder IO and overlap handling, limited to complete local calendar days."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from math import isfinite

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.util.unit_conversion import EnergyConverter

from .const import Aggregation
from .exceptions import SmartHubDataError

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def series_id(
    account: str, location: str, period: Aggregation, key: str = "USAGE"
) -> str:
    """Retain the original import/export identifiers for unambiguous accounts."""
    part = {"USAGE": "energy", "USAGE_RETURN": "energy_return", "COST_USD": "cost_usd"}[
        key
    ]
    tail = f"{account}_{location}"
    if not re.fullmatch("[a-z0-9]+_[a-z0-9]+", tail):
        raise SmartHubDataError("Unsupported account or location identifier")
    return f"smarthub:smarthub_{part}_sensor{period.suffix}_{tail}"


def instant(value: datetime | float) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise SmartHubDataError("Naive recorder time")
        return value.astimezone(UTC)
    return datetime.fromtimestamp(value, UTC)


def bounds(
    now: datetime, last: datetime | None, period: Aggregation, lookback: int
) -> tuple[datetime, datetime]:
    """Recheck two days, advance at least one day per hourly window."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if last is None:
        start = today - DAY * lookback
    else:
        local = instant(last).astimezone(now.tzinfo)
        start = local.replace(hour=0, minute=0, second=0, microsecond=0) - DAY
    if start >= today:
        raise SmartHubDataError("Recorder ahead of utility")
    return start, min(today, start + (3 if period == Aggregation.HOURLY else 31) * DAY)


def window(data: dict, start: datetime, end: datetime, period: Aggregation) -> dict:
    """Trim inclusive endpoints. An unavailable tail may lag the request."""
    if not data or not data.get("USAGE"):
        raise SmartHubDataError("Missing consumption")
    result = dict(data)
    for key in ("USAGE", "USAGE_RETURN", "COST_USD"):
        if key not in data:
            continue
        rows = [
            p
            for p in data[key]
            if start.timestamp() <= p["reading_time"].timestamp() < end.timestamp()
        ]
        if not rows:
            raise SmartHubDataError("Empty time range")
        if period == Aggregation.HOURLY:
            # A partial trailing day is normal. Wait for its last hour.
            last = rows[-1]["reading_time"]
            if last.hour != 23:
                rows = [p for p in rows if p["reading_time"].date() != last.date()]
        if not rows or rows[0]["reading_time"].timestamp() != start.timestamp():
            raise SmartHubDataError("Missing beginning of report")
        for prior, read in zip(rows, rows[1:]):
            before = prior["reading_time"]
            expected = (
                instant(before) + HOUR
                if period == Aggregation.HOURLY
                else instant(before + DAY)
            )
            if instant(read["reading_time"]) != expected:
                raise SmartHubDataError("Discontinuous report")
        result[key] = rows
    return result


def rebuild(
    points: list[dict], stored: list[dict], latest: datetime | float | None
) -> list[dict]:
    """Recompute from an immutable anchor. Never overwrite an incomplete suffix."""
    if not points:
        raise SmartHubDataError("No intervals")
    start = instant(points[0]["reading_time"])
    end = instant(points[-1]["reading_time"])
    old = {instant(p["start"]): p for p in stored}
    if latest is None:
        if old:
            raise SmartHubDataError("Recorder changed during import")
        total = 0.0
    else:
        latest = instant(latest)
        # A first poll can save just one day. The next two-day overlap
        # can then begin before our first saved row. Do not backdate its sum.
        if old and start < min(old):
            start = min(old)
            points = [p for p in points if instant(p["reading_time"]) >= start]
            if not points or instant(points[0]["reading_time"]) != start:
                raise SmartHubDataError("Missing start of saved history")
        if latest > end or latest not in old or start not in old:
            raise SmartHubDataError("Incomplete overlap with saved history")
        anchor = old[start]
        if anchor.get("sum") is None or anchor.get("state") is None:
            raise SmartHubDataError("Missing recorder anchor")
        total = anchor["sum"] - anchor["state"]
        if not isfinite(total):
            raise SmartHubDataError("Invalid anchor")
    result = []
    for point in points:
        current = instant(point["reading_time"])
        value = point["consumption"]
        if (
            not isfinite(value)
            or value < 0
            or (result and current <= result[-1]["start"])
        ):
            raise SmartHubDataError("Invalid interval")
        total += value
        if not isfinite(total):
            raise SmartHubDataError("Invalid sum")
        result.append({"start": current, "state": value, "sum": total})
    if old.keys() - {r["start"] for r in result}:
        raise SmartHubDataError("Would skip existing rows")
    return result


async def last_time(hass, stat: str) -> datetime | None:
    stats = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, stat, False, set()
    )
    if not stats.get(stat):
        return None
    return instant(stats[stat][0]["start"])


async def store_report(
    hass, account: str, location, period: Aggregation, data: dict
) -> None:
    """Prepare every replacement before queuing writes to Recorder."""
    rec = get_instance(hass)
    writes = []
    for key in ("USAGE", "USAGE_RETURN", "COST_USD"):
        if not data.get(key):
            continue
        stat = series_id(account, location.id, period, key)
        pts = data[key]
        latest = await last_time(hass, stat)
        existing = []
        if latest is not None:
            if latest < instant(pts[0]["reading_time"]) or latest > instant(
                pts[-1]["reading_time"]
            ):
                if key == "COST_USD":
                    continue
                raise SmartHubDataError("Report does not overlap saved history")
            previous = await rec.async_add_executor_job(
                statistics_during_period,
                hass,
                instant(pts[0]["reading_time"]),
                latest + HOUR,
                {stat},
                "hour",
                None,
                {"state", "sum"},
            )
            existing = previous.get(stat, [])
        try:
            prepared = rebuild(pts, existing, latest)
        except SmartHubDataError:
            if key == "COST_USD":
                continue
            raise
        cost = key == "COST_USD"
        label = {"USAGE": "Usage", "USAGE_RETURN": "Return", "COST_USD": "Cost"}[key]
        metadata = dict(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"SmartHub {period.label} {label} {account} / {location.id}",
            source="smarthub",
            statistic_id=stat,
            unit_class=None if cost else EnergyConverter.UNIT_CLASS,
            unit_of_measurement="USD" if cost else "kWh",
        )
        writes.append((metadata, prepared))
    for meta, points in writes:
        async_add_external_statistics(hass, meta, points)
    await rec.async_block_till_done()
    # An empty queue can also mean Recorder has popped the last job and
    # is still committing it. Never advance using an unconfirmed cursor.
    for meta, points in writes:
        for delay in (0, 0.025, 0.1, 0.25, 0.5, 1.0):
            if delay:
                await asyncio.sleep(delay)
            if await last_time(hass, meta["statistic_id"]) == points[-1]["start"]:
                break
        else:
            raise SmartHubDataError("Recorder did not confirm the latest interval")
