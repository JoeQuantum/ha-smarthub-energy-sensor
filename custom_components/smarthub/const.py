"""SmartHub configuration limits and report types."""

from enum import StrEnum

DOMAIN = "smarthub"
DEFAULT_POLL_INTERVAL = 360  # minutes
MIN_POLL_INTERVAL = 15
MAX_POLL_INTERVAL = 1440
DEFAULT_STALE_HOURS = 54  # one day of lag, one complete day and one poll
DEFAULT_TIMEOUT = 30  # seconds
ELECTRIC_SERVICE = "electric"
FALLBACK_SERVICES = ("ELEC", "1ELEC", "VELEC", "GELEC")


class Aggregation(StrEnum):
    """SmartHub report types and the original Recorder ID convention."""

    HOURLY = "HOURLY"
    DAILY = "DAILY"
    MONTHLY = "MONTHLY"

    @property
    def label(self) -> str:
        return self.value.title()

    @property
    def suffix(self) -> str:
        return "" if self == self.HOURLY else f"_{self.value.lower()}"
