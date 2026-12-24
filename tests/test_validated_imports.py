"""Synthetic SmartHub reports. Never contact a utility or use real credentials."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smarthub.api import Aggregation, SmartHubAPI, SmartHubLocation
from custom_components.smarthub.binary_sensor import Stale
from custom_components.smarthub.coordinator import SmartHubDataUpdateCoordinator
from custom_components.smarthub.exceptions import (
    SmartHubAuthenticationError,
    SmartHubConfigError,
    SmartHubConnectionError,
    SmartHubDataError,
)
from custom_components.smarthub.history import (
    bounds,
    last_time,
    rebuild,
    series_id,
    store_report,
    window,
)
from custom_components.smarthub.readings import parse
from custom_components.smarthub.utils import sanitize_host

ZONE = "America/Los_Angeles"
PACIFIC = ZoneInfo(ZONE)
START = datetime(2026, 2, 3, tzinfo=PACIFIC)
LOC = SmartHubLocation("123", "electric", "", "Example", "42")
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
HOURLY = Aggregation.HOURLY
DAILY = Aggregation.DAILY


def client():
    return SmartHubAPI(
        "demo@example.invalid", "test-only", "42", ZONE, "", "demo.smarthub.coop"
    )


def report(start=START, n=24, step=HOUR, kind="FORWARD", period=HOURLY):
    def stamp(i):
        actual = (
            (start.astimezone(UTC) + step * i).astimezone(PACIFIC)
            if period == HOURLY
            else start + step * i
        )
        return int(actual.replace(tzinfo=UTC).timestamp() * 1000)

    series = [{"x": stamp(i), "y": 1} for i in range(n)]
    usage = {
        "type": "USAGE",
        "unitOfMeasure": "KWH",
        "accountNumber": "42",
        "serviceLocationNumber": "123",
        "timeFrame": period.value,
        "meters": [{"seriesId": "a", "flowDirection": kind}],
        "series": [{"name": "a", "data": series}],
    }
    return {"status": "COMPLETE", "data": {"ELECTRIC": [usage]}}


def read(body, period=HOURLY):
    return parse(body, ZONE, period, account="42", location="123")


@pytest.mark.parametrize(
    "host",
    [
        "wrong.example.com",
        "http://x.smarthub.coop@invalid.example",
        "a.smarthub.coop/path",
        "a.smarthub.coop:88",
        "test.smarthub.coop.evil.invalid",
        "../a.smarthub.coop",
    ],
)
def test_reject_non_tenant(host):
    with pytest.raises(SmartHubConfigError):
        sanitize_host(host)


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), -1, "7", True])
def test_invalid_reading(bad):
    body = report()
    body["data"]["ELECTRIC"][0]["series"][0]["data"][5]["y"] = bad
    with pytest.raises(SmartHubDataError):
        read(body)


@pytest.mark.parametrize(
    "key,value",
    [
        ("accountNumber", "3"),
        ("serviceLocationNumber", "998"),
        ("unitOfMeasure", "WH"),
        ("timeFrame", "DAILY"),
    ],
)
def test_scope(key, value):
    body = report()
    body["data"]["ELECTRIC"][0][key] = value
    with pytest.raises(SmartHubDataError):
        read(body)


@pytest.mark.parametrize(
    "day,hours",
    [
        (datetime(2026, 3, 8, tzinfo=PACIFIC), 23),
        (datetime(2026, 11, 1, tzinfo=PACIFIC), 25),
        (START, 24),
    ],
)
def test_dst_days(day, hours):
    rows = window(read(report(day, hours)), day, day + DAY, HOURLY)["USAGE"]
    assert len({p["reading_time"].timestamp() for p in rows}) == hours
    assert sum(p["consumption"] for p in rows) == hours


def test_gap_duplicate_sparse_and_partial():
    for index in [1, 13]:
        body = report()
        points = body["data"]["ELECTRIC"][0]["series"][0]["data"]
        points[index]["x"] = points[index - 1]["x"]
        with pytest.raises(SmartHubDataError):
            read(body)
        points.pop(index)
        with pytest.raises(SmartHubDataError):
            read(body)
    sparse = report(n=3, step=DAY)
    for p in sparse["data"]["ELECTRIC"][0]["series"][0]["data"]:
        p["y"] = 0
    with pytest.raises(SmartHubDataError):
        read(sparse)
    with pytest.raises(SmartHubDataError):
        window(read(report(n=9)), START, START + DAY, HOURLY)
    with pytest.raises(SmartHubDataError):
        read(report(n=95, step=timedelta(minutes=15)))
    assert len(window(read(report(n=25)), START, START + DAY, HOURLY)["USAGE"]) == 24


def test_total_and_quarter_hour():
    rows = read(report(n=96, step=timedelta(minutes=15), kind="TOTAL"))["USAGE"]
    assert len(rows) == 24 and all(r["consumption"] == 4 for r in rows)


def test_register_priority_and_ambiguous_meter():
    body = report()
    block = body["data"]["ELECTRIC"][0]
    for name, kind in (("b", "REVERSE"), ("n", "NET")):
        block["meters"].append({"seriesId": name, "flowDirection": kind})
        block["series"].append(
            {
                "name": name,
                "data": [dict(x=p["x"], y=-2) for p in block["series"][0]["data"]],
            }
        )
    streams = read(body)
    assert streams["USAGE"][0]["consumption"] == 1
    assert streams["USAGE_RETURN"][0]["consumption"] == 2
    block["meters"][1]["flowDirection"] = "FORWARD"
    with pytest.raises(SmartHubDataError):
        read(body)


@pytest.mark.parametrize(
    "unit,expected", [("KWH", False), ("USD", True), ("CAD", False), (None, False)]
)
def test_only_explicit_currency(unit, expected):
    body = report(n=3, step=DAY, period=DAILY)
    block = body["data"]["ELECTRIC"][0]
    cost = dict(block, type="COST", unitOfMeasure=unit)
    body["data"]["ELECTRIC"].append(cost)
    assert ("COST_USD" in read(body, DAILY)) is expected
    cost["series"] = [{"data": [{"x": 0, "y": -2}]}]
    assert "COST_USD" not in read(body, DAILY)


async def test_scope_and_logging(caplog):
    api = client()
    api.token = "dummy"
    account = {
        "services": ["ELEC"],
        "address": "Test Address",
        "serviceLocationToUserDataServiceLocationSummaries": {
            "123": [{"services": ["ELEC"]}]
        },
    }
    api._request = AsyncMock(
        return_value=[
            dict(account, account="42"),
            dict(account, account="43"),
            dict(account, account="42", inactive=True),
        ]
    )
    with caplog.at_level("DEBUG", logger="custom_components.smarthub"):
        found = await api.get_service_locations()
    assert [(s.account, s.id) for s in found] == [("42", "123")]
    assert "Test Address" not in caplog.text
    api.account_id = "99"
    with pytest.raises(SmartHubConfigError):
        await api.get_service_locations()


async def test_retry_expiration_and_recovery():
    api = client()
    pending = {"status": "PENDING"}
    with patch("custom_components.smarthub.api.asyncio.sleep", new_callable=AsyncMock):
        api._request = AsyncMock(return_value=pending)
        with pytest.raises(SmartHubDataError):
            await api.get_energy_data(LOC, HOURLY, START, START + DAY)
        assert api._request.await_count == 6
        api._request = AsyncMock(side_effect=[pending, report(n=3, step=DAY), report()])
        rows = await api.get_energy_data(LOC, HOURLY, START, START + DAY)
        assert len(rows["USAGE"]) == 24
        assert api._request.await_count == 3
        payload = api._request.await_args.kwargs["json"]
        assert payload["startDateTime"] == int(START.timestamp() * 1000)
        assert payload["selectedIndustry"] == "ELECTRIC"
        assert payload["accountNumber"] == LOC.account


async def test_login_redaction_and_redirects(caplog):
    api = client()
    session = MagicMock()
    api._get_session = AsyncMock(return_value=session)
    reply = session.post.return_value.__aenter__.return_value
    for status, error in (
        (403, SmartHubAuthenticationError),
        (302, SmartHubConnectionError),
        (503, SmartHubConnectionError),
    ):
        reply.status = status
        reply.text = AsyncMock(return_value="private response")
        with pytest.raises(error) as exc:
            await api.get_token()
        assert session.post.call_args.kwargs["allow_redirects"] is False
        assert "private response" not in str(exc.value) + caplog.text
        assert api.email not in caplog.text and api.password not in caplog.text
        reply.text.assert_not_awaited()


async def test_limited_totp_retry():
    api = client()
    api.mfa_totp = "dummy"
    api._request = AsyncMock(return_value={})
    with (
        patch("custom_components.smarthub.api.pyotp.TOTP") as otp,
        patch("custom_components.smarthub.api.asyncio.sleep") as sleep,
    ):
        otp.return_value.at.return_value = "synthetic"
        with pytest.raises(SmartHubAuthenticationError):
            await api.get_token()
        assert api._request.await_count == 2
        assert sleep.await_count >= 1


def test_rebuild_refuses_to_rewind():
    rows = read(report())["USAGE"]
    stored = [
        dict(start=p["reading_time"].timestamp(), state=1, sum=81 + i)
        for i, p in enumerate(rows)
    ]
    assert rebuild(rows, stored, stored[-1]["start"])[-1]["sum"] == 104
    with pytest.raises(SmartHubDataError):
        rebuild(rows[::3], stored, stored[-1]["start"])
    with pytest.raises(SmartHubDataError):
        rebuild(rows[:1] + rows[2:], stored, stored[-1]["start"])
    assert bounds(START + DAY * 18, START + 23 * HOUR, HOURLY, 7) == (
        START - DAY,
        START + 2 * DAY,
    )


async def test_recorder_replay_and_correction(hass):
    sid = series_id("42", LOC.id, HOURLY)
    first = read(report(n=72))
    for _ in range(2):
        await store_report(hass, "42", LOC, HOURLY, first)
    assert await last_time(hass, sid) == START + 71 * HOUR
    next_batch = read(report(START + DAY, n=72))
    next_batch["USAGE"][3]["consumption"] = 3
    await store_report(hass, "42", LOC, HOURLY, next_batch)
    with pytest.raises(SmartHubDataError):
        await store_report(hass, "42", LOC, HOURLY, first)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        START.astimezone(UTC),
        None,
        {sid},
        "hour",
        None,
        {"sum", "state"},
    )
    assert len(stats[sid]) == 96
    assert stats[sid][-1]["sum"] == 98
    assert stats[sid][27]["state"] == 3


async def test_freshness_and_no_false_reset(hass):
    entry = MockConfigEntry(
        domain="smarthub", data={"account_id": "42", "timezone": ZONE}
    )
    entry.add_to_hass(hass)
    api = client()
    api.get_service_locations = AsyncMock(return_value=[LOC])
    api.get_energy_data = AsyncMock(return_value={})
    c = SmartHubDataUpdateCoordinator(hass, api, 6 * HOUR, entry)
    now = datetime.now(PACIFIC)
    c.data = {
        LOC.id: {
            "location": LOC,
            "period": now.strftime("%Y-%m"),
            "current_energy_usage": 34,
            "last_reading_time": now - 3 * DAY,
        }
    }
    stale = Stale(c, entry, LOC)
    assert stale.is_on
    c.data = await c._async_update_data()
    assert c.data[LOC.id]["current_energy_usage"] == 34
    c.data[LOC.id]["last_reading_time"] = now - HOUR
    assert not stale.is_on
    c.data[LOC.id]["period"] = "1999-01"
    assert "current_energy_usage" not in (await c._async_update_data())[LOC.id]


async def test_one_day_then_restart_and_catch_up(hass):
    """The first report ends two days early. Resume solely from Recorder."""
    entry = MockConfigEntry(
        domain="smarthub", data={"account_id": "42", "timezone": ZONE}
    )
    entry.add_to_hass(hass)
    api = client()
    sid = series_id("42", LOC.id, HOURLY)
    now = START + 7 * DAY
    await store_report(hass, "42", LOC, HOURLY, read(report()))
    calls = []

    async def poll(method, path, *, json):
        start = datetime.fromtimestamp(json["startDateTime"] / 1000, PACIFIC)
        end = datetime.fromtimestamp(json["endDateTime"] / 1000, PACIFIC)
        assert start < end <= now and end - start <= 3 * DAY
        calls.append(start)
        return report(start, int((end - start) / HOUR) + 1)

    api._request = poll
    for days in [4, 7]:
        c = SmartHubDataUpdateCoordinator(hass, api, 6 * HOUR, entry)
        assert await c._sync(LOC, HOURLY, now) == START + days * DAY - HOUR
    assert len(calls) == 6
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        (START - DAY).astimezone(UTC),
        None,
        {sid},
        "hour",
        None,
        {"sum", "state"},
    )
    assert len(stats[sid]) == 168
    assert stats[sid][-1]["sum"] == 168


async def test_quarter_hours_with_inclusive_midnight():
    api = client()
    api._request = AsyncMock(return_value=report(n=97, step=timedelta(minutes=15)))
    rows = await api.get_energy_data(LOC, HOURLY, START, START + DAY)
    assert len(rows["USAGE"]) == 24
    assert api._request.await_count == 1


async def test_daily_cost_independent_of_kwh(hass):
    body = report(n=3, step=DAY, period=DAILY)
    block = body["data"]["ELECTRIC"][0]
    cost = dict(
        block,
        type="COST",
        unitOfMeasure="USD",
        series=[{"data": [dict(p, y=0.25) for p in block["series"][0]["data"]]}],
    )
    body["data"]["ELECTRIC"].append(cost)
    await store_report(hass, "42", LOC, DAILY, read(body, DAILY))
    sid = series_id("42", LOC.id, DAILY)
    usd = series_id("42", LOC.id, DAILY, "COST_USD")
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        START.astimezone(UTC),
        None,
        {sid, usd},
        "hour",
        None,
        {"sum", "state"},
    )
    assert stats[sid][-1]["sum"] == 3
    assert stats[usd][-1]["sum"] == 0.75
    cost.update(unitOfMeasure="KWH", currencyCode="USD")
    assert "COST_USD" not in read(body, DAILY)


async def test_location_belongs_to_wrong_account():
    api = client()
    api._request = AsyncMock()
    with pytest.raises(SmartHubConfigError):
        await api.get_energy_data(
            SmartHubLocation("123", "electric", "", "", "43"),
            HOURLY,
            START,
            START + DAY,
        )
    api._request.assert_not_awaited()


async def test_failed_hourly_keeps_saved_timestamp(hass):
    entry = MockConfigEntry(
        domain="smarthub", data={"account_id": "42", "timezone": ZONE}
    )
    entry.add_to_hass(hass)
    api = client()
    await store_report(hass, "42", LOC, HOURLY, read(report()))
    c = SmartHubDataUpdateCoordinator(hass, api, 6 * HOUR, entry)
    c.locations = [LOC]
    c.data = await c._async_update_data()
    api.get_energy_data = AsyncMock(side_effect=SmartHubDataError)
    c.data = await c._async_update_data()
    assert c.data[LOC.id]["last_reading_time"] == START + DAY - HOUR
    assert c.data[LOC.id]["sync_failed"]
    assert api.get_energy_data.await_count == 3


def test_missing_units_and_all_zero_day():
    body = report()
    block = body["data"]["ELECTRIC"][0]
    for point in block["series"][0]["data"]:
        point["y"] = 0
    assert len(window(read(body), START, START + DAY, HOURLY)["USAGE"]) == 24
    del block["unitOfMeasure"]
    with pytest.raises(SmartHubDataError):
        read(body)


def test_reject_register_reuse():
    body = report()
    block = body["data"]["ELECTRIC"][0]
    block["meters"].append({"seriesId": "a", "flowDirection": "RETURN"})
    with pytest.raises(SmartHubDataError):
        read(body)
