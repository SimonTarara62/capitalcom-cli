"""Unit tests for RiskEngine size validation and guard flows (offline)."""

import pytest

from capital_cli.core.models import RiskCheck
from capital_cli.core.risk import RiskEngine


def _validate(size, *, min_size=0.01, max_size=100.0, increment=0.01, auto=False):
    engine = RiskEngine()
    return engine._validate_size(size, min_size, max_size, increment, auto_normalize=auto)


def test_size_below_minimum_fails_and_is_unchanged():
    effective, check = _validate(0.001, min_size=0.01)
    assert isinstance(check, RiskCheck)
    assert check.passed is False
    assert effective == 0.001
    assert "below" in check.message.lower()


def test_size_above_maximum_fails_and_is_unchanged():
    effective, check = _validate(500.0, max_size=100.0)
    assert check.passed is False
    assert effective == 500.0
    assert "above" in check.message.lower()


def test_aligned_size_passes_unchanged():
    effective, check = _validate(0.05, increment=0.01)
    assert check.passed is True
    assert effective == 0.05


def test_misaligned_size_fails_without_opt_in():
    effective, check = _validate(0.055, increment=0.01, auto=False)
    assert check.passed is False
    assert effective == 0.055
    assert "Nearest valid size is 0.06" in check.message
    assert "--" not in check.message


def test_misaligned_size_rounds_only_with_opt_in():
    effective, check = _validate(0.054, increment=0.01, auto=True)
    assert check.passed is True
    assert effective == pytest.approx(0.05)
    assert "normalized" in check.message.lower()


def test_auto_normalize_still_fails_if_rounding_crosses_minimum():
    # 0.0124 is >= the 0.012 minimum, but rounding to the 0.01 increment gives
    # 0.01, which is below the minimum -> must fail even with the opt-in, and the
    # size must be returned unchanged.
    effective, check = _validate(0.0124, min_size=0.012, max_size=100.0, increment=0.01, auto=True)
    assert check.passed is False
    assert effective == 0.0124
    assert "0.01" in check.message  # mentions the out-of-range rounded value


def test_mutation_guard_blocks_in_dry_run():
    from capital_cli.core.config import get_config
    from capital_cli.core.errors import DryRunError

    cfg = get_config()
    cfg.cap_dry_run = True
    try:
        with pytest.raises(DryRunError):
            RiskEngine().validate_mutation_guards(confirm=True)
    finally:
        cfg.cap_dry_run = False


def test_mutation_guard_requires_confirm():
    from capital_cli.core.errors import ConfirmRequiredError

    with pytest.raises(ConfirmRequiredError):
        RiskEngine().validate_mutation_guards(confirm=False)


def test_mutation_guard_allows_without_trading_enabled():
    # Trading is disabled by default in the test config; a mutation must still be allowed.
    RiskEngine().validate_mutation_guards(confirm=True)  # must not raise


# ----- T6: enforce working-order size + max-open-positions limits -----


def _arm_market_details(engine, *, min_size=0.1, max_size=1000.0, increment=0.1):
    from unittest.mock import AsyncMock

    engine._get_market_details = AsyncMock(
        return_value={
            "dealingRules": {
                "minDealSize": {"value": min_size},
                "maxDealSize": {"value": max_size},
                "minSizeIncrement": {"value": increment},
            },
            "snapshot": {"bid": 2000.0, "offer": 2001.0},
        }
    )


async def test_working_order_size_uses_working_order_limit(monkeypatch):
    """A working order over cap_max_working_order_size fails, separate from cap_max_position_size."""
    from capital_cli.core.config import get_config
    from capital_cli.core.models import Direction, PreviewWorkingOrderRequest, WorkingOrderType

    cfg = get_config()
    cfg.cap_allow_trading = True
    cfg.cap_allowed_epics = "ALL"
    cfg.cap_max_position_size = 100.0
    cfg.cap_max_working_order_size = 1.0
    try:
        engine = RiskEngine()
        _arm_market_details(engine)
        request = PreviewWorkingOrderRequest(
            epic="GOLD",
            direction=Direction.BUY,
            type=WorkingOrderType.LIMIT,
            level=1900.0,
            size=5.0,  # within position limit (100) but over working-order limit (1)
        )
        result = await engine.preview_working_order(request)
        assert result.all_checks_passed is False
        failed = [c for c in result.checks if not c.passed]
        assert any(c.check == "max_working_order_size" for c in failed)
    finally:
        cfg.cap_allow_trading = False
        cfg.cap_allowed_epics = ""
        cfg.cap_max_position_size = 1.0
        cfg.cap_max_working_order_size = 1.0


def test_check_open_position_limit_rejects_at_cap():
    from capital_cli.core.config import get_config
    from capital_cli.core.errors import RiskLimitError

    cfg = get_config()
    cfg.cap_max_open_positions = 3
    try:
        engine = RiskEngine()
        engine.check_open_position_limit(2)  # below cap: ok
        with pytest.raises(RiskLimitError):
            engine.check_open_position_limit(3)  # at cap: reject
        with pytest.raises(RiskLimitError):
            engine.check_open_position_limit(5)  # over cap: reject
    finally:
        cfg.cap_max_open_positions = 3


# ----- T8: harden broker dealing-rules parsing (null / non-finite) -----


def test_safe_positive_float_coerces_bad_values():
    from capital_cli.core.risk import _safe_positive_float

    assert _safe_positive_float(None, 0.1) == 0.1
    assert _safe_positive_float({}, 0.1) == 0.1  # not a number
    assert _safe_positive_float("nan", 0.1) == 0.1
    assert _safe_positive_float(float("nan"), 0.1) == 0.1
    assert _safe_positive_float(float("inf"), 0.1) == 0.1
    assert _safe_positive_float(-5.0, 0.1) == 0.1  # non-positive
    assert _safe_positive_float(0.0, 0.1) == 0.1
    assert _safe_positive_float(2.5, 0.1) == 2.5
    assert _safe_positive_float("2.5", 0.1) == 2.5


async def _preview_with_rules(rules, *, size=1.0):
    from capital_cli.core.config import get_config
    from capital_cli.core.models import Direction, PreviewPositionRequest

    cfg = get_config()
    cfg.cap_allow_trading = True
    cfg.cap_allowed_epics = "ALL"
    cfg.cap_max_position_size = 1000.0
    try:
        from unittest.mock import AsyncMock

        engine = RiskEngine()
        engine._get_market_details = AsyncMock(
            return_value={"dealingRules": rules, "snapshot": {"bid": 2000.0, "offer": 2001.0}}
        )
        request = PreviewPositionRequest(epic="GOLD", direction=Direction.BUY, size=size)
        return await engine.preview_position(request)
    finally:
        cfg.cap_allow_trading = False
        cfg.cap_allowed_epics = ""
        cfg.cap_max_position_size = 1.0


async def test_dealing_rules_value_null_does_not_crash():
    # minDealSize value is null -> falls back to default, no TypeError.
    result = await _preview_with_rules(
        {
            "minDealSize": {"value": None},
            "maxDealSize": {"value": 1000.0},
            "minSizeIncrement": {"value": 0.1},
        }
    )
    assert isinstance(result.all_checks_passed, bool)  # produced a clean result


async def test_dealing_rules_null_rule_does_not_crash():
    # The whole minDealSize rule is null.
    result = await _preview_with_rules(
        {
            "minDealSize": None,
            "maxDealSize": None,
            "minSizeIncrement": None,
        }
    )
    assert isinstance(result.all_checks_passed, bool)


async def test_dealing_rules_non_finite_increment_does_not_crash():
    # A non-finite increment must not poison the round(size/increment) math.
    result = await _preview_with_rules(
        {
            "minDealSize": {"value": 0.1},
            "maxDealSize": {"value": 1000.0},
            "minSizeIncrement": {"value": float("inf")},
        }
    )
    assert isinstance(result.all_checks_passed, bool)


def test_validate_size_guards_non_positive_increment():
    engine = RiskEngine()
    # increment <= 0 must not raise ZeroDivision / produce garbage.
    effective, check = engine._validate_size(1.0, 0.1, 1000.0, 0.0, auto_normalize=False)
    assert isinstance(check, RiskCheck)
    assert effective == 1.0
    assert check.passed is True
    effective, check = engine._validate_size(1.0, 0.1, 1000.0, -1.0, auto_normalize=False)
    assert check.passed is True


async def test_working_order_preview_persists_type_level_to_state_file(tmp_path):
    """A passing working-order preview must persist type/level to the state file.

    The CLI's `trade execute-order` runs in a separate process that loads the
    preview from the state file. Regression for the `'type'` KeyError raised when
    the working-order fields were only mutated in-memory and never re-saved.
    """
    from capital_cli.core.config import get_config
    from capital_cli.core.models import Direction, PreviewWorkingOrderRequest, WorkingOrderType
    from capital_cli.core.state import StateStore
    from capital_cli.services.confirmations import build_broker_request

    cfg = get_config()
    cfg.cap_allow_trading = True
    cfg.cap_allowed_epics = "ALL"
    cfg.cap_max_position_size = 100.0
    cfg.cap_max_working_order_size = 100.0
    try:
        engine = RiskEngine()
        # Real temp-file-backed state store so save/load round-trips through JSON.
        engine.state = StateStore(path=tmp_path / "state.json")
        _arm_market_details(engine)
        request = PreviewWorkingOrderRequest(
            epic="GOLD",
            direction=Direction.BUY,
            type=WorkingOrderType.LIMIT,
            level=1900.0,  # far from market (bid 2000 / offer 2001)
            size=0.5,
        )
        result = await engine.preview_working_order(request)
        assert result.all_checks_passed is True

        # Simulate a fresh process: drop the in-memory cache so we load from disk.
        engine._preview_cache.clear()
        reloaded = engine.get_preview(result.preview_id)

        assert reloaded.normalized_request.get("type") == "LIMIT"
        assert "level" in reloaded.normalized_request

        body = build_broker_request(reloaded.normalized_request, include_order_fields=True)
        assert body["type"] == "LIMIT"
    finally:
        cfg.cap_allow_trading = False
        cfg.cap_allowed_epics = ""
        cfg.cap_max_position_size = 1.0
        cfg.cap_max_working_order_size = 1.0


# ----- single-use preview claim -----


def _claim_engine(tmp_path, mode="block"):
    from capital_cli.core.config import PreviewReuse, get_config
    from capital_cli.core.state import StateStore

    get_config().cap_preview_reuse = PreviewReuse(mode)
    engine = RiskEngine()
    engine.state = StateStore(path=tmp_path / "state.json")
    return engine


def _saved_preview(engine, created_at=None):
    from capital_cli.core.models import PreviewResult

    kwargs = {"created_at": created_at} if created_at else {}
    preview = PreviewResult(
        normalized_request={"epic": "X"}, checks=[], all_checks_passed=True, **kwargs
    )
    engine._preview_cache[preview.preview_id] = preview
    engine.state.save_preview(preview)
    return preview.preview_id


def _unknown_msg(pid):
    return (
        f"Preview {pid} was already submitted and its outcome is unknown. "
        "Check open positions and orders before creating a new preview."
    )


def _known_msg(pid, ref):
    return (
        f"Preview {pid} was already executed (deal reference {ref}). "
        "Create a new preview to trade again."
    )


@pytest.mark.parametrize("mode", ["block", "ask"])
def test_second_claim_refused_with_unknown_outcome(tmp_path, mode):
    from capital_cli.core.errors import PreviewError

    engine = _claim_engine(tmp_path, mode)
    pid = _saved_preview(engine)
    claimed = engine.claim_preview(pid)
    assert claimed.executed_at is not None
    with pytest.raises(PreviewError) as exc:
        engine.claim_preview(pid)
    assert exc.value.code == "PREVIEW_ALREADY_USED"
    assert exc.value.message == _unknown_msg(pid)


def test_refusal_names_deal_reference_after_record(tmp_path):
    from capital_cli.core.errors import PreviewError

    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)
    engine.record_preview_execution(pid, "o_ref1")
    with pytest.raises(PreviewError) as exc:
        engine.claim_preview(pid)
    assert exc.value.message == _known_msg(pid, "o_ref1")


def test_new_engine_same_state_refuses_naming_reference(tmp_path):
    from capital_cli.core.errors import PreviewError

    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)
    engine.record_preview_execution(pid, "o_ref1")
    other = _claim_engine(tmp_path)
    with pytest.raises(PreviewError) as exc:
        other.claim_preview(pid)
    assert exc.value.code == "PREVIEW_ALREADY_USED"
    assert exc.value.message == _known_msg(pid, "o_ref1")


def test_cache_alone_refuses_when_state_file_deleted(tmp_path):
    from capital_cli.core.errors import PreviewError

    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)
    (tmp_path / "state.json").unlink()
    with pytest.raises(PreviewError) as exc:
        engine.claim_preview(pid)
    assert exc.value.code == "PREVIEW_ALREADY_USED"


def test_release_allows_next_claim(tmp_path):
    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)
    engine.release_preview_claim(pid)
    assert engine._preview_cache[pid].executed_at is None
    assert engine.state.load_preview(pid).executed_at is None
    assert engine.claim_preview(pid).executed_at is not None


@pytest.mark.parametrize("mode", ["block", "allow"])
def test_order_counts_on_the_day_it_was_claimed_for(tmp_path, mode):
    engine = _claim_engine(tmp_path, mode)
    pid = _saved_preview(engine)
    engine.claim_preview(pid, count_on="2000-01-01")
    assert engine.state.get_order_count("2000-01-01") == 1
    engine.release_preview_claim(pid, counted_on="2000-01-01")
    assert engine.state.get_order_count("2000-01-01") == 0


@pytest.mark.parametrize("mode", ["block", "allow"])
def test_order_claimed_for_a_day_that_is_over_counts_on_the_new_day(tmp_path, mode):
    """It took its day before midnight UTC and got the state file after it."""
    engine = _claim_engine(tmp_path, mode)
    pid = _saved_preview(engine)
    engine.state.increment_order_count("2000-01-02")
    engine.state.increment_order_count("2000-01-02")
    engine.claim_preview(pid, count_on="2000-01-01")
    assert engine.state.get_order_count("2000-01-02") == 3
    # Released for the day it asked for: which day it was counted on is not known.
    engine.release_preview_claim(pid, counted_on="2000-01-01")
    assert engine.state.get_order_count("2000-01-02") == 3


def test_daily_limit_check_of_a_day_that_is_over_sees_the_new_day(tmp_path, monkeypatch):
    from capital_cli.core import risk

    engine = _claim_engine(tmp_path)
    engine.config.cap_max_orders_per_day = 2
    engine.state.increment_order_count("2000-01-02")
    engine.state.increment_order_count("2000-01-02")
    monkeypatch.setattr(risk, "order_day", lambda: "2000-01-01")
    check = engine._check_daily_limit()
    assert not check.passed and "2/2" in check.message


def test_allow_mode_writes_no_claim(tmp_path):
    engine = _claim_engine(tmp_path, "allow")
    pid = _saved_preview(engine)
    assert engine.claim_preview(pid).executed_at is None
    assert engine.claim_preview(pid).executed_at is None
    engine.record_preview_execution(pid, "o_ref1")
    engine.release_preview_claim(pid)
    stored = engine.state.load_preview(pid)
    assert stored.executed_at is None
    assert stored.deal_reference is None


def test_expired_claimed_preview_is_deleted(tmp_path):
    from datetime import datetime, timedelta, timezone

    from capital_cli.core.errors import PreviewError

    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
    engine.state.claim_preview(engine._preview_cache[pid], datetime.now(timezone.utc))
    with pytest.raises(PreviewError) as exc:
        engine.claim_preview(pid)
    assert exc.value.code == "PREVIEW_EXPIRED"
    assert engine.state.load_preview(pid) is None


def test_execution_guards_do_not_refuse_claimed_preview(tmp_path):
    from capital_cli.core.config import get_config

    get_config().cap_allow_trading = True
    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)
    engine.validate_execution_guards(confirm=True, preview_id=pid)


def test_record_execution_swallows_store_errors(tmp_path):
    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)

    def boom(*_a, **_k):
        raise OSError("disk full")

    engine.state.set_preview_deal_reference = boom
    engine.record_preview_execution(pid, "o_ref1")
    assert engine._preview_cache[pid].deal_reference == "o_ref1"


def test_claim_fails_closed_when_store_raises(tmp_path):
    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)

    def boom(*_a, **_k):
        raise OSError("read-only")

    engine.state.claim_preview = boom
    with pytest.raises(OSError):
        engine.claim_preview(pid)
    assert engine._preview_cache[pid].executed_at is None


def test_order_definitely_not_accepted_rule():
    import asyncio

    from capital_cli.core.errors import RateLimitError, SessionError, UpstreamError
    from capital_cli.core.risk import order_definitely_not_accepted as rule

    for status in (400, 404, 429):
        assert rule(UpstreamError("x", status_code=status)) is True
    assert rule(SessionError("x", code="AUTH_FAILED")) is True
    assert rule(RateLimitError()) is True
    assert rule(UpstreamError("Request failed after 3 attempts: timeout")) is False
    for status in (500, 502, 504):
        assert rule(UpstreamError("x", status_code=status)) is False
    assert rule(SessionError("x")) is False
    assert rule(RuntimeError("x")) is False
    assert rule(asyncio.CancelledError()) is False


def _two_engines_sharing_state(tmp_path):
    engine_a = _claim_engine(tmp_path)
    pid = _saved_preview(engine_a)
    engine_b = _claim_engine(tmp_path)
    engine_b._preview_cache[pid] = engine_a._preview_cache[pid].model_copy()
    return engine_a, engine_b, pid


def test_other_engine_unclaimed_cache_refused_by_store_with_reference(tmp_path):
    from capital_cli.core.errors import PreviewError

    a, b, pid = _two_engines_sharing_state(tmp_path)
    a.claim_preview(pid)
    a.record_preview_execution(pid, "o_r")
    assert b._preview_cache[pid].executed_at is None
    with pytest.raises(PreviewError) as exc:
        b.claim_preview(pid)
    assert exc.value.code == "PREVIEW_ALREADY_USED"
    assert exc.value.message == _known_msg(pid, "o_r")
    assert b._preview_cache[pid].executed_at is None


def test_other_engine_unclaimed_cache_refused_by_store_outcome_unknown(tmp_path):
    from capital_cli.core.errors import PreviewError

    a, b, pid = _two_engines_sharing_state(tmp_path)
    a.claim_preview(pid)
    with pytest.raises(PreviewError) as exc:
        b.claim_preview(pid)
    assert exc.value.code == "PREVIEW_ALREADY_USED"
    assert exc.value.message == _unknown_msg(pid)


def test_release_swallows_store_errors_and_claim_stays(tmp_path):
    from capital_cli.core.errors import PreviewError

    engine = _claim_engine(tmp_path)
    pid = _saved_preview(engine)
    engine.claim_preview(pid)
    real_release = engine.state.release_preview_claim

    def boom(*_a, **_k):
        raise OSError("disk full")

    engine.state.release_preview_claim = boom
    engine.release_preview_claim(pid)
    engine.state.release_preview_claim = real_release
    with pytest.raises(PreviewError) as exc:
        _claim_engine(tmp_path).claim_preview(pid)
    assert exc.value.code == "PREVIEW_ALREADY_USED"


# ----- failed previews are stored and reported -----


def _failed_engine(tmp_path, **cfg_overrides):
    """A RiskEngine on a temp state file with trading enabled and overrides applied."""
    from capital_cli.core.config import get_config
    from capital_cli.core.state import StateStore

    cfg = get_config()
    cfg.cap_allow_trading = True
    cfg.cap_allowed_epics = "ALL"
    cfg.cap_max_position_size = 100.0
    cfg.cap_max_working_order_size = 100.0
    for name, value in cfg_overrides.items():
        setattr(cfg, name, value)
    engine = RiskEngine()
    engine.state = StateStore(path=tmp_path / "state.json")
    _arm_market_details(engine)
    return engine


def _fresh_engine(tmp_path):
    from capital_cli.core.state import StateStore

    engine = RiskEngine()
    engine.state = StateStore(path=tmp_path / "state.json")
    return engine


def _position_request(size=0.5):
    from capital_cli.core.models import Direction, PreviewPositionRequest

    return PreviewPositionRequest(epic="GOLD", direction=Direction.BUY, size=size)


def _order_request(size=0.5):
    from capital_cli.core.models import Direction, PreviewWorkingOrderRequest, WorkingOrderType

    return PreviewWorkingOrderRequest(
        epic="GOLD",
        direction=Direction.BUY,
        type=WorkingOrderType.LIMIT,
        level=1900.0,
        size=size,
    )


async def _fail_trading_disabled(tmp_path, build):
    engine = _failed_engine(tmp_path, cap_allow_trading=False)
    return await engine.preview_position(build(0.5))


async def _fail_epic(tmp_path, build):
    engine = _failed_engine(tmp_path, cap_allowed_epics="SILVER")
    return await engine.preview_position(build(0.5))


async def _fail_daily(tmp_path, build):
    from datetime import datetime, timezone

    engine = _failed_engine(tmp_path, cap_max_orders_per_day=1)
    engine.state.increment_order_count(datetime.now(timezone.utc).date().isoformat())
    return await engine.preview_position(build(0.5))


async def _fail_market(tmp_path, build):
    from unittest.mock import AsyncMock

    engine = _failed_engine(tmp_path)
    engine._get_market_details = AsyncMock(side_effect=RuntimeError("boom"))
    return await engine.preview_position(build(0.5))


async def _fail_min(tmp_path, build):
    engine = _failed_engine(tmp_path)
    _arm_market_details(engine, min_size=1.0)
    return await engine.preview_position(build(0.5))


async def _fail_policy(tmp_path, build):
    engine = _failed_engine(tmp_path, cap_max_position_size=0.1)
    return await engine.preview_position(build(0.5))


_FAIL_PATHS = [
    _fail_trading_disabled,
    _fail_epic,
    _fail_daily,
    _fail_market,
    _fail_min,
    _fail_policy,
]


@pytest.fixture
def _restore_config():
    from capital_cli.core.config import reset_config

    yield
    reset_config()


@pytest.mark.parametrize("path", _FAIL_PATHS, ids=lambda f: f.__name__)
async def test_failed_position_preview_is_stored(tmp_path, _restore_config, path):
    result = await path(tmp_path, _position_request)
    assert result.all_checks_passed is False

    stored = _fresh_engine(tmp_path).get_preview(result.preview_id)
    assert stored.all_checks_passed is False
    assert [c.check for c in stored.checks] == [c.check for c in result.checks]
    norm = stored.normalized_request
    assert norm["epic"] == "GOLD"
    assert norm["direction"] == "BUY"
    assert norm["size"] == 0.5


async def test_failed_working_order_preview_is_stored_with_order_fields(
    tmp_path, _restore_config
):
    engine = _failed_engine(tmp_path, cap_max_orders_per_day=0)
    request = _order_request()
    request.good_till_date = "2030-01-01T00:00:00"
    result = await engine.preview_working_order(request)
    assert result.all_checks_passed is False

    norm = _fresh_engine(tmp_path).get_preview(result.preview_id).normalized_request
    assert norm["type"] == "LIMIT"
    assert norm["level"] == 1900.0
    assert norm["good_till_date"] == "2030-01-01T00:00:00"
    assert norm["epic"] == "GOLD"


async def test_failed_preview_keeps_suggested_size(tmp_path, _restore_config):
    engine = _failed_engine(tmp_path)
    result = await engine.preview_position(_position_request(0.55))
    assert result.all_checks_passed is False
    assert result.suggested_size is not None
    stored = _fresh_engine(tmp_path).get_preview(result.preview_id)
    assert stored.suggested_size == result.suggested_size
    assert stored.normalized_request["size"] == 0.55


async def test_passing_working_order_preview_is_saved_once(tmp_path, _restore_config):
    engine = _failed_engine(tmp_path)
    saves = []
    original = engine.state.save_preview
    engine.state.save_preview = lambda p, **kw: (saves.append(p.normalized_request.copy()), original(p, **kw))[1]
    result = await engine.preview_working_order(_order_request())
    assert result.all_checks_passed is True
    assert len(saves) == 1
    assert saves[0]["type"] == "LIMIT"


async def test_execute_guard_lists_failed_daily_limit_check(tmp_path, _restore_config):
    from capital_cli.core.errors import ErrorCode, PreviewError

    result = await _fail_daily(tmp_path, _position_request)
    engine = _fresh_engine(tmp_path)
    with pytest.raises(PreviewError) as exc_info:
        engine.validate_execution_guards(confirm=True, preview_id=result.preview_id)
    exc = exc_info.value
    assert exc.code == ErrorCode.PREVIEW_CHECKS_FAILED
    failed = [c for c in result.checks if not c.passed]
    assert len(failed) == 1
    assert exc.message == (
        f"Preview {result.preview_id} did not pass its checks and cannot be executed: "
        f"{failed[0].check}: {failed[0].message.removesuffix('.')}. "
        "Fix the cause and create a new preview."
    )
    assert failed[0].message.endswith(".")
    assert ".. " not in exc.message
    assert exc.details["failed_checks"] == [
        {"check": failed[0].check, "message": failed[0].message}
    ]


async def test_execute_guard_lists_every_failed_check_in_order(tmp_path, _restore_config):
    from capital_cli.core.config import get_config
    from capital_cli.core.errors import ErrorCode, PreviewError
    from capital_cli.core.models import PreviewResult, RiskCheck

    get_config().cap_allow_trading = True
    engine = _fresh_engine(tmp_path)
    preview = PreviewResult(
        normalized_request={"epic": "GOLD"},
        checks=[
            RiskCheck(check="a", passed=False, message="first."),
            RiskCheck(check="b", passed=True, message="fine"),
            RiskCheck(check="c", passed=False, message="second"),
        ],
        all_checks_passed=False,
    )
    engine.state.save_preview(preview)
    with pytest.raises(PreviewError) as exc_info:
        engine.validate_execution_guards(confirm=True, preview_id=preview.preview_id)
    exc = exc_info.value
    assert exc.code == ErrorCode.PREVIEW_CHECKS_FAILED
    assert exc.message == (
        f"Preview {preview.preview_id} did not pass its checks and cannot be executed: "
        "a: first; c: second. Fix the cause and create a new preview."
    )
    assert exc.details["failed_checks"] == [
        {"check": "a", "message": "first."},
        {"check": "c", "message": "second"},
    ]


async def test_expired_failed_preview_reports_expired(tmp_path, _restore_config):
    from datetime import datetime, timedelta, timezone

    from capital_cli.core.errors import ErrorCode, PreviewError

    result = await _fail_daily(tmp_path, _position_request)
    old = result.model_copy(
        update={"created_at": datetime.now(timezone.utc) - timedelta(seconds=3600)}
    )
    engine = _fresh_engine(tmp_path)
    engine.state.save_preview(old)
    with pytest.raises(PreviewError) as exc_info:
        engine.validate_execution_guards(confirm=True, preview_id=result.preview_id)
    assert exc_info.value.code == ErrorCode.PREVIEW_EXPIRED


def test_preview_error_carries_details():
    from capital_cli.core.errors import ErrorCode, PreviewError

    assert PreviewError("x").details == {}
    err = PreviewError("x", ErrorCode.PREVIEW_CHECKS_FAILED, {"k": 1})
    assert err.details == {"k": 1}
    assert err.code == ErrorCode.PREVIEW_CHECKS_FAILED


async def test_execute_guard_without_recorded_failed_check(tmp_path, _restore_config):
    from capital_cli.core.config import get_config
    from capital_cli.core.errors import ErrorCode, PreviewError
    from capital_cli.core.models import PreviewResult, RiskCheck

    get_config().cap_allow_trading = True
    engine = _fresh_engine(tmp_path)
    preview = PreviewResult(
        normalized_request={"epic": "GOLD"},
        checks=[RiskCheck(check="a", passed=True, message="fine")],
        all_checks_passed=False,
    )
    engine.state.save_preview(preview)
    with pytest.raises(PreviewError) as exc_info:
        engine.validate_execution_guards(confirm=True, preview_id=preview.preview_id)
    assert exc_info.value.code == ErrorCode.PREVIEW_CHECKS_FAILED
    assert exc_info.value.message == (
        f"Preview {preview.preview_id} did not pass its checks and cannot be executed: "
        "no failed check was recorded. Fix the cause and create a new preview."
    )
    assert exc_info.value.details["failed_checks"] == []


async def test_short_ttl_save_does_not_unclaim_a_preview_in_another_process(
    tmp_path, _restore_config
):
    import json
    from datetime import datetime, timedelta, timezone

    from capital_cli.core.config import PreviewReuse, get_config
    from capital_cli.core.errors import ErrorCode, PreviewError

    get_config().cap_preview_reuse = PreviewReuse("block")
    get_config().cap_preview_cache_ttl_s = 600
    engine_a = _failed_engine(tmp_path)
    result = await engine_a.preview_position(_position_request())
    assert result.all_checks_passed
    engine_a.claim_preview(result.preview_id)

    path = tmp_path / "state.json"
    data = json.loads(path.read_text())
    data["previews"][result.preview_id]["created_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=121)
    ).isoformat()
    path.write_text(json.dumps(data))

    # Another process with a short TTL saves a preview and prunes.
    other = _fresh_engine(tmp_path)
    other.state.save_preview(_position_preview_stub(), ttl_s=120)
    assert result.preview_id in json.loads(path.read_text())["previews"]

    engine_a._preview_cache.clear()
    with pytest.raises(PreviewError) as exc_info:
        engine_a.claim_preview(result.preview_id)
    assert exc_info.value.code == ErrorCode.PREVIEW_ALREADY_USED


def _position_preview_stub():
    from capital_cli.core.models import PreviewResult

    return PreviewResult(normalized_request={"epic": "GOLD"}, checks=[], all_checks_passed=True)
