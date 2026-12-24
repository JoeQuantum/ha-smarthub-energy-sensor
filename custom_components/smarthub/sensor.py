"""Display the monthly summary separately from late-arriving statistics."""

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import SmartHubDataUpdateCoordinator

__all__ = ["SmartHubDataUpdateCoordinator"]


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(
        entity(coordinator, entry, loc)
        for loc in coordinator.locations
        for entity in (Monthly, LastInterval)
    )


class SmartHubEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, location):
        super().__init__(coordinator)
        self.location_id = location.id
        self._attr_unique_id = f"{entry.entry_id}_{location.id}_{self.key}"
        self._attr_device_info = {
            "identifiers": {("smarthub", f"{entry.entry_id}_{location.id}")},
            "name": f"SmartHub {location.id}",
            "manufacturer": "NISC",
            "model": "Electricity usage",
        }

    @property
    def row(self):
        return (self.coordinator.data or {}).get(self.location_id, {})


class Monthly(SmartHubEntity, SensorEntity):
    key = "monthly"
    _attr_name = "Monthly usage"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"

    # This late billing summary must not become a second total-increasing series.
    @property
    def native_value(self):
        if self.row.get("period") == datetime.now(self.coordinator.zone).strftime(
            "%Y-%m"
        ):
            return self.row.get("current_energy_usage")
        return None


class LastInterval(SmartHubEntity, SensorEntity):
    key = "last_interval"
    _attr_name = "Latest hourly interval"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        return self.row.get("last_reading_time")

    @property
    def extra_state_attributes(self):
        return {"last_sync_had_errors": self.row.get("sync_failed")}
