"""SmartHub config entry lifecycle."""

from datetime import timedelta

from homeassistant.const import Platform
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)

from .api import SmartHubAPI
from .const import DEFAULT_POLL_INTERVAL
from .coordinator import SmartHubDataUpdateCoordinator
from .exceptions import SmartHubAuthenticationError, SmartHubConfigError, SmartHubError

PLATFORMS = (Platform.SENSOR, Platform.BINARY_SENSOR)


async def async_setup_entry(hass, entry):
    config = entry.data
    if not all(config.get(k) for k in ("email", "password", "account_id", "host")):
        raise ConfigEntryError("Incomplete SmartHub configuration")
    try:
        api = SmartHubAPI(
            email=config["email"],
            password=config["password"],
            account_id=config["account_id"],
            timezone=config.get("timezone", "GMT"),
            mfa_totp=config.get("mfa_totp", ""),
            host=config["host"],
        )
    except (SmartHubConfigError, KeyError, ValueError):
        raise ConfigEntryError("Check SmartHub host and time zone") from None
    ready = False
    try:
        await api.get_token()
        interval = config.get("poll_interval") or DEFAULT_POLL_INTERVAL
        coordinator = SmartHubDataUpdateCoordinator(
            hass, api, timedelta(minutes=interval), entry
        )
        coordinator.locations = await api.get_service_locations()
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        entry.async_create_background_task(
            hass, coordinator.async_refresh(), "SmartHub initial import"
        )
        ready = True
        return True
    except SmartHubAuthenticationError:
        raise ConfigEntryAuthFailed("Sign in again to SmartHub") from None
    except SmartHubConfigError:
        raise ConfigEntryError("No matching electricity account") from None
    except SmartHubError:
        raise ConfigEntryNotReady("SmartHub temporarily unavailable") from None
    finally:
        if not ready:
            await api.close()


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.api.close()
    return True
