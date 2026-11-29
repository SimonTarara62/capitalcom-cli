"""SDK e2e for the behaviour changed in 0.8.0, against the real demo API.

    CAPCTL_E2E=1 pytest tests/e2e/test_sdk_release_0_8_e2e.py -m e2e -v

Read-only and preview-only tests run on CAPCTL_E2E. The amend lifecycle places an
order and so also needs CAPCTL_E2E_TRADING=I_UNDERSTAND; it uses the minimum
ETHUSD size, cleans up in ``finally`` and only ever touches the position it
opened. Nothing here cancels or amends an order or position it did not create.
conftest._use_real_env points config at the real .env and a private state file.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.e2e
if not os.environ.get("CAPCTL_E2E"):
    pytest.skip("set CAPCTL_E2E=1", allow_module_level=True)

requires_trading = pytest.mark.skipif(
    os.environ.get("CAPCTL_E2E_TRADING") != "I_UNDERSTAND",
    reason="set CAPCTL_E2E_TRADING=I_UNDERSTAND to run the SDK amend lifecycle",
)
EPIC = "ETHUSD"
MIN_SIZE = 0.001


def _deal_id(result: dict) -> str | None:
    conf = result.get("confirmation") or {}
    affected = conf.get("affectedDeals") or []
    return (affected[0].get("dealId") if affected else None) or conf.get("dealId")


def _parse_utc(raw) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


@requires_trading
def test_sdk_amend_keeps_unmentioned_side_and_removes_on_request():
    from capital_cli.core.models import Direction, PreviewPositionRequest
    from capital_cli.sdk import CapitalComApp

    started = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=5)

    async def _run():
        problems: list[str] = []
        async with CapitalComApp() as app:
            if not app.risk_policy.allow_trading:
                pytest.skip("trading disabled in the demo environment")
            if not app.config.is_epic_allowed(EPIC):
                pytest.skip(f"{EPIC} is not in the allowlist")
            mkt = await app.markets.get(EPIC)
            snap = mkt.get("snapshot", {})
            if snap.get("marketStatus") != "TRADEABLE":
                pytest.skip(f"{EPIC} not TRADEABLE right now")
            price = float(snap["offer"])
            distance = round(price * 0.05, 2)
            req = PreviewPositionRequest(
                epic=EPIC,
                direction=Direction.BUY,
                size=MIN_SIZE,
                stop_distance=distance,
                profit_distance=distance,
            )
            preview = await app.trading.preview_position(req)
            assert preview.all_checks_passed, preview.checks
            deal_id: str | None = None
            attempted = False
            body_error: BaseException | None = None
            try:
                # From here on an order may exist, even if execute_position raises.
                attempted = True
                result = await app.trading.execute_position(
                    preview.preview_id, confirm=True, timeout_s=30
                )
                deal_id = _deal_id(result)
                assert (result.get("confirmation") or {}).get("status") == "ACCEPTED", result
                assert deal_id, result

                before = (await app.trading.get_position(deal_id))["position"]
                stop0, profit0 = before.get("stopLevel"), before.get("profitLevel")
                assert stop0 is not None and profit0 is not None, before

                # Amend only the stop: the take-profit must survive.
                new_stop = round(float(stop0) - price * 0.01, 2)
                amended = await app.trading.amend_position(
                    deal_id, body={"stopLevel": new_stop}, confirm=True, timeout_s=30
                )
                assert (amended.get("confirmation") or {}).get("status") == "ACCEPTED", amended
                assert "profitLevel" in amended["amend_request"], amended["amend_request"]
                after = (await app.trading.get_position(deal_id))["position"]
                assert after.get("profitLevel") == profit0, (profit0, after)
                assert abs(float(after["stopLevel"]) - new_stop) < 0.02, (new_stop, after)

                # Remove only the take-profit: the stop must survive.
                removed = await app.trading.amend_position(
                    deal_id, body={}, remove_profit=True, confirm=True, timeout_s=30
                )
                assert (removed.get("confirmation") or {}).get("status") == "ACCEPTED", removed
                assert "profitLevel" not in removed["amend_request"], removed["amend_request"]
                final = (await app.trading.get_position(deal_id))["position"]
                assert final.get("profitLevel") is None, final
                assert abs(float(final["stopLevel"]) - new_stop) < 0.02, (new_stop, final)
            except BaseException as exc:
                body_error = exc
                raise
            finally:
                if attempted:
                    try:
                        to_close: list[str] = [deal_id] if deal_id else []
                        if not deal_id:
                            # Id unknown: only a position this test must have opened
                            # (test EPIC, test size, created after the test started).
                            listing = await app.trading.list_positions()
                            for item in listing.get("positions", []):
                                pos = item.get("position", {})
                                created = _parse_utc(pos.get("createdDateUTC"))
                                if (
                                    item.get("market", {}).get("epic") == EPIC
                                    and float(pos.get("size", 0)) == MIN_SIZE
                                    and created is not None
                                    and created >= started
                                    and pos.get("dealId")
                                ):
                                    to_close.append(pos["dealId"])
                        for did in to_close:
                            await app.trading.close_position(did, confirm=True, timeout_s=30)
                    except Exception as exc:  # noqa: BLE001 - must not mask the test failure
                        problems.append(f"cleanup failed: {exc!r}")
                if body_error is not None and problems:
                    # Report both: the test failure and the position that may be left open.
                    raise AssertionError(
                        f"test failed: {body_error!r}; and {'; '.join(problems)}"
                    ) from body_error
        return problems

    problems = asyncio.run(_run())
    assert not problems, problems


def test_sdk_activity_history_reaches_past_24_hours_and_refuses_long_last_period():
    from capital_cli.core.errors import CapitalCLIError, ErrorCode
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            with pytest.raises(CapitalCLIError) as exc:
                await app.accounts.history_activity(last_period=86401)
            assert exc.value.code == ErrorCode.INVALID_REQUEST

            end = datetime.now(timezone.utc).replace(microsecond=0)
            fmt = "%Y-%m-%dT%H:%M:%S"
            older: list[datetime] = []
            cutoff = (end - timedelta(hours=24)).replace(tzinfo=None)
            for days_from, days_to in ((7, 0), (14, 7)):
                data = await app.accounts.history_activity(
                    from_date=(end - timedelta(days=days_from)).strftime(fmt),
                    to_date=(end - timedelta(days=days_to)).strftime(fmt),
                )
                assert isinstance(data.get("activities"), list), data
                for row in data["activities"]:
                    stamp = _parse_utc(row.get("dateUTC") or row.get("date"))
                    if stamp is not None and stamp < cutoff:
                        older.append(stamp)
            if not older:
                pytest.skip("the account has no activity older than 24 hours in the past 14 days")

    asyncio.run(_run())


def test_sdk_failed_preview_cannot_be_executed_and_names_the_check():
    from capital_cli.core.errors import ErrorCode, PreviewError
    from capital_cli.core.models import Direction, PreviewPositionRequest
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            if not app.risk_policy.allow_trading:
                pytest.skip("trading disabled in the demo environment")
            if not app.config.is_epic_allowed(EPIC):
                pytest.skip(f"{EPIC} is not in the allowlist")
            mkt = await app.markets.get(EPIC)
            rules = mkt.get("dealingRules", {})
            min_size = float((rules.get("minDealSize") or {}).get("value") or MIN_SIZE)
            req = PreviewPositionRequest(
                epic=EPIC, direction=Direction.BUY, size=min_size / 10
            )
            preview = await app.trading.preview_position(req)
            assert not preview.all_checks_passed
            failed = [c.check for c in preview.checks if not c.passed]
            if "size" not in failed:
                pytest.skip(f"preview failed on {failed}, not on size")
            assert preview.normalized_request["requested_size"] == min_size / 10
            with pytest.raises(PreviewError) as exc:
                await app.trading.execute_position(preview.preview_id, confirm=True)
            assert exc.value.code == ErrorCode.PREVIEW_CHECKS_FAILED
            assert "size" in str(exc.value)
            assert any(f["check"] == "size" for f in exc.value.details["failed_checks"])

    asyncio.run(_run())


def test_sdk_position_preview_on_closed_market_fails_market_open():
    from capital_cli.core.models import Direction, PreviewPositionRequest
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            if not app.risk_policy.allow_trading:
                pytest.skip("trading disabled in the demo environment")
            for epic in ("GOLD", "EURUSD", "US500"):
                if not app.config.is_epic_allowed(epic):
                    continue
                mkt = await app.markets.get(epic)
                if mkt.get("snapshot", {}).get("marketStatus") == "TRADEABLE":
                    continue
                req = PreviewPositionRequest(epic=epic, direction=Direction.BUY, size=1.0)
                preview = await app.trading.preview_position(req)
                by_name = {c.check: c for c in preview.checks}
                assert "market_open" in by_name, preview.checks
                assert not by_name["market_open"].passed, by_name["market_open"]
                assert not preview.all_checks_passed
                return
            pytest.skip("GOLD, EURUSD and US500 are all open (or not allowed) right now")

    asyncio.run(_run())
