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


@requires_trading
def test_sdk_amend_keeps_unmentioned_side_and_removes_on_request():
    from capital_cli.core.models import Direction, PreviewPositionRequest
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            mkt = await app.markets.get(EPIC)
            snap = mkt.get("snapshot", {})
            if snap.get("marketStatus") != "TRADEABLE":
                pytest.skip(f"{EPIC} not TRADEABLE right now")
            if not app.risk_policy.allow_trading:
                pytest.skip("trading disabled in the demo environment")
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
            result = await app.trading.execute_position(
                preview.preview_id, confirm=True, timeout_s=30
            )
            assert (result.get("confirmation") or {}).get("status") == "ACCEPTED", result
            deal_id = _deal_id(result)
            assert deal_id, result
            try:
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
            finally:
                await app.trading.close_position(deal_id, confirm=True, timeout_s=30)
                positions = await app.trading.list_positions()
                open_ids = [
                    p.get("position", {}).get("dealId") for p in positions.get("positions", [])
                ]
                assert deal_id not in open_ids, "amend lifecycle left its position open"

    asyncio.run(_run())


def test_sdk_activity_history_reaches_past_24_hours_and_refuses_long_last_period():
    from capital_cli.core.errors import CapitalCLIError, ErrorCode
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            with pytest.raises(CapitalCLIError) as exc:
                await app.accounts.history_activity(last_period=86401)
            assert exc.value.code == ErrorCode.INVALID_REQUEST

            end = datetime.now(timezone.utc).replace(microsecond=0)
            start = end - timedelta(days=7)
            data = await app.accounts.history_activity(
                from_date=start.strftime("%Y-%m-%dT%H:%M:%S"),
                to_date=end.strftime("%Y-%m-%dT%H:%M:%S"),
            )
            assert isinstance(data.get("activities"), list), data
            stamps = []
            for row in data["activities"]:
                raw = row.get("dateUTC") or row.get("date")
                try:
                    stamps.append(datetime.fromisoformat(str(raw).replace("Z", "")))
                except ValueError:
                    continue
            cutoff = (end - timedelta(hours=24)).replace(tzinfo=None)
            older = [s for s in stamps if s < cutoff]
            if not older:
                pytest.skip("the account has no activity between 7 days and 24 hours ago")
            assert min(older) >= start.replace(tzinfo=None)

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
