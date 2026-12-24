"""Input normalization shared by setup and the client."""

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .exceptions import SmartHubConfigError


def sanitize_host(host: str) -> str:
    """Send credentials only to an HTTPS NISC tenant, without redirects."""
    if not host:
        return ""
    value = (
        host.strip()
        .lower()
        .removeprefix("https://")
        .removeprefix("http://")
        .rstrip("/")
    )
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.smarthub\.coop", value):
        raise SmartHubConfigError("Expected a SmartHub tenant hostname")
    return value


def parse_epoch_set_timezone(epoch: float, target_tz: ZoneInfo) -> datetime:
    """These numbers encode local clock labels as if they were UTC."""
    return datetime.fromtimestamp(epoch, UTC).replace(tzinfo=target_tz)
