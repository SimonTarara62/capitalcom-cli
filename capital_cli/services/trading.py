"""TradingService — positions, orders, previews, and guarded broker mutations.

Presentation-free: each method moves the broker orchestration out of
``cli/trade_cmds.py`` and returns the parsed JSON / preview result. No
Typer/Rich/output here.

MOVE-NOT-REWRITE: every mutation reproduces the exact CLI sequence —
execution guards, the open-position-limit check (execute-position only),
preview lookup, broker-request build, the single-use preview claim (order
executes only), the HTTP call with the same ``rate_limit_type``, recording the
deal reference on the claimed preview, ``increment_order_count``, the
confirmation wait, the ``active_account_id`` annotation, and the
``audit_mutation`` call — MINUS the presentation-only ``warn_if_live`` banner,
which stays in the CLI command.

The claim is released only when the broker definitely did not accept the order
(``order_definitely_not_accepted``); any other failure, including cancellation,
keeps it so the same preview cannot submit a second order.

Each mutation belongs to the account that was active when it passed the guards. The
client refuses to send it on another one, and the result and the audit line name it.

``audit_mutation`` moves INTO the service because the audit line is a
side-effect of the mutation: SDK consumers get the same audit logging the CLI
has, not just CLI users.
"""

from __future__ import annotations

from typing import Any

from capital_cli.core.audit import audit_mutation
from capital_cli.core.config import get_config
from capital_cli.core.errors import CapitalCLIError, ErrorCode, PreviewError
from capital_cli.core.http_client import get_client
from capital_cli.core.models import (
    PreviewPositionRequest,
    PreviewResult,
    PreviewWorkingOrderRequest,
)
from capital_cli.core.risk import RiskEngine, get_risk_engine, order_definitely_not_accepted
from capital_cli.core.session import get_session_manager
from capital_cli.services.confirmations import (
    build_broker_request,
    mutation_status,
    wait_for_confirmation,
)

_STOP_KEYS = ("stopLevel", "stopDistance", "stopAmount")
_PROFIT_KEYS = ("profitLevel", "profitDistance", "profitAmount")


def merge_amend_body(
    current: dict[str, Any],
    body: dict[str, Any],
    *,
    remove_stop: bool,
    remove_profit: bool,
    close_price: float | None = None,
) -> dict[str, Any]:
    """Build the full PUT body for an amend from the current state and the changes.

    The broker removes whatever a PUT omits, so every stop, take-profit, level
    and expiry the caller did not mention is carried over from ``current`` (a
    position's, or a working order's ``workingOrderData``). Caller keys always
    win and ``None`` values are ignored. Nothing is invented: a side that has no
    current stop or take-profit stays absent.

    - Stop untouched: ``stopLevel`` is carried; a trailing stop is instead sent
      as ``trailingStop`` plus ``stopDistance`` (its distance from
      ``close_price``) when the close price is known, unless the caller passes
      ``trailingStop=False`` (then the fixed ``stopLevel`` is kept). A current guaranteed stop
      is carried unless the caller sets ``guaranteedStop``.
    - Stop changed: the caller's keys are sent; ``trailingStop`` is carried only
      when the new stop is distance-based.
    - ``remove_stop`` / ``remove_profit``: that side is left out of the body.
    - Working orders: ``level`` is the caller's or the current ``orderLevel``;
      the expiry is the caller's or, for a good-till-date order, the current
      UTC expiry (the local-time field is never sent).
    """
    body = {k: v for k, v in body.items() if v is not None}
    merged: dict[str, Any] = dict(body)

    if remove_stop:
        for key in _STOP_KEYS:
            merged.pop(key, None)
    else:
        stop_changed = any(k in body for k in _STOP_KEYS)
        stop_level = current.get("stopLevel")
        if not stop_changed and stop_level is not None:
            if (
                current.get("trailingStop") is True
                and close_price is not None
                and body.get("trailingStop") is not False
            ):
                merged["trailingStop"] = True
                merged["stopDistance"] = round(abs(close_price - stop_level), 10)
            else:
                merged["stopLevel"] = stop_level
        elif (
            stop_changed
            and current.get("trailingStop") is True
            and "trailingStop" not in body
            and "stopDistance" in merged
        ):
            merged["trailingStop"] = True
        has_stop = any(k in merged for k in _STOP_KEYS)
        if has_stop and current.get("guaranteedStop") is True and "guaranteedStop" not in body:
            merged["guaranteedStop"] = True

    if remove_profit:
        for key in _PROFIT_KEYS:
            merged.pop(key, None)
    elif not any(k in body for k in _PROFIT_KEYS) and current.get("profitLevel") is not None:
        merged["profitLevel"] = current["profitLevel"]

    if "level" not in body and current.get("orderLevel") is not None:
        merged["level"] = current["orderLevel"]
    if (
        "goodTillDate" not in body
        and current.get("timeInForce") == "GOOD_TILL_DATE"
        and current.get("goodTillDateUTC")
    ):
        merged["goodTillDate"] = str(current["goodTillDateUTC"])[:19]
    return merged


def _validate_amend(body: dict[str, Any], remove_stop: bool, remove_profit: bool) -> dict[str, Any]:
    """Drop ``None`` values and refuse an empty or self-contradicting amend."""
    body = {k: v for k, v in body.items() if v is not None}
    if not body and not remove_stop and not remove_profit:
        raise CapitalCLIError(
            ErrorCode.INVALID_REQUEST,
            "Nothing to amend: give at least one field to change, or remove the stop "
            "or take-profit.",
        )
    if remove_stop and any(k in body for k in _STOP_KEYS):
        raise CapitalCLIError(
            ErrorCode.INVALID_REQUEST,
            "remove_stop cannot be combined with a new stop (stopLevel, stopDistance or "
            "stopAmount).",
        )
    if remove_profit and any(k in body for k in _PROFIT_KEYS):
        raise CapitalCLIError(
            ErrorCode.INVALID_REQUEST,
            "remove_profit cannot be combined with a new take-profit (profitLevel, "
            "profitDistance or profitAmount).",
        )
    return body


def _require_preview_kind(risk: RiskEngine, preview_id: str, *, working_order: bool) -> None:
    """Refuse to execute a preview as the other kind (a working-order preview carries "type")."""
    is_working_order = "type" in risk.get_preview(preview_id).normalized_request
    if is_working_order and not working_order:
        raise PreviewError(
            f"Preview {preview_id} is a working-order preview. Execute it as a working order.",
            code=ErrorCode.INVALID_REQUEST,
        )
    if working_order and not is_working_order:
        raise PreviewError(
            f"Preview {preview_id} is a position preview. Execute it as a position.",
            code=ErrorCode.INVALID_REQUEST,
        )


async def _submit_claimed_order(
    risk: RiskEngine, preview_id: str, path: str, body: dict[str, Any], account: str | None
) -> dict[str, Any]:
    """Claim the preview, POST the order, then record its deal reference.

    Between a successful claim and the POST outcome nothing releases the claim
    except a failure that certainly did not reach the broker. ``BaseException``
    is caught so a cancelled task keeps the claim; the error always propagates.
    """
    client = get_client()
    risk.claim_preview(preview_id)
    try:
        data: dict[str, Any] = (
            await client.post(path, json=body, rate_limit_type="trading", account=account)
        ).json()
    except BaseException as exc:
        if order_definitely_not_accepted(exc):
            risk.release_preview_claim(preview_id)
        raise
    risk.record_preview_execution(preview_id, data.get("dealReference"))
    return data


def _apply_limit(rows: list[Any], limit: int | None) -> list[Any]:
    """Return at most ``limit`` rows (all rows when ``limit`` is None)."""
    return rows if limit is None else rows[:limit]


class TradingService:
    # ----- Read-only -----

    async def list_positions(self, *, limit: int | None = None) -> dict[str, Any]:
        """List open positions (truncated client-side to ``limit`` when given)."""
        sm = get_session_manager()
        client = get_client()
        await sm.ensure_logged_in()
        data = (await client.get("/positions")).json()
        data["positions"] = _apply_limit(data.get("positions", []), limit)
        return data

    async def get_position(self, deal_id: str) -> dict[str, Any]:
        """Get a single position by deal ID."""
        sm = get_session_manager()
        client = get_client()
        await sm.ensure_logged_in()
        return (await client.get(f"/positions/{deal_id}")).json()

    async def list_orders(self, *, limit: int | None = None) -> dict[str, Any]:
        """List working orders (truncated client-side to ``limit`` when given)."""
        sm = get_session_manager()
        client = get_client()
        await sm.ensure_logged_in()
        data = (await client.get("/workingorders")).json()
        data["workingOrders"] = _apply_limit(data.get("workingOrders", []), limit)
        return data

    # ----- Preview (no side effects) -----

    async def preview_position(self, request: PreviewPositionRequest) -> PreviewResult:
        """Validate a position against risk policy (no trade). Delegates to risk engine."""
        sm = get_session_manager()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        return await risk.preview_position(request, account_id=sm.account_id)

    async def preview_working_order(self, request: PreviewWorkingOrderRequest) -> PreviewResult:
        """Validate a working order against risk policy (no order). Delegates to risk engine."""
        sm = get_session_manager()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        return await risk.preview_working_order(request, account_id=sm.account_id)

    # ----- Execute (side effects, guarded) -----

    async def execute_position(
        self, preview_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Execute a previewed position (SIDE EFFECT).

        Sequence: guard -> preview kind -> open-position-limit -> preview -> build -> claim ->
        POST /positions -> record -> increment -> confirm -> audit.
        """
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm, preview_id=preview_id, account_id=account)
        account = risk.get_preview(preview_id).account_id or account
        _require_preview_kind(risk, preview_id, working_order=False)
        # Enforce the max-open-positions safety limit (engine makes no HTTP calls).
        open_positions = (await client.get("/positions")).json().get("positions", [])
        risk.check_open_position_limit(len(open_positions))
        normalized = risk.get_preview(preview_id).normalized_request
        body = build_broker_request(normalized, include_order_fields=False)
        data = await _submit_claimed_order(risk, preview_id, "/positions", body, account)
        risk.increment_order_count()
        if wait and "dealReference" in data:
            data["confirmation"] = await wait_for_confirmation(
                data["dealReference"], timeout_s=timeout_s
            )
        data["active_account_id"] = account
        audit_mutation(
            command="execute-position",
            env=get_config().cap_env.value,
            account=account,
            epic=normalized.get("epic"),
            size=normalized.get("size"),
            preview_id=preview_id,
            deal_reference=data.get("dealReference"),
            status=mutation_status(data),
        )
        return data

    async def execute_working_order(
        self, preview_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Execute a previewed working order (SIDE EFFECT).

        Sequence: guard -> preview kind -> preview -> build -> claim -> POST /workingorders ->
        record -> increment -> confirm -> audit.
        """
        sm = get_session_manager()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm, preview_id=preview_id, account_id=account)
        account = risk.get_preview(preview_id).account_id or account
        _require_preview_kind(risk, preview_id, working_order=True)
        normalized = risk.get_preview(preview_id).normalized_request
        body = build_broker_request(normalized, include_order_fields=True)
        data = await _submit_claimed_order(risk, preview_id, "/workingorders", body, account)
        risk.increment_order_count()
        if wait and "dealReference" in data:
            data["confirmation"] = await wait_for_confirmation(
                data["dealReference"], timeout_s=timeout_s
            )
        data["active_account_id"] = account
        audit_mutation(
            command="execute-order",
            env=get_config().cap_env.value,
            account=account,
            epic=normalized.get("epic"),
            size=normalized.get("size"),
            preview_id=preview_id,
            deal_reference=data.get("dealReference"),
            status=mutation_status(data),
        )
        return data

    async def close_position(
        self, deal_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Close an open position (SIDE EFFECT).

        Sequence: guard -> DELETE /positions/{id} -> confirm -> audit.
        """
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        data = (await client.delete(f"/positions/{deal_id}", account=account)).json()
        if wait and "dealReference" in data:
            data["confirmation"] = await wait_for_confirmation(
                data["dealReference"], timeout_s=timeout_s
            )
        data["active_account_id"] = account
        audit_mutation(
            command="close",
            env=get_config().cap_env.value,
            account=account,
            deal_reference=data.get("dealReference"),
            status=mutation_status(data),
        )
        return data

    async def cancel_order(
        self, deal_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Cancel a working order (SIDE EFFECT).

        Sequence: guard -> DELETE /workingorders/{id} -> confirm -> audit.
        """
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        data = (await client.delete(f"/workingorders/{deal_id}", account=account)).json()
        if wait and "dealReference" in data:
            data["confirmation"] = await wait_for_confirmation(
                data["dealReference"], timeout_s=timeout_s
            )
        data["active_account_id"] = account
        audit_mutation(
            command="cancel",
            env=get_config().cap_env.value,
            account=account,
            deal_reference=data.get("dealReference"),
            status=mutation_status(data),
        )
        return data

    async def amend_position(
        self,
        deal_id: str,
        *,
        body: dict[str, Any],
        confirm: bool,
        wait: bool = True,
        timeout_s: float = 15.0,
        remove_stop: bool = False,
        remove_profit: bool = False,
    ) -> dict[str, Any]:
        """Amend the stop-loss / take-profit on an open position (SIDE EFFECT).

        The broker removes whatever a PUT omits, so the position is read first
        (GET /positions/{id}) and the stop and take-profit the caller did not
        mention are carried over (see ``merge_amend_body``). ``remove_stop`` /
        ``remove_profit`` explicitly remove that side and cannot be combined
        with a new value for it. Sequence: validate -> guard -> GET -> merge ->
        PUT /positions/{id} -> confirm -> audit. The result carries the merged
        body as ``amend_request``.
        """
        body = _validate_amend(body, remove_stop, remove_profit)
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        current_data = (await client.get(f"/positions/{deal_id}")).json()
        current = current_data.get("position") if isinstance(current_data, dict) else None
        if not isinstance(current, dict) or not current:
            raise CapitalCLIError(ErrorCode.NOT_FOUND, f"Position {deal_id} not found.")
        market = current_data.get("market")
        market = market if isinstance(market, dict) else {}
        direction = current.get("direction")
        close_price = (
            market.get("bid")
            if direction == "BUY"
            else (market.get("offer") if direction == "SELL" else None)
        )
        merged = merge_amend_body(
            current,
            body,
            remove_stop=remove_stop,
            remove_profit=remove_profit,
            close_price=close_price,
        )
        data = (await client.put(f"/positions/{deal_id}", json=merged, account=account)).json()
        if wait and "dealReference" in data:
            data["confirmation"] = await wait_for_confirmation(
                data["dealReference"], timeout_s=timeout_s
            )
        data["amend_request"] = merged
        data["active_account_id"] = account
        audit_mutation(
            command="amend-position",
            env=get_config().cap_env.value,
            account=account,
            deal_reference=data.get("dealReference"),
            status=mutation_status(data),
        )
        return data

    async def amend_order(
        self,
        deal_id: str,
        *,
        body: dict[str, Any],
        confirm: bool,
        wait: bool = True,
        timeout_s: float = 15.0,
        remove_stop: bool = False,
        remove_profit: bool = False,
    ) -> dict[str, Any]:
        """Amend a working order's level/expiry/stops-limits (SIDE EFFECT).

        The broker removes whatever a PUT omits, so the order is read first
        (from GET /workingorders, picking its ``dealId``; unknown ids raise
        NOT_FOUND) and the level, expiry, stop and take-profit the caller did
        not mention are carried over (see ``merge_amend_body``). ``remove_stop``
        / ``remove_profit`` explicitly remove that side. A good-till-date order
        whose UTC expiry is not reported is refused unless the caller passes
        ``goodTillDate``. Sequence: validate -> guard -> GET -> merge ->
        PUT /workingorders/{id} -> confirm -> audit.
        The result carries the merged body as ``amend_request``.
        """
        body = _validate_amend(body, remove_stop, remove_profit)
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        listing = (await client.get("/workingorders")).json()
        current: dict[str, Any] | None = None
        for item in listing.get("workingOrders") or []:
            wod = item.get("workingOrderData") if isinstance(item, dict) else None
            if isinstance(wod, dict) and wod.get("dealId") == deal_id:
                current = wod
                break
        if current is None:
            raise CapitalCLIError(ErrorCode.NOT_FOUND, f"Working order {deal_id} not found.")
        utc_expiry = current.get("goodTillDateUTC")
        if (
            current.get("timeInForce") == "GOOD_TILL_DATE"
            and "goodTillDate" not in body
            and not (isinstance(utc_expiry, str) and len(utc_expiry) >= 19)
        ):
            # Sending the PUT without an expiry would silently drop it.
            raise CapitalCLIError(
                ErrorCode.UPSTREAM_ERROR,
                f"Working order {deal_id} has an expiry that the broker did not report in UTC. "
                "Pass the expiry explicitly to amend this order.",
            )
        merged = merge_amend_body(
            current, body, remove_stop=remove_stop, remove_profit=remove_profit
        )
        data = (await client.put(f"/workingorders/{deal_id}", json=merged, account=account)).json()
        if wait and "dealReference" in data:
            data["confirmation"] = await wait_for_confirmation(
                data["dealReference"], timeout_s=timeout_s
            )
        data["amend_request"] = merged
        data["active_account_id"] = account
        audit_mutation(
            command="amend-order",
            env=get_config().cap_env.value,
            account=account,
            deal_reference=data.get("dealReference"),
            status=mutation_status(data),
        )
        return data
