"""A saved login belongs to one environment and one Capital.com login."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pytest

from capital_cli.core import session as session_mod
from capital_cli.core.state import StateStore
from tests.test_session_account_reapply import _Client, _env, _sm


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Start the next ``capctl`` process: only the state file is kept."""

    def start(*, env="demo", identifier="id@example.com", key="k", broker_account="A"):
        _env(monkeypatch, tmp_path)
        monkeypatch.setenv("CAP_ENV", env)
        monkeypatch.setenv("CAP_IDENTIFIER", identifier)
        monkeypatch.setenv("CAP_API_KEY", key)
        return _sm(_Client(broker_account))

    start.file = tmp_path / "state.json"
    return start


OTHERS = pytest.mark.parametrize(
    "other",
    [{"env": "live"}, {"identifier": "other@example.com"}],
    ids=["environment", "login"],
)


async def _choose(manager, account: str) -> None:
    await manager.ensure_logged_in()
    await manager.switch_account(account)


@OTHERS
async def test_another_login_does_not_touch_the_selected_account(run, other):
    await _choose(run(), "B")

    second = run(**other)
    assert second.tokens is None and second.selected_account_id is None
    await second.ensure_logged_in()
    assert second.account_id == "A" and second.client.puts == []

    first = run(broker_account="B")
    assert first.tokens is not None  # no new login needed
    assert (first.account_id, first.selected_account_id) == ("B", "B")


@OTHERS
async def test_each_login_keeps_its_own_account(run, other):
    await _choose(run(), "B")
    await _choose(run(**other), "C")
    assert run().selected_account_id == "B"
    assert run(**other).selected_account_id == "C"


@OTHERS
async def test_logout_ends_only_its_own_login(run, other):
    await _choose(run(), "B")
    second = run(**other)
    await _choose(second, "C")
    await second.logout()
    assert run(**other).selected_account_id is None
    first = run()
    assert first.tokens is not None and first.selected_account_id == "B"


@pytest.mark.parametrize(
    "same", [{"key": "new"}, {"identifier": " ID@Example.com "}], ids=["new_key", "spelling"]
)
async def test_same_login_keeps_its_account(run, same):
    await _choose(run(), "B")
    assert run(**same).selected_account_id == "B"


async def test_state_file_does_not_name_the_login(run):
    await _choose(run(identifier="someone@example.com", key="secret-key"), "B")
    text = run.file.read_text()
    assert "someone" not in text and "secret-key" not in text and "pw" not in text


# ----- the one record of versions up to 0.8.1, which may still use the same file -----


def _old_record(run, **changes: Any) -> dict[str, Any]:
    record = {
        "env": "demo",
        "cst": "OLD",
        "x_security_token": "OLD",
        "last_used_at": datetime.now(timezone.utc).isoformat(),
        "account_id": "B",
        "selected_account_id": "B",
        **changes,
    }
    data = json.loads(run.file.read_text()) if run.file.exists() else {}
    run.file.write_text(json.dumps({**data, "session": record}))
    return record


async def test_account_of_an_old_record_is_taken_over_without_its_session(run):
    old = _old_record(run)
    manager = run()
    assert manager.tokens is None  # it may belong to another login
    assert manager.selected_account_id == "B"
    await manager.ensure_logged_in()
    assert manager.account_id == "B"

    # An older version that uses the same file goes on as before.
    assert json.loads(run.file.read_text())["session"] == old


@pytest.mark.parametrize("log_in_first", [True, False])
async def test_logout_forgets_the_old_record_for_its_own_login_only(run, log_in_first):
    other = {"identifier": "other@example.com"}
    old = _old_record(run)
    if log_in_first:
        await run().ensure_logged_in()
    await run().logout()
    assert run().selected_account_id is None
    assert run(**other).selected_account_id == "B"

    await run(**other).logout()
    assert run(**other).selected_account_id is None
    assert run().selected_account_id is None
    assert json.loads(run.file.read_text())["session"] == old


@pytest.mark.parametrize("chosen", ["C", None])
async def test_own_record_wins_over_an_old_one(run, chosen):
    if chosen:
        await _choose(run(), chosen)
    else:
        await run().ensure_logged_in()
    _old_record(run)
    manager = run()
    assert manager.tokens is not None and manager.selected_account_id == chosen


@pytest.mark.parametrize("before", ["logout", "nothing_selected", "no_tokens"])
async def test_old_record_written_later_is_not_taken_over(run, before):
    """The older version goes on and replaces its record; this login has had its own."""
    _old_record(run)
    if before == "logout":
        await run().logout()
    else:
        await run().ensure_logged_in()
        data = json.loads(run.file.read_text())
        (own,) = data["sessions"].values()
        own["selected_account_id"] = None
        own["last_used_at"] = "2026-01-01T00:00:00+00:00"
        if before == "no_tokens":
            own["cst"] = ""
        run.file.write_text(json.dumps(data))
        assert run().selected_account_id is None  # any command may remove the ended session
    _old_record(run, account_id="C", selected_account_id="C")

    manager = run()
    assert manager.tokens is None and manager.selected_account_id is None


@pytest.mark.parametrize(
    "changes",
    [{"env": "live"}, {"selected_account_id": None}, {"selected_account_id": ["B"]}],
    ids=["other_environment", "nothing_selected", "corrupt"],
)
async def test_old_record_that_says_nothing_is_ignored(run, changes):
    _old_record(run, **changes)
    manager = run()
    assert manager.tokens is None and manager.selected_account_id is None


OWN = session_mod.session_owner("demo", "id@example.com")


@pytest.mark.parametrize(
    "sessions",
    ["x", [], None, *({OWN: own} for own in (1, "x", [], None, {"cst": ["x"]}))],
    ids=str,
)
async def test_corrupt_records_count_as_none(run, sessions):
    run.file.write_text(json.dumps({"sessions": sessions, "session": sessions}))
    manager = run()
    assert manager.tokens is None and manager.selected_account_id is None
    await _choose(manager, "B")
    assert run().selected_account_id == "B"


def test_other_parts_of_the_file_are_kept(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.increment_order_count("2026-12-16")
    store.save_session("demo:1", cst="c", x_security_token="x", last_used_at="t", account_id=None)
    store.save_session("live:1", cst="d", x_security_token="x", last_used_at="t", account_id=None)
    store.clear_session("demo:1")
    assert store.load_session("demo:1") is None
    assert store.load_session("live:1")["cst"] == "d"
    assert store.get_order_count("2026-12-16") == 1


def test_owner_depends_on_environment_and_login_only():
    owner = session_mod.session_owner
    assert owner("demo", "a@b.c") == owner("demo", "A@b.c ")
    logins = ["max@straße.example", "max@strasse.example"]
    logins += [f"a{n}@b.c" for n in range(1000)] + [f"a@{n}.c" for n in range(1000)]
    assert len({owner(env, login) for env in ("demo", "live") for login in logins}) == 4004
