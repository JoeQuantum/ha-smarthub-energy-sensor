"""Test the SmartHub Coop Energy config flow."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.smarthub.const import DOMAIN
from custom_components.smarthub.exceptions import (
    SmartHubAuthenticationError,
    SmartHubConnectionError,
)


async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {}

    with (
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.get_token",
            return_value="test-token",
        ),
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.close",
            return_value=None,
        ),
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.get_service_locations",
            return_value=[object()],
        ),
        patch(
            "custom_components.smarthub.async_setup_entry",
            return_value=True,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "email": "test@example.com",
                "password": "test-password",
                "account_id": "12345",
                "host": "test.smarthub.coop",
                "timezone": "UTC",
                "poll_interval": 360,
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] == FlowResultType.CREATE_ENTRY
    assert result2["title"] == "SmartHub"
    assert result2["data"] == {
        "email": "test@example.com",
        "password": "test-password",
        "account_id": "12345",
        "host": "test.smarthub.coop",
        "timezone": "UTC",
        "poll_interval": 360,
        "history_days": 7,
        "stale_hours": 54,
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_invalid_auth(hass: HomeAssistant) -> None:
    """Test we handle invalid auth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.get_token",
            side_effect=SmartHubAuthenticationError,
        ),
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.close",
            return_value=None,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "email": "test@example.com",
                "password": "test-password",
                "account_id": "12345",
                "host": "test.smarthub.coop",
                "timezone": "UTC",
                "poll_interval": 360,
            },
        )

    assert result2["type"] == FlowResultType.FORM
    assert result2["errors"] == {"base": "invalid_auth"}


async def test_form_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.get_token",
            side_effect=SmartHubConnectionError,
        ),
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.close",
            return_value=None,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "email": "test@example.com",
                "password": "test-password",
                "account_id": "12345",
                "host": "test.smarthub.coop",
                "timezone": "UTC",
                "poll_interval": 360,
            },
        )

    assert result2["type"] == FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}


async def test_form_unknown_exception(hass: HomeAssistant) -> None:
    """Test we handle unknown exception."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.get_token",
            side_effect=Exception,
        ),
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.close",
            return_value=None,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "email": "test@example.com",
                "password": "test-password",
                "account_id": "12345",
                "host": "test.smarthub.coop",
                "timezone": "UTC",
                "poll_interval": 360,
            },
        )

    assert result2["type"] == FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}


async def test_legacy_entry_cannot_have_a_second_writer(hass):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    config = {
        "host": "demo.smarthub.coop",
        "account_id": "42",
        "email": "test@example.invalid",
        "password": "test-only",
        "timezone": "UTC",
        "poll_interval": 360,
    }
    entry = MockConfigEntry(domain=DOMAIN, data=config, unique_id=None)
    entry.add_to_hass(hass)
    with patch("custom_components.smarthub.config_flow.SmartHubAPI.get_token") as login:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}, data=config
        )
        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        login.assert_not_called()


async def test_reconfigure_and_reauthenticate(hass):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    config = {
        "host": "demo.smarthub.coop",
        "account_id": "42",
        "email": "demo@example.invalid",
        "password": "test-only",
        "timezone": "UTC",
        "poll_interval": 360,
    }
    entry = MockConfigEntry(domain=DOMAIN, data=config, unique_id="42")
    entry.add_to_hass(hass)
    with (
        patch("custom_components.smarthub.config_flow.SmartHubAPI.get_token"),
        patch(
            "custom_components.smarthub.config_flow.SmartHubAPI.get_service_locations",
            return_value=[object()],
        ),
        patch("custom_components.smarthub.async_setup_entry", return_value=True),
    ):
        for source in (config_entries.SOURCE_RECONFIGURE, config_entries.SOURCE_REAUTH):
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": source, "entry_id": entry.entry_id},
                data=config if source == config_entries.SOURCE_REAUTH else None,
            )
            assert result["type"] == FlowResultType.FORM
            revised = dict(config, password="changed-" + source, poll_interval=720)
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], revised
            )
            await hass.async_block_till_done()
            assert result["type"] == FlowResultType.ABORT
            assert result["reason"] in ("reauth_successful", "reconfigure_successful")
            assert entry.data["password"] == revised["password"]
            assert entry.data["poll_interval"] == 720
