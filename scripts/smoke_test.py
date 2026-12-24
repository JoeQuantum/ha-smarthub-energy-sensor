"""Exercise the built component across two offline HA boots and one SQLite DB."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.components.energy import data as energy_data
from homeassistant.components.energy.validate import async_validate
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import __version__
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.recorder import async_initialize_recorder
from pytest_socket import disable_socket

ZONE = ZoneInfo("America/Los_Angeles")
TODAY = datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
HOURLY = "smarthub:smarthub_energy_sensor_42_123"
DAILY = "smarthub:smarthub_energy_sensor_daily_42_123"
COST = "smarthub:smarthub_cost_usd_sensor_daily_42_123"
CONFIG = {
    "host": "demo.smarthub.coop",
    "account_id": "42",
    "email": "test@example.invalid",
    "password": "test-only",
    "timezone": ZONE.key,
    "history_days": 3,
    "stale_hours": 54,
    "poll_interval": 360,
}


def epoch(local):
    """Model a supplier encoding local clock labels as UTC milliseconds."""
    return int(local.replace(tzinfo=UTC).timestamp() * 1000)


def hourly_values(start, end, correction):
    stamp = start.astimezone(UTC)
    while stamp < end.astimezone(UTC):
        local = stamp.astimezone(ZONE)
        value = 1 + (local.hour % 4) * 0.25
        if local == TODAY - 2 * DAY + 5 * HOUR:
            value += correction
        yield local, value
        stamp += HOUR


class Portal:
    """Synthetic read-only service. Keep the actual client and its retry logic."""

    correction = 0
    delayed = True
    status = 200
    logins = 0

    async def send(self, method, path, *, login, **kwargs):
        from custom_components.smarthub.exceptions import SmartHubAuthenticationError

        if login:
            assert (method, path) == ("POST", "oauth/auth/v2")
            self.logins += 1
            return {"authorizationToken": "synthetic"}
        if self.status != 200:
            status, self.status = self.status, 200
            raise SmartHubAuthenticationError(status=status)
        if path == "secured/user-data":
            assert method == "GET"
            return [
                {
                    "account": "42",
                    "services": ["ELEC"],
                    "serviceLocationToUserDataServiceLocationSummaries": {
                        "123": [{"services": ["ELEC"]}]
                    },
                }
            ]
        assert (method, path) == ("POST", "secured/utility-usage/poll")
        payload = kwargs["json"]
        assert payload["accountNumber"] == "42"
        assert payload["serviceLocationNumber"] == "123"
        start = datetime.fromtimestamp(payload["startDateTime"] / 1000, ZONE)
        end = datetime.fromtimestamp(payload["endDateTime"] / 1000, ZONE)
        assert start.hour == start.minute == 0
        period = payload["timeFrame"]
        if period == "MONTHLY":
            assert start.day == 1
            points = [{"x": epoch(start), "y": 12.5}]
        else:
            assert end.hour == end.minute == 0 and end <= TODAY
            if self.delayed:
                end = min(end, TODAY - DAY)
            if period == "HOURLY":
                points = [
                    {"x": epoch(local), "y": value}
                    for local, value in hourly_values(start, end, self.correction)
                ]
            else:
                assert period == "DAILY"
                points = []
                while start < end:
                    total = sum(
                        v for _, v in hourly_values(start, start + DAY, self.correction)
                    )
                    points.append({"x": epoch(start), "y": total})
                    start += DAY
        usage = {
            "type": "USAGE",
            "unitOfMeasure": "KWH",
            "meters": [{"seriesId": "demo", "flowDirection": "FORWARD"}],
            "series": [{"name": "demo", "data": points}],
        }
        return {
            "status": "COMPLETE",
            "data": {"ELECTRIC": [usage, {**usage, "type": "COST"}]},
        }


async def check(hass, entry, portal):
    async with asyncio.timeout(30):
        while (
            entry.state != config_entries.ConfigEntryState.LOADED
            or "sync_failed" not in entry.runtime_data.data["123"]
        ):
            await asyncio.sleep(0.05)
    assert not entry.runtime_data.data["123"]["sync_failed"]
    entities = {
        s.entity_id: s for s in hass.states.async_all() if "smarthub" in s.entity_id
    }
    assert len(entities) == 3, entities
    end = TODAY - DAY if portal.delayed else TODAY
    start = TODAY - 3 * DAY
    expected = list(hourly_values(start, end, portal.correction))
    latest = entities["sensor.smarthub_123_latest_hourly_interval"]
    assert datetime.fromisoformat(latest.state) == expected[-1][0].astimezone(UTC)
    assert latest.attributes["last_sync_had_errors"] is False
    monthly = entities["sensor.smarthub_123_monthly_usage"]
    if TODAY.day != 1 or datetime.now(ZONE).hour:
        assert float(monthly.state) == 12.5
    assert "state_class" not in monthly.attributes
    assert entities["binary_sensor.smarthub_123_usage_data_stale"].state == "off"
    rec = get_instance(hass)
    for resolution in ("hour", "day"):
        stats = await rec.async_add_executor_job(
            statistics_during_period,
            hass,
            start.astimezone(UTC),
            None,
            {HOURLY, DAILY, COST},
            resolution,
            None,
            {"sum", "state", "change"},
        )
        assert set(stats) == {HOURLY, DAILY}
        if resolution == "hour":
            assert [(p["start"], p["change"]) for p in stats[HOURLY]] == [
                (local.timestamp(), value) for local, value in expected
            ]
        else:
            assert [p["change"] for p in stats[HOURLY]] == [
                p["change"] for p in stats[DAILY]
            ]
        assert len(stats[DAILY]) == (end - start).days
        assert (
            stats[HOURLY][-1]["sum"]
            == stats[DAILY][-1]["sum"]
            == sum(v for _, v in expected)
        )
    manager = await energy_data.async_get_manager(hass)
    if manager.data is None:
        grid = energy_data.GRID_SOURCE_SCHEMA(
            {"type": "grid", "stat_energy_from": HOURLY, "cost_adjustment_day": 0}
        )
        await manager.async_update({"energy_sources": [grid]})
    assert manager.data["energy_sources"][0]["stat_energy_from"] == HOURLY
    assert (await async_validate(hass)).as_dict()["energy_sources"] == [[]]
    print(
        f"Verified {len(expected)} hours, {(end - start).days} days, {stats[HOURLY][-1]['sum']} kWh, entities and Energy."
    )


async def run(config_dir, portal, restart):
    hass = core.HomeAssistant(config_dir)
    loader.async_setup(hass)
    hass.config.skip_pip = True
    config = {"recorder": {"commit_interval": 0}}
    hass.config_entries = entries = config_entries.ConfigEntries(hass, config)
    try:
        assert await bootstrap.async_load_base_functionality(hass)
        await hass.config.async_set_time_zone(ZONE.key)
        async_initialize_recorder(hass)
        assert await setup.async_setup_component(hass, "recorder", config)
        await hass.async_start()
        from custom_components.smarthub import api

        assert Path(api.__file__).resolve().is_relative_to(Path(config_dir).resolve())
        with patch.object(api.SmartHubAPI, "_send", portal.send):
            if restart:
                (entry,) = entries.async_entries("smarthub")
                assert (await energy_data.async_get_manager(hass)).data
                # Check disk persistence before the client has a chance to refill it.
                stored = await get_instance(hass).async_add_executor_job(
                    statistics_during_period,
                    hass,
                    (TODAY - 3 * DAY).astimezone(UTC),
                    None,
                    {HOURLY, DAILY},
                    "hour",
                    None,
                    {"sum"},
                )
                expected = list(
                    hourly_values(TODAY - 3 * DAY, TODAY, portal.correction)
                )
                assert len(stored[HOURLY]) == len(expected) and len(stored[DAILY]) == 3
                assert (
                    stored[HOURLY][-1]["sum"]
                    == stored[DAILY][-1]["sum"]
                    == sum(v for _, v in expected)
                )
                assert await entries.async_setup(entry.entry_id)
            else:
                flow = await entries.flow.async_init(
                    "smarthub", context={"source": "user"}
                )
                result = await entries.flow.async_configure(
                    flow["flow_id"], dict(CONFIG)
                )
                assert result["type"] == FlowResultType.CREATE_ENTRY, result
                entry = result["result"]
            await check(hass, entry, portal)
            if not restart:
                # Repoll an unchanged day, renew once, then fill the lag and correct an hour.
                logins = portal.logins
                portal.status = 401
                await entry.runtime_data.async_refresh()
                assert portal.logins == logins + 2
                await check(hass, entry, portal)
                portal.delayed = False
                portal.correction = 2
                await entry.runtime_data.async_refresh()
                await check(hass, entry, portal)
            else:
                portal.status = 403
                await entry.runtime_data.async_refresh()
                assert not entry.runtime_data.last_update_success
                await hass.async_block_till_done()
                (flow,) = entries.flow.async_progress_by_handler("smarthub")
                assert flow["context"]["source"] == "reauth"
                result = await entries.flow.async_configure(
                    flow["flow_id"], {**CONFIG, "password": "changed-test-only"}
                )
                assert result["reason"] == "reauth_successful", result
                await hass.async_block_till_done()
                assert entry.data["password"] == "changed-test-only"
                await check(hass, entry, portal)
            assert await entries.async_unload(entry.entry_id)
            assert entry.state == config_entries.ConfigEntryState.NOT_LOADED
            assert not hasattr(entry, "runtime_data")
            assert all(
                s.state == "unavailable"
                for s in hass.states.async_all()
                if "smarthub" in s.entity_id
            )
    finally:
        await hass.async_stop(force=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run this test with assertions enabled")
    disable_socket(allow_unix_socket=True)
    with TemporaryDirectory() as tmp:
        with ZipFile(sys.argv[1]) as package:
            package.extractall(tmp)
        sys.path.insert(0, tmp)
        portal = Portal()
        asyncio.run(run(tmp, portal, False))
        asyncio.run(run(tmp, portal, True))
        print(
            f"Home Assistant {__version__} passed offline setup, recovery, restart, reauth and unload."
        )
