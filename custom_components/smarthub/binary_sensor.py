"""An automation-ready problem sensor, even when new data stops arriving."""

from datetime import UTC, datetime, timedelta

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval

from .sensor import SmartHubEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(Stale(coordinator, entry, loc) for loc in coordinator.locations)


class Stale(SmartHubEntity, BinarySensorEntity):
    key = "stale"
    _attr_name = "Usage data stale"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    async def async_added_to_hass(self):
        await super().async_added_to_hass()

        @callback
        def update(_):
            self.async_write_ha_state()

        self.async_on_remove(
            async_track_time_interval(self.hass, update, timedelta(minutes=15))
        )

    @property
    def available(self):
        return True

    @property
    def is_on(self):
        last = self.row.get("last_reading_time")
        if last is None:
            return True if self.row.get("sync_failed") else None
        return datetime.now(UTC) - last - timedelta(hours=1) > timedelta(
            hours=self.coordinator.stale_hours
        )
