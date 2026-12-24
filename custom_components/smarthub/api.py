"""Minimal authenticated SmartHub client. Only read operations and login."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import aiohttp
import pyotp
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util.dt import async_get_time_zone

from .const import DEFAULT_TIMEOUT, ELECTRIC_SERVICE, FALLBACK_SERVICES, Aggregation
from .exceptions import (
    SmartHubAuthenticationError,
    SmartHubConfigError,
    SmartHubConnectionError,
    SmartHubDataError,
)
from .exceptions import SmartHubError as SmartHubAPIError
from .history import series_id, window
from .readings import join_fall_reports, parse
from .utils import sanitize_host

__all__ = ["Aggregation", "SmartHubAPI", "SmartHubAPIError", "SmartHubLocation"]


@dataclass(repr=False)
class SmartHubLocation:
    id: str
    service: str
    description: str
    provider: str
    account: str = ""


class SmartHubAPI:
    """One account on one NISC tenant, with a session scoped to a refresh."""

    def __init__(
        self,
        email,
        password,
        account_id,
        timezone,
        mfa_totp,
        host,
        timeout=DEFAULT_TIMEOUT,
        *,
        hass=None,
        zone=None,
    ):
        self.host = sanitize_host(host)
        self.email = email
        self.password = password
        self.account_id = str(account_id).strip()
        self.timezone = timezone
        self.zone = zone or ZoneInfo(timezone)
        self._hass = hass
        self.mfa_totp = mfa_totp
        self.timeout = timeout
        self.token = None
        self.primary_username = email
        self._session = None
        self._totp_windows = {}
        if not self.host or not self.account_id:
            raise SmartHubConfigError("Missing tenant or account")

    @classmethod
    async def async_from_config(cls, hass, config):
        """Load the zone off the event loop and isolate cookies per client."""
        timezone = config.get("timezone", "GMT")
        if (zone := await async_get_time_zone(timezone)) is None:
            raise SmartHubConfigError("Unknown utility time zone")
        client = cls(
            config["email"],
            config["password"],
            config["account_id"],
            timezone,
            config.get("mfa_totp", ""),
            config["host"],
            hass=hass,
            zone=zone,
        )
        if client.mfa_totp:
            # Validation and entry setup create different clients in quick succession.
            # Keep only time steps, never the code or secret, across those clients.
            client._totp_windows = hass.data.setdefault("smarthub_totp_windows", {})
        return client

    def parse_usage(self, data, aggregation=None, location=None, *, end=None):
        return parse(
            data,
            self.timezone,
            aggregation,
            account=self.account_id,
            location=location,
            end=end,
        )

    def parse_locations(self, location_json: list[dict]) -> list[SmartHubLocation]:
        """Find electricity providers by description or a known service code."""
        locations = []
        for entry in location_json:
            if entry.get("inactive", False):
                continue
            descriptions = entry.get(
                "serviceToServiceDescription", {"ELEC": "Electric Service"}
            )
            electric = {
                service
                for service, desc in descriptions.items()
                if isinstance(desc, str) and ELECTRIC_SERVICE in desc.lower()
            }
            electric.update(
                set(FALLBACK_SERVICES).intersection(entry.get("services", []))
            )
            providers = entry.get("serviceToProviders", {})
            names = entry.get("providerToDescription", {})
            summaries = entry.get(
                "serviceLocationToUserDataServiceLocationSummaries", {}
            )
            for location_id, rows in summaries.items():
                for row in rows:
                    if row.get("serviceStatus", "ACTIVE") != "ACTIVE":
                        continue
                    service = next(
                        (s for s in row.get("services", []) if s in electric), None
                    )
                    if not service:
                        continue
                    provider = (providers.get(service) or ["unknown"])[0]
                    locations.append(
                        SmartHubLocation(
                            id=str(location_id),
                            account=str(entry.get("account") or ""),
                            service=ELECTRIC_SERVICE,
                            description=row.get("description", ""),
                            provider=names.get(provider, provider),
                        )
                    )
        return locations

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            if self._hass is None:
                self._session = aiohttp.ClientSession(timeout=timeout)
            else:
                self._session = async_create_clientsession(
                    self._hass, auto_cleanup=False, timeout=timeout
                )
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            if self._hass is None:
                await self._session.close()
            else:
                self._session.detach()
            self._session = None
        self.token = None

    async def _request(self, method, path, *, login=False, **kwargs):
        """Renew a rejected bearer once, never retry a denied login or a 403."""
        if not login and not self.token:
            await self.get_token()
        for attempt in range(2):
            try:
                return await self._send(method, path, login=login, **kwargs)
            except SmartHubAuthenticationError as err:
                self.token = None
                if login or attempt or err.status != 401:
                    raise
                await self.get_token()

    async def _send(self, method, path, *, login, **kwargs):
        headers = {"User-Agent": "HomeAssistant SmartHub Integration"}
        if not login:
            headers.update(
                {
                    "Authorization": f"Bearer {self.token}",
                    "X-Nisc-Smarthub-Username": self.email,
                }
            )
        try:
            session = await self._get_session()
            send = session.get if method == "GET" else session.post
            async with send(
                f"https://{self.host}/services/{path}",
                headers=headers,
                allow_redirects=False,
                **kwargs,
            ) as response:
                if response.status in (401, 403):
                    raise SmartHubAuthenticationError(
                        "Authorization rejected", status=response.status
                    )
                if response.status != 200:
                    raise SmartHubConnectionError(f"SmartHub HTTP {response.status}")
                return await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError):
            raise SmartHubConnectionError("SmartHub request failed") from None

    async def get_token(self) -> str:
        for attempt in range(2):
            auth = {"userId": self.email, "password": self.password}
            if self.mfa_totp:
                key = (self.host, self.email.casefold())
                now = time.time()
                if int(now // 30) == self._totp_windows.get(key) or 30 - now % 30 < 5:
                    await asyncio.sleep(30 - now % 30 + 0.5)
                now = time.time()
                self._totp_windows[key] = int(now // 30)
                try:
                    auth["twoFactorCode"] = pyotp.TOTP(self.mfa_totp).at(
                        datetime.fromtimestamp(now, UTC)
                    )
                except (ValueError, TypeError):
                    raise SmartHubAuthenticationError(
                        "Invalid authenticator configuration"
                    ) from None
            result = await self._request("POST", "oauth/auth/v2", login=True, data=auth)
            if (
                isinstance(result, dict)
                and isinstance(result.get("authorizationToken"), str)
                and result["authorizationToken"]
            ):
                self.primary_username = result.get("primaryUsername") or self.email
                self.token = result["authorizationToken"]
                return self.token
            if not self.mfa_totp or attempt:
                break
        raise SmartHubAuthenticationError("No authorization token received")

    async def get_service_locations(self) -> list[SmartHubLocation]:
        if not self.token:
            await self.get_token()
        raw = await self._request(
            "GET", "secured/user-data", params={"userId": self.primary_username}
        )
        try:
            if not isinstance(raw, list):
                raise SmartHubDataError("Invalid location list")
            found = self.parse_locations(
                [row for row in raw if str(row.get("account")) == self.account_id]
            )
            active = {x.id: x for x in found if x.account == self.account_id}
            if not active:
                raise SmartHubConfigError(
                    "No active electricity location on selected account"
                )
            # Fail validation here instead of accepting a permanently unusable entry.
            for location_id in active:
                try:
                    series_id(self.account_id, location_id, Aggregation.HOURLY)
                except SmartHubDataError:
                    raise SmartHubConfigError(
                        "Unsupported service identifier"
                    ) from None
            return list(active.values())
        except (TypeError, AttributeError, IndexError, KeyError):
            raise SmartHubDataError("Invalid location metadata") from None

    async def get_energy_data(
        self,
        location: SmartHubLocation,
        aggregation: Aggregation,
        start_datetime: datetime | None = None,
        end_datetime: datetime | None = None,
    ) -> dict:
        if location.account != self.account_id:
            raise SmartHubConfigError("Location outside configured account")
        now = datetime.now(self.zone).replace(minute=0, second=0, microsecond=0)
        if end_datetime is not None and end_datetime.tzinfo is None:
            raise SmartHubDataError("Naive report endpoint")
        end = min(end_datetime, now) if end_datetime else now
        start = start_datetime or end - timedelta(days=3)
        if start.tzinfo is None or end <= start:
            raise SmartHubDataError("Invalid report window")
        payload = {
            "timeFrame": aggregation.value,
            "userId": self.email,
            "screen": "USAGE_EXPLORER",
            "includeDemand": False,
            "serviceLocationNumber": location.id,
            "accountNumber": self.account_id,
            "industries": ["ELECTRIC"],
            "selectedIndustry": "ELECTRIC",
            "startDateTime": int(start.timestamp() * 1000),
            "endDateTime": int(end.timestamp() * 1000),
        }
        split = None
        if (
            self.host == "opalco.smarthub.coop"
            and self.timezone == "America/Los_Angeles"
            and aggregation == Aggregation.HOURLY
        ):
            split = _pacific_fall_boundary(
                start.astimezone(self.zone), end.astimezone(self.zone)
            )

        def validate(data):
            if split is not None:
                data = join_fall_reports(first, data, split)
            result = self.parse_usage(
                data,
                aggregation.value,
                location.id,
                end=end if aggregation != Aggregation.MONTHLY else None,
            )
            if not result.get("USAGE"):
                raise SmartHubDataError("Empty report")
            if aggregation == Aggregation.MONTHLY:
                return result
            return window(result, start, end, aggregation)

        # Both requests share a deadline. Never save one side on its own.
        try:
            async with asyncio.timeout(65):
                if split is not None:
                    boundary = int(split.timestamp() * 1000)

                    def validate_first(data):
                        # Check scope and units before taking any data from this report.
                        result = self.parse_usage(data, aggregation.value, location.id)
                        if (
                            not result.get("USAGE")
                            or result["USAGE"][-1]["reading_time"].timestamp()
                            != split.timestamp() - 3600
                        ):
                            raise SmartHubDataError(
                                "Missing first occurrence of repeated hour"
                            )
                        return data

                    first = await self._poll(
                        {**payload, "endDateTime": boundary}, validate_first
                    )
                    payload["startDateTime"] = boundary
                return await self._poll(payload, validate)
        except TimeoutError:
            raise SmartHubDataError("Report timed out") from None

    async def _poll(self, payload, validate):
        """Wait for a usable response, including transient incomplete reports."""
        for delay in (0, 3, 5, 8, 12, 15):
            if delay:
                await asyncio.sleep(delay)
            data = await self._request(
                "POST", "secured/utility-usage/poll", json=payload
            )
            if not isinstance(data, dict):
                raise SmartHubDataError("Invalid poll response")
            if data.get("status") == "COMPLETE":
                try:
                    return validate(data)
                except SmartHubDataError:
                    continue
            elif data.get("status") != "PENDING":
                raise SmartHubDataError("Unexpected report status")
        raise SmartHubDataError("No usable report within retry budget")


def _pacific_fall_boundary(start: datetime, end: datetime) -> datetime | None:
    """Find the second 01:00 within a short Pacific report window."""
    candidate = start.replace(hour=1, minute=0, second=0, microsecond=0, fold=1)
    while candidate.date() <= end.date():
        if (
            candidate.timestamp() - candidate.replace(fold=0).timestamp() == 3600
            and start.timestamp() < candidate.timestamp() < end.timestamp()
        ):
            return candidate
        candidate = (candidate + timedelta(days=1)).replace(fold=1)
    return None
