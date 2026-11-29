"""History windows: date ranges reach past 24 hours; last_period validated locally."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from capital_cli.core.errors import CapitalCLIError, ErrorCode
from capital_cli.services import accounts as accounts_mod
from capital_cli.services.accounts import AccountService

FMT = "%Y-%m-%dT%H:%M:%S"
NOW = datetime(2026, 11, 29, 12, 0, 0)


class _Resp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._p = payload

    def json(self) -> dict[str, Any]:
        return self._p


class _Client:
    def __init__(self, responder: Any = None) -> None:
        self.params: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self._responder = responder

    async def get(self, path: str, **kw: Any) -> _Resp:
        self.paths.append(path)
        self.params.append(kw["params"])
        n = len(self.params) - 1
        if self._responder is not None:
            return _Resp(self._responder(n, kw["params"]))
        key = "transactions" if "transactions" in path else "activities"
        return _Resp({key: []})


class _Session:
    async def ensure_logged_in(self) -> None:
        return None


@pytest.fixture
def wired(monkeypatch):
    def _wire(responder: Any = None) -> _Client:
        c = _Client(responder)
        monkeypatch.setattr(accounts_mod, "get_client", lambda: c)
        monkeypatch.setattr(accounts_mod, "get_session_manager", lambda: _Session())
        monkeypatch.setattr(accounts_mod, "_utcnow", lambda: NOW)
        return c

    return _wire


def _p(s: str) -> datetime:
    return datetime.strptime(s, FMT)


async def test_dates_drop_last_period_both_methods(wired):
    c = wired()
    svc = AccountService()
    await svc.history_activity(last_period=600, from_date="2026-11-28", to_date="2026-11-29")
    await svc.history_transactions(last_period=600, from_date="2026-11-28", to_date="2026-11-29")
    assert len(c.params) == 2
    assert all("lastPeriod" not in p for p in c.params)


async def test_no_dates_sends_last_period(wired):
    c = wired()
    await AccountService().history_activity(last_period=900)
    await AccountService().history_transactions(last_period=900)
    assert [p["lastPeriod"] for p in c.params] == [900, 900]


@pytest.mark.parametrize("method", ["history_activity", "history_transactions"])
async def test_last_period_over_limit_without_dates(wired, method):
    c = wired()
    with pytest.raises(CapitalCLIError) as ei:
        await getattr(AccountService(), method)(last_period=86401)
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    assert (
        "last_period must be at most 86400 seconds (24 hours). Use from_date and to_date for older history."
        in str(ei.value)
    )
    assert c.params == []


async def test_last_period_over_limit_with_dates_accepted(wired):
    c = wired()
    await AccountService().history_activity(
        last_period=86401, from_date="2026-11-28", to_date="2026-11-29"
    )
    assert len(c.params) == 1


async def test_seven_day_window_chunks(wired):
    c = wired()
    await AccountService().history_activity(from_date="2026-11-22", to_date="2026-11-29")
    assert len(c.params) == 7
    spans = [(_p(p["from"]), _p(p["to"])) for p in c.params]
    assert all(b - a <= timedelta(days=1) for a, b in spans)
    assert spans[0][1] == _p("2026-11-29T00:00:00")
    for (a1, _b1), (_a2, b2) in zip(spans, spans[1:], strict=False):
        assert b2 == a1  # contiguous, newest first
    assert spans[-1][0] == _p("2026-11-22T00:00:00")


async def test_results_concatenated_in_order(wired):
    wired(lambda n, p: {"activities": [{"dealId": f"D{n}a"}, {"dealId": f"D{n}b"}], "x": n})
    out = await AccountService().history_activity(from_date="2026-11-26", to_date="2026-11-29")
    assert [a["dealId"] for a in out["activities"]] == ["D0a", "D0b", "D1a", "D1b", "D2a", "D2b"]
    assert out["x"] == 0


async def test_36_hour_window_two_requests(wired):
    c = wired()
    await AccountService().history_activity(
        from_date="2026-11-27T12:00:00", to_date="2026-11-29T00:00:00"
    )
    assert len(c.params) == 2
    assert _p(c.params[1]["from"]) == _p("2026-11-27T12:00:00")
    assert _p(c.params[1]["to"]) == _p("2026-11-28T00:00:00")


async def test_exactly_24_hours_single_request(wired):
    c = wired()
    await AccountService().history_activity(
        from_date="2026-11-28T00:00:00", to_date="2026-11-29T00:00:00"
    )
    assert len(c.params) == 1


async def test_edge_duplicate_across_adjacent_chunks_skipped(wired):
    edge = {"dealId": "EDGE", "dateUTC": "2026-11-28T00:00:00.000"}

    def responder(n, p):
        # the edge row shows up at the end of chunk 0 and the start of chunk 1 only
        return {"activities": {0: [{"dealId": "A"}, edge], 1: [edge, {"dealId": "B"}]}.get(n, [])}

    wired(responder)
    out = await AccountService().history_activity(from_date="2026-11-26", to_date="2026-11-29")
    assert [a["dealId"] for a in out["activities"]] == ["A", "EDGE", "B"]


async def test_identical_rows_within_one_chunk_survive_single_request(wired):
    row = {"dealId": "SAME", "type": "POSITION"}
    wired(lambda n, p: {"activities": [row, dict(row)]})
    out = await AccountService().history_activity(from_date="2026-11-28", to_date="2026-11-29")
    assert out["activities"] == [row, row]


async def test_identical_rows_within_one_chunk_survive_multi_chunk(wired):
    row = {"dealId": "SAME"}
    wired(lambda n, p: {"activities": [row, dict(row)] if n == 0 else [{"dealId": f"U{n}"}]})
    out = await AccountService().history_activity(from_date="2026-11-27", to_date="2026-11-29")
    assert [a["dealId"] for a in out["activities"]] == ["SAME", "SAME", "U1"]


async def test_only_from_date_uses_now(wired):
    c = wired()
    await AccountService().history_activity(from_date="2026-11-29T00:00:00")
    assert len(c.params) == 1
    assert c.params[0]["to"] == NOW.strftime(FMT)


async def test_only_to_date_previous_day(wired):
    c = wired()
    await AccountService().history_activity(to_date="2026-11-29T06:00:00")
    assert len(c.params) == 1
    assert c.params[0]["from"] == "2026-11-28T06:00:00"
    assert c.params[0]["to"] == "2026-11-29T06:00:00"


async def test_window_over_31_days(wired):
    c = wired()
    with pytest.raises(CapitalCLIError) as ei:
        await AccountService().history_activity(from_date="2026-10-28", to_date="2026-11-29")
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    assert "The activity history window is limited to 31 days per call (got 32 days)." in str(
        ei.value
    )
    assert c.params == []


async def test_31_day_window_allowed(wired):
    c = wired()
    await AccountService().history_activity(from_date="2026-10-29", to_date="2026-11-29")
    assert len(c.params) == 31


@pytest.mark.parametrize(
    "value",
    ["2026-11-22T10:00:00Z", "2026-11-22T12:00:00+02:00", "2026-11-22T10:00:00"],
)
async def test_offsets_converted_to_utc(wired, value):
    c = wired()
    await AccountService().history_transactions(from_date=value, to_date="2026-11-23")
    assert c.params[0]["from"] == "2026-11-22T10:00:00"


async def test_bare_date_is_midnight(wired):
    c = wired()
    await AccountService().history_transactions(from_date="2026-11-22", to_date="2026-11-23")
    assert c.params[0] == {"from": "2026-11-22T00:00:00", "to": "2026-11-23T00:00:00"}


@pytest.mark.parametrize("method", ["history_activity", "history_transactions"])
async def test_garbage_date(wired, method):
    wired()
    with pytest.raises(CapitalCLIError) as ei:
        await getattr(AccountService(), method)(from_date="yesterday")
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    assert "from_date is not a valid ISO 8601 date-time: 'yesterday'." in str(ei.value)


async def test_from_after_to(wired):
    c = wired()
    with pytest.raises(CapitalCLIError) as ei:
        await AccountService().history_activity(from_date="2026-11-29", to_date="2026-11-28")
    assert "from_date must be before to_date." in str(ei.value)
    assert c.params == []


async def test_transactions_long_window_single_request(wired):
    c = wired()
    await AccountService().history_transactions(
        type_="DEPOSIT", from_date="2026-09-30", to_date="2026-11-29"
    )
    assert c.paths == ["/history/transactions"]
    assert c.params == [
        {"type": "DEPOSIT", "from": "2026-09-30T00:00:00", "to": "2026-11-29T00:00:00"}
    ]


async def test_detailed_and_deal_id_on_every_chunk(wired):
    c = wired()
    await AccountService().history_activity(
        from_date="2026-11-27", to_date="2026-11-29", detailed=True, deal_id="D1"
    )
    assert len(c.params) == 2
    assert all(p["detailed"] == "true" and p["dealId"] == "D1" for p in c.params)


@pytest.mark.parametrize("method", ["history_activity", "history_transactions"])
@pytest.mark.parametrize("kw", ["from_date", "to_date"])
async def test_empty_date_string_refused(wired, method, kw):
    c = wired()
    with pytest.raises(CapitalCLIError) as ei:
        await getattr(AccountService(), method)(**{kw: ""})
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    assert f"{kw} is not a valid ISO 8601 date-time: ''." in str(ei.value)
    assert c.params == []


async def test_lowercase_z_and_fractional_seconds(wired):
    c = wired()
    await AccountService().history_transactions(
        from_date="2026-11-22T10:00:00z", to_date="2026-11-22T11:00:00.250Z"
    )
    assert c.params[0] == {"from": "2026-11-22T10:00:00", "to": "2026-11-22T11:00:00"}
    c2 = wired()
    await AccountService().history_transactions(from_date="2026-11-22T10:00:00.250Z")
    assert c2.params[0]["from"] == "2026-11-22T10:00:00"


async def test_from_equals_to_single_request(wired):
    c = wired()
    await AccountService().history_activity(
        from_date="2026-11-28T10:00:00", to_date="2026-11-28T10:00:00"
    )
    assert len(c.params) == 1
    assert c.params[0]["from"] == c.params[0]["to"] == "2026-11-28T10:00:00"


async def test_31_days_plus_one_second_rejected(wired):
    c = wired()
    with pytest.raises(CapitalCLIError) as ei:
        await AccountService().history_activity(
            from_date="2026-10-29T00:00:00", to_date="2026-11-29T00:00:01"
        )
    assert "limited to 31 days per call (got 32 days)." in str(ei.value)
    assert c.params == []
