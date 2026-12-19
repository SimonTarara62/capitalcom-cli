"""Persistent CLI state shared across capctl invocations.

A single-shot CLI process cannot keep the preview cache or the daily order
counter in memory the way a long-lived server can, so both are stored in a
small JSON file (default: ~/.config/capital-cli/state.json; override with
the CAPCTL_STATE_FILE environment variable).

Every read-modify-write runs under a portable cross-process lock file
(``<state path>.lock``, created with ``O_CREAT | O_EXCL``), so a preview can
be claimed for execution exactly once even across concurrent processes.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar

from pydantic import TypeAdapter

from .errors import CapitalCLIError, ErrorCode
from .models import PreviewResult

_LOCK_STALE_S = 5.0
_LOCK_TIMEOUT_S = 10.0
_LOCK_POLL_S = 0.01
# How long an operation refused with PermissionError is tried again (see _retry_refused).
_REFUSED_RETRY_S = 0.5
# A record that was claimed for execution is the only thing refusing a second
# execution, and the preview TTL is per-process configuration, so such records
# outlive any TTL and are pruned only after this long.
_EXECUTED_RETENTION_S = 86400
_DATETIME = TypeAdapter(datetime)
_T = TypeVar("_T")


def _default_state_path() -> Path:
    override = os.environ.get("CAPCTL_STATE_FILE")
    if override:
        return Path(override)
    return Path.home() / ".config" / "capital-cli" / "state.json"


class StateStore:
    """Tiny JSON-file-backed store for previews and the daily order counter."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or _default_state_path()

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Hold the cross-process state lock (not re-entrant).

        Fails closed with INTERNAL_ERROR if the lock cannot be taken within
        ``_LOCK_TIMEOUT_S``. A lock older than ``_LOCK_STALE_S`` is treated as
        left behind by a crashed process and taken over (see ``_break_stale_lock``).
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        token = f"{os.getpid()}-{uuid.uuid4().hex}"
        deadline = time.monotonic() + _LOCK_TIMEOUT_S
        while True:
            if _try_create(lock, token):
                break
            # The deadline applies whatever the reason the lock is unavailable,
            # including a stale lock that cannot be deleted.
            progressed = _break_stale_lock(lock)
            if time.monotonic() >= deadline:
                raise CapitalCLIError(
                    ErrorCode.INTERNAL_ERROR,
                    f"State file is locked: {lock}. "
                    "Remove it if no other capctl process is running.",
                )
            if not progressed:
                time.sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            # Only remove the lock if it is still ours: if it was taken over as
            # stale, it now belongs to another holder.
            with contextlib.suppress(OSError):
                if lock.read_text() == token:
                    lock.unlink()

    def _read(self) -> dict[str, Any]:
        """Return the stored state; empty if the file is missing or not valid JSON.

        A file that exists but cannot be read is an error. Taken for empty, it would
        forget which previews were executed and how many orders were sent today, and
        the next write would make that permanent.
        """
        try:
            return json.loads(_retry_refused(self.path.read_text))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
        except OSError as e:
            raise CapitalCLIError(
                ErrorCode.INTERNAL_ERROR,
                f"State file cannot be read: {self.path} ({e.strerror or e}). "
                "It records executed previews and today's order count, so capctl stops "
                "rather than treat it as empty. Make the file readable for your user.",
            ) from e

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, default=str))
        _retry_refused(lambda: tmp.replace(self.path))
        with contextlib.suppress(OSError):
            self.path.chmod(0o600)

    # ----- previews -----

    def save_preview(self, preview: PreviewResult, *, ttl_s: int | None = None) -> None:
        """Store ``preview``; with ``ttl_s``, also drop records at least that old.

        Records that are not dicts or lack a parseable ``created_at`` are left
        alone, and the preview being saved is never pruned.
        """
        with self._locked():
            data = self._read()
            previews = data.setdefault("previews", {})
            if ttl_s is not None:
                now = datetime.now(timezone.utc)
                for key in [k for k, raw in previews.items() if _is_expired_record(raw, now, ttl_s)]:
                    del previews[key]
            previews[preview.preview_id] = json.loads(preview.model_dump_json())
            self._write(data)

    def load_preview(self, preview_id: str) -> PreviewResult | None:
        return _parse_preview(self._read().get("previews", {}).get(preview_id))

    def delete_preview(self, preview_id: str) -> None:
        with self._locked():
            data = self._read()
            if data.get("previews", {}).pop(preview_id, None) is not None:
                self._write(data)

    def claim_preview(
        self, preview: PreviewResult, executed_at: datetime, *, count_on: str | None = None
    ) -> PreviewResult | None:
        """Atomically mark a preview as executed; at most one caller wins.

        With ``count_on``, the same write adds one order to that day's counter.

        Returns ``None`` when this call won the claim (the stored record, or
        ``preview`` itself if none is stored, now carries ``executed_at``).
        Returns the stored record when it was already claimed. A corrupt
        stored record that still carries ``executed_at`` is refused too (fail
        closed), with a refusal record rebuilt from ``preview``.
        """
        with self._locked():
            data = self._read()
            previews = data.setdefault("previews", {})
            raw = previews.get(preview.preview_id)
            stored = _parse_preview(raw)
            if stored is not None and stored.executed_at is not None:
                return stored
            if stored is None and isinstance(raw, dict) and raw.get("executed_at"):
                return _refusal_from_corrupt(preview, raw, executed_at)
            claimed = (stored or preview).model_copy(update={"executed_at": executed_at})
            previews[preview.preview_id] = json.loads(claimed.model_dump_json())
            if count_on is not None:
                _add_orders(data, count_on, 1, self.path)
            self._write(data)
            return None

    def release_preview_claim(self, preview_id: str, *, counted_on: str | None = None) -> None:
        """Clear a claim (the broker definitely did not accept the order).

        With ``counted_on``, the same write takes the order off that day's counter.
        """
        with self._locked():
            data = self._read()
            record = data.get("previews", {}).get(preview_id)
            if isinstance(record, dict):
                record.update(executed_at=None, deal_reference=None)
            if counted_on is not None:
                _add_orders(data, counted_on, -1, self.path)
            self._write(data)

    def set_preview_deal_reference(self, preview_id: str, deal_reference: str) -> None:
        self._update_preview_record(preview_id, deal_reference=deal_reference)

    def _update_preview_record(self, preview_id: str, **fields: Any) -> None:
        with self._locked():
            data = self._read()
            record = data.get("previews", {}).get(preview_id)
            if not isinstance(record, dict):
                return
            record.update(fields)
            self._write(data)

    # ----- daily order counter -----

    def get_order_count(self, date: str) -> int:
        """Orders counted so far for a caller whose day is ``date`` (see ``_counted``)."""
        return _counted(self._read(), date, self.path)[1]

    def increment_order_count(self, date: str, *, by: int = 1) -> None:
        with self._locked():
            data = self._read()
            _add_orders(data, date, by, self.path)
            self._write(data)

    # ----- saved logins (issue #10), one per owner (see session.session_owner) -----

    def save_session(self, owner: str, *, cst: str, x_security_token: str,
                     last_used_at: str, account_id: str | None,
                     selected_account_id: str | None = None,
                     made_with: str | None = None) -> None:
        with self._locked():
            data = self._read()
            _sessions(data)[owner] = {
                "cst": cst, "x_security_token": x_security_token,
                "last_used_at": last_used_at, "account_id": account_id,
                "selected_account_id": selected_account_id,
                "made_with": made_with,
            }
            self._write(data)

    def load_session(self, owner: str) -> dict[str, Any] | None:
        data = self._read()
        sessions = _sessions(data)
        if owner not in sessions:
            return _from_old_session(data, owner)
        sess = sessions[owner]
        if not isinstance(sess, dict) or not sess.get("cst") or not sess.get("x_security_token"):
            return None
        return sess

    def clear_session(self, owner: str) -> None:
        with self._locked():
            data = self._read()
            # Empty, not removed: the next load would take over an old record again.
            _sessions(data)[owner] = {}
            self._write(data)


def _sessions(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data.get("sessions"), dict):
        data["sessions"] = {}
    return data["sessions"]


def _from_old_session(data: dict[str, Any], owner: str) -> dict[str, Any] | None:
    """The account selected in the single record of versions up to 0.8.1, as an expired session.

    Only for an ``owner`` without a record of its own. The old one does not say whose login
    it is, so its tokens are never used. It stays in the file: an older version may share
    the file, and would go on with the default account if its record were gone.
    """
    old = data.get("session")
    if not isinstance(old, dict) or old.get("env") != owner.partition(":")[0]:
        return None
    selected = old.get("selected_account_id")
    if not selected:
        return None
    return {
        "cst": "", "x_security_token": "", "last_used_at": "1970-01-01T00:00:00+00:00",
        "account_id": None, "selected_account_id": selected,
    }


def _counted(data: dict[str, Any], date: str, path: Path) -> tuple[str, int]:
    """The day the counter stands on for a caller whose day is ``date``, and its count.

    A caller takes its day first and may get the state file only after midnight UTC, when
    another process has started the counter of the next day. Its own day is over then: it
    reads and counts on the next day. A counter of any other day counts as none; a clock
    that was once wrong must not keep the count for good. (While a counter stands one day
    ahead of the real day, orders are counted on it: too many on that day, never too few.)

    A counter of the caller's day whose count cannot be read is an error. Counted from
    zero, it would lift the daily limit.
    """
    if "order_counter" not in data:
        return date, 0
    counter = data["order_counter"]
    if not isinstance(counter, dict):
        raise _unreadable_counter(counter, path)
    stored = counter.get("date")
    if not isinstance(stored, str) or stored not in (date, _next_day(date)):
        return date, 0
    count = counter.get("count", 0)
    if isinstance(count, float) and count.is_integer():
        count = int(count)
    if not isinstance(count, int) or isinstance(count, bool):
        raise _unreadable_counter(counter, path)
    if stored != date:
        # Nothing writes a count below zero. One put there by hand for the next day
        # must not give the orders of this day a head start.
        count = max(count, 0)
    return stored, count


def _unreadable_counter(counter: Any, path: Path) -> CapitalCLIError:
    shown = json.dumps(counter, default=str)
    if len(shown) > 80:
        shown = shown[:77] + "..."
    return CapitalCLIError(
        ErrorCode.INTERNAL_ERROR,
        f'The order count in the state file cannot be read: {path} ("order_counter" is '
        f"{shown}). Counted from zero it would lift the daily order limit, so capctl stops "
        'here. Correct the "order_counter" entry in that file. If you remove it instead, '
        "orders already sent today are no longer counted.",
    )


def _next_day(date: str) -> str | None:
    try:
        day = datetime.strptime(date, "%Y-%m-%d").date()
        return (day + timedelta(days=1)).isoformat()
    except (ValueError, OverflowError):
        return None


def _add_orders(data: dict[str, Any], date: str, by: int, path: Path) -> None:
    """Add ``by`` orders to the counter of the caller's day (see ``_counted``).

    An order is never taken off another day's count. One that was counted on the next
    day, because its own day was over, therefore stays counted when it is released.
    Taking an order off never fails: a counter that cannot be read is left as it is, so
    that the refusal which released the order is what the caller gets to see.
    """
    try:
        day, count = _counted(data, date, path)
    except CapitalCLIError:
        if by > 0:
            raise
        return
    if by > 0 or (count > 0 and day == date):
        data["order_counter"] = {"date": day, "count": count + by}


def _parse_preview(raw: Any) -> PreviewResult | None:
    if raw is None:
        return None
    try:
        return PreviewResult.model_validate(raw)
    except Exception:  # noqa: BLE001 - corrupt entry is equivalent to missing
        return None


def _is_expired_record(raw: Any, now: datetime, ttl_s: int) -> bool:
    """True when ``raw`` is a preview record old enough to prune.

    Unexecuted records go once ``created_at`` is ``ttl_s`` old; executed ones (any
    truthy ``executed_at``) are kept for ``max(ttl_s, _EXECUTED_RETENTION_S)``.
    """
    if not isinstance(raw, dict):
        return False
    try:
        created = _DATETIME.validate_python(raw["created_at"])
    except Exception:  # noqa: BLE001 - unparseable or missing: not ours to prune
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    limit = max(ttl_s, _EXECUTED_RETENTION_S) if raw.get("executed_at") else ttl_s
    return (now - created).total_seconds() >= limit


def _refusal_from_corrupt(
    preview: PreviewResult, raw: dict[str, Any], executed_at: datetime
) -> PreviewResult:
    try:
        when = _DATETIME.validate_python(raw["executed_at"])
    except Exception:  # noqa: BLE001 - unparseable time: fall back to the claim time
        when = executed_at
    ref = raw.get("deal_reference")
    return preview.model_copy(
        update={"executed_at": when, "deal_reference": ref if isinstance(ref, str) else None}
    )


def _retry_refused(action: Callable[[], _T]) -> _T:
    """Run ``action``, trying again for a moment while it raises PermissionError.

    Windows refuses to create a file whose old copy is still being deleted, and
    to replace or open a file that another process is using at that instant.
    Such a refusal passes within milliseconds. A missing permission does not, so
    the error is raised once ``_REFUSED_RETRY_S`` is over.
    """
    deadline = time.monotonic() + _REFUSED_RETRY_S
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
        time.sleep(_LOCK_POLL_S)


def _try_create(path: Path, content: str = "") -> bool:
    """Atomically create ``path`` holding ``content``; False if it already exists."""
    try:
        fd = _retry_refused(lambda: os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    except PermissionError:
        # Still refused: a file that stays pending deletion counts as existing;
        # anything else (e.g. an unwritable directory) is a real error.
        # os.path.exists, because Path.exists can itself raise PermissionError here.
        if os.path.exists(path):
            return False
        raise
    try:
        os.write(fd, content.encode())
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()
        raise
    os.close(fd)
    return True


def _is_stale(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime > _LOCK_STALE_S
    except OSError:  # vanished (or unreadable) -- not ours to remove
        return False


def _remove(path: Path) -> bool:
    """Delete ``path``; True if it is gone (already-missing counts as gone)."""
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError:  # e.g. owned by another user, immutable, or held open
        return False
    return True


def _break_stale_lock(lock: Path) -> bool:
    """Remove ``lock`` if stale; True only if a stale file was actually removed.

    Removal happens only while holding a secondary ``<lock>.break`` file
    (also O_EXCL), and staleness is re-checked under it. This closes the
    classic race where two waiters both see a stale lock, one replaces it
    with a fresh lock, and the other then deletes that fresh lock: the
    second breaker re-checks under ``.break`` and sees a fresh lock.
    """
    if not _is_stale(lock):
        return False
    breaker = lock.with_name(lock.name + ".break")
    if not _try_create(breaker):
        # Someone else is breaking. Only clear the breaker itself if it was
        # left behind by a process that crashed mid-takeover.
        return _is_stale(breaker) and _remove(breaker)
    try:
        return _is_stale(lock) and _remove(lock)
    finally:
        with contextlib.suppress(OSError):
            breaker.unlink()


_state_store: StateStore | None = None


def get_state_store() -> StateStore:
    """Get or create the global state store instance."""
    global _state_store
    if _state_store is None:
        _state_store = StateStore()
    return _state_store


def reset_state_store() -> None:
    """Reset the global state store (mainly for testing)."""
    global _state_store
    _state_store = None
