"""Translate SmartHub wall-clock labels into validated, ordered local reads."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from .exceptions import SmartHubDataError
from .utils import parse_epoch_set_timezone


def reject(reason):
    raise SmartHubDataError(reason)


def join_fall_reports(first, second, split):
    """Join two OPALCO ranges before resolving the two identical wall labels.

    The caller validates the first report independently and parses the joined
    data under the second report's scope. Only one forward register is verified.
    """

    def forward(data):
        (block,) = (b for b in data["data"]["ELECTRIC"] if b.get("type") == "USAGE")
        (meter,) = block["meters"]
        (series,) = block["series"]
        if (
            meter["flowDirection"] != "FORWARD"
            or meter["seriesId"] != series["name"]
            or not isinstance(series["data"], list)
            or not series["data"]
        ):
            reject("Unexpected fall register")
        return block, series

    try:
        _, left = forward(first)
        block, right = forward(second)
        label = int(split.replace(tzinfo=UTC).timestamp() * 1000)
        if (
            left["name"] != right["name"]
            or left["data"][-1]["x"] != label
            or right["data"][0]["x"] != label
        ):
            reject("Mismatched fall reports")
        # Preserve both real values, even when they happen to be equal.
        series = {**right, "data": left["data"] + right["data"]}
        return {**second, "data": {"ELECTRIC": [{**block, "series": [series]}]}}
    except (AttributeError, TypeError, KeyError, ValueError):
        raise SmartHubDataError("Malformed fall report") from None


def _points(points, tz, mode, period, end=None):
    """Keep strict wire checks separate from the unwindowed parser used by callers."""
    by_hour = {}
    seen = set()
    previous = None
    for point in points:
        x, y = point["x"], point["y"]
        if (
            type(x) not in (int, float)
            or type(y) not in (int, float)
            or not isfinite(y)
            or not isfinite(x)
        ):
            reject("Missing or non-finite reading")
        stamp = parse_epoch_set_timezone(x / 1000, tz)
        # Some utilities append the next local midnight to a report.
        if end and stamp.timestamp() == end.timestamp():
            continue
        if stamp.timestamp() in seen:
            # The second wall-clock hour in a fall-back transition is a different instant.
            stamp = stamp.replace(fold=1)
        ts = stamp.timestamp()
        if ts in seen or (previous is not None and ts <= previous):
            reject("Duplicate or unordered reading")
        if datetime.fromtimestamp(ts, tz) != stamp:
            reject("Nonexistent local time")
        seen.add(ts)
        if period and (stamp.second or stamp.microsecond or stamp.minute % 15):
            reject("Unexpected interval boundary")
        if period == "DAILY" and (stamp.minute or stamp.hour):
            reject("Daily reading not at midnight")
        if period == "HOURLY" and previous is not None and ts - previous > 3600:
            reject("Gap in hourly series")
        if (
            period == "DAILY"
            and previous is not None
            and stamp.date()
            != datetime.fromtimestamp(previous, tz).date() + timedelta(days=1)
        ):
            reject("Gap in daily series")
        previous = ts
        if mode == "export":
            value = abs(y)
        elif mode == "net_out":
            value = max(0, -y)
        elif mode == "net_in":
            value = max(0, y)
        elif y < 0:
            reject("Unexpected negative reading")
        else:
            value = y
        hour = stamp.replace(minute=0, second=0, microsecond=0)
        key = hour.timestamp()
        if key not in by_hour:
            by_hour[key] = (
                {
                    "reading_time": hour,
                    "consumption": 0.0,
                    "raw_timestamp": int(hour.replace(tzinfo=UTC).timestamp() * 1000),
                },
                [],
            )
        row, minutes = by_hour[key]
        row["consumption"] += value
        if not isfinite(row["consumption"]):
            reject("Interval total overflow")
        minutes.append(stamp.minute)
    if period == "HOURLY":
        layouts = {tuple(m) for _, m in by_hour.values()}
        if len(layouts) > 1 or layouts - {(0,), (0, 30), (0, 15, 30, 45)}:
            reject("Incomplete or inconsistent sub-hour intervals")
    return [row for row, _ in by_hour.values()]


def _streams(block, tz, period, end):
    series = block.get("series") or []
    if not series:
        return {}
    meters = block.get("meters") or []
    if not meters and len(series) == 1 and not period:
        # Old fixtures without a block-level meter description.
        return {
            "USAGE": _points(series[0].get("data") or [], tz, "forward", period, end)
        }
    indexed = {s["name"]: s for s in series}
    if len(indexed) != len(series):
        reject("Ambiguous series names")
    groups = defaultdict(list)
    used = set()
    for meter in meters:
        direction = meter.get("flowDirection", None if period else "FORWARD")
        name = meter["seriesId"]
        kind = {
            "RETURN": "export",
            "REVERSE": "export",
            "FORWARD": "forward",
            "TOTAL": "forward",
            "NET": "net",
        }.get(direction)
        if kind is None or groups[kind] or name in used:
            reject("Unsupported or ambiguous register layout")
        used.add(name)
        groups[kind].append((name, (indexed.get(name) or {}).get("data") or []))

    if period and (not used or used != indexed.keys() or None in used or "" in used):
        reject("Unmapped usage series")

    def get(kind):
        return groups[kind][0] if groups[kind] else (None, [])

    name, forward = get("forward")
    _, export = get("export")
    net_name, net = get("net")
    if period and (
        (groups["forward"] and not forward) or (groups["export"] and not export)
    ):
        reject("Missing register data")
    if period and groups["net"] and bool(groups["forward"]) != bool(groups["export"]):
        reject("Incomplete directional pair alongside net register")
    if net and not (forward and export):
        incoming = _points(net, tz, "net_in", period, end)
        outgoing = _points(net, tz, "net_out", period, end)
        name = net_name
    elif forward:
        incoming = _points(forward, tz, "forward", period, end)
        outgoing = _points(export, tz, "export", period, end)
    else:
        return {}
    result = {"USAGE": incoming, "meter_name": name}
    if outgoing:
        if period and [p["reading_time"].timestamp() for p in outgoing] != [
            p["reading_time"].timestamp() for p in incoming
        ]:
            reject("Mismatched import and export windows")
        result["USAGE_RETURN"] = outgoing
    return result


def parse(data, zone, period=None, *, account=None, location=None, end=None):
    """Reject ambiguous usage. A malformed optional cost block cannot damage kWh."""
    try:
        tz = ZoneInfo(zone)
        blocks = data.get("data", {}).get("ELECTRIC") or []
        usage = [b for b in blocks if b.get("type") == "USAGE"]
        if not usage:
            return {}
        if len(usage) != 1:
            reject("Multiple usage blocks")
        block = usage[0]

        def matches(row):
            return all(
                expected is None or str(row.get(key, expected)) == str(expected)
                for key, expected in (
                    ("accountNumber", account),
                    ("serviceLocationNumber", location),
                    ("timeFrame", period),
                )
            )

        if (
            not matches(data)
            or not matches(block)
            or str(block.get("unitOfMeasure", None if period else "KWH")).upper()
            != "KWH"
        ):
            reject("Unexpected usage response scope or units")
        if period:
            for row in (*block.get("meters", []), *block.get("series", [])):
                if (
                    not matches(row)
                    or str(row.get("unitOfMeasure", "KWH")).upper() != "KWH"
                ):
                    reject("Conflicting meter or series metadata")
        result = _streams(block, tz, period, end)
        if not result or period != "DAILY":
            return result
        costs = [b for b in blocks if b.get("type") == "COST"]
        if len(costs) == 1:
            cost = costs[0]
            # Some providers repeat the energy unit on a COST block. No implicit currency.
            try:
                series = cost["series"]
                if (
                    not isinstance(series, list)
                    or len(series) != 1
                    or str(
                        cost.get("currencyCode") or cost.get("unitOfMeasure")
                    ).upper()
                    != "USD"
                ):
                    return result
                sources = (cost, series[0], *cost.get("meters", []))
                labels = {
                    str(row[key]).upper()
                    for row in sources
                    for key in ("currencyCode", "unitOfMeasure")
                    if row.get(key) is not None
                }
                if labels != {"USD"} or not all(matches(row) for row in sources):
                    return result
                money = _points(series[0]["data"], tz, "cost", period, end)
                if money and [p["raw_timestamp"] for p in money] == [
                    p["raw_timestamp"] for p in result["USAGE"]
                ]:
                    result["COST_USD"] = money
            except (
                SmartHubDataError,
                KeyError,
                TypeError,
                ValueError,
                AttributeError,
                OverflowError,
                OSError,
            ):
                pass
        return result
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError):
        raise SmartHubDataError("Malformed usage response") from None
