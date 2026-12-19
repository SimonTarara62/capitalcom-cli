"""TradingService — positions, orders, previews, and guarded broker mutations.

Presentation-free: each method moves the broker orchestration out of
``cli/trade_cmds.py`` and returns the parsed JSON / preview result. No
Typer/Rich/output here.

Every mutation has the same sequence: execution guards, the open-position-limit
check (execute-position only), preview lookup, broker-request build, the claim of
the preview and the count of the order (order executes only), the HTTP call,
recording the deal reference on the claimed preview, the confirmation wait, the
``active_account_id`` annotation, and the ``audit_mutation`` call. The
presentation-only ``warn_if_live`` banner stays in the CLI command.

The claim and the count are undone only when the broker definitely did not accept
the order (``order_definitely_not_accepted``); any other failure, including
cancellation, keeps them so the same preview cannot submit a second order.

Once the broker took a request, nothing raises any more except a cancellation: an
error there would read as if nothing had been sent (``_read_answer``, ``_complete``).

Each mutation belongs to the account that was active when it passed the guards. The
client refuses to send it on another one, and the result and the audit line name it.

``audit_mutation`` moves INTO the service because the audit line is a
side-effect of the mutation: SDK consumers get the same audit logging the CLI
has, not just CLI users.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from capital_cli.core.audit import audit_mutation
from capital_cli.core.config import get_config
from capital_cli.core.errors import CapitalCLIError, ErrorCode, PreviewError, UpstreamError
from capital_cli.core.http_client import get_client
from capital_cli.core.models import (
    PreviewPositionRequest,
    PreviewResult,
    PreviewWorkingOrderRequest,
)
from capital_cli.core.paths import check_identifier, item_path
from capital_cli.core.risk import (
    RiskEngine,
    get_risk_engine,
    order_day,
    order_definitely_not_accepted,
)
from capital_cli.core.session import get_session_manager
from capital_cli.services.confirmations import (
    build_broker_request,
    mutation_status,
    unconfirmed,
    wait_for_confirmation,
)

logger = logging.getLogger(__name__)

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
    """Claim the preview and count the order, then POST it.

    Between a successful claim and the POST outcome nothing releases the claim
    except a failure that certainly did not reach the broker. ``BaseException``
    is caught so a cancelled task keeps the claim; the error always propagates.
    """
    client = get_client()
    day = order_day()
    risk.claim_preview(preview_id, count_on=day)
    try:
        response = await client.post(path, json=body, rate_limit_type="trading", account=account)
    except BaseException as exc:
        if order_definitely_not_accepted(exc):
            risk.release_preview_claim(preview_id, counted_on=day)
        raise
    return _read_answer(response)


def _read_answer(response: httpx.Response) -> dict[str, Any]:
    """The broker's answer to a request it took, also when it does not say which deal it is."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data, reason = {}, "The broker's answer could not be read."
    elif data.get("dealReference"):
        return data
    else:
        reason = "The broker's answer has no deal reference."
    return {**data, "confirmation": unconfirmed(reason, UpstreamError(reason))}


async def _complete(
    data: dict[str, Any],
    *,
    command: str,
    account: str | None,
    wait: bool,
    timeout_s: float,
    preview_id: str | None = None,
    **audit: Any,
) -> dict[str, Any]:
    """Record a request the broker took, and add its confirmation and account to the answer."""
    reference = data.get("dealReference")
    try:
        if preview_id is not None:
            get_risk_engine().record_preview_execution(preview_id, reference)
        if wait and reference:
            try:
                confirmation = await wait_for_confirmation(reference, timeout_s=timeout_s)
            except Exception as exc:  # noqa: BLE001 - whatever it is, the request was sent
                confirmation = unconfirmed("The confirmation could not be read.", exc)
                reason = confirmation["error"]["message"]
                logger.warning(f"The confirmation of {reference} could not be read: {reason}")
            data["confirmation"] = confirmation
        # A cancellation from the meantime is raised here, where it is reported. Without
        # this it would silently replace the result when the task ends.
        await asyncio.sleep(0)
    except BaseException:
        logger.error(
            f"Interrupted, but the request was sent (deal reference {reference}). "
            "Check open positions and orders before repeating it."
        )
        raise
    finally:
        audit_mutation(
            command=command,
            env=get_config().cap_env.value,
            account=account,
            deal_reference=reference,
            status=mutation_status(data),
            preview_id=preview_id,
            **audit,
        )
    data["active_account_id"] = account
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
        path = item_path("/positions", deal_id=deal_id)
        sm = get_session_manager()
        client = get_client()
        await sm.ensure_logged_in()
        return (await client.get(path)).json()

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
        check_identifier("epic", request.epic)
        sm = get_session_manager()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        return await risk.preview_position(request, account_id=sm.account_id)

    async def preview_working_order(self, request: PreviewWorkingOrderRequest) -> PreviewResult:
        """Validate a working order against risk policy (no order). Delegates to risk engine."""
        check_identifier("epic", request.epic)
        sm = get_session_manager()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        return await risk.preview_working_order(request, account_id=sm.account_id)

    # ----- Execute (side effects, guarded) -----

    async def execute_position(
        self, preview_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Execute a previewed position (SIDE EFFECT).

        Sequence: guard -> preview kind -> open-position-limit -> preview -> build ->
        claim and count -> POST /positions -> record -> confirm -> audit.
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
        return await _complete(
            data,
            command="execute-position",
            account=account,
            wait=wait,
            timeout_s=timeout_s,
            epic=normalized.get("epic"),
            size=normalized.get("size"),
            preview_id=preview_id,
        )

    async def execute_working_order(
        self, preview_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Execute a previewed working order (SIDE EFFECT).

        Sequence: guard -> preview kind -> preview -> build -> claim and count ->
        POST /workingorders -> record -> confirm -> audit.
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
        return await _complete(
            data,
            command="execute-order",
            account=account,
            wait=wait,
            timeout_s=timeout_s,
            epic=normalized.get("epic"),
            size=normalized.get("size"),
            preview_id=preview_id,
        )

    async def close_position(
        self, deal_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Close an open position (SIDE EFFECT).

        Sequence: guard -> DELETE /positions/{id} -> confirm -> audit.
        """
        path = item_path("/positions", deal_id=deal_id)
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        data = _read_answer(await client.delete(path, account=account))
        return await _complete(
            data, command="close", account=account, wait=wait, timeout_s=timeout_s
        )

    async def cancel_order(
        self, deal_id: str, *, confirm: bool, wait: bool = True, timeout_s: float = 15.0
    ) -> dict[str, Any]:
        """Cancel a working order (SIDE EFFECT).

        Sequence: guard -> DELETE /workingorders/{id} -> confirm -> audit.
        """
        path = item_path("/workingorders", deal_id=deal_id)
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        data = _read_answer(await client.delete(path, account=account))
        return await _complete(
            data, command="cancel", account=account, wait=wait, timeout_s=timeout_s
        )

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
        path = item_path("/positions", deal_id=deal_id)
        body = _validate_amend(body, remove_stop, remove_profit)
        sm = get_session_manager()
        client = get_client()
        risk = get_risk_engine()
        await sm.ensure_logged_in()
        account = sm.account_id
        risk.validate_execution_guards(confirm=confirm)
        current_data = (await client.get(path)).json()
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
        data = _read_answer(await client.put(path, json=merged, account=account))
        data["amend_request"] = merged
        return await _complete(
            data, command="amend-position", account=account, wait=wait, timeout_s=timeout_s
        )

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
        path = item_path("/workingorders", deal_id=deal_id)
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
        data = _read_answer(await client.put(path, json=merged, account=account))
        data["amend_request"] = merged
        return await _complete(
            data, command="amend-order", account=account, wait=wait, timeout_s=timeout_s
        )
