"""Exceptions for SmartHub integration."""


class SmartHubError(Exception):
    """Base class for SmartHub errors."""


class SmartHubConfigError(SmartHubError):
    """Configuration error."""


class SmartHubConnectionError(SmartHubError):
    """Connection error."""


class SmartHubAuthenticationError(SmartHubError):
    """Authentication error, optionally carrying the numeric HTTP status."""

    def __init__(self, message="Authorization failed", *, status=None):
        super().__init__(message)
        self.status = status


class SmartHubDataError(SmartHubError):
    """Data parsing error."""


class SmartHubTimeoutError(SmartHubError):
    """Request timeout error."""
