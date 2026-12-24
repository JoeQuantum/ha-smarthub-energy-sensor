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
                "data": [{"x": p["x"], "y": -2} for p in block["series"][0]["data"]],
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
        {"start": p["reading_time"].timestamp(), "state": 1, "sum": 81 + i}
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


@pytest.mark.parametrize(
    "group,field,value",
    [
        ("series", "unitOfMeasure", "WH"),
        ("meters", "accountNumber", "99"),
        ("series", "serviceLocationNumber", "999"),
        ("meters", "timeFrame", "DAILY"),
    ],
)
def test_nested_scope_conflicts(group, field, value):
    body = report()
    body["data"]["ELECTRIC"][0][group][0][field] = value
    with pytest.raises(SmartHubDataError):
        read(body)


@pytest.mark.parametrize("defect", ["unmatched", "no_direction", "mixed_net"])
def test_reject_uncertain_direction(defect):
    body = report()
    usage = body["data"]["ELECTRIC"][0]
    if defect == "no_direction":
        del usage["meters"][0]["flowDirection"]
    else:
        usage["series"].append({**usage["series"][0], "name": "b"})
        if defect == "mixed_net":
            usage["meters"].append({"seriesId": "b", "flowDirection": "NET"})
    with pytest.raises(SmartHubDataError):
        read(body)


@pytest.mark.parametrize(
    "field, value",
    [("currencyCode", "CAD"), ("unitOfMeasure", "KWH"), ("accountNumber", "99")],
)
def test_nested_cost_conflict_preserves_energy(field, value):
    body = report(n=2, step=DAY, period=DAILY)
    block = body["data"]["ELECTRIC"][0]
    cost = {
        **block,
        "type": "COST",
        "unitOfMeasure": "USD",
        "series": [{**block["series"][0], field: value}],
    }
    body["data"]["ELECTRIC"].append(cost)
    result = read(body, DAILY)
    assert len(result["USAGE"]) == 2
    assert "COST_USD" not in result


async def test_inactive_and_unrelated_locations():
    api = client()
    api.token = "synthetic"
    api._request = AsyncMock(
        return_value=[
            {"account": "99", "serviceToServiceDescription": None},
            {
                "account": "42",
                "serviceLocationToUserDataServiceLocationSummaries": {
                    "123": [{"services": ["ELEC"], "serviceStatus": "ACTIVE"}],
                    "456": [{"services": ["ELEC"], "serviceStatus": "INACTIVE"}],
                },
            },
        ]
    )
    assert [loc.id for loc in await api.get_service_locations()] == ["123"]


@pytest.mark.parametrize(
    "statuses,logins", [([401, 200], 1), ([401, 401], 1), ([403], 0)]
)
async def test_bounded_bearer_renewal(statuses, logins, caplog):
    api = client()
    api.token = "expired"
    session = MagicMock()
    api._get_session = AsyncMock(return_value=session)

    def response(status, body):
        reply = MagicMock()
        reply.__aenter__.return_value.status = status
        reply.__aenter__.return_value.json = AsyncMock(return_value=body)
        return reply

    session.get.side_effect = [response(status, []) for status in statuses]
    session.post.return_value = response(200, {"authorizationToken": "renewed"})
    if statuses[-1] == 200:
        assert await api._request("GET", "secured/user-data") == []
        assert api.token == "renewed"
    else:
        with pytest.raises(SmartHubAuthenticationError):
            await api._request("GET", "secured/user-data")
        assert api.token is None
    assert session.post.call_count == logins
    assert session.get.call_count == len(statuses)
    for call, bearer in zip(session.get.call_args_list, ["expired", "renewed"]):
        assert call.kwargs["headers"]["Authorization"] == f"Bearer {bearer}"
        assert bearer not in caplog.text


async def test_totp_window_shared_across_flow_and_setup(hass):
    api = client()
    config = {
        "account_id": "42",
        "host": api.host,
        "email": api.email,
        "password": api.password,
        "mfa_totp": "test-only",
    }
    with (
        patch("custom_components.smarthub.api.time") as clock,
        patch("custom_components.smarthub.api.asyncio.sleep") as sleep,
        patch("custom_components.smarthub.api.pyotp.TOTP") as totp,
        patch.object(
            SmartHubAPI, "_request", return_value={"authorizationToken": "synthetic"}
        ),
    ):
        clock.time.side_effect = [61, 61, 62, 90.5]
        for _ in range(2):
            hub = await SmartHubAPI.async_from_config(hass, config)
            await hub.get_token()
            await hub.close()
        sleep.assert_awaited_once_with(28.5)
        assert [c.args[0].timestamp() for c in totp.return_value.at.call_args_list] == [
            61,
            90.5,
        ]


async def test_private_session_lifetime(hass):
    api = client()
    config = {
        "account_id": "42",
        "host": api.host,
        "email": api.email,
        "password": api.password,
    }
    first = await SmartHubAPI.async_from_config(hass, config)
    second = await SmartHubAPI.async_from_config(hass, config)
    a = await first._get_session()
    b = await second._get_session()
    try:
        assert a.cookie_jar is not b.cookie_jar
        await first.close()
        assert a.closed and not b.closed
    finally:
        await first.close()
        await second.close()


async def test_detect_failed_same_total_correction(hass):
    """A missing Recorder write must not look like a successful correction."""
    data = read(report())
    await store_report(hass, "42", LOC, HOURLY, data)
    with patch(
        "custom_components.smarthub.history.async_add_external_statistics"
    ) as write:
        await store_report(hass, "42", LOC, HOURLY, data)
        write.assert_not_called()
        data["USAGE"][5]["consumption"] = 2
        data["USAGE"][6]["consumption"] = 0
        with pytest.raises(SmartHubDataError, match="did not confirm"):
            await store_report(hass, "42", LOC, HOURLY, data)
        write.assert_called_once()
    await store_report(hass, "42", LOC, HOURLY, data)


async def test_preserve_prior_return_history(hass):
    await store_report(hass, "42", LOC, HOURLY, read(report(kind="NET")))
    with pytest.raises(SmartHubDataError, match="return register"):
        await store_report(hass, "42", LOC, HOURLY, read(report(n=48)))
    assert await last_time(hass, series_id("42", LOC.id, HOURLY)) == START + DAY - HOUR


@pytest.mark.parametrize("prior_sum", [5, -1, None])
async def test_reject_inconsistent_prefix(hass, prior_sum):
    data = read(report())
    rows = [
        {"start": START, "state": 1, "sum": 11},
        {"start": START - HOUR, "state": 1, "sum": prior_sum},
    ]
    with (
        patch("custom_components.smarthub.history._tail", return_value=rows),
        patch(
            "custom_components.smarthub.history.async_add_external_statistics"
        ) as write,
        pytest.raises(SmartHubDataError, match="history boundary"),
    ):
        await store_report(hass, "42", LOC, HOURLY, data)
    write.assert_not_called()


async def test_reject_negative_anchor(hass):
    with (
        patch(
            "custom_components.smarthub.history._tail",
            return_value=[{"start": START, "state": 1, "sum": 0}],
        ),
        pytest.raises(SmartHubDataError, match="Invalid anchor"),
    ):
        await store_report(hass, "42", LOC, HOURLY, read(report()))


async def test_recovery_after_partial_batch_updates_latest(hass):
    entry = MockConfigEntry(
        domain="smarthub", data={"account_id": "42", "timezone": ZONE}
    )
    entry.add_to_hass(hass)
    api = client()
    c = SmartHubDataUpdateCoordinator(hass, api, 6 * HOUR, entry)
    c.locations = [LOC]
    c.data = await c._async_update_data()
    initial = (
        datetime.now(PACIFIC).replace(hour=0, minute=0, second=0, microsecond=0)
        - 7 * DAY
    )
    api.get_energy_data = AsyncMock(
        side_effect=[
            read(report(initial)),
            SmartHubDataError,
            SmartHubDataError,
            SmartHubDataError,
        ]
    )
    result = await c._async_update_data()
    assert result[LOC.id]["sync_failed"]
    assert result[LOC.id]["last_reading_time"] == (initial.astimezone(UTC) + 23 * HOUR)
    # Resume at the first day this account actually has, including after restart.
    assert api.get_energy_data.await_args_list[1].kwargs["start_datetime"] == initial


@pytest.mark.parametrize("month,day", [(3, 8), (11, 1)])
async def test_daily_corrections_across_dst(hass, month, day):
    start = datetime(2026, month, day, tzinfo=PACIFIC)
    await store_report(
        hass, "42", LOC, DAILY, read(report(start, 3, DAY, period=DAILY), DAILY)
    )
    data = read(report(start + DAY, 3, DAY, period=DAILY), DAILY)
    data["USAGE"][0]["consumption"] = 3
    await store_report(hass, "42", LOC, DAILY, data)
    stat = series_id("42", LOC.id, DAILY)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start.astimezone(UTC),
        None,
        {stat},
        "hour",
        None,
        {"change", "sum"},
    )
    assert [r["change"] for r in stats[stat]] == [1, 3, 1, 1]
    assert stats[stat][-1]["sum"] == 6


async def test_live_check_synthetic_mismatch_redacts_values(capsys):
    from scripts.check_opalco import compare

    api = client()
    api.get_service_locations = AsyncMock(return_value=[LOC])
    hourly = read(report(n=48))
    daily = read(report(n=2, step=DAY, period=DAILY), DAILY)
    for row in daily["USAGE"]:
        row["consumption"] = 24
    api.get_energy_data = AsyncMock(side_effect=[hourly, daily, hourly, daily])
    assert await compare(api, START + 3 * DAY) == 0
    daily["USAGE"][0]["consumption"] = 99.888
    assert await compare(api, START + 3 * DAY) == 1
    output = capsys.readouterr().out
    assert "99.888" not in output and api.email not in output
    assert "No verified USD series" in output


async def test_duplicate_legacy_entries_refuse_setup(hass):
    from homeassistant.exceptions import ConfigEntryError

    from custom_components.smarthub import async_setup_entry

    api = client()
    config = {
        "account_id": "42",
        "host": api.host,
        "email": api.email,
        "password": api.password,
    }
    for tenant in ("one", "two"):
        entry = MockConfigEntry(
            domain="smarthub", data={**config, "host": f"{tenant}.smarthub.coop"}
        )
        entry.add_to_hass(hass)
    with (
        patch.object(SmartHubAPI, "get_token") as login,
        pytest.raises(ConfigEntryError, match="Duplicate"),
    ):
        await async_setup_entry(hass, entry)
    login.assert_not_awaited()


def test_currency_on_meter_alone_is_not_cost_evidence():
    body = report(n=2, step=DAY, period=DAILY)
    block = body["data"]["ELECTRIC"][0]
    cost = {**block, "type": "COST", "meters": [{"currencyCode": "USD"}]}
    del cost["unitOfMeasure"]
    body["data"]["ELECTRIC"].append(cost)
    assert "COST_USD" not in read(body, DAILY)


async def test_unsupported_service_id_rejected_during_discovery():
    api = client()
    api.token = "synthetic"
    api._request = AsyncMock(
        return_value=[
            {
                "account": "42",
                "serviceLocationToUserDataServiceLocationSummaries": {
                    "unsupported:location": [{"services": ["ELEC"]}]
                },
            }
        ]
    )
    with pytest.raises(SmartHubConfigError, match="Unsupported service"):
        await api.get_service_locations()


async def test_reject_incompatible_saved_units(hass):
    stat = series_id("42", LOC.id, HOURLY)
    metadata = {
        stat: (1, {"source": "smarthub", "has_sum": True, "unit_of_measurement": "Wh"})
    }
    with (
        patch("custom_components.smarthub.history.get_metadata", return_value=metadata),
        patch(
            "custom_components.smarthub.history.async_add_external_statistics"
        ) as write,
        pytest.raises(SmartHubDataError, match="Incompatible saved"),
    ):
        await store_report(hass, "42", LOC, HOURLY, read(report()))
    write.assert_not_called()


async def test_monthly_expires_between_polls(hass):
    entry = MockConfigEntry(
        domain="smarthub",
        data={
            "account_id": "42",
            "host": "demo.smarthub.coop",
            "email": "demo@example.invalid",
            "password": "test-only",
            "timezone": ZONE,
        },
    )
    entry.add_to_hass(hass)
    end = datetime(2026, 3, 31, 23, 59, tzinfo=PACIFIC)
    monthly = {"USAGE": [{"reading_time": end, "consumption": 55}]}
    with (
        patch.object(SmartHubAPI, "get_token"),
        patch.object(SmartHubAPI, "get_service_locations", return_value=[LOC]),
        patch.object(
            SmartHubAPI,
            "get_energy_data",
            side_effect=[SmartHubDataError, SmartHubDataError, monthly],
        ),
        patch("custom_components.smarthub.sensor.datetime") as clock,
        patch("custom_components.smarthub.coordinator.datetime") as poll_clock,
        patch(
            "custom_components.smarthub.sensor.async_track_point_in_utc_time"
        ) as timer,
    ):
        clock.now.return_value = poll_clock.now.return_value = end
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        entity = "sensor.smarthub_123_monthly_usage"
        assert float(hass.states.get(entity).state) == 55
        _, rollover, when = timer.call_args.args
        clock.now.return_value = end + timedelta(minutes=1)
        assert when == clock.now.return_value.astimezone(UTC)
        rollover(when)
        assert hass.states.get(entity).state == "unknown"
        assert await hass.config_entries.async_unload(entry.entry_id)
        timer.return_value.assert_called_once()


FALL = datetime(2024, 11, 3, tzinfo=PACIFIC)
SECOND = FALL.replace(hour=1, fold=1)


@pytest.mark.parametrize("value", [1, 2])
async def test_opalco_fall_split_recorder_replay_and_correction(hass, value):
    """Adjacent reports each supply a real 01:00 with its own UTC instant."""
    api = client()
    api.host = "opalco.smarthub.coop"
    start = FALL - DAY
    end = FALL + 2 * DAY
    first, second = report(start, 26), report(SECOND, 47)
    second["data"]["ELECTRIC"][0]["series"][0]["data"][0]["y"] = value
    boundary = int(SECOND.timestamp() * 1000)

    async def poll(method, path, *, json):
        assert (method, path) == ("POST", "secured/utility-usage/poll")
        if json["startDateTime"] == int(start.timestamp() * 1000):
            assert json["endDateTime"] == boundary
            return first
        assert json["startDateTime"] == boundary
        assert json["endDateTime"] == int(end.timestamp() * 1000)
        return second

    api._request = AsyncMock(side_effect=poll)
    for _ in range(2):
        data = await api.get_energy_data(LOC, HOURLY, start, end)
        rows = data["USAGE"]
        assert len(rows) == 73
        assert [r["reading_time"].fold for r in rows[25:27]] == [0, 1]
        assert [r["consumption"] for r in rows[25:27]] == [1, value]
        await store_report(hass, "42", LOC, HOURLY, data)
    assert api._request.await_count == 4
    # A correction applies only to the later occurrence. Do not drop the next day.
    second["data"]["ELECTRIC"][0]["series"][0]["data"][0]["y"] = 3
    corrected = await api.get_energy_data(LOC, HOURLY, start, end)
    await store_report(hass, "42", LOC, HOURLY, corrected)
    stat = series_id("42", LOC.id, HOURLY)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start.astimezone(UTC),
        end.astimezone(UTC),
        {stat},
        "hour",
        None,
        {"sum", "change"},
    )
    saved = stats[stat]
    assert [r["start"] for r in saved] == [
        start.timestamp() + i * 3600 for i in range(73)
    ]
    assert [r["change"] for r in saved[25:27]] == [1, 3]
    assert saved[-1]["sum"] == 75


@pytest.mark.parametrize(
    "defect",
    [
        "first_scope",
        "second_scope",
        "meter",
        "unit",
        "missing_first",
        "missing_second",
        "overlap",
        "direction",
        "duplicate",
        "malformed",
    ],
)
async def test_opalco_fall_split_rejects_ambiguous_fragments(defect):
    api = client()
    api.host = "opalco.smarthub.coop"
    left, right = report(FALL, 2), report(SECOND, 23)
    before = left["data"]["ELECTRIC"][0]
    after = right["data"]["ELECTRIC"][0]
    points = after["series"][0]["data"]
    if defect == "first_scope":
        before["meters"][0]["accountNumber"] = "77"
    elif defect == "second_scope":
        after["serviceLocationNumber"] = "777"
    elif defect == "meter":
        after["meters"][0]["seriesId"] = after["series"][0]["name"] = "other"
    elif defect == "unit":
        after["series"][0]["unitOfMeasure"] = "USD"
    elif defect == "missing_first":
        before["series"][0]["data"].pop()
    elif defect == "missing_second":
        points.pop(0)
    elif defect == "overlap":
        points.insert(0, before["series"][0]["data"][0])
    elif defect == "direction":
        before["meters"][0]["flowDirection"] = "TOTAL"
    elif defect == "duplicate":
        points.insert(0, points[0])
    else:
        after["series"] = []

    async def poll(method, path, *, json):
        return left if json["endDateTime"] == int(SECOND.timestamp() * 1000) else right

    api._request = AsyncMock(side_effect=poll)
    with (
        patch("custom_components.smarthub.api.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(SmartHubDataError),
    ):
        await api.get_energy_data(LOC, HOURLY, FALL, FALL + DAY)
    assert api._request.await_count <= 7


@pytest.mark.parametrize(
    ("tenant", "period", "start", "count"),
    [
        ("demo", HOURLY, FALL, 25),
        ("opalco", DAILY, FALL, 1),
        ("opalco", HOURLY, FALL + DAY, 24),
        ("opalco", HOURLY, datetime(2024, 3, 10, tzinfo=PACIFIC), 23),
    ],
)
async def test_only_opalco_hourly_fall_is_split(tenant, period, start, count):
    api = client()
    api.host = f"{tenant}.smarthub.coop"
    api._request = AsyncMock(return_value=report(start, count, period=period))
    result = await api.get_energy_data(LOC, period, start, start + DAY)
    assert len(result["USAGE"]) == count
    api._request.assert_awaited_once()
