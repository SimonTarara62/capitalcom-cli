# Scripting & automation

capctl is built to be driven by scripts, cron, and CI. This page collects the
machine-facing contract in one place.

## Credentials in CI

Provide credentials via environment variables (never via flags — flags leak into
`ps` and shell history):

```bash
export CAP_API_KEY=...           # required
export CAP_IDENTIFIER=you@example.com
export CAP_API_PASSWORD=...       # the API-key custom password
export CAP_ENV=demo               # stay on demo until proven
```

Or point at a file with `--env-file /path/to/.env`.

## Non-interactive behavior

- capctl never prompts. Mutating commands require `--yes`; without it they **fail
  closed** (exit code 4) rather than hang — safe for CI.
- Use `--json` for machine-readable output and `--plain` for tab-delimited rows.
- Disable color with `--no-color` or `NO_COLOR=1`.
- The global flags `--json`, `--plain`, and `--no-color` work in **any
  position** — `capctl session status --json` is equivalent to
  `capctl --json session status`.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Unexpected internal error |
| 2 | Invalid input |
| 3 | Configuration error (missing/invalid credentials) |
| 4 | Safety policy block (trading disabled, dry-run, confirm required, epic not allowed, risk limit) |
| 5 | Authentication/session failure, or streaming disabled (`STREAMING_DISABLED`) |
| 6 | Local rate limit exceeded |
| 7 | Broker / upstream API error, including the broker's rate limit (`RATE_LIMITED`, HTTP 429) |
| 8 | Preview not found, expired, already used, failed checks, or created on another account |
| 130 | Interrupted (Ctrl-C) |

Branch on them directly:

```bash
RESULT=$(capctl --json trade execute-position "$PREVIEW" --yes)
case $? in
  0) printf '%s\n' "$RESULT" | jq -r .confirmation.status ;;  # ACCEPTED, REJECTED or TIMEOUT (unknown)
  4) echo "blocked by safety policy" ;;
  5) echo "auth problem" ;;
  7) echo "broker error — check positions and orders before you send it again" ;;
esac
```

For a command that changes something, 0 means that the request was sent. What became of
it is in the confirmation (see [below](#safe-retries--ambiguous-confirmations)).

## Previews, amends and streams in scripts

- Every preview is stored, passed or not. Check `all_checks_passed` in the
  preview output before executing; executing a failed preview exits 8 with the
  error code `PREVIEW_CHECKS_FAILED` and a message listing the failed checks
  (the JSON error carries only the code and the message; SDK users also get
  them as `exc.details["failed_checks"]`). A preview executed on another
  account than it was created on exits 8 with `PREVIEW_ACCOUNT_MISMATCH`.
- `trade preview-*` output has `suggested_size` (the nearest valid size when
  only the broker increment failed, else `null`) and `normalized_request`
  is always filled.
- `trade amend-position` / `amend-order` carry over the stop, take-profit, level
  and expiry you do not mention; use `--remove-stop` / `--remove-profit` to drop
  one. The JSON result has the request that was sent as `amend_request`. An
  unreadable position or order fails with `NOT_FOUND` (exit 1); an amend with
  nothing to change exits 2 (`INVALID_REQUEST`).
- `stream portfolio --json` prints one JSON line per snapshot with `positions`
  (rows with `current_price` and `pnl`), `total_pnl`, `prices` (closing-side
  price per EPIC, `null` before a price is known) and `timestamp`. With
  `CAP_WS_ENABLED=false` it fails with `STREAMING_DISABLED` (exit 5).
- `account history-activity --last` is at most 86400 seconds; for older rows use
  `--from` / `--to` (UTC, up to 31 days for activity).

## Safe retries & ambiguous confirmations

A confirmation result of `{"status": "TIMEOUT"}` (from `execute-position`,
`execute-order`, `close`, `cancel`, or `amend-*` with `--wait`) is **ambiguous**:
the request may have reached the broker and the order may have landed — capctl
has no confirmation of it. There is **no broker idempotency key**, so blindly
re-running `execute-*` can place a **duplicate** order.

`TIMEOUT` is also the status when the confirmation, or the broker's answer to the
request, could not be read (a rate limit, a lost session, an invalid answer), or the
answer has no deal reference. The confirmation then has an `error` with `code` and
`message`, and the command still exits with 0. If the result has a `dealReference`,
`capctl trade confirm <dealReference>` reads the confirmation later.

On TIMEOUT, an automation or agent MUST reconcile before retrying:

```bash
capctl --json trade execute-position "$PREVIEW" --yes
# If the confirmation status is TIMEOUT, do NOT resend. Reconcile first:
capctl --json trade positions   # did the position appear?
capctl --json trade orders      # or did a working order land?
# Only retry execute-* if neither shows the intended order.
```

Previews are single-use by default, so a retry of the same `preview_id` is
refused with `PREVIEW_ALREADY_USED` (exit code 8) instead of placing a second
order. If the message says the outcome is unknown, the order may have landed:
reconcile with `trade positions` / `trade orders` before creating a new
preview. If it names a deal reference, the broker accepted the request for
processing; the confirmation can still report a rejection, so check
`capctl trade positions` / `capctl trade orders` (or the confirmation) for the
outcome.

A command that fails because no complete answer arrived, or with an HTTP 5xx, exits
with 7, and its message says that the broker **may have processed** the request.
Reconcile in the same way. Every order counts towards `CAP_MAX_ORDERS_PER_DAY` unless
it was certainly refused, so one that failed without an answer counts as well.

The same applies to `close`/`cancel`/`amend-*`: re-check `trade positions` /
`trade orders` to see whether the mutation already took effect.

## jq recipes

Extract the GOLD bid:

```bash
capctl --json market search --epics GOLD | jq -r '.markets[0].bid'
```

Export daily candles to CSV:

```bash
capctl --json market prices GOLD --resolution DAY --max 200 \
  | jq -r '.prices[] | [.snapshotTime, .openPrice.bid, .highPrice.bid, .lowPrice.bid, .closePrice.bid] | @csv'
```

<!-- NOTE: verify the .position.upl path against a real demo response before relying on this (tracked in the maintainer's manual e2e step). -->
Total unrealised P&L across open positions:

```bash
capctl --json trade positions | jq '[.positions[].position.upl] | add'
```

## Plain output without jq

```bash
capctl --plain market search --epics GOLD,SILVER | cut -f1,3
```
