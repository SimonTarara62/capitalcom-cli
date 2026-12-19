"""Session management for Capital.com API."""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from .config import get_config
from .errors import (
    AccountChangedError,
    CapitalCLIError,
    ErrorCode,
    RateLimitedError,
    RateLimitError,
    SessionError,
    UpstreamError,
)
from .http_client import get_client
from .models import SessionStatus, SessionTokens
from .state import get_state_store
from .utils import PerLoop

logger = logging.getLogger(__name__)

_LONG_AGO = datetime.fromtimestamp(0, timezone.utc)
# "Log in whatever the session is": no request was rejected with any tokens.
_NO_REQUEST = SessionTokens(cst="", x_security_token="")


def _switch_refused(exc: BaseException) -> bool:
    """True when a failed account switch certainly left the session on its account."""
    if isinstance(exc, SessionError | RateLimitError):
        return exc.details.get("status_code") != 401  # 401: the session has ended
    status = exc.details.get("status_code") if isinstance(exc, UpstreamError) else None
    return isinstance(status, int) and 400 <= status <= 499


def session_owner(env: str, identifier: str) -> str:
    """Whose saved login it is: one environment and one Capital.com login (hashed).

    The API key is not part of it: after a new key the remembered account still applies.
    """
    login = hashlib.sha256(identifier.strip().lower().encode()).hexdigest()
    return f"{env}:{login[:16]}"


# Rounds of the hash behind ``api_key_mark``: about 30 ms on a laptop, once per process.
_MARK_ROUNDS = 100_000


def api_key_mark(owner: str, api_key: str) -> str:
    """Tells whether a saved session was made with this API key.

    A shortened, deliberately slow hash (PBKDF2-HMAC-SHA-256) of the key, salted with the
    owner: whoever has the state file can try out keys against it only slowly. Nothing
    made from the password is saved at all: with the API key at hand, which every request
    carries, such a value could be used to try out passwords.
    """

    def raw(text: str) -> bytes:
        return text.encode("utf-8", "backslashreplace")

    salt = raw(f"capctl saved session\0{owner}")
    return hashlib.pbkdf2_hmac("sha256", raw(api_key), salt, _MARK_ROUNDS, dklen=8).hex()


class SessionManager:
    """
    Manages session lifecycle for Capital.com API.

    Handles:
    - Login (POST /session)
    - Token storage (CST, X-SECURITY-TOKEN)
    - Auto-refresh on expiry
    - Keep-alive (GET /ping)
    - Logout (DELETE /session)
    """

    def __init__(self) -> None:
        self.config = get_config()
        self.client = get_client()
        self.client.set_relogin(self._force_relogin)
        self.client.set_session_hooks(gate=self.wait_until_settled, account=self._active_account)
        self.tokens: SessionTokens | None = None
        self.account_id: str | None = None
        # The account explicitly chosen via switch_account() / login(account_id=...);
        # re-applied after every re-login until logout().
        self.selected_account_id: str | None = None
        self._login_locks = PerLoop(asyncio.Lock)
        self._in_progress = False
        # Called after the broker switched the active account (see _switch).
        self._account_switch_listeners: list[Callable[[], Awaitable[None]]] = []
        self._state = get_state_store()
        self._owner = session_owner(self.config.cap_env.value, self.config.cap_identifier)
        self._mark: str | None = None  # see _made_with
        if self.config.cap_persist_session:
            self._restore_session()

    @asynccontextmanager
    async def _exclusive(self) -> AsyncIterator[None]:
        """One login or account switch at a time. Suspends only to wait for another one."""
        async with self._login_locks.get():
            if self._in_progress:
                # Another event loop was stopped in the middle of one.
                self._forget_tokens()
            self._in_progress = True
            try:
                yield
            except GeneratorExit:
                raise  # abandoned halfway with its event loop: the mark has to stay
            except BaseException:
                self._in_progress = False
                raise
            self._in_progress = False

    def _active_account(self) -> str | None:
        return self.account_id

    def _made_with(self) -> str:
        """The mark of this process's API key, made when a saved session first needs it."""
        if self._mark is None:
            self._mark = api_key_mark(self._owner, self.config.cap_api_key)
        return self._mark

    def _restore_session(self) -> None:
        """Adopt cached tokens from the state file if present and not expired."""
        cached = self._state.load_session(self._owner)
        if not cached:
            return
        try:
            tokens = SessionTokens(
                cst=cached["cst"],
                x_security_token=cached["x_security_token"],
                last_used_at=cached["last_used_at"],
            )
            selected = cached.get("selected_account_id")
            if isinstance(selected, str) and selected:
                # Adopt even when the tokens are stale: the next login re-applies it.
                self.selected_account_id = selected
            # Made with another API key (or by a version that did not say): only a login
            # with the current key may act for it. The record stays; the next login
            # replaces it, and the process that made it may still be using it.
            if cached.get("made_with") != self._made_with():
                return
            if tokens.is_expired():
                if not self.selected_account_id:
                    self._state.clear_session(self._owner)
                return
            self.tokens = tokens
            self.client.session_tokens = tokens
            self.account_id = cached.get("account_id")
        except Exception:  # noqa: BLE001 - corrupt entry is equivalent to no cached session
            logger.warning("Discarding corrupt cached session entry")
            self._state.clear_session(self._owner)
            return

    def _persist_session(self, *, usable: bool = True) -> None:
        """Save the session; not ``usable`` saves it as expired.

        Another process then logs in again instead of using it, and still takes over
        the remembered account.
        """
        if not (self.config.cap_persist_session and self.tokens):
            return
        last_used_at = self.tokens.last_used_at if usable else _LONG_AGO
        self._state.save_session(
            self._owner,
            cst=self.tokens.cst,
            x_security_token=self.tokens.x_security_token,
            last_used_at=last_used_at.isoformat(),
            account_id=self.account_id,
            selected_account_id=self.selected_account_id,
            made_with=self._made_with(),
        )

    def _forget_tokens(self) -> None:
        """Stop using a session whose account is not certain; the next call logs in again."""
        self.tokens = None
        self.client.session_tokens = None

    async def wait_until_settled(self) -> None:
        """Wait until no login and no account switch is in flight.

        A new session starts on the default account and only then switches to the
        pinned or selected one. The HTTP client waits here before it sends a
        request, so nothing goes out on a session that is not on its account yet.
        It must not suspend between the moment the lock is free and its return.
        """
        async with self._exclusive():
            pass

    async def _force_relogin(
        self,
        *,
        keep_account: bool = False,
        failed_tokens: SessionTokens | None = _NO_REQUEST,
        account: str | None = None,
    ) -> None:
        """Re-login callback used by the HTTP client on auth expiry.

        ``failed_tokens`` are the tokens the rejected request was sent with (``None``
        when there was no session): when the session has been renewed since (another
        request failed first), no further login is made.

        With ``keep_account`` (used before a request that changes something is
        sent again) the session must be on ``account`` — the account that was
        active when the request was sent — before this returns. A new session
        starts on the default account, so the account is selected again and then
        read back from the broker; if that cannot be done or confirmed this
        raises ``AUTH_FAILED`` and nothing is retried.
        """
        if not keep_account:
            await self._renew(failed_tokens)
            return

        expected = account if account is not None else self.account_id
        if expected is None:
            raise SessionError(
                "Authentication failed: the session has ended and the active account is "
                "not known, so the request was not sent again. Log in and repeat it.",
                code=ErrorCode.AUTH_FAILED,
            )
        try:
            await self._renew(failed_tokens, account=expected)
            if self.account_id != expected:
                # Another request renewed the session, or the account was switched
                # meanwhile: do not undo that.
                raise AccountChangedError(expected, self.account_id)
            # No re-login from inside this check: a 401 here means "not confirmed".
            response = await self.client.request("GET", "/session", retry_on_auth_error=False)
            data = response.json() if response.text else {}
            active = data.get("accountId") if isinstance(data, dict) else None
        except (RateLimitedError, AccountChangedError):
            raise  # these keep their own error code
        except Exception as e:  # noqa: BLE001 - any failure means "do not retry"
            reason = e.message if isinstance(e, CapitalCLIError) else str(e)
            raise SessionError(
                f"Authentication failed: the session has ended and could not be renewed "
                f"on account {expected} ({reason}). The request was not sent again.",
                code=ErrorCode.AUTH_FAILED,
                details=dict(e.details) if isinstance(e, CapitalCLIError) else None,
            ) from e
        if self.account_id != expected:  # switched while the answer was on its way
            raise AccountChangedError(expected, self.account_id)
        if active != expected:
            try:
                self._persist_session(usable=False)
            finally:
                self._forget_tokens()
            raise SessionError(
                f"Authentication failed: the session was renewed, but the broker reports "
                f"account {active} as active instead of account {expected}. "
                "The request was not sent again.",
                code=ErrorCode.AUTH_FAILED,
            )

    async def _renew(
        self, failed_tokens: SessionTokens | None, *, account: str | None = None
    ) -> None:
        """Start a new session unless there is a newer one than ``failed_tokens``.

        With ``account`` the new session ends on it. If another account is active by now
        (a switch or a logout meanwhile), nothing is done; the caller has to check.
        """
        async with self._exclusive():
            if (
                self.tokens is not None
                and failed_tokens is not _NO_REQUEST
                and (failed_tokens is None or self.tokens.cst != failed_tokens.cst)
            ):
                return
            if account is not None and account != self.account_id:
                return
            _, switched = await self._login_locked(keep_account_id=account)
        if switched:
            await self._notify_switched()

    async def login(self, *, force: bool = False, account_id: str | None = None) -> dict[str, Any]:
        """
        Create a new session.

        Args:
            force: Force login even if session is valid
            account_id: Account ID to switch to after login

        Returns:
            Login response data
        """
        async with self._exclusive():
            # Check if already logged in
            if not force and self.tokens and not self.tokens.is_expired():
                logger.debug("Session still valid, skipping login")
                response_data, switched = {"message": "Session already active"}, False
                if account_id and not (account_id == self.account_id == self.selected_account_id):
                    _, switched = await self._switch_locked(account_id, remember=True)
            else:
                response_data, switched = await self._login_locked(account_id=account_id)
        if switched:
            await self._notify_switched()
        return response_data

    async def _login_locked(
        self, *, account_id: str | None = None, keep_account_id: str | None = None
    ) -> tuple[dict[str, Any], bool]:
        """POST /session and select the account; the caller is in ``_exclusive()``.

        ``account_id`` is an explicit choice and is remembered; ``keep_account_id``
        only says where the new session has to end. Returns the login response and
        whether the account was switched.
        """
        logger.info(f"Logging in to {self.config.cap_env.value} environment")

        # Prepare login request
        login_data = {
            "identifier": self.config.cap_identifier,
            "password": self.config.cap_api_password,
            "encryptedPassword": False,
        }

        try:
            # POST /session with special rate limit
            response = await self.client.post(
                "/session",
                json=login_data,
                rate_limit_type="session",
            )

            # Extract tokens from headers
            cst = response.headers.get("CST")
            x_security_token = response.headers.get("X-SECURITY-TOKEN")

            if not cst or not x_security_token:
                raise SessionError("Login response missing required tokens")

            # Store tokens
            self.tokens = SessionTokens(
                cst=cst,
                x_security_token=x_security_token,
            )

            # Update client tokens
            self.client.session_tokens = self.tokens

            # Parse response body
            response_data: dict[str, Any] = response.json()

            # The account the broker starts the session on. It becomes the active account
            # only if the session stays on it, so that nothing is made for it by accident.
            current = response_data.get("currentAccountId", self.account_id)

            # Switch account if requested. Only an explicit login(account_id=...) becomes
            # the remembered selection; a pin (cap_default_account_id) or a re-applied
            # selection leaves it as it was.
            target_account = (
                account_id
                or keep_account_id
                or self.config.cap_default_account_id
                or self.selected_account_id
            )
            switched = False
            if target_account and target_account != current:
                _, switched = await self._switch_locked(
                    target_account, remember=bool(account_id), new_session=True
                )
            else:
                self.account_id = current
                if account_id:
                    self.selected_account_id = account_id
                self._persist_session()

            logger.info(f"Login successful, account: {self.account_id}")
            return response_data, switched

        except BaseException as e:  # also a cancelled login: it may not be on its account yet
            logger.error(f"Login failed: {str(e) or type(e).__name__}")
            self._forget_tokens()
            raise

    def add_account_switch_listener(self, listener: Callable[[], Awaitable[None]]) -> None:
        """Register an async callback run after every completed account switch.

        Switching to an account of another type removes the subscriptions of
        every WebSocket connection of the session while the connections stay
        open; the WebSocket client uses this to repeat its subscriptions.
        """
        self._account_switch_listeners.append(listener)

    async def switch_account(self, account_id: str) -> dict[str, Any]:
        """
        Switch to a different account.

        Args:
            account_id: Target account ID

        Returns:
            Response data
        """
        return await self._switch(account_id, remember=True)

    async def _switch(self, account_id: str, *, remember: bool) -> dict[str, Any]:
        """Switch once no login or other switch is in flight, then tell the listeners."""
        async with self._exclusive():
            result, switched = await self._switch_locked(account_id, remember=remember)
        if switched:
            await self._notify_switched()
        return result

    async def _switch_locked(
        self, account_id: str, *, remember: bool, new_session: bool = False
    ) -> tuple[dict[str, Any], bool]:
        """PUT /session to ``account_id``; the caller is in ``_exclusive()``.

        The account is recorded as the selection only if ``remember``. Returns the
        broker's answer and whether the account changed. The client sends this once
        every request that changes something and is on its way has been answered.

        If it fails without a clear refusal (timeout, dropped connection, 5xx,
        cancellation), the broker may have switched, so the session is not used again.
        A ``new_session`` is not on ``self.account_id`` yet: after a refusal the login
        fails, and the state file must not offer that session as usable either.
        """
        if not self.tokens:
            raise SessionError("Not logged in", code="SESSION_NOT_INITIALIZED")

        logger.info(f"Switching to account: {account_id}")

        # In case this process ends before the answer: no other one may take the session
        # for one that is still on the old account.
        self._persist_session(usable=False)
        switched = True
        try:
            response = await self.client.put(
                "/session",
                json={"accountId": account_id},
            )
            result: dict[str, Any] = response.json()
        except BaseException as e:
            switched = False
            # The broker refuses a switch to the account that is already active.
            if not isinstance(e, UpstreamError) or "error.not-different.accountId" not in e.message:
                if not _switch_refused(e):
                    self._forget_tokens()
                elif not new_session:
                    try:
                        self._persist_session()
                    except Exception as error:  # noqa: BLE001 - the refusal matters more
                        logger.warning(f"The session could not be saved: {error}")
                self._explain_refused_selection(account_id, remember, e)
                raise
            logger.debug(f"Account {account_id} is already active")
            result = {}

        # Update stored account ID
        self.account_id = account_id
        if remember:
            self.selected_account_id = account_id
        self._persist_session()

        return result, switched

    def _explain_refused_selection(
        self, account_id: str, remember: bool, error: BaseException
    ) -> None:
        """Raise a clearer error when the remembered account, not a chosen one, is refused."""
        if (
            isinstance(error, UpstreamError)
            and not isinstance(error, RateLimitedError)
            and _switch_refused(error)
            and not remember
            and account_id == self.selected_account_id
            and account_id != self.config.cap_default_account_id
        ):
            raise UpstreamError(
                f"The remembered account {account_id} could not be selected "
                f"({error.message}). Log in with another account, or log out to forget it.",
                status_code=error.details.get("status_code"),
                response_body=error.details.get("response_body"),
            ) from error

    async def _notify_switched(self) -> None:
        """Run the listeners; without the lock, so they can use the session."""
        for listener in list(self._account_switch_listeners):
            try:
                await listener()
            except Exception as e:  # noqa: BLE001 - the switch itself succeeded
                logger.warning(f"Account-switch listener failed: {e}")

    async def ping(self) -> dict[str, Any]:
        """
        Keep session alive.

        Returns:
            Ping response
        """
        if not self.tokens:
            raise SessionError("Not logged in", code="SESSION_NOT_INITIALIZED")

        logger.debug("Pinging session")
        response = await self.client.get("/ping")
        return response.json() if response.text else {"status": "ok"}

    async def server_time(self) -> dict[str, Any]:
        """Return the broker's current server time. No authentication required."""
        response = await self.client.get("/time")
        data = response.json() if response.text else {}
        return data if isinstance(data, dict) else {"serverTime": data}

    async def details(self) -> dict[str, Any]:
        """Return server-side session details (client id, account id, currency, timezone)."""
        await self.ensure_logged_in()
        response = await self.client.get("/session")
        return response.json() if response.text else {}

    async def encryption_key(self) -> dict[str, Any]:
        """Fetch the API encryption key and timestamp (encrypted-password login)."""
        response = await self.client.get("/session/encryptionKey")
        return response.json() if response.text else {}

    async def logout(self) -> None:
        """End session and clear tokens (and the remembered account selection)."""
        self.selected_account_id = None
        if not self.tokens:
            if self.config.cap_persist_session:
                self._state.clear_session(self._owner)
            logger.debug("Not logged in, nothing to logout")
            return

        try:
            logger.info("Logging out")
            await self.client.delete("/session")
        except Exception as e:
            logger.warning(f"Logout request failed: {e}")
        finally:
            # Clear tokens regardless of response
            self.tokens = None
            self.account_id = None
            self.client.session_tokens = None
            if self.config.cap_persist_session:
                self._state.clear_session(self._owner)

    async def ensure_logged_in(self, *, force: bool = False) -> None:
        """Ensure session is active, refresh if needed.

        ``force`` starts a new session even when the cached one looks valid
        locally (the broker may have ended it: logout elsewhere, expiry).
        """
        if force:
            logger.info("Forced re-login")
            await self.login(force=True)
            return

        if self.tokens and self.account_id is None:
            # The first login may still be selecting its account.
            await self.wait_until_settled()

        if not self.tokens:
            logger.info("No session, logging in")
            await self.login()
            return

        if self.tokens.is_expired():
            logger.info("Session expired, re-logging in")
            await self.login(force=True)
            return

        # Token is present and live (e.g. restored from cache). login() handles the
        # target-account switch on its own paths, but a still-valid/restored token
        # skips login entirely, so reconcile the active account here: the pin,
        # else the remembered selection (the selection itself is unchanged).
        if self._account_to_reapply() is None:
            return
        switched = False
        async with self._exclusive():
            # Read again: a switch or a login may have finished while this waited.
            target_account = self._account_to_reapply()
            if target_account is not None:
                logger.info(f"Reconciling active account to {target_account}")
                _, switched = await self._switch_locked(target_account, remember=False)
        if switched:
            await self._notify_switched()

    def _account_to_reapply(self) -> str | None:
        """The pinned, else the remembered account, when another account is active."""
        target = self.config.cap_default_account_id or self.selected_account_id
        return target if target and target != self.account_id else None

    def get_status(self) -> SessionStatus:
        """Get current session status."""
        if not self.tokens:
            return SessionStatus(
                env=self.config.cap_env.value,
                base_url=self.config.base_url,
                logged_in=False,
            )

        # Calculate expiry estimate (last_used_at is tz-aware UTC)
        age = (datetime.now(timezone.utc) - self.tokens.last_used_at).total_seconds()
        expires_in = max(0, int(540 - age))  # 9 minutes = 540 seconds

        return SessionStatus(
            env=self.config.cap_env.value,
            base_url=self.config.base_url,
            logged_in=True,
            account_id=self.account_id,
            last_used_at=self.tokens.last_used_at.isoformat(),
            expires_in_s_estimate=expires_in,
        )


# Global session manager instance
_session_manager: SessionManager | None = None


def get_session_manager() -> SessionManager:
    """Get or create the global session manager instance."""
    global _session_manager
    if _session_manager is None:
        _session_manager = SessionManager()
    return _session_manager


def reset_session_manager() -> None:
    """Reset the global session manager (mainly for testing)."""
    global _session_manager
    _session_manager = None
