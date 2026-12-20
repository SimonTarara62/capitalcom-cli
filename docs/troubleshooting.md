# Troubleshooting

## How to read failures

`capctl` prints errors to stderr as `Error (CODE): message` (or JSON with
`--json`) and exits with a code that tells you the failure *class*:

| Exit code | Class | Typical cause & fix |
|-----------|-------|---------------------|
| 1 | Internal/unexpected | Re-run with `--verbose`; if it persists, open an issue with the output |
| 2 | Invalid input | A flag or argument failed validation — check `--help` for the command |
| 3 | Configuration | `.env` missing or incomplete — see below |
| 4 | Safety policy | Trading disabled / confirmation missing / EPIC not allowed / risk limit |
| 5 | Authentication | Wrong credentials, expired session, or streaming disabled — see below |
| 6 | Local rate limit | You're sending commands too fast; wait a second |
| 7 | Broker / upstream | Capital.com rejected the request (market closed, insufficient funds, outage), or its rate limit was reached (`RATE_LIMITED`, HTTP 429) |
| 8 | Preview problem | Preview id wrong, older than 2 minutes, already executed, its checks failed, or created on another account |

## Common problems

### `capctl: command not found`
The virtualenv isn't active. Run `source .venv/bin/activate` (Windows:
`.venv\Scripts\activate`), or install globally with `pipx install .`.

### Exit 3: "Field required" mentioning `cap_api_key` / `cap_identifier` / `cap_api_password`
The CLI can't find your credentials. Confirm `.env` exists in the directory
you're running from (or pass `--env-file /path/to/.env`), and that all
three values are filled in.

### Exit 5: authentication failed
- `CAP_API_PASSWORD` must be the **custom password you set when generating
  the API key**, not your Capital.com account password.
- The API key may be expired or revoked — generate a new one in
  **Settings → API integrations**.
- Check you're on the right environment: a demo key won't work with
  `--live` and vice versa.
- The message carries the broker's own code. `error.invalid.api.key` means the
  API key does not exist or is paused; the broker checks the key before the
  password and does not check a rejected key again for up to a minute, so wait
  before the next attempt. `error.invalid.details` means the key was accepted
  and the identifier or password is wrong. The SDK exposes the code as
  `exc.details["broker_error_code"]`.

### Exit 5 on a trade call: "the session has ended and could not be renewed on account X"
The cached session had ended on the broker side. For a request that changes
something (`execute-*`, `close`, `cancel`, `amend-*`) capctl logs in again and
sends the request once more, but only after the account that was active before
has been selected again and confirmed by the broker — a new session starts on
the default account. When that is not possible the call fails with
`AUTH_FAILED` and nothing is sent again. The rejected request did not reach the
order book (the broker answered 401), so it is safe to log in, check the active
account (`capctl session status`) and repeat the command.

### Exit 4: "Trading is disabled"
Set `CAP_ALLOW_TRADING=true` in `.env` — and list the markets you want in
`CAP_ALLOWED_EPICS` (e.g. `GOLD,BTCUSD`, or `ALL`).

### Exit 4: "Explicit confirmation required"
Add `--yes` to the command. This is deliberate friction for anything that
changes state.

### Exit 4: "Epic 'X' not in allowlist"
Add the EPIC to `CAP_ALLOWED_EPICS` in `.env`.

### Failed preview check: "Daily order limit reached (N/LIMIT today, resets at 00:00 UTC)"
This is the `daily_order_limit` check of a preview: the preview command itself
succeeds and shows the check as failed, and executing that preview exits 8
(`PREVIEW_CHECKS_FAILED`). The day's order counter is at `CAP_MAX_ORDERS_PER_DAY`.
An order that failed counts too, unless it was certainly refused, because it may have
landed. The count resets at 00:00 UTC. Unset, the limit is 20 on live and 200 on demo; `capctl doctor`
shows the value in effect, how many orders are used, and whether you set the
limit. Raising it on a live account raises your real-money exposure.
The count is kept per state file, not per environment, so demo orders also count
against the live limit (stricter, never looser); use a separate
`CAPCTL_STATE_FILE` per environment to keep them apart.

### Failed preview check: "Size X exceeds the limit of L set by CAP_MAX_POSITION_SIZE"
A preview check (executing the preview exits 8, `PREVIEW_CHECKS_FAILED`). The size is above your size ceiling (`CAP_MAX_WORKING_ORDER_SIZE` for working
orders). Unset, it is `1.0` on live and `100000` on demo. If the message adds
that the broker minimum for the EPIC is above the limit, the market cannot be
traded under that limit at all: foreign-exchange sizes are in currency units, so
the live default of `1.0` blocks them until you raise the setting. Raise the
limit only as far as your plan needs; on a live account that raises your
real-money exposure.

### Exit 4: "Open position limit reached (N/LIMIT)"
Raised when you execute a position (`RISK_LIMIT`). Close a position or raise `CAP_MAX_OPEN_POSITIONS` (live `3`, demo `10` when
unset).

### Failed preview check: "Size X is not a multiple of the broker increment ..."
The preview output has `suggested_size`, the nearest valid size. Use it, or pass
`--auto-normalize-size` to the preview command.

### Failed preview check: "Market X is not open for trading (status: ...)"
The `market_open` check of a position preview failed (executing it exits 8) because the market is
closed or suspended. Retry when it opens, or place a working order, which can be
placed while a market is closed.

### Exit 8: "Preview ... did not pass its checks and cannot be executed: ..."
Error code `PREVIEW_CHECKS_FAILED`. The preview was stored but one or more
checks failed; the message lists each failed check and why (SDK users also get
them as `exc.details["failed_checks"]`). Fix the cause and run a new `trade preview-*`.

### Exit 8: "Preview ... was created on account A, but the active account is B"
Error code `PREVIEW_ACCOUNT_MISMATCH`. Switch back to account A, or create a new
preview on the account you are using.

### "This request was made for account A, but the active account is now B"
Error code `PREVIEW_ACCOUNT_MISMATCH`. The account was switched while a request that
changes something (an order, close, cancel or amend, for example) was being
prepared, so the broker did not process it. This happens in programs that use the
SDK and do both at once. Switch back to account A and repeat the request; a preview
can still be executed.

### "The remembered account B could not be selected"
`capctl session switch` or `session login --account` chose account B earlier, and the
broker refuses it now (`error.invalid.accountId`, for example because the account was
closed). Every command that logs in stops, so that nothing runs on another account by
accident. Choose another account with `capctl session login --account ID` (SDK:
`app.session.login(account_id=...)`), or forget it with `capctl session logout`.

After an update from 0.8.0 or 0.8.1 this can also happen with a second Capital.com
login that never chose an account. The old version did not save whose account it was,
so each login first takes it over. The same two ways out apply, once per login and
environment.

### Exit 2: "deal_id must not be empty" / "epic must not contain a slash or backslash"
Error code `INVALID_REQUEST`. The EPIC or ID cannot be used in a request, and nothing was
sent for it. The message names the argument. Take the value from the `--json` output of
`market search`, `market nav-root`, `trade positions`, `trade orders` or `watchlist list`
(a table can cut long values), or the deal reference from the result of the trade command.
In a script, check that the variable is not empty.

### Exit 2: "Preview ... is a working-order preview. Execute it as a working order."
Error code `INVALID_REQUEST`. The preview was made with `trade preview-order`;
run `trade execute-order` with it. Nothing was sent and the preview is still
unused.

### Exit 2: "Preview ... is a position preview. Execute it as a position."
Error code `INVALID_REQUEST`. The preview was made with `trade preview-position`;
run `trade execute-position` with it. Nothing was sent and the preview is still
unused.

### Exit 2: "last_period must be at most 86400 seconds"
`--last` / `last_period` is limited to 24 hours. For older history use
`--from` and `--to` (ISO 8601, UTC). Activity windows are limited to 31 days per
call ("The activity history window is limited to 31 days per call"); transactions
return at most 100 rows, newest first, so narrow the window to reach older ones.

### Exit 8: "Preview ... expired"
Previews are valid for 120 seconds. Run the preview command again and
execute the fresh `preview_id`.

### Exit 8: "Preview ... was already executed" / "was already submitted and its outcome is unknown"
Two messages share this entry: `Preview <id> was already executed (deal
reference <ref>)` and `Preview <id> was already submitted and its outcome is
unknown`.

Since 0.7.0 a preview can be executed only once (`CAP_PREVIEW_REUSE=block`,
the default). Running `execute-position` or `execute-order` again with the same
`preview_id` is refused without sending an order. If the message gives a
deal reference, the broker accepted the request for processing (the
confirmation can still report a rejection); check `capctl trade positions` /
`capctl trade orders` (or the confirmation) for the outcome. If it says
the outcome is unknown, the request may have reached the broker (timeout,
network error or HTTP 5xx): check `trade positions` / `trade orders` before creating a new
preview. To trade again, run a new `trade preview-*`. Setting
`CAP_PREVIEW_REUSE=allow` restores the old repeatable behaviour; use it only if
you understand that each execute places another order.

### Exit 7 on execute: market closed / rejected
Stock and commodity markets have trading hours; try a 24/7 market like
`BTCUSD` to verify your setup, or retry during market hours. The
confirmation message from the broker (shown in the output) says why.

### `RATE_LIMITED` — HTTP 429: error.too-many.requests
The broker's own rate limit was reached. capctl reports it with the error code
`RATE_LIMITED` (exit 7; `RATE_LIMITED_LOCAL`, exit 6, is capctl's own limiter)
and never sends the request again by itself. The limits Capital.com documents:

- **Logins:** 1 per second and 20 per 5 minutes per API key, and 500 per
  5 minutes per IP address. Everything that uses the same API key — other
  scripts, other tools, other machines — shares this budget.
- **Order creation:** 1000 per hour, on live as well as demo. Amending a
  pending (working) order counts against the same limit.
- **Everything else:** 10 requests per second per endpoint.

An order or amend refused with HTTP 429 (or another 4xx) was not processed. With an
HTTP 5xx that is not certain, and the message says that the broker may have processed
the request. In both cases wait, then check
`capctl trade positions` / `capctl trade orders` before repeating it. On login,
wait a couple of minutes. Scripts that fire many capctl commands in a tight
loop should pause ~1 second between them. By default capctl caches the
short-lived session token (`CAP_PERSIST_SESSION=true`) so back-to-back
commands reuse one login instead of re-authenticating each time, which is the
main mitigation for this error; keep it enabled (set `CAP_PERSIST_SESSION=false`
only if you need in-process-only tokens).

### `WebSocket streaming is disabled` (`STREAMING_DISABLED`, exit 5)
Set `CAP_WS_ENABLED=true` in `.env`. Streaming also requires valid login
credentials. Before 0.8.0 this failure carried the code `SESSION_EXPIRED`.

### Streaming shows no ticks
Quiet markets tick rarely outside their trading hours. Try `BTCUSD`, which
trades around the clock.

### A stream reconnects or logs in again
The broker closes a streaming connection after 5 minutes without a message in
either direction; capctl sends a keep-alive ping every 60 seconds, so a quiet
market does not lose the connection. Only that ping (or a REST request) keeps
the session itself active — other WebSocket messages do not. When the session
behind a connection has ended (logout elsewhere, expiry) the broker closes with
code 1008, reason `session revoked`; capctl then starts a new session before it
reconnects and repeats the subscriptions. Other disconnects (for example 4500,
slow client, or 1006) reconnect with the current session. After 3 failed
attempts the stream ends with an upstream error.

At most 40 instruments can be subscribed per connection; prices and candles are
counted separately. Switching to an account of another type removes the
subscriptions of every open connection of the session; capctl repeats them for
its own connection after the switch.

### "State file is locked: ..."
State-file updates are serialised with a lock file next to the state file.
capctl waits up to 10 seconds for it; a lock older than 5 seconds is treated as
left behind and removed automatically. If you still see this message, remove the
lock file named in it, provided no other capctl process is running.

### "State file cannot be read: ..."
The state file exists, but your user may not read it, for example because
capctl once ran with `sudo`. It records which previews were executed and how
many orders were sent today, so capctl stops instead of starting from zero.
On macOS and Linux, make the folder yours again with
`sudo chown -R "$USER" ~/.config/capital-cli`. On Windows, check the file's
permissions and whether another program, such as a virus scanner, keeps it
open. Commands that only read also stop, because the cached login is in the
same file; with `CAP_PERSIST_SESSION=false` they do without it.

### Where is my state stored?
Trade previews, the daily order counter, and (by default) the cached
short-lived session token persist in `~/.config/capital-cli/state.json`
(mode `0600`, override with `CAPCTL_STATE_FILE`) so they survive between
commands. Expired previews are removed whenever a preview is saved, and executed
ones after 24 hours (or the preview lifetime, if that is longer). Deleting the file is safe (you'll just lose unexecuted previews
and have to log in again). Your API key/password are never written there; a saved
session carries a shortened, slow hash that tells whether it was made with the current API key
(see "Session token caching" in `SECURITY.md`).

## Still stuck?

Run the failing command with `--verbose` and open a GitHub issue including
the command, the output (it never contains your secrets), and your OS and
Python version.
