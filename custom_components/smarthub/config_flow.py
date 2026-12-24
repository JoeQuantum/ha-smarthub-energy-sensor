"""Validate the tenant and selected account before starting background imports."""

import zoneinfo

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import SmartHubAPI
from .const import (
    DEFAULT_POLL_INTERVAL,
    DEFAULT_STALE_HOURS,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
)
from .exceptions import SmartHubAuthenticationError, SmartHubConfigError, SmartHubError
from .utils import sanitize_host


class SmartHubConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 1

    async def async_step_reauth(self, entry_data):
        return await self.async_step_user()

    async def async_step_reconfigure(self, user_input=None):
        return await self.async_step_user(user_input)

    async def async_step_user(self, user_input=None):
        errors = {}
        old = None
        if self.source == config_entries.SOURCE_RECONFIGURE:
            old = self._get_reconfigure_entry()
        elif self.source == config_entries.SOURCE_REAUTH:
            old = self._get_reauth_entry()
        defaults = old.data if old else {}
        zones = await self.hass.async_add_executor_job(zoneinfo.available_timezones)
        zone = defaults.get("timezone", "GMT" if old else self.hass.config.time_zone)
        if user_input is not None:
            data = dict(user_input)
            try:
                data["host"] = sanitize_host(data["host"])
                data["account_id"] = data["account_id"].strip()
                data["email"] = data["email"].strip()
                if (
                    not data["email"]
                    or not data["password"]
                    or not data["account_id"].isascii()
                    or not data["account_id"].isdigit()
                ):
                    raise SmartHubConfigError()
                if old and (
                    data["account_id"] != str(defaults["account_id"]).strip()
                    or data["host"] != sanitize_host(defaults["host"])
                    or data["timezone"] != zone
                ):
                    return self.async_abort(reason="wrong_account")
                if not old:
                    # Upstream statistic IDs omit the tenant. Avoid two writers,
                    # including legacy entries with no unique ID.
                    if any(
                        str(e.data.get("account_id")).strip() == data["account_id"]
                        for e in self._async_current_entries()
                    ):
                        return self.async_abort(reason="already_configured")
                    await self.async_set_unique_id(data["account_id"])
                    self._abort_if_unique_id_configured()
                hub = await SmartHubAPI.async_from_config(self.hass, data)
                try:
                    await hub.get_token()
                    await hub.get_service_locations()
                finally:
                    await hub.close()
            except SmartHubAuthenticationError:
                errors["base"] = "invalid_auth"
            except (SmartHubConfigError, KeyError, ValueError):
                errors["base"] = "invalid_input"
            except SmartHubError:
                errors["base"] = "cannot_connect"
            except AbortFlow:
                raise
            except Exception:  # noqa: BLE001 - prevent credential-bearing tracebacks
                errors["base"] = "unknown"
            else:
                if old:
                    return self.async_update_reload_and_abort(
                        old,
                        data={**defaults, **data, "mfa_totp": data.get("mfa_totp", "")},
                    )
                return self.async_create_entry(title="SmartHub", data=data)
        secret = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
        schema = vol.Schema(
            {
                vol.Required("email"): str,
                vol.Required("password"): secret,
                vol.Required("account_id"): str,
                vol.Required("host"): str,
                vol.Required(
                    "timezone", default=zone if zone in zones else "GMT"
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=sorted(zones), mode=SelectSelectorMode.DROPDOWN
                    )
                ),
                vol.Optional("mfa_totp"): secret,
                vol.Required(
                    "poll_interval",
                    default=defaults.get("poll_interval") or DEFAULT_POLL_INTERVAL,
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_POLL_INTERVAL, max=MAX_POLL_INTERVAL),
                ),
                vol.Required(
                    "history_days", default=defaults.get("history_days", 7)
                ): vol.All(vol.Coerce(int), vol.Range(min=2, max=90)),
                vol.Required(
                    "stale_hours",
                    default=defaults.get("stale_hours", DEFAULT_STALE_HOURS),
                ): vol.All(vol.Coerce(int), vol.Range(min=2, max=168)),
            }
        )
        safe = {
            key: defaults[key]
            for key in ("email", "account_id", "host")
            if key in defaults
        }
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, safe),
            errors=errors,
        )
