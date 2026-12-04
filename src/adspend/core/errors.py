"""Errors raised on purpose. Anything else is a bug and should crash loudly."""


class AdspendError(Exception):
    """Base class for the errors this package expects and reports."""


class ConfigError(AdspendError):
    """The configuration is missing or invalid; the message names the file or variable."""


class DataError(AdspendError):
    """Data broke a rule of the landing contract, so nothing was written."""


class StorageError(AdspendError):
    """The warehouse or the archive failed a write or a read; the message names the system."""


class ConnectorError(AdspendError):
    """A call to an outside service failed: an ad platform, the NBU, the app, ERPNext, Gemini or
    the warehouse's MCP server.

    transient: trying again later can succeed (rate limit, timeout, server error).
    retry_after_s: how long the platform asked to wait, when it said.
    """

    def __init__(
        self,
        source: str,
        message: str,
        *,
        transient: bool,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source
        self.transient = transient
        self.retry_after_s = retry_after_s


class AuthError(ConnectorError):
    """The credentials are missing, expired or lack access; waiting does not help."""

    def __init__(self, source: str, message: str) -> None:
        super().__init__(source, message, transient=False)


class ResponseShapeError(ConnectorError):
    """The answer does not have the shape this code reads, which usually means an API change."""

    def __init__(self, source: str, message: str) -> None:
        super().__init__(source, message, transient=False)
