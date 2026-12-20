"""HTTP client wrapper for Capital.com API."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any

import httpx

from capital_cli import __version__

from .config import get_config
from .errors import (
    AccountChangedError,
    RateLimitedError,
    SessionError,
    UpstreamError,
    redact_secrets,
)
from .models import SessionTokens
from .rate_limit import get_rate_limiter
from .utils import PerLoop

logger = logging.getLogger(__name__)

TOO_MANY_REQUESTS = "error.too-many.requests"
INVALID_API_KEY = "error.invalid.api.key"

# Ends the message of a broker rate limit.
WAIT_BEFORE_REPEATING = "Wait before sending the request again."

# Said about a request that changes something when its answer is missing or a 5xx.
_MAY_BE_PROCESSED = (
    "The broker may have processed this request: check the current state before repeating it."
)
# Failures before anything was sent.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)


def _broker_error_code(response: httpx.Response) -> str | None:
    """The broker's ``errorCode`` from an error response body, if it has one."""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - a non-JSON body simply has no code
        return None
    code = body.get("errorCode") if isinstance(body, dict) else None
    return code if isinstance(code, str) and code else None


def _auth_error(response: httpx.Response) -> SessionError:
    """AUTH_FAILED for a 401/403, keeping the broker's error code when it sent one.

    The code tells a paused or unknown API key (``error.invalid.api.key``, checked
    before the password) apart from wrong login details (``error.invalid.details``).
    """
    status = response.status_code
    details: dict[str, Any] = {"status_code": status}
    message = f"Authentication failed: {status}"
    broker_code = _broker_error_code(response)
    if broker_code:
        details["broker_error_code"] = broker_code
        message += f" ({broker_code})"
        if broker_code == INVALID_API_KEY:
            message += (
                ". The API key does not exist or is paused. A rejected key is not "
                "checked again for up to a minute, so wait before logging in again."
            )
    return SessionError(message, code="AUTH_FAILED", details=details)


_HOST_SHOWN = 100


def _redirect_error(response: httpx.Response, *, changes: bool) -> UpstreamError:
    """UPSTREAM_ERROR for a 3xx: the answer is no result, and a redirect is never followed.

    Following it would send the session tokens to wherever it points. Of the target only
    the host is named: its path and query can hold anything. Only a 4xx says that a
    change was refused, so after a 3xx its outcome is as open as after a 5xx.
    """
    status = response.status_code
    try:
        # The ASCII form: decoded, a host written in other letters can read like a known one.
        target = httpx.URL(response.headers.get("location") or "")
        host = target.raw_host.decode("ascii", "replace")
    except Exception:  # noqa: BLE001 - a target that cannot be read is simply not named
        host = ""
    if len(host) > _HOST_SHOWN:
        host = host[:_HOST_SHOWN] + "..."
    message = f"HTTP {status}: the answer is a redirect{f' to {host}' if host else ''}"
    message += ", which is not followed."
    if changes:
        message += f" {_MAY_BE_PROCESSED}"
    return UpstreamError(message, status_code=status)


class _ChangesOnTheirWay:
    """Counts requests that change something and are sent but not answered yet."""

    def __init__(self) -> None:
        self._count = 0
        self._none = asyncio.Event()
        self._none.set()

    def __enter__(self) -> None:
        self._count += 1
        self._none.clear()

    def __exit__(self, *_: object) -> None:
        self._count -= 1
        if not self._count:
            self._none.set()

    async def wait_for_none(self) -> None:
        await self._none.wait()


class CapitalClient:
    """HTTP client for Capital.com REST API."""

    def __init__(self) -> None:
        self.config = get_config()
        self.rate_limiter = get_rate_limiter()
        self.session_tokens: SessionTokens | None = None
        self._client: httpx.AsyncClient | None = None
        self._relogin: Callable[..., Awaitable[None]] | None = None
        self._session_gate: Callable[[], Awaitable[None]] | None = None
        self._active_account: Callable[[], str | None] | None = None
        self._changes_on_their_way = PerLoop(_ChangesOnTheirWay)

    def set_relogin(self, callback: Callable[..., Awaitable[None]]) -> None:
        """Register an async callback used to force a re-login on auth expiry.

        It always receives ``failed_tokens`` (the tokens the rejected request was
        sent with, so a session that was renewed meanwhile is not renewed again).
        Before a request other than a GET is retried it also receives
        ``keep_account=True`` and ``account`` (the account that was active when the
        request was sent): it must raise unless the session is on that account.
        """
        self._relogin = callback

    def set_session_hooks(
        self,
        *,
        gate: Callable[[], Awaitable[None]],
        account: Callable[[], str | None],
    ) -> None:
        """Register the session manager's hooks.

        ``gate`` is awaited before every request except the session calls
        themselves (login, switch, logout): it returns once no login or account
        switch is in flight, so a request never goes out on a session that has not
        been switched to its account yet. ``account`` returns the active account id.
        """
        self._session_gate = gate
        self._active_account = account

    def _active(self) -> str | None:
        return self._active_account() if self._active_account else None

    def _get_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.config.api_base_url,
                timeout=httpx.Timeout(self.config.cap_http_timeout_s),
                follow_redirects=False,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": (
                        f"capitalcom-cli/{__version__} "
                        "(+https://github.com/SimonTarara62/capitalcom-cli)"
                    ),
                },
            )
        return self._client

    async def close(self) -> None:
        """Close HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _get_auth_headers(self) -> dict[str, str]:
        """Get authentication headers."""
        headers: dict[str, str] = {}

        # Add API key header for session creation
        headers["X-CAP-API-KEY"] = self.config.cap_api_key

        # Add session tokens if available
        if self.session_tokens:
            headers["CST"] = self.session_tokens.cst
            headers["X-SECURITY-TOKEN"] = self.session_tokens.x_security_token
            self.session_tokens.update_last_used()

        return headers

    def _log_request(self, method: str, url: str, **kwargs: Any) -> None:
        """Log HTTP request (with secret redaction)."""
        if logger.isEnabledFor(logging.DEBUG):
            safe_kwargs = {
                k: redact_secrets(v) if isinstance(v, dict) else v for k, v in kwargs.items()
            }
            logger.debug(f"Request: {method} {url} {safe_kwargs}")

    def _log_response(self, response: httpx.Response) -> None:
        """Log HTTP response (with secret redaction)."""
        if logger.isEnabledFor(logging.DEBUG):
            try:
                body = response.json()
                safe_body = redact_secrets(body) if isinstance(body, dict) else body
                logger.debug(f"Response: {response.status_code} {safe_body}")
            except Exception:
                logger.debug(f"Response: {response.status_code} (non-JSON)")

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        rate_limit_type: str = "global",
        retry_on_auth_error: bool = True,
        max_retries: int = 3,
        account: str | None = None,
    ) -> httpx.Response:
        """
        Make HTTP request with rate limiting and error handling.

        A request that changes something (any method but GET, ``/session`` excepted)
        belongs to one account: ``account``, or the account active when this is called.
        It is sent only while that account is active.

        Args:
            method: HTTP method
            path: API path (e.g., "/markets")
            json: JSON body
            params: Query parameters
            rate_limit_type: Type of rate limiting ("global", "session", "trading")
            retry_on_auth_error: Whether to re-login and retry once on an auth error
                (GET: 401/403; other methods: 401 only, never on /session)
            max_retries: Max retries for safe operations (GETs)
            account: Account a request that changes something was made for

        Returns:
            HTTP response

        Raises:
            UpstreamError: On HTTP errors
            SessionError: On auth errors
            AccountChangedError: Another account became active; the request was not processed
        """
        is_get = method.upper() == "GET"
        session_call = not is_get and path.rstrip("/") == "/session"
        changes = not is_get and not session_call
        if account is None:
            account = self._active()

        # Acquire rate limit token
        if rate_limit_type == "session":
            acquired = await self.rate_limiter.acquire_session()
        elif rate_limit_type == "trading":
            acquired = await self.rate_limiter.acquire_trading()
        else:
            acquired = await self.rate_limiter.acquire_global()

        if not acquired:
            from .errors import RateLimitError

            raise RateLimitError("Rate limit timeout")

        # Prepare request
        client = self._get_client()
        url = path

        self._log_request(method, url, json=json, params=params)

        attempt = 0
        auth_retried = False
        while True:
            if not session_call:
                if self._session_gate is not None:
                    await self._session_gate()
            elif method.upper() == "PUT":
                # An account switch: what was sent before it is still meant for the old
                # account. The gate holds back new requests meanwhile.
                await self._changes_on_their_way.get().wait_for_none()
            # What this attempt is sent with (no await between here and the send
            # being scheduled, so tokens and account belong together).
            sent_tokens = self.session_tokens
            sent_account = self._active()
            if changes and self._active_account is not None:
                if account is None:
                    account = sent_account
                elif sent_account != account:
                    raise AccountChangedError(account, sent_account)
            headers = self._get_auth_headers()
            try:
                with self._changes_on_their_way.get() if changes else nullcontext():
                    response = await client.request(
                        method=method,
                        url=url,
                        json=json,
                        params=params,
                        headers=headers,
                    )
            except asyncio.CancelledError:
                if changes:
                    logger.error(f"{method.upper()} {path} was interrupted. {_MAY_BE_PROCESSED}")
                raise
            except httpx.RequestError as e:
                if not changes and not isinstance(e, httpx.TimeoutException | httpx.ConnectError):
                    raise
                attempt += 1
                logger.warning(f"Request timeout/error (attempt {attempt}/{max_retries}): {e}")

                # Only retry safe operations (GETs)
                if not is_get or attempt >= max_retries:
                    message = f"Request failed after {max_retries} attempts: {str(e)}"
                    if changes and not isinstance(e, _NOT_SENT):
                        message = f"{message.rstrip('.')}. {_MAY_BE_PROCESSED}"
                    raise UpstreamError(message) from e

                # Exponential backoff
                await asyncio.sleep(min(2 ** (attempt - 1), 10))
                continue

            self._log_response(response)

            # Handle auth errors
            if response.status_code in (401, 403):
                if (
                    retry_on_auth_error
                    and not auth_retried
                    and self._relogin is not None
                    and self._may_relogin(method, path, response.status_code)
                ):
                    auth_retried = True
                    if is_get:
                        logger.warning("Auth error on GET; re-logging in and retrying once")
                        await self._relogin(failed_tokens=sent_tokens)
                    else:
                        # A 401 means the request was rejected, so sending it once
                        # more cannot duplicate an order. The re-login must end on
                        # the account that was active before, or it raises and the
                        # request is not sent again.
                        logger.warning(
                            f"401 on {method.upper()}; re-logging in on the same account "
                            "and retrying once"
                        )
                        await self._relogin(
                            keep_account=True, failed_tokens=sent_tokens, account=sent_account
                        )
                    continue
                raise _auth_error(response)

            # Handle other errors
            if response.status_code >= 400:
                error_body = None
                error_message = response.reason_phrase or "Error"

                try:
                    error_body = response.text
                    # Try to extract error from JSON response
                    if error_body:
                        try:
                            error_json = response.json()
                            # Capital.com returns {"errorCode": "message"}
                            if isinstance(error_json, dict) and "errorCode" in error_json:
                                error_message = error_json["errorCode"]
                            # Or it might be {"error": "...", "message": "..."}
                            elif isinstance(error_json, dict):
                                if "message" in error_json:
                                    error_message = error_json["message"]
                                elif "error" in error_json:
                                    error_message = error_json["error"]
                                else:
                                    # Use full JSON as string
                                    error_message = str(error_json)
                        except Exception:
                            # If JSON parsing fails, use raw text (truncate long responses)
                            if len(error_body) > 200:
                                error_message = error_body[:200] + "..."
                            else:
                                error_message = error_body
                except Exception:
                    pass

                if response.status_code == 429 or error_message == TOO_MANY_REQUESTS:
                    # The broker's own limit (logins, order creation, amends of
                    # pending orders). Never sent again automatically.
                    broker_code = _broker_error_code(response) or TOO_MANY_REQUESTS
                    message = (
                        f"HTTP {response.status_code}: {broker_code}. The broker's rate "
                        f"limit was reached. {WAIT_BEFORE_REPEATING}"
                    )
                    if changes and response.status_code >= 500:
                        # Only a 4xx says that the broker refused a change, whatever
                        # code the body of a 5xx has.
                        message = f"{message} {_MAY_BE_PROCESSED}"
                    raise RateLimitedError(
                        message,
                        status_code=response.status_code,
                        response_body=error_body,
                        broker_error_code=broker_code,
                    )

                message = f"HTTP {response.status_code}: {error_message}"
                if changes and response.status_code >= 500:
                    message = f"{message.rstrip('.')}. {_MAY_BE_PROCESSED}"
                raise UpstreamError(
                    message,
                    status_code=response.status_code,
                    response_body=error_body,
                )

            if response.status_code >= 300:
                raise _redirect_error(response, changes=changes)

            return response

    @staticmethod
    def _may_relogin(method: str, path: str, status_code: int) -> bool:
        """Whether an auth error on this request may trigger a re-login and one retry.

        GET requests: on 401 and 403, as before. Other methods: only on 401, and
        never on ``/session`` itself (login, account switch, logout) — a login that
        fails must not start another login.
        """
        if method.upper() == "GET":
            return True
        return status_code == 401 and path.rstrip("/") != "/session"

    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        """Make GET request."""
        return await self.request("GET", path, params=params)

    async def post(
        self,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        rate_limit_type: str = "global",
        account: str | None = None,
    ) -> httpx.Response:
        """Make POST request."""
        return await self.request(
            "POST",
            path,
            json=json,
            rate_limit_type=rate_limit_type,
            max_retries=1,  # No retries for POSTs
            account=account,
        )

    async def put(
        self, path: str, *, json: dict[str, Any] | None = None, account: str | None = None
    ) -> httpx.Response:
        """Make PUT request."""
        return await self.request(
            "PUT",
            path,
            json=json,
            max_retries=1,  # No retries for PUTs
            account=account,
        )

    async def delete(self, path: str, *, account: str | None = None) -> httpx.Response:
        """Make DELETE request."""
        return await self.request(
            "DELETE",
            path,
            max_retries=1,  # No retries for DELETEs
            account=account,
        )


# Global client instance
_client: CapitalClient | None = None


def get_client() -> CapitalClient:
    """Get or create the global client instance."""
    global _client
    if _client is None:
        _client = CapitalClient()
    return _client


async def close_client() -> None:
    """Close the global client."""
    global _client
    if _client is not None:
        await _client.close()
        _client = None


def reset_client() -> None:
    """Reset the global client (mainly for testing)."""
    global _client
    _client = None
