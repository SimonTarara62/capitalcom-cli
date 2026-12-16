"""Risk engine and preview cache for trade validation."""

import logging
import math
from datetime import datetime, timezone
from typing import Any

from .config import get_config
from .errors import (
    AccountChangedError,
    CapitalCLIError,
    ConfirmRequiredError,
    DryRunError,
    ErrorCode,
    PreviewError,
    RateLimitError,
    RiskLimitError,
    SessionError,
    TradingDisabledError,
    UpstreamError,
)
from .http_client import get_client
from .models import (
    Direction,
    PreviewPositionRequest,
    PreviewResult,
    PreviewWorkingOrderRequest,
    RiskCheck,
)
from .state import get_state_store

logger = logging.getLogger(__name__)


def order_definitely_not_accepted(exc: BaseException) -> bool:
    """True only when a failed order POST certainly did not reach the broker.

    That is a 4xx upstream response, an auth failure (401/403), the local rate
    limiter or a changed account (request never sent). Anything else (timeout/network error
    with no status, 5xx, unknown exceptions, cancellation) is ambiguous: the
    order may have landed, so the preview claim must be kept.
    """
    if isinstance(exc, RateLimitError | AccountChangedError):
        return True
    if isinstance(exc, SessionError):
        return exc.code == ErrorCode.AUTH_FAILED
    if isinstance(exc, UpstreamError):
        status = exc.details.get("status_code")
        return isinstance(status, int) and 400 <= status <= 499
    return False


def _safe_positive_float(value: Any, default: float) -> float:
    """Coerce a broker-supplied value to a finite, positive float.

    Returns ``default`` when ``value`` is None/missing, not a real number, or
    non-finite/non-positive (NaN, inf, <= 0). This keeps malformed dealing-rules
    from poisoning the size math with TypeError/ValueError/ZeroDivisionError.
    """
    try:
        coerced = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(coerced) or coerced <= 0:
        return default
    return coerced


def _extract_rule_value(rules: dict[str, Any], key: str, default: float) -> float:
    """Pull ``rules[key]["value"]`` defensively (the rule or its value may be null)."""
    rule = rules.get(key)
    raw = rule.get("value") if isinstance(rule, dict) else None
    return _safe_positive_float(raw, default)


class RiskEngine:
    """
    Risk engine for trade validation and preview caching.

    Implements:
    - Trading enable/disable checks
    - Epic allowlist validation
    - Size limit validation
    - Position/order count limits
    - Preview cache with TTL
    - Size normalization
    """

    def __init__(self) -> None:
        self.config = get_config()
        self.client = get_client()
        self.state = get_state_store()

        # Preview cache: {preview_id: PreviewResult} (in-process fast path;
        # the persistent copy in StateStore is the source of truth)
        self._preview_cache: dict[str, PreviewResult] = {}
        # Day on which the order of a claimed preview was counted
        self._counted_on: dict[str, str] = {}

    def _check_daily_limit(self) -> RiskCheck:
        """Check if daily order limit is reached (persisted across invocations)."""
        # The trading "day" is the UTC day (matches the broker's server time).
        today = datetime.now(timezone.utc).date().isoformat()
        count = self.state.get_order_count(today)

        if count >= self.config.cap_max_orders_per_day:
            return RiskCheck(
                check="daily_order_limit",
                passed=False,
                message=(
                    f"Daily order limit reached ({count}/{self.config.cap_max_orders_per_day} "
                    "today, resets at 00:00 UTC). "
                    "The limit is set by CAP_MAX_ORDERS_PER_DAY."
                ),
            )

        return RiskCheck(
            check="daily_order_limit",
            passed=True,
            message=f"Daily orders: {count}/{self.config.cap_max_orders_per_day}",
        )

    def increment_order_count(self) -> str:
        """Increment the persisted daily order counter and return the day it counted on."""
        # The trading "day" is the UTC day (matches the broker's server time).
        today = datetime.now(timezone.utc).date().isoformat()
        self.state.increment_order_count(today)
        return today

    async def _get_market_details(self, epic: str) -> dict[str, Any]:
        """Fetch market details including dealing rules."""
        response = await self.client.get(f"/markets/{epic}")
        return response.json()

    def _validate_size(
        self,
        size: float,
        min_size: float,
        max_size: float,
        increment: float,
        *,
        auto_normalize: bool,
    ) -> tuple[float, RiskCheck]:
        """Validate the requested size (see ``_validate_size_detail``)."""
        effective, check, _ = self._validate_size_detail(
            size, min_size, max_size, increment, auto_normalize=auto_normalize
        )
        return effective, check

    def _validate_size_detail(
        self,
        size: float,
        min_size: float,
        max_size: float,
        increment: float,
        *,
        auto_normalize: bool,
    ) -> tuple[float, RiskCheck, float | None]:
        """Validate the requested size against broker dealing rules WITHOUT silently
        changing it.

        Returns (effective_size, check, suggested_size). ``suggested_size`` is the
        nearest valid size, set only when the check failed solely because of the
        increment. The effective size equals the requested
        size, except that increment misalignment is rounded ONLY when auto_normalize
        is True. Sizes below the broker minimum or above the broker maximum always
        fail (they are never silently clamped to the boundary).
        """
        if size < min_size:
            return (
                size,
                RiskCheck(
                    check="size",
                    passed=False,
                    message=f"Size {size} is below the broker minimum {min_size}. Use at least {min_size}.",
                ),
                None,
            )
        if size > max_size:
            return (
                size,
                RiskCheck(
                    check="size",
                    passed=False,
                    message=f"Size {size} is above the broker maximum {max_size}. Use at most {max_size}.",
                ),
                None,
            )
        valid = RiskCheck(check="size", passed=True, message=f"Size {size} is valid.")
        # Guard the increment math: a missing/zero/negative/non-finite increment
        # means "no increment constraint", so the size passes as-is.
        if not math.isfinite(increment) or increment <= 0:
            return size, valid, None
        rounded = round(size / increment) * increment
        tol = max(increment * 1e-4, 1e-9)
        if abs(rounded - size) <= tol:
            return size, valid, None
        if not auto_normalize:
            return (
                size,
                RiskCheck(
                    check="size",
                    passed=False,
                    message=(
                        f"Size {size} is not a multiple of the broker increment {increment}. "
                        f"Nearest valid size is {rounded}."
                    ),
                ),
                rounded if min_size <= rounded <= max_size else None,
            )
        if rounded < min_size or rounded > max_size:
            return (
                size,
                RiskCheck(
                    check="size",
                    passed=False,
                    message=f"Size {size} rounds to {rounded}, outside the broker range [{min_size}, {max_size}].",
                ),
                None,
            )
        return (
            rounded,
            RiskCheck(
                check="size",
                passed=True,
                message=f"Size normalized from {size} to {rounded} (increment {increment}).",
            ),
            None,
        )

    def check_open_position_limit(self, count: int) -> None:
        """Reject execution when the account already holds the maximum open positions.

        The risk engine never makes HTTP calls, so the caller (the execute-position
        command) supplies the current open-position count.

        Raises:
            RiskLimitError: If ``count`` is already at or above cap_max_open_positions.
        """
        limit = self.config.cap_max_open_positions
        if count >= limit:
            raise RiskLimitError(
                f"Open position limit reached ({count}/{limit}). "
                "Close a position or raise CAP_MAX_OPEN_POSITIONS.",
                details={"open_positions": count, "limit": limit},
            )

    def _finish(
        self,
        request: PreviewPositionRequest,
        checks: list[RiskCheck],
        *,
        effective_size: float | None = None,
        extra: dict[str, Any] | None = None,
        estimated_entry: float | None = None,
        estimated_risk_notes: str | None = None,
        suggested_size: float | None = None,
        account_id: str | None = None,
    ) -> PreviewResult:
        """Build, cache and persist a preview (passed or failed).

        ``normalized_request`` is always the request itself with the effective
        size once known; ``extra`` carries order-specific fields. Storing failed
        previews lets a later execute report which checks failed.
        """
        normalized_request = request.model_dump(mode="json")
        if effective_size is not None:
            normalized_request["size"] = effective_size
        if extra:
            normalized_request.update(extra)
        if any(c.check == "size" and not c.passed for c in checks):
            # Kept from earlier releases, where this was the whole normalized request.
            normalized_request["requested_size"] = request.size
        result = PreviewResult(
            normalized_request=normalized_request,
            account_id=account_id,
            checks=checks,
            all_checks_passed=all(c.passed for c in checks),
            estimated_entry=estimated_entry,
            estimated_risk_notes=estimated_risk_notes,
            suggested_size=suggested_size,
        )
        self._preview_cache[result.preview_id] = result
        self.state.save_preview(result, ttl_s=self.config.cap_preview_cache_ttl_s)
        logger.info(f"Created preview {result.preview_id} for {request.epic}")
        return result

    async def preview_position(
        self,
        request: PreviewPositionRequest,
        *,
        size_policy_limit: float | None = None,
        size_policy_label: str = "max_position_size",
        account_id: str | None = None,
        allow_closed_market: bool = False,
    ) -> PreviewResult:
        """
        Preview a position and validate against risk policy.

        Args:
            request: Position preview request
            size_policy_limit: Policy size ceiling to enforce. Defaults to
                cap_max_position_size; working-order previews pass
                cap_max_working_order_size instead.
            size_policy_label: Check name/label for the size-policy ceiling.
            account_id: Account the preview is created on; execution on another
                account is refused.
            allow_closed_market: Do not fail the ``market_open`` check on a closed
                market (working orders may be placed while a market is closed).

        Returns:
            Preview result with checks and normalized values
        """
        return await self._preview(
            request,
            size_policy_limit=size_policy_limit,
            size_policy_label=size_policy_label,
            extra=None,
            account_id=account_id,
            allow_closed_market=allow_closed_market,
        )

    async def _preview(
        self,
        request: PreviewPositionRequest,
        *,
        size_policy_limit: float | None,
        size_policy_label: str,
        extra: dict[str, Any] | None,
        account_id: str | None = None,
        allow_closed_market: bool = False,
    ) -> PreviewResult:
        if size_policy_limit is None:
            size_policy_limit = self.config.cap_max_position_size
        checks: list[RiskCheck] = []

        # Check 1: Trading enabled
        if not self.config.cap_allow_trading:
            checks.append(
                RiskCheck(
                    check="trading_enabled",
                    passed=False,
                    message="Trading is disabled (CAP_ALLOW_TRADING=false)",
                )
            )
            return self._finish(request, checks, extra=extra, account_id=account_id)

        checks.append(RiskCheck(check="trading_enabled", passed=True, message="Trading is enabled"))

        # Check 2: Epic allowlist
        if not self.config.is_epic_allowed(request.epic):
            checks.append(
                RiskCheck(
                    check="epic_allowed",
                    passed=False,
                    message=f"Epic '{request.epic}' not in allowlist",
                )
            )
            return self._finish(request, checks, extra=extra, account_id=account_id)

        checks.append(
            RiskCheck(
                check="epic_allowed", passed=True, message=f"Epic '{request.epic}' is allowed"
            )
        )

        # Check 3: stop / take-profit inputs (no network needed)
        conflicts = [
            f"{level} cannot be combined with {other}; give only one."
            for level, others in (
                ("stop_level", ("stop_distance", "stop_amount")),
                ("profit_level", ("profit_distance", "profit_amount")),
            )
            if getattr(request, level) is not None
            for other in others
            if getattr(request, other) is not None
        ]
        if conflicts:
            checks.append(
                RiskCheck(check="exclusive_inputs", passed=False, message=" ".join(conflicts))
            )
            return self._finish(request, checks, extra=extra, account_id=account_id)
        checks.append(
            RiskCheck(
                check="exclusive_inputs",
                passed=True,
                message="Stop and take-profit inputs are consistent.",
            )
        )

        # Check 4: Daily order limit
        daily_check = self._check_daily_limit()
        checks.append(daily_check)

        if not daily_check.passed:
            return self._finish(request, checks, extra=extra, account_id=account_id)

        # Fetch market details
        try:
            market_data = await self._get_market_details(request.epic)
        except Exception as e:
            logger.error(f"Failed to fetch market details for {request.epic}: {e}")
            checks.append(
                RiskCheck(
                    check="market_details",
                    passed=False,
                    message=f"Failed to fetch market details: {str(e)}",
                )
            )
            return self._finish(request, checks, extra=extra, account_id=account_id)

        checks.append(
            RiskCheck(check="market_details", passed=True, message="Market details fetched")
        )

        # Market status (a closed market does not stop the size checks from running)
        snapshot = market_data.get("snapshot")
        if not isinstance(snapshot, dict):
            snapshot = {}
        status = snapshot.get("marketStatus")
        if not isinstance(status, str):
            market_open = RiskCheck(
                check="market_open",
                passed=True,
                message=f"Market status for {request.epic} was not reported.",
            )
        elif status == "TRADEABLE":
            market_open = RiskCheck(
                check="market_open",
                passed=True,
                message=f"Market {request.epic} is open (status: TRADEABLE).",
            )
        elif allow_closed_market:
            market_open = RiskCheck(
                check="market_open",
                passed=True,
                message=(
                    f"Market {request.epic} is not open (status: {status}); "
                    "a working order can still be placed."
                ),
            )
        else:
            market_open = RiskCheck(
                check="market_open",
                passed=False,
                message=f"Market {request.epic} is not open for trading (status: {status}).",
            )
        checks.append(market_open)

        # Extract dealing rules (broker values may be null/missing/non-finite)
        dealing_rules = market_data.get("dealingRules")
        if not isinstance(dealing_rules, dict):
            dealing_rules = {}
        min_deal_size = _extract_rule_value(dealing_rules, "minDealSize", 0.1)
        max_deal_size = _extract_rule_value(dealing_rules, "maxDealSize", 1000.0)
        min_size_increment = _extract_rule_value(dealing_rules, "minSizeIncrement", 0.1)

        # Check 6: Validate size against broker dealing rules (no silent changes)
        effective_size, size_check, suggested_size = self._validate_size_detail(
            request.size,
            min_deal_size,
            max_deal_size,
            min_size_increment,
            auto_normalize=request.auto_normalize_size,
        )
        checks.append(size_check)
        if not size_check.passed:
            return self._finish(
                request,
                checks,
                effective_size=effective_size,
                extra=extra,
                suggested_size=suggested_size,
                account_id=account_id,
            )

        # Check 7: Max size policy (position vs working-order limit, per caller)
        if effective_size > size_policy_limit:
            setting = (
                "CAP_MAX_WORKING_ORDER_SIZE"
                if size_policy_label == "max_working_order_size"
                else "CAP_MAX_POSITION_SIZE"
            )
            message = (
                f"Size {effective_size} exceeds the limit of {size_policy_limit} set by {setting}."
            )
            if min_deal_size > size_policy_limit:
                message += (
                    f" The broker minimum for {request.epic} is {min_deal_size}, "
                    f"so {request.epic} cannot be traded under this limit."
                )
            checks.append(RiskCheck(check=size_policy_label, passed=False, message=message))
            return self._finish(
                request,
                checks,
                effective_size=effective_size,
                extra=extra,
                account_id=account_id,
            )

        checks.append(
            RiskCheck(
                check=size_policy_label,
                passed=True,
                message=f"Size {effective_size} within limit {size_policy_limit}",
            )
        )

        # Extract snapshot for entry price estimate
        estimated_entry = None
        if request.direction == Direction.BUY:
            estimated_entry = snapshot.get("offer")
        else:
            estimated_entry = snapshot.get("bid")

        return self._finish(
            request,
            checks,
            effective_size=effective_size,
            extra=extra,
            account_id=account_id,
            estimated_entry=estimated_entry,
            estimated_risk_notes="Preview only; actual execution may differ based on market conditions.",
        )

    async def preview_working_order(
        self, request: PreviewWorkingOrderRequest, *, account_id: str | None = None
    ) -> PreviewResult:
        """Preview a working order (similar to position preview)."""
        # Convert to position request for validation
        position_request = PreviewPositionRequest(
            epic=request.epic,
            direction=request.direction,
            size=request.size,
            guaranteed_stop=request.guaranteed_stop,
            trailing_stop=request.trailing_stop,
            stop_level=request.stop_level,
            stop_distance=request.stop_distance,
            stop_amount=request.stop_amount,
            profit_level=request.profit_level,
            profit_distance=request.profit_distance,
            profit_amount=request.profit_amount,
            auto_normalize_size=request.auto_normalize_size,
        )

        # Order-specific fields are stored with the preview so the CLI's separate
        # execute-order process (which loads from the state file) sees them.
        extra: dict[str, Any] = {"type": request.type.value, "level": request.level}
        if request.good_till_date:
            extra["good_till_date"] = request.good_till_date

        # Run position checks, but enforce the working-order size ceiling.
        return await self._preview(
            position_request,
            size_policy_limit=self.config.cap_max_working_order_size,
            size_policy_label="max_working_order_size",
            extra=extra,
            account_id=account_id,
            allow_closed_market=True,
        )

    def get_preview(self, preview_id: str) -> PreviewResult:
        """
        Get a cached preview result.

        Args:
            preview_id: Preview ID

        Returns:
            Preview result

        Raises:
            PreviewError: If preview not found or expired
        """
        preview = self._preview_cache.get(preview_id)
        if preview is None:
            preview = self.state.load_preview(preview_id)

        if not preview:
            raise PreviewError(f"Preview {preview_id} not found", code="PREVIEW_NOT_FOUND")

        if preview.is_expired(self.config.cap_preview_cache_ttl_s):
            self._preview_cache.pop(preview_id, None)
            self.state.delete_preview(preview_id)
            raise PreviewError(f"Preview {preview_id} expired", code="PREVIEW_EXPIRED")

        return preview

    def claim_preview(self, preview_id: str) -> PreviewResult:
        """Claim a preview for a single execution and count its order (right before the POST).

        The claim is persisted to the state file and the cache; a preview already
        claimed (in this process or any other) raises PREVIEW_ALREADY_USED. In
        ``allow`` mode there is no claim, only the count. Store errors propagate: an
        order that cannot be recorded must not be sent. Recording it afterwards
        instead could fail and hide an order that the broker took.
        """
        preview = self.get_preview(preview_id)
        if not self.config.preview_single_use:
            self._counted_on[preview_id] = self.increment_order_count()
            return preview

        now = datetime.now(timezone.utc)
        deal_reference = preview.deal_reference
        already_used = preview.executed_at is not None
        if not already_used:
            today = now.date().isoformat()
            existing = self.state.claim_preview(preview, now, count_on=today)
            if existing is not None:
                already_used = True
                deal_reference = existing.deal_reference or deal_reference
        if already_used:
            if deal_reference:
                message = (
                    f"Preview {preview_id} was already executed "
                    f"(deal reference {deal_reference}). Create a new preview to trade again."
                )
            else:
                message = (
                    f"Preview {preview_id} was already submitted and its outcome is unknown. "
                    "Check open positions and orders before creating a new preview."
                )
            raise PreviewError(message, code=ErrorCode.PREVIEW_ALREADY_USED)

        self._counted_on[preview_id] = today
        claimed = preview.model_copy(update={"executed_at": now})
        self._preview_cache[preview_id] = claimed
        return claimed

    def release_preview_claim(self, preview_id: str) -> None:
        """Undo a claim and its count: the broker certainly did not accept the order.

        Best effort: what cannot be undone stays claimed and counted, which fails closed.
        """
        counted_on = self._counted_on.pop(preview_id, None)
        single_use = self.config.preview_single_use
        cached = self._preview_cache.get(preview_id)
        if single_use and cached is not None:
            self._preview_cache[preview_id] = cached.model_copy(
                update={"executed_at": None, "deal_reference": None}
            )
        try:
            if single_use:
                self.state.release_preview_claim(preview_id, counted_on=counted_on)
            elif counted_on is not None:
                self.state.increment_order_count(counted_on, by=-1)
        except (OSError, CapitalCLIError) as e:
            logger.warning(f"Could not release claim for preview {preview_id}: {e}")

    def record_preview_execution(self, preview_id: str, deal_reference: str | None) -> None:
        """Remember the broker deal reference on a claimed preview (best effort).

        The order is already placed and the claim already persisted, so a
        store failure here is logged and swallowed.
        """
        if not self.config.preview_single_use or not deal_reference:
            return
        cached = self._preview_cache.get(preview_id)
        if cached is not None:
            self._preview_cache[preview_id] = cached.model_copy(
                update={"deal_reference": deal_reference}
            )
        try:
            self.state.set_preview_deal_reference(preview_id, deal_reference)
        except (OSError, CapitalCLIError) as e:
            logger.warning(f"Could not store deal reference for preview {preview_id}: {e}")

    def validate_execution_guards(
        self, *, confirm: bool, preview_id: str | None = None, account_id: str | None = None
    ) -> None:
        """
        Validate execution guards before trade execution.

        Args:
            confirm: Explicit confirmation flag
            preview_id: Optional preview ID to validate
            account_id: Active account; a preview created on another account is refused

        Raises:
            TradingDisabledError: If trading is disabled
            DryRunError: If dry-run mode is enabled
            ConfirmRequiredError: If confirmation is required but not provided
            PreviewError: If preview not found or checks failed
        """
        # Guard 1: Trading enabled
        if not self.config.cap_allow_trading:
            raise TradingDisabledError()

        # Guard 2: Dry-run mode
        if self.config.cap_dry_run:
            raise DryRunError()

        # Guard 3: Explicit confirmation
        if self.config.cap_require_explicit_confirm and not confirm:
            raise ConfirmRequiredError()

        # Guard 4: Preview validation
        if preview_id:
            preview = self.get_preview(preview_id)
            if not preview.all_checks_passed:
                failed = [
                    {"check": c.check, "message": c.message} for c in preview.checks if not c.passed
                ]
                listing = (
                    "; ".join(f"{f['check']}: {f['message'].removesuffix('.')}" for f in failed)
                    or "no failed check was recorded"
                )
                raise PreviewError(
                    f"Preview {preview_id} did not pass its checks and cannot be executed: "
                    f"{listing}. Fix the cause and create a new preview.",
                    code=ErrorCode.PREVIEW_CHECKS_FAILED,
                    details={"failed_checks": failed},
                )
            if preview.account_id and account_id and preview.account_id != account_id:
                raise PreviewError(
                    f"Preview {preview_id} was created on account {preview.account_id}, "
                    f"but the active account is {account_id}. "
                    f"Switch back to account {preview.account_id} or create a new preview.",
                    code=ErrorCode.PREVIEW_ACCOUNT_MISMATCH,
                )

    def validate_mutation_guards(self, *, confirm: bool) -> None:
        """Validate guards for account/settings mutations (not trade execution).

        Unlike trade execution, this does NOT require CAP_ALLOW_TRADING — changing
        account preferences is risk-sensitive but is not opening or closing a trade.
        Still blocked by dry-run mode and the explicit-confirm requirement.

        Raises:
            DryRunError: If dry-run mode is enabled.
            ConfirmRequiredError: If confirmation is required but not provided.
        """
        if self.config.cap_dry_run:
            raise DryRunError()
        if self.config.cap_require_explicit_confirm and not confirm:
            raise ConfirmRequiredError()


# Global risk engine instance
_risk_engine: RiskEngine | None = None


def get_risk_engine() -> RiskEngine:
    """Get or create the global risk engine instance."""
    global _risk_engine
    if _risk_engine is None:
        _risk_engine = RiskEngine()
    return _risk_engine


def reset_risk_engine() -> None:
    """Reset the global risk engine (mainly for testing)."""
    global _risk_engine
    _risk_engine = None
