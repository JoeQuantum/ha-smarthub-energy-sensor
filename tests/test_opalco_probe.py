"""Offline tests for the opt-in OPALCO comparison command."""

from unittest.mock import AsyncMock, patch

import pytest

from custom_components.smarthub.api import SmartHubAPI
from custom_components.smarthub.exceptions import (
    SmartHubConfigError,
    SmartHubConnectionError,
)
from scripts import check_opalco as probe


@pytest.fixture(autouse=True)
def synthetic_environment(monkeypatch):
    for name in ("OPALCO_EMAIL", "OPALCO_PASSWORD", "OPALCO_ACCOUNT_ID", "OPALCO_TOTP"):
        monkeypatch.delenv(name, raising=False)


def test_prompt_is_private_and_ignores_partial_environment(monkeypatch, capsys):
    monkeypatch.setenv("OPALCO_EMAIL", "placeholder")
    inputs = ["demo@example.invalid", "test-only", "0042", ""]
    with (
        patch.object(probe.sys.stdin, "isatty", return_value=True),
        patch.object(probe, "getpass", side_effect=inputs),
    ):
        assert probe.credentials(prompt=True) == inputs
    assert capsys.readouterr() == ("", "")


def test_prompt_requires_terminal():
    with (
        patch.object(probe.sys.stdin, "isatty", return_value=False),
        pytest.raises(SmartHubConfigError),
    ):
        probe.credentials(prompt=True)


@pytest.mark.parametrize(
    "email, account", [("placeholder", "42"), ("demo@example.invalid", "placeholder")]
)
async def test_placeholder_is_not_a_login(monkeypatch, email, account):
    monkeypatch.setenv("OPALCO_EMAIL", email)
    monkeypatch.setenv("OPALCO_PASSWORD", "test-only")
    monkeypatch.setenv("OPALCO_ACCOUNT_ID", account)
    with patch.object(SmartHubAPI, "_send") as send, pytest.raises(SmartHubConfigError):
        await probe.run()
    send.assert_not_awaited()


@pytest.mark.parametrize(
    "proxies,bypass", [({}, False), ({"https": "http://proxy.invalid"}, True)]
)
async def test_proxy_required_before_credentials(proxies, bypass):
    with (
        patch.object(probe, "getproxies", return_value=proxies),
        patch.object(probe, "proxy_bypass", return_value=bypass),
        patch.object(probe, "credentials") as credentials,
        pytest.raises(SmartHubConnectionError),
    ):
        await probe.run(use_env_proxy=True)
    credentials.assert_not_called()


async def test_proxy_used_for_login_and_reads(monkeypatch):
    monkeypatch.setenv("OPALCO_EMAIL", "demo@example.invalid")
    monkeypatch.setenv("OPALCO_PASSWORD", "test-only")
    monkeypatch.setenv("OPALCO_ACCOUNT_ID", "42")
    proxy = "http://proxy.invalid"
    with (
        patch.object(probe, "getproxies", return_value={"https": proxy}),
        patch.object(probe, "proxy_bypass", return_value=False),
        patch.object(
            SmartHubAPI,
            "_send",
            new=AsyncMock(side_effect=[{"authorizationToken": "synthetic"}, []]),
        ) as send,
        pytest.raises(SmartHubConfigError, match="No active electricity"),
    ):
        await probe.run(use_env_proxy=True)
    assert [call.args[1] for call in send.await_args_list] == [
        "oauth/auth/v2",
        "secured/user-data",
    ]
    assert all(call.kwargs["proxy"] == proxy for call in send.await_args_list)
