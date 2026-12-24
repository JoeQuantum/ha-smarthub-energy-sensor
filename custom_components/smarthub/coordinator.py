"""Refresh usage in bounded windows and never substitute zero for absent data."""

from __future__ import annotations

import logging
from datetime import datetime

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_STALE_HOURS, DOMAIN, Aggregation
from .exceptions import SmartHubAuthenticationError, SmartHubDataError, SmartHubError
from .history import bounds, last_time, recovery_range, series_id, store_report

_LOGGER = logging.getLogger(__name__)


class SmartHubDataUpdateCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, api, update_interval, config_entry):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=update_interval,
            config_entry=config_entry,
        )
        self.api = api
        self.account_id = str(config_entry.data["account_id"]).strip()
        self.zone = api.zone
        self.lookback = int(config_entry.data.get("history_days", 7))
        self.stale_hours = int(
            config_entry.data.get("stale_hours", DEFAULT_STALE_HOURS)
        )
        self.locations = []
        self.initial = True

    async def _sync(self, loc, period, now):
        stat = series_id(self.account_id, loc.id, period)
        latest, floor = await recovery_range(self.hass, stat, period, self.zone)
        for _ in range(3):
            start, end = bounds(now, latest, period, self.lookback)
            if floor is None:
                floor = start
            start = max(start, floor)
            report = await self.api.get_energy_data(
                loc, period, start_datetime=start, end_datetime=end
            )
            if not report or not report.get("USAGE"):
                raise SmartHubDataError("Empty report")
            await store_report(self.hass, self.account_id, loc, period, report)
            saved = await last_time(self.hass, stat)
            if (
                saved is None
                or (latest and saved <= latest)
                or end.date() >= now.date()
            ):
                return saved
            latest = saved
        return latest

    async def _async_update_data(self):
        if self.initial and self.locations:
            # Expose entities first. No historical request blocks HA startup.
            self.initial = False
            return {
                loc.id: {
                    "location": loc,
                    "last_reading_time": await last_time(
                        self.hass,
                        series_id(self.account_id, loc.id, Aggregation.HOURLY),
                    ),
                }
                for loc in self.locations
            }
        self.initial = False
        try:
            now = datetime.now(self.zone)
            if not self.locations:
                self.locations = await self.api.get_service_locations()
            result = {}
            for loc in self.locations:
                previous = (self.data or {}).get(loc.id, {})
                row = {
                    "location": loc,
                    "last_reading_time": previous.get("last_reading_time"),
                }
                if previous.get("period") == now.strftime("%Y-%m"):
                    row.update(previous)
                row["period"] = now.strftime("%Y-%m")
                row["sync_failed"] = False
                for period in (
                    Aggregation.HOURLY,
                    Aggregation.DAILY,
                    Aggregation.MONTHLY,
                ):
                    try:
                        if period != Aggregation.MONTHLY:
                            last = await self._sync(loc, period, now)
                            if period == Aggregation.HOURLY and last:
                                row["last_reading_time"] = last
                            continue
                        first = now.replace(
                            day=1, hour=0, minute=0, second=0, microsecond=0
                        )
                        if now.replace(minute=0, second=0, microsecond=0) <= first:
                            continue
                        report = await self.api.get_energy_data(
                            loc, period, start_datetime=first
                        )
                        if report and report.get("USAGE"):
                            current = report["USAGE"][-1]
                            if (
                                first.date()
                                <= current["reading_time"].date()
                                <= now.date()
                            ):
                                row["current_energy_usage"] = current["consumption"]
                    except SmartHubAuthenticationError:
                        raise
                    except SmartHubError:
                        # A later window can fail after earlier windows committed.
                        if period == Aggregation.HOURLY:
                            row["last_reading_time"] = await last_time(
                                self.hass, series_id(self.account_id, loc.id, period)
                            )
                        row["sync_failed"] = True
                        _LOGGER.warning(
                            "SmartHub %s report unavailable or inconsistent. Retaining saved data",
                            period.value,
                        )
                result[loc.id] = row
            return result
        except SmartHubAuthenticationError:
            raise ConfigEntryAuthFailed("Sign in again to SmartHub") from None
        except SmartHubError:
            raise UpdateFailed("Could not retrieve SmartHub locations") from None
        finally:
            # Close the HTTP connection after every report batch.
            await self.api.close()
