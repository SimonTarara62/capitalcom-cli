# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.8.3] - 2026-12-20

### Fixed
- **A redirect is an error, not a success.** An answer with a 3xx status, for example
  from a proxy or a sign-in page between you and the broker, was taken for a result:
  `watchlist delete` and `watchlist remove` reported "deleted" and "removed",
  `session ping` reported "ok", and other commands failed while reading the empty
  answer. Every request now fails with `UPSTREAM_ERROR` (exit code 7) and names the
  status and the host the redirect points to. For a request that changes something the
  message says that the broker may have processed it: check before repeating it. An
  order answered this way stays counted and its preview stays used.
- **The streaming connection no longer follows a redirect.** With recent versions of
  `websockets`, a redirect answered to the `stream` commands' connection was followed,
  also to another host, and the session tokens went along. The connection now fails with
  `UPSTREAM_ERROR` instead. Requests to the REST API never followed one.
- **A saved session is used only with the API key it was made with.** After a new API
  key for the same login, capctl went on with the saved session of the old key until it
  ended, up to 10 minutes after its last use. It now logs in again; the remembered
  account still applies. To tell, the state file holds a shortened, deliberately slow
  hash of the API key, and nothing made from the password (see "Session token caching"
  in `SECURITY.md`). A changed password alone, with the same key, still takes effect at
  the next login only. **Updating:** the first command after the update logs
  in once more, because a session saved by 0.8.2 does not say what made it. Version
  0.8.2 itself ignores the mark: while it shares a state file with a newer version, it
  still uses a session made with another key, and the newer one logs in again after each
  run of the older one that logs in or switches the account.
- **A character that cannot be written no longer ends a command.** The broker's
  answers are JSON, which can hold half of a surrogate pair; no encoding can write
  that. A command whose result held one stopped with a Python error in the middle of
  its output on stdout. `close`, `cancel` and `amend-*` did so after the request was
  sent, which hid it. The same happened with any character that the encoding of a pipe
  or terminal lacks, for example on a Windows pipe. Such a character is now written to
  stdout as its JSON escape (`\ud800`), in table, plain and JSON output; JSON output
  stays valid and loses nothing. Whatever could be written before is written as before
  (also a surrogate that Python's UTF-8 mode writes as a raw byte), and stderr, which
  never failed this way, is not changed.
- **An order sent around midnight UTC no longer resets the day's order count.** An
  order takes its day before it waits for the state file. When midnight UTC passed
  meanwhile and another capctl process had already counted orders of the new day,
  the late order replaced that count with a count of 1 for the day before, and the new
  day started again from zero: `CAP_MAX_ORDERS_PER_DAY` could be exceeded. Such an
  order now counts on the new day, and a limit check from just before midnight reads
  the new day's count. If that order is then certainly refused, it stays counted.
- **A damaged order count stops an order instead of counting as zero.** When the
  `order_counter` entry of the state file is no object, or belongs to the current or the
  next day and its count cannot be read (a hand-edited file, for example), a preview, an
  order and `capctl doctor` now end with an error that names the file. Some such entries
  used to end with a Python error; none is now read as "no orders today". A whole number
  written as `3.0` is read as 3.
- **A rate limit answered with an HTTP 5xx no longer reads like a refusal.** When the
  broker answers a request that changes something (an order, a close, a cancel, an
  amend, a watchlist or preferences change) with a 5xx status and the code
  `error.too-many.requests`, the `RATE_LIMITED` message now ends with the sentence that
  other changing requests carry on a 5xx: "The broker may have processed this request:
  check the current state before repeating it." The text of that sentence is unchanged. Such an order
  already kept its preview and its place in the day's order count; only the message did
  not say so. HTTP 429, or the code with another 4xx status, stays a refusal.

## [0.8.2] - 2026-12-19

Fixes for orders, accounts and identifiers, and a new release pipeline. Two entries
change what scripts and existing setups see, so read them before you update: "An error
after an order was sent no longer hides the order" (exit codes) and "Demo and live each
keep their own login and selected account" (updating).

Programs that depend on `capitalcom-cli` without pinning a version, such as the
unofficial [Capital.com MCP Server](https://github.com/SimonTarara62/capitalcom-mcp-server)
installed with pip or uvx, use 0.8.2 once they are installed or updated again. The
Claude Desktop bundle of that server installs from a lock file and gets 0.8.2 with the
server's next release.

### Changed
- **Releases are built with pinned tools, carry signed provenance, and can be
  verified.** Each GitHub Release holds the wheel, the source distribution,
  `SHA256SUMS` and a signed provenance bundle; "Verifying a release" in
  `SECURITY.md` shows how to check them. The maintainer's steps are in
  `RELEASING.md`. No change to the CLI or the SDK.

### Fixed
- **An error after an order was sent no longer hides the order.** When the
  confirmation could not be read (a rate limit, a lost session, an invalid answer),
  `execute-*`, `close`, `cancel` and `amend-*` failed as if nothing had been sent,
  and the deal reference was lost. They now return the result with the deal reference
  and the confirmation status `TIMEOUT`; `confirmation.error` holds the reason (#46).
  **Scripts:** these commands then exit with 0, no longer with 1, 5 or 7. Exit code 0
  means that the request was sent; read `confirmation.status` for what became of it.
  An answer without a deal reference has the status `TIMEOUT` as well.
- **An order is counted before it is sent.** An order that fails now counts towards
  `CAP_MAX_ORDERS_PER_DAY`, because it may have landed, unless it was certainly
  refused. With `CAP_PREVIEW_REUSE=allow`, an order that cannot be counted is no longer
  sent; before, it was sent and the command then failed.
- **A request without a clear answer says so.** After a timeout, a dropped connection
  or an HTTP 5xx, the error of a request that changes something says that the broker
  may have processed it. A dropped connection is now an `UPSTREAM_ERROR` (exit code 7)
  instead of an `INTERNAL_ERROR`. Interrupting such a request logs an error, with the
  deal reference if there is one.
- **Text from the broker no longer breaks the table output.** Square brackets in it
  were taken for formatting: the text disappeared, or the command ended with a
  traceback.
- **Demo and live each keep their own login and selected account.** The state file
  had room for one login. A single `--live` command replaced the demo login, the
  account selected for demo was forgotten, and the next demo order ran on the default
  account; the other way round as well.
- **A saved login is no longer used for another `CAP_IDENTIFIER`.** `capctl --env-file
  other.env …` could run on the login saved for someone else, orders included. A saved
  login now belongs to one environment and one `CAP_IDENTIFIER`.

  **Updating from 0.8.0 or 0.8.1:** the first command logs in again and takes over the
  account selected in the state file. Older versions did not save the selection, so
  select the account again after updating from one of them. From then on an older
  version that uses the same state file (for example an MCP server in another Python
  environment) keeps its own login: an account selected in one is not selected in the
  other. An older version you go back to continues with the account that was last
  selected in it, so select the account again.
- **Identifiers are checked and encoded before they go into a request path.** This
  concerns EPICs, deal IDs, deal references, watchlist IDs, market IDs and navigation
  node IDs. A value that is empty, is not text, is `.` or `..`, is longer than 1000
  characters, or contains a slash, a backslash, a percent sign, a line break or another
  invisible character is refused with `INVALID_REQUEST` (exit code 2) before anything is
  sent or counted. Other special characters are encoded, so pass an identifier as the
  broker gives it, not already encoded.
- **Windows: several `capctl` processes or threads can use the state file at
  the same time.** Windows refuses for a moment to create, replace or open a
  file that is in use or being deleted. Taking the lock or writing the file
  could then fail with "Permission denied". The operation is now tried again
  for up to half a second.
- **A state file that cannot be read is an error, no longer an empty file.**
  Taken for empty, it reset the daily order count, allowed a preview that was
  already executed to be claimed again, and was overwritten by the next write.
  Commands that need the state file now stop with "State file cannot be read".
  A missing file, or one that is not valid JSON, still counts as empty.
- **An order can no longer land on another account when the account is switched
  at the same moment.** This concerns programs that do both at once with the SDK;
  a single `capctl` command does not. A switch between the account check and the
  order moved the order to the new account without an error. Every request that
  changes something (orders, closes, cancels, amends, watchlists, preferences) now
  belongs to the account it was made for. If another account is active when it
  would be sent, it is refused with `PREVIEW_ACCOUNT_MISMATCH` (SDK:
  `AccountChangedError`, a `PreviewError`), the broker does not process it, and a
  preview can still be used. This is also the code when the account changed before
  a request could be sent again after a 401 (before: `AUTH_FAILED`). A switch first
  waits for such requests that are already on their way, and other requests wait
  for the switch. The result and the audit log name the account the request was
  sent on.
- **An account switch without a clear answer no longer leaves the wrong account on
  record.** After a timeout, a dropped connection or a server error the broker may
  have switched, while `capctl` went on with the old account, also in the next
  command. The next request now logs in again and selects the remembered account.
- **`session login --account ID` on a session that is still valid selects and
  remembers the account.** Before, it did nothing, and the next command ran on the
  account remembered earlier.
- **A remembered account that the broker refuses is named in the error,** with the
  ways out. Before, the next command went on with the broker's default account.

## [0.8.1] - 2026-12-13

Follows the Capital.com Open API documentation changes of November and
December 2026. No endpoint or field changed; limits and disconnect rules are
now stated precisely, and this release keeps to them.

### Fixed
- **Streams on a quiet market no longer lose the connection.** The broker
  closes a streaming connection after 5 minutes without messages and the
  keep-alive ping was sent at exactly 300 seconds. It now goes out every
  60 seconds.
- **A stream whose session ended reconnects.** When the broker closes with code
  1008 (reason `session revoked`) or answers with `error.invalid.session.token`,
  a new session is started before reconnecting and re-subscribing. Before, all
  three reconnect attempts reused the dead session. Other close codes (4500,
  1006) still reconnect with the current session.
- **A trade call with an ended session is retried once.** A 401 on a request
  that is not a GET (`execute-*`, `close`, `cancel`, `amend-*`, watchlist and
  preference changes) now logs in again and sends the request once more, as
  GET requests already did. A new session starts on the default account, so the
  account that was active before is selected again and read back from the
  broker first; if that cannot be done or confirmed, the call fails with
  `AUTH_FAILED` and nothing is sent again. A retried trade never lands on
  another account. `/session` itself (login, switch, logout) and 403 responses
  are not retried.
- **Requests no longer overtake a login.** A new session starts on the default
  account and is then switched to the pinned or selected one; a request sent in
  between went out on the default account. Requests now wait until the login
  has finished, and requests that fail together share one new session instead
  of logging in once each (logins are limited to 20 per 5 minutes per API key).
- **Lists longer than 50.** `market sentiment` and `market search --epics`
  (SDK: `MarketService.sentiment`, `MarketService.search(epics=...)`) send at
  most 50 items per request, the broker's limit, and merge the results.
- **Streams survive an account switch.** Switching to an account of another
  type removes the subscriptions of every streaming connection of the session.
  After a completed switch the price and candle subscriptions are sent again.

### Added
- **`RATE_LIMITED`.** HTTP 429 or `error.too-many.requests` from the broker
  raises `RateLimitedError` (a subclass of `UpstreamError`) with the new error
  code `RATE_LIMITED` and the broker's code in the message and in
  `details["broker_error_code"]`, instead of a generic `UPSTREAM_ERROR`. It is
  never retried automatically. The CLI exit code stays 7; `RATE_LIMITED_LOCAL`
  (exit 6) remains the local limiter.
- **Broker code in authentication failures.** A 401/403 keeps the broker's
  code: `Authentication failed: 401 (error.invalid.details)`, also in
  `details["broker_error_code"]`. For `error.invalid.api.key` the message adds
  that the key does not exist or is paused and that a rejected key is not
  checked again for up to a minute.
- `SessionManager.ensure_logged_in(force=True)` starts a new session even when
  the cached one looks valid locally; `SessionError` accepts `details`.

### Documentation
- Login limits (1 per second and 20 per 5 minutes per API key, shared by
  everything that uses the key; 500 per 5 minutes per IP address), the order
  creation limit (1000 per hour on live and demo, amends of pending orders
  included), 10 requests per second per endpoint, the 40 instruments per
  connection counted separately for prices and candles, and what keeps a
  session active (a ping or a REST request) are described in
  `docs/troubleshooting.md` and `docs/sdk.md`.

## [0.8.0] - 2026-11-29

### Changed
- **Risk-limit defaults now depend on `CAP_ENV`.** An unset limit takes the
  default of the environment; a value you set (environment variable or `.env`)
  always wins. Live is unchanged and stays strict; any `CAP_ENV` other than
  `demo` gets the live defaults.

  | Limit | live | demo |
  |-------|------|------|
  | `CAP_MAX_ORDERS_PER_DAY` | 20 | 200 |
  | `CAP_MAX_OPEN_POSITIONS` | 3 | 10 |
  | `CAP_MAX_POSITION_SIZE` | 1.0 | 100000 |
  | `CAP_MAX_WORKING_ORDER_SIZE` | 1.0 | 100000 |

  A blank limit variable (for example `CAP_MAX_ORDERS_PER_DAY=`) now means
  "unset", even when a `.env` file sets a value. If your demo setup relied on
  the old demo limits (20 orders a day, 3 positions, size 1.0), set them
  explicitly. `.env.example` no longer sets the four limits, so a copy follows
  the environment default.

  Upgrade note: a `.env` copied from the old example sets the four limits
  explicitly, so demo keeps 20 orders a day, 3 open positions and size 1.0 /
  1.0 until those lines are removed or commented out.
- **`amend-position` / `amend-order` keep what you do not mention.** The broker
  removes whatever a PUT leaves out, so amending only the stop used to drop the
  take-profit (and the reverse), and amending an order's level could drop its
  expiry. The position (or working order) is now read first and the stop,
  take-profit, level and good-till date you did not mention are carried over;
  what you pass always wins. Use `remove_stop` / `remove_profit` (SDK) or
  `--remove-stop` / `--remove-profit` (CLI) to remove one on purpose. The merged
  request is returned as `amend_request`. When the position or order cannot be
  read the amend is refused with `NOT_FOUND`; an amend with nothing to change is
  refused with `INVALID_REQUEST`. A trailing stop is carried over as
  `trailingStop` plus a `stopDistance` measured from the current closing-side
  price, which follows the API's documented request shape; this one case could
  not be exercised on the demo account at release time.
- **Previews that fail are stored and reported.** Every preview, passed or
  failed, is now stored. Executing a failed preview raises
  `PREVIEW_CHECKS_FAILED` (exit code 8) with a message that lists the failed
  checks, and `details["failed_checks"]` carries them as data; before, the
  preview was not found (`PREVIEW_NOT_FOUND`). `normalized_request` is now
  always filled (the request itself, with the effective size once known); after
  a failed size check it also keeps `requested_size`, as before.
- **Account history.** Calls with `from_date` / `to_date` no longer send
  `lastPeriod` as well, so windows reach back further than 24 hours.
  Activity history is paged: the broker serves one day per request, so a window
  is fetched in day-sized requests (newest first) and joined, up to 31 days.
  Dates are ISO 8601 and read as UTC (a bare date is midnight). `last_period`
  above 86400 seconds is refused locally with `INVALID_REQUEST` instead of
  reaching the broker.
- **Streaming disabled has its own code.** `CAP_WS_ENABLED=false` now raises
  `STREAMING_DISABLED` (it was `SESSION_EXPIRED`). The exit code is unchanged
  (5). `capctl stream portfolio` with streaming disabled now exits 5 even when
  there are no open positions: the disabled check comes first.
- **`capctl stream portfolio` output.** Each JSON snapshot now has `positions`
  (one row per position: price and P&L) and `total_pnl` besides `prices` and
  `timestamp`. `prices` holds the closing-side price (bid for a long, offer for
  a short) instead of the mid price, and a value is `null` until the first tick
  for that EPIC when the broker did not report one. The final summary's
  `positions` is the number of open positions.
- **Messages from the core and the services name the setting, not a CLI flag.**
  The daily limit message now reads `Daily order limit reached (N/LIMIT today,
  resets at 00:00 UTC). The limit is set by CAP_MAX_ORDERS_PER_DAY.`; a size
  over the limit reads `Size X exceeds the limit of L set by CAP_MAX_POSITION_SIZE.`
  (or `CAP_MAX_WORKING_ORDER_SIZE`) and, when the broker minimum is above the
  limit, adds that the EPIC cannot be traded under it; the increment message
  gives the nearest valid size without a flag; `ConfirmRequiredError` reads
  `Explicit confirmation required.`; the missing-credentials hint points at
  `CAP_ENV_FILE`. The CLI appends its own hints (`Pass --yes to proceed.`,
  `Re-run with --auto-normalize-size to use N.`).
- **A re-login re-applies the selected account.** After
  `switch_account()` (or `login(account_id=...)`) the choice is remembered in
  `SessionManager.selected_account_id` and re-applied after every re-login until
  logout. With `CAP_PERSIST_SESSION=true` (the default) it is stored with the
  session in the state file, so it also holds across commands. Precedence:
  explicit argument, then `CAP_DEFAULT_ACCOUNT_ID`, then the remembered
  selection. A switch that fails is not remembered. A pinned account
  (`CAP_DEFAULT_ACCOUNT_ID`, or the CLI's global `--account` option) is applied
  but not remembered: a later run without the pin returns to the remembered
  selection; when there is no remembered selection, the cached session stays on
  the pinned account until it expires (then the broker's default account
  applies) or until the account is switched.
- **Switching to the account that is already active is not an error.** The
  broker refuses it (`error.not-different.accountId`); the switch now returns
  `{}` and counts as done.
- **A preview executes only as its own kind.** Executing a working-order preview
  as a position, or a position preview as a working order, is refused with
  `INVALID_REQUEST` (exit code 2) before anything is sent; the preview stays
  unused.
- **`amend-order` refuses an expiry it cannot carry over.** A good-till-date
  order whose expiry the broker did not report in UTC is refused with
  `UPSTREAM_ERROR` unless the new expiry is passed explicitly.
- Expired previews are pruned from the state file whenever a preview is saved;
  previews that were executed are kept for 24 hours (or the preview lifetime, if
  that is longer), so a repeat is still refused.

### Added
- `Config.limit_sources` (`"set"` or `"default"` per limit),
  `Config.effective_limits` (value and source), the `LIMIT_FIELDS` and
  `ENV_LIMIT_DEFAULTS` constants in `capital_cli.core.config`, and
  `RiskPolicy.limit_sources`. `Config.model_dump()` carries an extra
  `limit_sources` key so a dump can be validated again for another environment
  without taking demo defaults to live.
- `capctl doctor` reports `max_position_size`, `max_working_order_size`,
  `max_open_positions` and `limit_sources` besides `max_orders_per_day`.
- Preview checks `exclusive_inputs` (a level cannot be combined with a distance
  or amount for the same stop or take-profit) and `market_open` (positions only:
  working orders can be placed while a market is closed). Check order:
  `trading_enabled`, `epic_allowed`, `exclusive_inputs`, `daily_order_limit`,
  `market_details`, `market_open`, `size`, then the size ceiling.
- `PreviewResult.account_id` and `PreviewResult.suggested_size` (the nearest
  valid size when only the increment failed); `suggested_size` is also in the
  CLI preview output. Error code `PREVIEW_ACCOUNT_MISMATCH` (exit code 8): a
  preview can be executed only on the account it was created on.
- Error code `STREAMING_DISABLED` (exit code 5).
- `remove_stop` / `remove_profit` on `amend_position` and `amend_order`,
  `--remove-stop` / `--remove-profit` on `capctl trade amend-position` and
  `amend-order`, and `amend_request` in the amend result.
- `StreamService.portfolio_snapshots(duration=..., interval=...)`: portfolio
  snapshots with price and P&L per open position (see `docs/sdk.md`).
- `SessionManager.selected_account_id`.

### Fixed
- The test suites no longer read or write your state file: the offline suite and
  the end-to-end suite use a private temporary one, so running them cannot spend
  your daily order budget.

### Notes
- `CAP_PING_INTERVAL_S` is reserved and has no effect: the session is kept alive
  by logging in again when it expires, and the stream sends its own keep-alive.
  The setting is still accepted.

## [0.7.0] - 2026-11-29

### Changed
- **Trade previews are now single-use by default.** Before 0.7.0 a `preview_id`
  could be executed repeatedly until it expired (120 s), and each call placed
  another order. Now the first `execute-position` / `execute-order` (CLI) or
  `execute_position` / `execute_working_order` (SDK) claims the preview before
  the order is sent. A repeat is refused with the new error code
  `PREVIEW_ALREADY_USED` (exit code 8) without sending an order, changing the daily
  order counter or writing to the audit log. Scripts that re-run `execute-*` with the same
  `preview_id` will now fail; create a new preview for each order. To restore
  the old behaviour set `CAP_PREVIEW_REUSE=allow`.
- The claim is released only when the broker answered with an HTTP 4xx (the
  order was definitely not accepted), or when the local rate limiter refused to
  send the request. After a timeout, network error or 5xx the preview stays
  used: reconcile with `trade positions` / `trade orders`, then create a new
  preview.

### Added
- `CAP_PREVIEW_REUSE` setting: `block` (default), `allow`, or `ask` (reserved
  for interactive hosts; treated as `block` here). The value is
  case-insensitive; anything else is a configuration error.
- `PreviewResult.executed_at` and `PreviewResult.deal_reference`.
- `preview_reuse` in `capctl doctor` and in `RiskPolicy`.
- Error code `PREVIEW_ALREADY_USED`.

### Fixed
- State-file updates from concurrent `capctl` processes are now serialised with
  a lock file, so parallel commands no longer overwrite each other's changes.

## [0.6.2] - 2026-06-15

### Added
- Richer PyPI metadata: search **keywords**, trove **classifiers** (audience,
  topic, supported Python versions), and `Documentation`/`Changelog`/`Source`
  project URLs. Improves discoverability on PyPI and Libraries.io. No API or
  behavior changes.

## [0.6.1] - 2026-06-15

### Changed
- Made the project's **unofficial** status explicit in the README title/tagline,
  the package description (PyPI summary), the GitHub repository "About", and the
  `capctl --help` text. Added `docs/awesome-submission.md` tracking curated-list
  targets and their requirements. No API or behavior changes.

## [0.6.0] - 2026-06-14

### Added
- SDK parity: `app.session.server_time()`, `app.session.details()`, and
  `app.session.encryption_key()` — the SDK now covers the full Open API surface
  (coverage matrix 164/164, no N/A). The CLI `session time`/`details`/
  `encryption-key` commands share these methods.

### Changed
- The SDK is now positioned as **stable within 0.x** (no breaking changes without
  a deprecation cycle); dropped the "experimental" label across the README,
  `docs/sdk.md`, and module docstrings.
- README and `docs/api-coverage.md` now describe **full** (not "main") Open API
  coverage, backed by the automated matrix; the coverage badge is relabeled
  **CLI + SDK coverage**.

## [0.5.1] - 2026-06-14

### Added
- Verified full Capital.com Open API coverage: a canonical endpoint registry
  (`tests/e2e/endpoints.py`) plus CLI and SDK positive/negative e2e tests for
  every endpoint, a generated coverage matrix in `docs/api-coverage.md`, and a
  README **API coverage** badge backed by `docs/coverage-badge.json`.

### Fixed
- `trade execute-order`: working-order previews now persist the `type`/`level`
  fields to the state file, so executing a previewed working order from a
  separate CLI invocation no longer crashes with an internal `'type'` error.

## [0.5.0] - 2026-06-14

### Fixed
- Broker request no longer drops stop/profit fields that equal `0.0` (#8).
- E2E trade lifecycle skips gracefully when the market is not tradeable (#9).

### Added
- **Experimental SDK / service layer.** Broker logic now lives in a
  presentation-free `capital_cli.services` layer (markets, accounts, watchlists,
  trading, streaming) with a public facade `capital_cli.sdk`
  (`CapitalComApp`, `CapitalComConfig`, `RiskPolicy`) so other tools (MCP
  servers, dashboards, automation) can import the tested broker engine directly
  instead of shelling out to the CLI. Import paths/models are intended-stable but
  experimental until 1.0 — see [docs/sdk.md](docs/sdk.md). CLI commands are now
  thin wrappers over these services; behavior is unchanged.
- Session tokens are cached (0600, env-scoped, ≤10 min) so back-to-back commands
  don't re-login and hit HTTP 429; opt out with `CAP_PERSIST_SESSION=false` (#10).
- `--limit/-n` on `trade positions` and `trade orders` (#2).
- Windows CI job (#7).

## [0.4.0] - 2026-06-13

### Added
- `AGENTS.md` (single source of truth for AI agents) and a `CLAUDE.md` import stub.
- Auto-generated `docs/CLI.md` command reference, gated in CI.
- `Makefile` task runner (`test`/`lint`/`fmt`/`typecheck`/`docs`/`e2e`/`check`).
- `--no-color` global flag; honors `NO_COLOR` / `CAPCTL_NO_COLOR` / `TERM=dumb`.
- `--plain` tab-delimited output mode for piping.
- Loud LIVE-account banner before mutating trade commands.
- Shell-completion docs, `docs/scripting.md`, and a PyPI trusted-publishing job.

### Changed
- Package version is now single-sourced from `capital_cli.__version__`.
- Clearer remediation hints on confirm-required, dry-run, and epic-not-allowed errors.

## [0.3.0] - 2026-06-13

### Changed (safety — behavior change)
- Trade preview no longer silently adjusts the requested size. A size below the
  broker minimum or above the broker maximum now **fails** the preview instead of
  being clamped to the boundary, and a size that isn't a multiple of the broker
  increment fails unless you pass the new `trade preview-position`/`preview-order`
  flag `--auto-normalize-size`. Execution always uses the exact requested size (or
  the explicitly opted-in rounded size).
- `account prefs-set` is now gated by a mutation guard (dry-run + explicit confirm)
  instead of the trade-execution guard, so changing leverage/hedging no longer
  requires `CAP_ALLOW_TRADING=true`.

### Added
- `--auto-normalize-size` opt-in flag on `trade preview-position` and `preview-order`.

### Changed
- HTTP client now sends a descriptive `User-Agent` and, on an auth-expiry (401/403)
  during a safe GET, re-logs in and retries once before failing.
- CI type-checks the whole `capital_cli` package.
- Docs: added an API coverage table, clarified the CLI-vs-SDK scope and short-lived
  session model, aligned install instructions, and expanded the security guidance.

## [0.2.0] - 2026-06-13

### Added
- `stream candles` — live OHLC candlestick streaming over WebSocket
  (`OHLCMarketData.subscribe`), with selectable resolution and classic or
  heikin-ashi bars.
- `account prefs-set --leverage ASSET=VALUE` — configure per-asset-class leverage.

### Changed
- WebSocket keep-alive now uses the documented application-level `ping` message,
  keeping streaming sessions alive for their full lifetime.

## [0.1.0] - 2026-06-13

### Added
- Initial release of `capctl`, a command-line client for the Capital.com Open API.
- Command groups: `session`, `market`, `account`, `trade`, `watchlist`, `stream`,
  covering the full Capital.com Open API surface — including server time, session
  details and encryption key, single and batch client sentiment, market
  navigation, OHLC prices, account preferences and history, position/order
  preview, execution, amendment, closing, and cancellation.
- Two-phase guarded trading (preview → execute) with an allowlist, size and
  daily-order limits, dry-run, and explicit confirmation.
- Human-readable Rich tables with a global `--json` mode for scripting, and
  distinct process exit codes per failure class.
- Real-time WebSocket streaming for prices, alerts, and portfolio snapshots.
- Persistent state for trade previews and the daily order counter.
- Documentation: getting-started, use cases, troubleshooting, contributing.

[Unreleased]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.8.3...HEAD
[0.8.3]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.8.2...v0.8.3
[0.8.2]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.6.2...v0.7.0
[0.6.2]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.6.1...v0.6.2
[0.4.0]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/SimonTarara62/capitalcom-cli/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/SimonTarara62/capitalcom-cli/releases/tag/v0.1.0
