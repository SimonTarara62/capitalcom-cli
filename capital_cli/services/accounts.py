"""AccountService — accounts, preferences, history, demo top-up.

Presentation-free: each method moves the request-building + HTTP call out of
``cli/account_cmds.py`` and returns the parsed JSON. No Typer/Rich/output here.

Mutation methods (``set_preferences``, ``demo_topup``) enforce their guard
*inside* the service, before any HTTP request, so SDK consumers are protected
exactly as the CLI is.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from capital_cli.core.config import get_config
from capital_cli.core.errors import CapitalCLIError, ConfirmRequiredError, ErrorCode
from capital_cli.core.http_client import get_client
from capital_cli.core.risk import get_risk_engine
from capital_cli.core.session import get_session_manager

MAX_LAST_PERIOD_S = 86400
MAX_ACTIVITY_WINDOW_DAYS = 31

_BROKER_FMT = "%Y-%m-%dT%H:%M:%S"


def _utcnow() -> datetime:
    """Current UTC time as a naive datetime (one seam so tests can freeze it)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_broker_datetime(value: str, name: str) -> datetime:
    """Parse ISO 8601 into a naive UTC datetime (bare date = midnight, naive = UTC)."""
    text = value.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise CapitalCLIError(
            ErrorCode.INVALID_REQUEST,
            f"{name} is not a valid ISO 8601 date-time: '{value}'.",
        ) from None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _check_last_period(last_period: int) -> None:
    if last_period > MAX_LAST_PERIOD_S:
        raise CapitalCLIError(
            ErrorCode.INVALID_REQUEST,
            f"last_period must be at most {MAX_LAST_PERIOD_S} seconds (24 hours). "
            "Use from_date and to_date for older history.",
        )


def _parse_bounds(
    from_date: str | None, to_date: str | None
) -> tuple[datetime | None, datetime | None]:
    start = _to_broker_datetime(from_date, "from_date") if from_date is not None else None
    end = _to_broker_datetime(to_date, "to_date") if to_date is not None else None
    if start is not None and end is not None and start > end:
        raise CapitalCLIError(ErrorCode.INVALID_REQUEST, "from_date must be before to_date.")
    return start, end


class AccountService:
    async def list(self) -> dict[str, Any]:
        """List all trading accounts (annotated with the active account id)."""
        sm = get_session_manager()
        await sm.ensure_logged_in()
        client = get_client()
        data = (await client.get("/accounts")).json()
        return {**data, "active_account_id": sm.account_id}

    async def get_preferences(self) -> dict[str, Any]:
        """Get account preferences (hedging, leverage)."""
        await get_session_manager().ensure_logged_in()
        client = get_client()
        return (await client.get("/accounts/preferences")).json()

    async def set_preferences(
        self,
        *,
        hedging: bool | None = None,
        leverages: dict[str, int] | None = None,
        confirm: bool,
    ) -> dict[str, Any]:
        """Set account preferences: hedging mode and/or per-asset-class leverage.

        Risk-gated: the mutation guard runs BEFORE the PUT request.
        """
        await get_session_manager().ensure_logged_in()
        client = get_client()
        get_risk_engine().validate_mutation_guards(confirm=confirm)
        body: dict[str, Any] = {}
        if hedging is not None:
            body["hedgingMode"] = hedging
        if leverages:
            body["leverages"] = leverages
        return (await client.put("/accounts/preferences", json=body)).json()

    async def demo_topup(self, amount: float, *, confirm: bool) -> dict[str, Any]:
        """Top up the demo account balance (demo environment only).

        Guarded: the demo-env check and the explicit-confirm check run BEFORE
        the POST request.
        """
        config = get_config()
        if config.cap_env.value != "demo":
            raise ValueError(
                "Demo top-up is only available on the demo environment (CAP_ENV=demo)."
            )
        if config.cap_require_explicit_confirm and not confirm:
            raise ConfirmRequiredError()
        await get_session_manager().ensure_logged_in()
        client = get_client()
        return (await client.post("/accounts/topUp", json={"amount": amount})).json()

    async def history_activity(
        self,
        *,
        last_period: int = 600,
        from_date: str | None = None,
        to_date: str | None = None,
        detailed: bool = False,
        deal_id: str | None = None,
    ) -> dict[str, Any]:
        """Get account activity history.

        Dates are ISO 8601 and interpreted as UTC (a bare date is midnight; a
        trailing ``Z`` or an offset is converted). With ``from_date`` and/or
        ``to_date`` the ``last_period`` is ignored: a missing ``to_date`` is now
        and a missing ``from_date`` is one day before ``to_date``. The broker
        serves activity one day per request, so the SDK pages the window in
        consecutive day-sized requests (newest first, up to 31 days) and
        concatenates the ``activities``. Without dates, ``last_period`` (at most
        86400 seconds) is sent as is.
        """
        start, end = _parse_bounds(from_date, to_date)
        windowed = start is not None or end is not None
        if not windowed:
            _check_last_period(last_period)
        await get_session_manager().ensure_logged_in()
        client = get_client()
        extra: dict[str, Any] = {}
        if detailed:
            extra["detailed"] = "true"
        if deal_id:
            extra["dealId"] = deal_id
        if not windowed:
            params = {"lastPeriod": last_period, **extra}
            return (await client.get("/history/activity", params=params)).json()

        if end is None:
            end = _utcnow().replace(microsecond=0)
        if start is None:
            start = end - timedelta(days=1)
        # Re-check: a defaulted bound (now / to - 1 day) can invert the order.
        if start > end:
            raise CapitalCLIError(ErrorCode.INVALID_REQUEST, "from_date must be before to_date.")
        span = end - start
        if span > timedelta(days=MAX_ACTIVITY_WINDOW_DAYS):
            days = -(-span // timedelta(days=1))
            raise CapitalCLIError(
                ErrorCode.INVALID_REQUEST,
                f"The activity history window is limited to {MAX_ACTIVITY_WINDOW_DAYS} days "
                f"per call (got {days} days).",
            )

        result: dict[str, Any] = {}
        activities: list[Any] = []
        chunk_end = end
        first = True
        while first or chunk_end > start:
            chunk_start = max(start, chunk_end - timedelta(days=1))
            params = {
                "from": chunk_start.strftime(_BROKER_FMT),
                "to": chunk_end.strftime(_BROKER_FMT),
                **extra,
            }
            data = (await client.get("/history/activity", params=params)).json()
            if first:
                result = dict(data)
                first = False
            earlier = list(activities)  # only rows from earlier chunks count as duplicates
            for row in data.get("activities", []):
                if row not in earlier:
                    activities.append(row)
            chunk_end = chunk_start
        result["activities"] = activities
        return result

    async def history_transactions(
        self,
        *,
        last_period: int = 600,
        type_: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
    ) -> dict[str, Any]:
        """Get transaction history.

        Dates are ISO 8601 and interpreted as UTC. With ``from_date`` and/or
        ``to_date`` the ``last_period`` is ignored and the window is sent in a
        single request. The broker returns at most 100 rows per call, newest
        first: narrow the window to reach older rows. Without dates,
        ``last_period`` (at most 86400 seconds) is sent as is.
        """
        start, end = _parse_bounds(from_date, to_date)
        if start is None and end is None:
            _check_last_period(last_period)
        await get_session_manager().ensure_logged_in()
        client = get_client()
        params: dict[str, Any] = {}
        if start is None and end is None:
            params["lastPeriod"] = last_period
        if type_:
            params["type"] = type_
        if start is not None:
            params["from"] = start.strftime(_BROKER_FMT)
        if end is not None:
            params["to"] = end.strftime(_BROKER_FMT)
        return (await client.get("/history/transactions", params=params)).json()
