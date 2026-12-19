"""StateStore persistence and cross-process RiskEngine preview flow."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from capital_cli.core.models import PreviewResult


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(path))
    from capital_cli.core.state import reset_state_store

    reset_state_store()
    yield path
    reset_state_store()


def _make_preview(**overrides) -> PreviewResult:
    defaults: dict = {
        "normalized_request": {"epic": "GOLD"},
        "checks": [],
        "all_checks_passed": True,
    }
    defaults.update(overrides)
    return PreviewResult(**defaults)


def test_preview_round_trip_across_instances(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    StateStore().save_preview(preview)

    # Fresh instance simulates a new CLI process.
    loaded = StateStore().load_preview(preview.preview_id)
    assert loaded is not None
    assert loaded.preview_id == preview.preview_id
    assert loaded.normalized_request == {"epic": "GOLD"}
    assert loaded.all_checks_passed is True


def test_load_missing_preview_returns_none(state_file):
    from capital_cli.core.state import StateStore

    assert StateStore().load_preview("nope") is None


def test_delete_preview(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    store = StateStore()
    store.save_preview(preview)
    store.delete_preview(preview.preview_id)
    assert StateStore().load_preview(preview.preview_id) is None


def test_order_counter_accumulates_and_resets_by_date(state_file):
    from capital_cli.core.state import StateStore

    store = StateStore()
    assert store.get_order_count("2026-06-12") == 0
    store.increment_order_count("2026-06-12")
    store.increment_order_count("2026-06-12")
    assert StateStore().get_order_count("2026-06-12") == 2
    # A new date starts from zero.
    assert StateStore().get_order_count("2026-06-13") == 0
    StateStore().increment_order_count("2026-06-13")
    assert StateStore().get_order_count("2026-06-13") == 1


def test_damaged_negative_count_still_counts_up(state_file):
    from capital_cli.core.state import StateStore

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text('{"order_counter": {"date": "2026-06-12", "count": -2}}')
    for _ in range(3):
        StateStore().increment_order_count("2026-06-12")
    assert StateStore().get_order_count("2026-06-12") == 1
    StateStore().increment_order_count("2026-06-12", by=-1)
    StateStore().increment_order_count("2026-06-12", by=-1)
    assert StateStore().get_order_count("2026-06-12") == 0


def test_risk_engine_reads_preview_saved_by_another_engine(state_file):
    from capital_cli.core.risk import RiskEngine

    preview = _make_preview()
    engine_a = RiskEngine()
    engine_a.state.save_preview(preview)

    engine_b = RiskEngine()  # fresh engine = fresh process
    loaded = engine_b.get_preview(preview.preview_id)
    assert loaded.preview_id == preview.preview_id


def test_risk_engine_rejects_expired_persisted_preview(state_file):
    from capital_cli.core.errors import PreviewError
    from capital_cli.core.risk import RiskEngine

    stale = _make_preview(created_at=datetime.now(timezone.utc) - timedelta(seconds=600))
    RiskEngine().state.save_preview(stale)
    with pytest.raises(PreviewError):
        RiskEngine().get_preview(stale.preview_id)


def test_risk_engine_daily_counter_uses_store(state_file):
    from capital_cli.core.risk import RiskEngine, order_day
    from capital_cli.core.state import StateStore

    StateStore().increment_order_count(order_day())
    check = RiskEngine()._check_daily_limit()
    assert check.passed is True
    assert "1/" in check.message


def test_preview_result_new_fields_default_to_none():
    preview = _make_preview()
    assert preview.executed_at is None
    assert preview.deal_reference is None


def test_preview_result_new_fields_round_trip_json():
    executed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    preview = _make_preview(executed_at=executed, deal_reference="DR1")
    restored = PreviewResult.model_validate(preview.model_dump(mode="json"))
    assert restored.executed_at == executed
    assert restored.executed_at.tzinfo is not None
    assert restored.deal_reference == "DR1"
    again = PreviewResult.model_validate_json(preview.model_dump_json())
    assert again.executed_at == executed and again.deal_reference == "DR1"


def test_load_preview_from_06x_record_without_new_keys(state_file):
    import json

    from capital_cli.core.state import StateStore

    record = {
        "preview_id": "old-1",
        "normalized_request": {"epic": "GOLD"},
        "checks": [],
        "all_checks_passed": True,
        "estimated_entry": None,
        "estimated_risk_notes": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    state_file.write_text(json.dumps({"previews": {"old-1": record}}))
    loaded = StateStore().load_preview("old-1")
    assert loaded is not None
    assert loaded.executed_at is None and loaded.deal_reference is None


# ----- atomic single-use claim (Task 2) -----

_T1 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


def _lock_path(state_file):
    return state_file.with_name(state_file.name + ".lock")


def test_claim_saved_preview_then_second_claim_is_refused(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    store = StateStore()
    store.save_preview(preview)

    assert store.claim_preview(preview, _T1) is None
    loaded = store.load_preview(preview.preview_id)
    assert loaded is not None and loaded.executed_at == _T1

    refused = store.claim_preview(preview, _T1 + timedelta(seconds=1))
    assert isinstance(refused, PreviewResult)
    assert refused.executed_at == _T1
    assert not _lock_path(state_file).exists()


def test_claim_inserts_missing_preview_as_claimed(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    store = StateStore()
    assert store.claim_preview(preview, _T1) is None
    loaded = store.load_preview(preview.preview_id)
    assert loaded is not None
    assert loaded.executed_at == _T1
    assert loaded.normalized_request == {"epic": "GOLD"}


def test_refused_claim_returns_deal_reference(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    store = StateStore()
    store.save_preview(preview)
    assert store.claim_preview(preview, _T1) is None
    store.set_preview_deal_reference(preview.preview_id, "DR-42")
    refused = store.claim_preview(preview, _T1)
    assert refused is not None and refused.deal_reference == "DR-42"


def test_release_claim_clears_fields_and_allows_new_claim(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    store = StateStore()
    store.save_preview(preview)
    assert store.claim_preview(preview, _T1) is None
    store.set_preview_deal_reference(preview.preview_id, "DR-1")
    store.release_preview_claim(preview.preview_id)
    loaded = store.load_preview(preview.preview_id)
    assert loaded is not None
    assert loaded.executed_at is None and loaded.deal_reference is None
    assert store.claim_preview(preview, _T1) is None


def test_release_and_set_deal_reference_are_noops_when_missing(state_file):
    from capital_cli.core.state import StateStore

    store = StateStore()
    store.release_preview_claim("missing")
    store.set_preview_deal_reference("missing", "DR")
    assert store.load_preview("missing") is None
    assert not _lock_path(state_file).exists()


def test_claim_is_visible_to_a_fresh_store_instance(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    StateStore().save_preview(preview)
    assert StateStore().claim_preview(preview, _T1) is None
    refused = StateStore().claim_preview(preview, _T1)
    assert refused is not None and refused.executed_at == _T1


def test_concurrent_claims_exactly_one_wins(state_file):
    import threading

    from capital_cli.core.state import StateStore

    preview = _make_preview()
    StateStore().save_preview(preview)
    n = 8
    barrier = threading.Barrier(n)
    results: list = [None] * n
    errors: list = []

    def worker(i: int) -> None:
        store = StateStore(state_file)
        barrier.wait()
        try:
            results[i] = ("ok", store.claim_preview(preview, _T1))
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    winners = [r for r in results if r == ("ok", None)]
    assert len(winners) == 1
    assert not _lock_path(state_file).exists()


def test_concurrent_increments_lose_no_update(state_file):
    import threading

    from capital_cli.core.state import StateStore

    barrier = threading.Barrier(2)
    errors: list = []

    def worker() -> None:
        store = StateStore(state_file)
        barrier.wait()
        try:
            for _ in range(25):
                store.increment_order_count("2026-11-29")
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert StateStore(state_file).get_order_count("2026-11-29") == 50


def test_stale_lock_is_taken_over(state_file):
    import os
    import time

    from capital_cli.core.state import StateStore

    lock = _lock_path(state_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    old = time.time() - 60
    os.utime(lock, (old, old))

    preview = _make_preview()
    StateStore().save_preview(preview)
    assert StateStore().load_preview(preview.preview_id) is not None
    assert not lock.exists()


def test_held_lock_times_out_fail_closed(state_file, monkeypatch):
    from capital_cli.core import state as state_mod
    from capital_cli.core.errors import CapitalCLIError, ErrorCode

    monkeypatch.setattr(state_mod, "_LOCK_TIMEOUT_S", 0.2)
    lock = _lock_path(state_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")

    with pytest.raises(CapitalCLIError) as excinfo:
        state_mod.StateStore().save_preview(_make_preview())
    assert excinfo.value.code == ErrorCode.INTERNAL_ERROR
    assert str(lock) in excinfo.value.message
    assert lock.exists()  # a live lock is never removed by a waiter


def test_lock_file_absent_after_every_write_method(state_file):
    from capital_cli.core.state import StateStore

    lock = _lock_path(state_file)
    store = StateStore()
    preview = _make_preview()
    store.save_preview(preview)
    assert not lock.exists()
    store.claim_preview(preview, _T1)
    assert not lock.exists()
    store.set_preview_deal_reference(preview.preview_id, "DR")
    assert not lock.exists()
    store.release_preview_claim(preview.preview_id)
    assert not lock.exists()
    store.delete_preview(preview.preview_id)
    assert not lock.exists()
    store.increment_order_count("2026-11-29")
    assert not lock.exists()
    store.save_session("demo:1", cst="c", x_security_token="x", last_used_at="t", account_id=None)
    assert not lock.exists()
    store.clear_session("demo:1")
    assert not lock.exists()


# ----- fix round 1 -----


def _age(path, seconds: float = 60) -> None:
    import os
    import time

    old = time.time() - seconds
    os.utime(path, (old, old))


def test_permission_error_without_lock_file_surfaces_promptly(state_file, monkeypatch):
    import time

    from capital_cli.core import state as state_mod

    def deny(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(state_mod.os, "open", deny)
    assert not _lock_path(state_file).exists()
    start = time.monotonic()
    with pytest.raises(PermissionError) as excinfo:
        state_mod.StateStore().save_preview(_make_preview())
    assert time.monotonic() - start < 1.0
    assert "Remove it" not in str(excinfo.value)


def test_lock_that_vanishes_after_a_permission_error_is_tried_again(state_file, monkeypatch):
    # Windows refuses to create a file whose old copy is still being deleted. By the time
    # the code looks, that copy can be gone: the refusal is over, not a missing permission.
    from capital_cli.core import state as state_mod

    real_open = state_mod.os.open
    refusals = iter([PermissionError(13, "Permission denied")] * 2)

    def flaky_open(path, *args, **kwargs):
        if str(path) == str(_lock_path(state_file)):
            for refusal in refusals:
                raise refusal
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(state_mod.os, "open", flaky_open)
    preview = _make_preview()
    state_mod.StateStore().save_preview(preview)

    assert next(refusals, None) is None  # both refusals were met
    assert state_mod.StateStore().load_preview(preview.preview_id) is not None
    assert not _lock_path(state_file).exists()


def _refuse_twice(monkeypatch, method, target):
    """Make Path.<method> on ``target`` fail twice, as Windows does while the file is in use."""
    from pathlib import Path

    original = getattr(Path, method)
    refusals = iter([PermissionError(13, "Access is denied")] * 2)

    def flaky(self, *args, **kwargs):
        if self == target:
            for refusal in refusals:
                raise refusal
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, flaky)
    return refusals


def test_write_is_tried_again_while_the_state_file_is_being_read(state_file, monkeypatch):
    from capital_cli.core.state import StateStore

    refusals = _refuse_twice(monkeypatch, "replace", state_file.with_name("state.json.tmp"))
    StateStore().increment_order_count("2026-12-16")

    assert next(refusals, None) is None
    assert StateStore().get_order_count("2026-12-16") == 1


def test_read_is_tried_again_while_the_state_file_is_being_replaced(state_file, monkeypatch):
    # Read as empty, the daily order limit would start again at 0.
    from capital_cli.core.state import StateStore

    StateStore().increment_order_count("2026-12-16")
    refusals = _refuse_twice(monkeypatch, "read_text", state_file)

    assert StateStore().get_order_count("2026-12-16") == 1
    assert next(refusals, None) is None


def test_refused_read_during_an_update_keeps_the_other_records(state_file, monkeypatch):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    StateStore().save_preview(preview)
    _refuse_twice(monkeypatch, "read_text", state_file)
    StateStore().increment_order_count("2026-12-16")

    assert StateStore().load_preview(preview.preview_id) is not None


def test_state_file_that_stays_unreadable_is_an_error_not_an_empty_file(state_file, monkeypatch):
    # Read as empty, an executed preview could be claimed again, the daily order limit
    # would start at 0, and the next write would drop every record.
    from pathlib import Path

    from capital_cli.core.errors import CapitalCLIError, ErrorCode
    from capital_cli.core.state import StateStore

    store = StateStore()
    preview = _make_preview()
    store.save_preview(preview)
    assert store.claim_preview(preview, _T1) is None
    before = state_file.read_bytes()
    real_read = Path.read_text

    def deny(self, *args, **kwargs):
        if self == state_file:
            raise PermissionError(13, "Permission denied")
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    for use in (
        lambda: store.claim_preview(preview, _T1),
        lambda: store.get_order_count("2026-12-16"),
        lambda: store.load_preview(preview.preview_id),
        lambda: store.increment_order_count("2026-12-16"),
    ):
        with pytest.raises(CapitalCLIError) as excinfo:
            use()
        assert excinfo.value.code == ErrorCode.INTERNAL_ERROR
        assert "cannot be read" in excinfo.value.message
        assert str(state_file) in excinfo.value.message
    assert state_file.read_bytes() == before
    assert not _lock_path(state_file).exists()


def test_missing_or_damaged_state_file_still_counts_as_empty(state_file):
    from capital_cli.core.state import StateStore

    assert StateStore().get_order_count("2026-12-16") == 0
    state_file.write_text("{not json")
    assert StateStore().get_order_count("2026-12-16") == 0


def test_write_that_stays_refused_fails_promptly(state_file, monkeypatch):
    import time
    from pathlib import Path

    from capital_cli.core.state import StateStore

    def deny(self, target):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(Path, "replace", deny)
    start = time.monotonic()
    with pytest.raises(PermissionError):
        StateStore().increment_order_count("2026-12-16")
    assert time.monotonic() - start < 1.5
    assert not _lock_path(state_file).exists()


def _run_together(*workers) -> list[str]:
    """Run the workers at the same moment; return the tracebacks of those that failed."""
    import threading
    import traceback

    barrier = threading.Barrier(len(workers))
    failures: list[str] = []

    def run(worker) -> None:
        barrier.wait()
        try:
            worker()
        except Exception:  # noqa: BLE001 - returned to the test
            failures.append(traceback.format_exc())

    threads = [threading.Thread(target=run, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return failures


# The next two tests put load on the file. Only Windows refuses operations on a file in use,
# so only the Windows CI jobs can make them fail.


def test_many_writers_never_fail_on_the_lock_file(state_file):
    from capital_cli.core.state import StateStore

    def write() -> None:
        store = StateStore(state_file)
        for _ in range(40):
            store.increment_order_count("2026-12-16")

    failures = _run_together(*[write] * 8)

    assert not failures, f"{len(failures)} of 8 writers failed:\n" + "\n".join(failures)
    assert StateStore(state_file).get_order_count("2026-12-16") == 8 * 40


def test_readers_and_a_writer_do_not_disturb_each_other(state_file):
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    StateStore(state_file).save_preview(preview)
    missed: list[int] = []

    def write() -> None:
        store = StateStore(state_file)
        for _ in range(200):
            store.increment_order_count("2026-12-16")

    def read() -> None:
        store = StateStore(state_file)
        missed.append(sum(store.load_preview(preview.preview_id) is None for _ in range(400)))

    failures = _run_together(write, read, read, read)

    assert not failures, f"{len(failures)} failed:\n" + "\n".join(failures)
    assert missed == [0, 0, 0]  # a stored preview is never reported as missing
    assert StateStore(state_file).get_order_count("2026-12-16") == 200


def test_corrupt_claimed_record_is_refused_not_overwritten(state_file):
    import json

    from capital_cli.core.state import StateStore

    preview = _make_preview()
    when = "2026-11-29T11:00:00+00:00"
    bad = {"preview_id": preview.preview_id, "executed_at": when, "deal_reference": "DR-9"}
    state_file.write_text(json.dumps({"previews": {preview.preview_id: bad}}))

    refused = StateStore().claim_preview(preview, _T1)
    assert refused is not None
    assert refused.executed_at == datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)
    assert refused.deal_reference == "DR-9"
    # The record on disk is untouched.
    stored = json.loads(state_file.read_text())["previews"][preview.preview_id]
    assert stored == bad


def test_corrupt_claimed_record_with_unparseable_time_uses_argument(state_file):
    import json

    from capital_cli.core.state import StateStore

    preview = _make_preview()
    bad = {"executed_at": "not-a-time", "deal_reference": 7}
    state_file.write_text(json.dumps({"previews": {preview.preview_id: bad}}))

    refused = StateStore().claim_preview(preview, _T1)
    assert refused is not None
    assert refused.executed_at == _T1
    assert refused.deal_reference is None


def test_release_does_not_remove_a_lock_owned_by_someone_else(state_file):
    from capital_cli.core.state import StateStore

    store = StateStore()
    lock = _lock_path(state_file)
    with store._locked():
        assert lock.read_text() != ""
        lock.write_text("other-holder-token")
    assert lock.exists()
    assert lock.read_text() == "other-holder-token"


def test_fresh_break_guard_blocks_takeover_of_stale_lock(state_file, monkeypatch):
    from capital_cli.core import state as state_mod
    from capital_cli.core.errors import CapitalCLIError, ErrorCode

    monkeypatch.setattr(state_mod, "_LOCK_TIMEOUT_S", 0.2)
    lock = _lock_path(state_file)
    breaker = lock.with_name(lock.name + ".break")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    _age(lock)
    breaker.write_text("")

    with pytest.raises(CapitalCLIError) as excinfo:
        state_mod.StateStore().save_preview(_make_preview())
    assert excinfo.value.code == ErrorCode.INTERNAL_ERROR
    assert lock.exists() and breaker.exists()


def test_stale_break_guard_and_stale_lock_recover(state_file):
    from capital_cli.core.state import StateStore

    lock = _lock_path(state_file)
    breaker = lock.with_name(lock.name + ".break")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    breaker.write_text("")
    _age(lock)
    _age(breaker)

    preview = _make_preview()
    StateStore().save_preview(preview)
    assert StateStore().load_preview(preview.preview_id) is not None
    assert not lock.exists() and not breaker.exists()


# ----- final fix: undeletable stale lock must not spin -----


def _run_save_in_thread(store, timeout: float = 3.0):
    import threading

    outcome: list = []

    def worker() -> None:
        try:
            store.save_preview(_make_preview())
            outcome.append(None)
        except Exception as exc:  # noqa: BLE001 - inspected by the caller
            outcome.append(exc)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout)
    return t.is_alive(), outcome


def _deny_unlink_of(monkeypatch, target):
    from pathlib import Path

    original = Path.unlink
    calls = {"n": 0}

    def fake_unlink(self, missing_ok=False):
        if self == target:
            calls["n"] += 1
            raise PermissionError(13, "Operation not permitted", str(self))
        return original(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fake_unlink)
    return calls


def test_undeletable_stale_lock_times_out_without_spinning(state_file, monkeypatch):
    import time

    from capital_cli.core import state as state_mod
    from capital_cli.core.errors import CapitalCLIError, ErrorCode

    monkeypatch.setattr(state_mod, "_LOCK_TIMEOUT_S", 0.3)
    lock = _lock_path(state_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    _age(lock)
    calls = _deny_unlink_of(monkeypatch, lock)

    start = time.monotonic()
    alive, outcome = _run_save_in_thread(state_mod.StateStore())
    assert not alive, "_locked kept spinning past _LOCK_TIMEOUT_S"
    assert time.monotonic() - start < 1.5
    assert len(outcome) == 1 and isinstance(outcome[0], CapitalCLIError)
    assert outcome[0].code == ErrorCode.INTERNAL_ERROR
    assert "State file is locked" in outcome[0].message
    # Sleeps _LOCK_POLL_S between attempts: a busy-spin would make thousands.
    assert calls["n"] < 200
    assert lock.exists()


def test_undeletable_stale_break_guard_times_out_without_spinning(state_file, monkeypatch):
    import time

    from capital_cli.core import state as state_mod
    from capital_cli.core.errors import CapitalCLIError, ErrorCode

    monkeypatch.setattr(state_mod, "_LOCK_TIMEOUT_S", 0.3)
    lock = _lock_path(state_file)
    breaker = lock.with_name(lock.name + ".break")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    breaker.write_text("")
    _age(lock)
    _age(breaker)
    calls = _deny_unlink_of(monkeypatch, breaker)

    start = time.monotonic()
    alive, outcome = _run_save_in_thread(state_mod.StateStore())
    assert not alive, "_locked kept spinning past _LOCK_TIMEOUT_S"
    assert time.monotonic() - start < 1.5
    assert len(outcome) == 1 and isinstance(outcome[0], CapitalCLIError)
    assert outcome[0].code == ErrorCode.INTERNAL_ERROR
    assert "State file is locked" in outcome[0].message
    assert calls["n"] < 200
    assert lock.exists() and breaker.exists()


# ----- pruning expired previews on save -----


def _aged(seconds: int, **overrides) -> PreviewResult:
    return _make_preview(
        created_at=datetime.now(timezone.utc) - timedelta(seconds=seconds), **overrides
    )


def _raw_previews(path):
    import json

    return json.loads(path.read_text()).get("previews", {})


def test_save_with_ttl_prunes_only_expired_records(state_file):
    import json

    from capital_cli.core.state import StateStore

    store = StateStore()
    old, young = _aged(121), _aged(119)
    store.save_preview(old)
    store.save_preview(young)
    data = json.loads(state_file.read_text())
    data["previews"]["garbage"] = {"created_at": "garbage"}
    data["previews"]["nondict"] = "oops"
    data["previews"]["nodate"] = {"preview_id": "nodate"}
    state_file.write_text(json.dumps(data))

    saved = _aged(1000)  # the one being saved is never removed, even if old
    store.save_preview(saved, ttl_s=120)

    previews = _raw_previews(state_file)
    assert old.preview_id not in previews
    assert young.preview_id in previews
    assert saved.preview_id in previews
    assert "garbage" in previews
    assert "nondict" in previews
    assert "nodate" in previews


def test_save_without_ttl_prunes_nothing(state_file):
    from capital_cli.core.state import StateStore

    store = StateStore()
    old = _aged(100000)
    store.save_preview(old)
    store.save_preview(_make_preview())
    assert old.preview_id in _raw_previews(state_file)


def test_many_expired_records_collapse_on_one_save(state_file):
    from capital_cli.core.state import StateStore

    store = StateStore()
    for _ in range(400):
        store.save_preview(_aged(500))
    assert len(_raw_previews(state_file)) == 400
    store.save_preview(_make_preview(), ttl_s=120)
    assert len(_raw_previews(state_file)) == 1


def _executed(seconds: int, **overrides) -> PreviewResult:
    return _aged(seconds, executed_at=datetime.now(timezone.utc), **overrides)


def test_executed_record_survives_short_ttl_but_not_a_day(state_file):
    from capital_cli.core.state import StateStore

    store = StateStore()
    recent, ancient = _executed(121), _executed(25 * 3600)
    store.save_preview(recent)
    store.save_preview(ancient)
    store.save_preview(_make_preview(), ttl_s=120)
    previews = _raw_previews(state_file)
    assert recent.preview_id in previews
    assert ancient.preview_id not in previews


def test_executed_record_with_unparseable_created_at_is_kept(state_file):
    import json

    from capital_cli.core.state import StateStore

    store = StateStore()
    store.save_preview(_make_preview())
    data = json.loads(state_file.read_text())
    data["previews"]["bad"] = {"created_at": "garbage", "executed_at": "2020-01-01T00:00:00Z"}
    state_file.write_text(json.dumps(data))
    store.save_preview(_make_preview(), ttl_s=120)
    assert "bad" in _raw_previews(state_file)


@pytest.mark.parametrize("age_h,pruned", [(25, False), (49, True)])
def test_executed_record_kept_for_max_of_ttl_and_retention(age_h, pruned):
    from capital_cli.core.state import _is_expired_record

    now = datetime.now(timezone.utc)
    created = now - timedelta(hours=age_h)
    raw = {"created_at": created.isoformat(), "executed_at": created.isoformat()}
    assert _is_expired_record(raw, now, 172800) is pruned


# ----- an order whose day ended while it waited for the state file -----

DAY_CHANGES = pytest.mark.parametrize(
    ("before", "after"),
    [("2026-06-12", "2026-06-13"), ("2026-12-31", "2027-01-01"), ("2028-02-29", "2028-03-01")],
)


@DAY_CHANGES
def test_order_of_the_day_before_does_not_reset_the_new_day(state_file, before, after):
    """It took its day before midnight UTC and got the state file after it."""
    from capital_cli.core.state import StateStore

    for _ in range(3):
        StateStore().increment_order_count(after)
    StateStore().increment_order_count(before)
    assert StateStore().get_order_count(after) == 4
    assert json.loads(state_file.read_text())["order_counter"] == {"date": after, "count": 4}


@DAY_CHANGES
def test_claim_of_the_day_before_does_not_reset_the_new_day(state_file, before, after):
    from capital_cli.core.state import StateStore

    for _ in range(3):
        StateStore().increment_order_count(after)
    preview = _make_preview()
    StateStore().save_preview(preview)
    assert StateStore().claim_preview(preview, datetime.now(timezone.utc), count_on=before) is None
    assert StateStore().get_order_count(after) == 4


@DAY_CHANGES
def test_count_read_for_the_day_before_is_the_one_of_the_new_day(state_file, before, after):
    """A limit check that took its day before midnight must not see an empty day."""
    from capital_cli.core.state import StateStore

    for _ in range(3):
        StateStore().increment_order_count(after)
    assert StateStore().get_order_count(before) == 3


@DAY_CHANGES
def test_order_is_never_taken_off_the_new_day(state_file, before, after):
    """Which day a released order was counted on is not known: it stays counted."""
    from capital_cli.core.state import StateStore

    for _ in range(3):
        StateStore().increment_order_count(after)
    StateStore().increment_order_count(before, by=-1)
    StateStore().release_preview_claim("none", counted_on=before)
    assert StateStore().get_order_count(after) == 3


@pytest.mark.parametrize("stored", ["2026-06-14", "2027-06-12", "2026-06-11", "2025-01-01"])
def test_counter_of_any_other_day_starts_again(state_file, stored):
    """Only the next day says that the caller's day is over; a clock that was wrong does not."""
    from capital_cli.core.state import StateStore

    for _ in range(3):
        StateStore().increment_order_count(stored)
    assert StateStore().get_order_count("2026-06-12") == 0
    StateStore().increment_order_count("2026-06-12")
    assert json.loads(state_file.read_text())["order_counter"] == {
        "date": "2026-06-12",
        "count": 1,
    }


@pytest.mark.parametrize(
    "counter",
    [
        {"date": "tomorrow", "count": 3},
        {"date": 20260613, "count": 3},
        {"date": None, "count": 3},
        {"date": ["2026-06-13"], "count": 3},
        {"count": 3},
        {"date": "tomorrow", "count": "many"},
    ],
)
def test_counter_without_a_day_of_the_caller_counts_as_none(state_file, counter):
    """As before: whatever its date holds, it is not the counter of this day."""
    from capital_cli.core.state import StateStore

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"order_counter": counter}))
    assert StateStore().get_order_count("2026-06-12") == 0
    StateStore().increment_order_count("2026-06-12")
    assert StateStore().get_order_count("2026-06-12") == 1


@pytest.mark.parametrize("date", ["2026-06-12", "2026-06-13"], ids=["same_day", "next_day"])
@pytest.mark.parametrize("count", [3, 3.0], ids=["int", "whole_float"])
def test_whole_number_written_as_a_float_is_still_the_count(state_file, date, count):
    from capital_cli.core.state import StateStore

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"order_counter": {"date": date, "count": count}}))
    assert StateStore().get_order_count("2026-06-12") == 3
    StateStore().increment_order_count("2026-06-12")
    assert json.loads(state_file.read_text())["order_counter"] == {"date": date, "count": 4}


def test_negative_count_of_the_next_day_is_not_taken_over(state_file):
    """A hand-edited counter of tomorrow must not give today's orders a head start."""
    from capital_cli.core.state import StateStore

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"order_counter": {"date": "2026-06-13", "count": -2}}))
    assert StateStore().get_order_count("2026-06-12") == 0
    for _ in range(3):
        StateStore().increment_order_count("2026-06-12")
    assert StateStore().get_order_count("2026-06-12") == 3


UNREADABLE = [
    '{"date": "2026-06-12", "count": true}',
    '{"date": "2026-06-12", "count": "3"}',
    '{"date": "2026-06-12", "count": null}',
    '{"date": "2026-06-12", "count": 3.5}',
    '{"date": "2026-06-12", "count": NaN}',
    '{"date": "2026-06-12", "count": Infinity}',
    '{"date": "2026-06-12", "count": [3]}',
    '{"date": "2026-06-13", "count": "3"}',
    '"2026-06-12"',
    "[3]",
    "3",
    "null",
]


@pytest.mark.parametrize("counter", UNREADABLE)
def test_counter_of_the_day_that_cannot_be_read_stops_the_order(state_file, counter):
    """Counting from zero instead would lift the daily limit."""
    from capital_cli.core.errors import CapitalCLIError, ErrorCode
    from capital_cli.core.state import StateStore

    state_file.parent.mkdir(parents=True, exist_ok=True)
    text = f'{{"order_counter": {counter}}}'
    state_file.write_text(text)
    preview = _make_preview()
    calls = [
        lambda: StateStore().get_order_count("2026-06-12"),
        lambda: StateStore().increment_order_count("2026-06-12"),
        lambda: StateStore().claim_preview(
            preview, datetime.now(timezone.utc), count_on="2026-06-12"
        ),
    ]
    for call in calls:
        with pytest.raises(CapitalCLIError) as exc:
            call()
        assert exc.value.code == ErrorCode.INTERNAL_ERROR
        assert "order_counter" in exc.value.message and str(state_file) in exc.value.message
    assert state_file.read_text() == text  # nothing was written over it


@pytest.mark.parametrize("counter", UNREADABLE)
def test_releasing_an_order_never_fails_on_a_counter_that_cannot_be_read(state_file, counter):
    """The refusal that released the order is what the caller must get to see."""
    from capital_cli.core.state import StateStore

    preview = _make_preview()
    store = StateStore()
    store.save_preview(preview)
    assert store.claim_preview(preview, datetime.now(timezone.utc)) is None
    data = json.loads(state_file.read_text())
    data["order_counter"] = json.loads(counter)
    state_file.write_text(json.dumps(data))

    StateStore().release_preview_claim(preview.preview_id, counted_on="2026-06-12")
    StateStore().increment_order_count("2026-06-12", by=-1)

    after = json.loads(state_file.read_text())
    assert after["previews"][preview.preview_id]["executed_at"] is None
    left = json.dumps(after["order_counter"])
    assert left == json.dumps(json.loads(counter))  # still stops the next order


def test_day_too_late_for_a_next_day_only_counts_on_itself(state_file):
    from capital_cli.core.state import StateStore

    StateStore().increment_order_count("9999-12-31")
    assert StateStore().get_order_count("9999-12-31") == 1


def test_day_that_is_no_date_only_counts_on_itself(state_file):
    from capital_cli.core.state import StateStore

    StateStore().increment_order_count("2026-06-13")
    assert StateStore().get_order_count("some day") == 0
    StateStore().increment_order_count("some day")
    assert StateStore().get_order_count("some day") == 1
