"""Error codes and exception handling for Capital.com CLI."""

from typing import Any

# ============================================================
# Error Codes (from spec section 16)
# ============================================================


class ErrorCode:
    """Standard error codes."""

    # Configuration errors
    CONFIG_MISSING = "CONFIG_MISSING"
    CONFIG_INVALID = "CONFIG_INVALID"

    # Trading safety errors
    TRADING_DISABLED = "TRADING_DISABLED"
    DRY_RUN_ENABLED = "DRY_RUN_ENABLED"
    CONFIRM_REQUIRED = "CONFIRM_REQUIRED"
    EPIC_NOT_ALLOWED = "EPIC_NOT_ALLOWED"
    RISK_LIMIT = "RISK_LIMIT"

    # Session errors
    SESSION_EXPIRED = "SESSION_EXPIRED"
    SESSION_NOT_INITIALIZED = "SESSION_NOT_INITIALIZED"
    AUTH_FAILED = "AUTH_FAILED"
    STREAMING_DISABLED = "STREAMING_DISABLED"

    # Rate limiting
    RATE_LIMITED_LOCAL = "RATE_LIMITED_LOCAL"  # the local limiter refused to send
    RATE_LIMITED = "RATE_LIMITED"  # the broker answered HTTP 429 / error.too-many.requests

    # Broker/upstream errors
    BROKER_REJECTED = "BROKER_REJECTED"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"

    # Preview/execution errors
    PREVIEW_NOT_FOUND = "PREVIEW_NOT_FOUND"
    PREVIEW_EXPIRED = "PREVIEW_EXPIRED"
    PREVIEW_CHECKS_FAILED = "PREVIEW_CHECKS_FAILED"
    PREVIEW_ALREADY_USED = "PREVIEW_ALREADY_USED"
    PREVIEW_ACCOUNT_MISMATCH = "PREVIEW_ACCOUNT_MISMATCH"

    # General errors
    INVALID_REQUEST = "INVALID_REQUEST"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL_ERROR = "INTERNAL_ERROR"


# ============================================================
# Custom Exceptions
# ============================================================


class CapitalCLIError(Exception):
    """Base exception for Capital CLI errors."""

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(message)


class ConfigError(CapitalCLIError):
    """Configuration error."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.CONFIG_INVALID, message, details)


class ConfigMissingError(CapitalCLIError):
    """Required configuration (credentials) is missing."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.CONFIG_MISSING, message)


class TradingDisabledError(CapitalCLIError):
    """Trading is disabled."""

    def __init__(
        self, message: str = "Trading is disabled. Set CAP_ALLOW_TRADING=true to enable."
    ) -> None:
        super().__init__(ErrorCode.TRADING_DISABLED, message)


class DryRunError(CapitalCLIError):
    """Dry-run mode is enabled."""

    def __init__(
        self,
        message: str = (
            "Dry-run mode is enabled (CAP_DRY_RUN=true). Set CAP_DRY_RUN=false to allow executions."
        ),
    ) -> None:
        super().__init__(ErrorCode.DRY_RUN_ENABLED, message)


class ConfirmRequiredError(CapitalCLIError):
    """Explicit confirmation is required."""

    def __init__(
        self,
        message: str = "Explicit confirmation required.",
    ) -> None:
        super().__init__(ErrorCode.CONFIRM_REQUIRED, message)


class EpicNotAllowedError(CapitalCLIError):
    """Epic is not in the allowlist."""

    def __init__(self, epic: str, allowed: list[str]) -> None:
        allowed_str = ", ".join(allowed) if allowed else "none"
        message = (
            f"Epic '{epic}' is not in the allowlist (allowed: {allowed_str}). "
            "Add it to CAP_ALLOWED_EPICS to trade it."
        )
        super().__init__(
            ErrorCode.EPIC_NOT_ALLOWED,
            message,
            {"epic": epic, "allowed_epics": allowed},
        )


class RiskLimitError(CapitalCLIError):
    """Risk limit exceeded."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.RISK_LIMIT, message, details)


class SessionError(CapitalCLIError):
    """Session-related error."""

    def __init__(
        self,
        message: str,
        code: str = ErrorCode.SESSION_EXPIRED,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message, details)


class RateLimitError(CapitalCLIError):
    """Rate limit exceeded."""

    def __init__(
        self,
        message: str = "Rate limit exceeded. Please slow down your requests.",
        retry_after: float | None = None,
    ) -> None:
        details = {"retry_after_seconds": retry_after} if retry_after else None
        super().__init__(ErrorCode.RATE_LIMITED_LOCAL, message, details)


class BrokerError(CapitalCLIError):
    """Broker rejected the request."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.BROKER_REJECTED, message, details)


class UpstreamError(CapitalCLIError):
    """Upstream API error."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response_body: str | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if status_code is not None:
            details["status_code"] = status_code
        if response_body is not None:
            details["response_body"] = response_body
        super().__init__(ErrorCode.UPSTREAM_ERROR, message, details)


class RateLimitedError(UpstreamError):
    """The broker answered that a rate limit was reached.

    Raised for HTTP 429 or the broker code ``error.too-many.requests``. The
    request is never sent again automatically. With a 4xx status the broker
    refused it. With a 5xx status that is not certain: the message of a request
    that changes something then says that the broker may have processed it. A
    subclass of ``UpstreamError`` (same ``details``), so existing handlers still
    catch it; only ``code`` differs: ``RATE_LIMITED``.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response_body: str | None = None,
        broker_error_code: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, response_body=response_body)
        self.code = ErrorCode.RATE_LIMITED
        if broker_error_code is not None:
            self.details["broker_error_code"] = broker_error_code


class PreviewError(CapitalCLIError):
    """Preview-related error."""

    def __init__(
        self,
        message: str,
        code: str = ErrorCode.PREVIEW_NOT_FOUND,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message, details)


class AccountChangedError(PreviewError):
    """A request that changes something was made for another account than the active one.

    Raised before the request is sent, or before it is sent again after a 401, so the
    broker did not process it. Its code is ``PREVIEW_ACCOUNT_MISMATCH``, also for
    requests without a preview (close, cancel, amend).
    """

    def __init__(self, account: str, active: str | None) -> None:
        now = f"the active account is now {active}" if active else "no account is active now"
        super().__init__(
            f"This request was made for account {account}, but {now}. The broker did not "
            f"process it. Switch back to account {account} to repeat it.",
            code=ErrorCode.PREVIEW_ACCOUNT_MISMATCH,
            details={"account_id": account, "active_account_id": active},
        )


# ============================================================
# Error Helper Functions
# ============================================================


# Substrings that, if present in a (lower-cased) key, mark its value as secret.
# Includes the login `identifier` (an email) and any `email` field so credentials
# never leak into --verbose/debug logs of the login request body.
# This list deliberately errs toward over-redaction: it is debug-only and
# fail-safe, so redacting a harmless field is preferable to leaking a secret.
_SECRET_KEY_SUBSTRINGS = (
    "password",
    "token",
    "key",
    "secret",
    "identifier",
    "email",
)


def redact_secrets(data: dict[str, Any]) -> dict[str, Any]:
    """Redact secret values (passwords, tokens, keys, login identifier/email) from a dict."""
    redacted: dict[str, Any] = {}
    for key, value in data.items():
        if any(secret in key.lower() for secret in _SECRET_KEY_SUBSTRINGS):
            redacted[key] = "***REDACTED***"
        elif isinstance(value, dict):
            redacted[key] = redact_secrets(value)
        elif isinstance(value, list):
            redacted[key] = [
                redact_secrets(item) if isinstance(item, dict) else item for item in value
            ]
        else:
            redacted[key] = value

    return redacted
