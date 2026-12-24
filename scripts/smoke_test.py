"""Boot the built component in a disposable Home Assistant with no network."""

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest.mock import patch
from zipfile import ZipFile

from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import __version__
from homeassistant.helpers.recorder import async_initialize_recorder
from pytest_socket import disable_socket


async def fake_request(self, method, path, **kwargs):
    """Simulate the three SmartHub endpoints using one kWh per hour."""
    if path == "oauth/auth/v2":
        return {"authorizationToken": "test"}
    if path == "secured/user-data":
        return [
            {
                "account": "42",
                "services": ["ELEC"],
                "serviceLocationToUserDataServiceLocationSummaries": {
                    "123": [{"services": ["ELEC"]}]
                },
            }
        ]
    assert path == "secured/utility-usage/poll"
    payload = kwargs["json"]
    assert payload["accountNumber"] == "42"
    assert payload["serviceLocationNumber"] == "123"
    step = {"HOURLY": 1, "DAILY": 24, "MONTHLY": 744}[payload["timeFrame"]]
    points = [
        {"x": x, "y": step}
        for x in range(payload["startDateTime"], payload["endDateTime"], step * 3600000)
    ]
    return {
        "status": "COMPLETE",
        "data": {
            "ELECTRIC": [
                {
                    "type": "USAGE",
                    "unitOfMeasure": "KWH",
                    "meters": [{"seriesId": "demo", "flowDirection": "FORWARD"}],
                    "series": [{"name": "demo", "data": points}],
                }
            ]
        },
    }


async def run(config_dir):
    hass = core.HomeAssistant(config_dir)
    loader.async_setup(hass)
    hass.config.skip_pip = True
    config = {"recorder": {"commit_interval": 0}}
    hass.config_entries = config_entries.ConfigEntries(hass, config)
    try:
        assert await bootstrap.async_load_base_functionality(hass)
        async_initialize_recorder(hass)
        assert await setup.async_setup_component(hass, "recorder", config)
        await hass.async_start()
        from custom_components.smarthub import api

        assert Path(api.__file__).resolve().is_relative_to(Path(config_dir).resolve())
        entry = config_entries.ConfigEntry(
            version=1,
            minor_version=1,
            domain="smarthub",
            title="Test",
            data={
                "host": "demo.smarthub.coop",
                "account_id": "42",
                "email": "test@example.invalid",
                "password": "test-only",
                "timezone": "UTC",
                "history_days": 2,
            },
            options={},
            subentries_data=None,
            source="user",
            unique_id="42",
            discovery_keys=MappingProxyType({}),
        )
        with patch.object(api.SmartHubAPI, "_request", fake_request):
            await hass.config_entries.async_add(entry)
            assert entry.state == config_entries.ConfigEntryState.LOADED
            async with asyncio.timeout(20):
                while not entry.runtime_data.data["123"].get("last_reading_time"):
                    await asyncio.sleep(0.05)
            assert (
                len([s for s in hass.states.async_entity_ids() if "smarthub" in s]) == 3
            )
            hourly = "smarthub:smarthub_energy_sensor_42_123"
            daily = "smarthub:smarthub_energy_sensor_daily_42_123"
            stats = await get_instance(hass).async_add_executor_job(
                statistics_during_period,
                hass,
                datetime(2000, 1, 1, tzinfo=UTC),
                None,
                {hourly, daily},
                "hour",
                None,
                {"sum", "state"},
            )
            assert len(stats[hourly]) == 48 and len(stats[daily]) == 2
            assert stats[hourly][-1]["sum"] == stats[daily][-1]["sum"] == 48
            assert await hass.config_entries.async_unload(entry.entry_id)
            print(
                f"Home Assistant {__version__} passed setup, three entities, 48 hourly and two daily rows, 48 kWh, unload."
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
        asyncio.run(run(tmp))
