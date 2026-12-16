# capctl — unofficial Capital.com CLI

An **unofficial**, fast, scriptable command-line client for the [Capital.com](https://capital.com) Open API, built with Typer and Rich. Independent project — not affiliated with or endorsed by Capital.com.

Browse markets, manage accounts and watchlists, preview and execute trades behind multiple safety guardrails, and stream real-time prices — from your terminal, in human-readable tables or raw JSON for automation.

[![CI](https://github.com/SimonTarara62/capitalcom-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/SimonTarara62/capitalcom-cli/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/capitalcom-cli.svg)](https://pypi.org/project/capitalcom-cli/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Release](https://img.shields.io/github/v/release/SimonTarara62/capitalcom-cli?sort=semver)](https://github.com/SimonTarara62/capitalcom-cli/releases)
[![CLI + SDK coverage](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/SimonTarara62/capitalcom-cli/main/docs/coverage-badge.json)](docs/api-coverage.md)

> **Related:** [Capital.com MCP Server](https://github.com/SimonTarara62/capitalcom-mcp-server)
> — the same broker engine exposed as a Model Context Protocol (MCP) server for
> LLM clients (Claude, Cursor, ChatGPT, …).

```text
$ capctl market search "gold"
Markets
┏━━━━━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━┓
┃ epic   ┃ instrumentName ┃ bid     ┃ offer   ┃ marketStatus ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━┩
│ GOLD   │ Gold           │ 2331.05 │ 2331.35 │ TRADEABLE    │
└────────┴────────────────┴─────────┴─────────┴──────────────┘
```

> **New to this?** The [getting-started guide](docs/getting-started.md) walks you from zero (no account, no API key) to your first practice trade on a demo account. Hit a problem? See [troubleshooting](docs/troubleshooting.md).

> **Risk disclaimer:** This is an unofficial tool, not affiliated with or endorsed by Capital.com, and nothing here is financial advice. CFD trading carries a high risk of losing money. The CLI defaults to the **demo** environment and disables trading until you explicitly opt in — keep it that way until you know exactly what you're doing. Use at your own risk.

## Why capctl?

The Capital.com web platform is built for clicking; `capctl` is built for **repeating, scripting, and automating**. Anything you do through it can be put in a shell script, a cron job, or a pipeline — with machine-readable JSON output and exit codes you can branch on. And unlike ad-hoc API scripts, every action goes through the same safety layer: demo by default, trading off by default, an explicit market allowlist, size and daily-order limits, and a two-phase preview→execute flow that makes "oops, wrong size" structurally hard.

**Who gets value from it:**

- **Traders who live in the terminal** — check positions, P&L, and orders in seconds without opening a browser; set a price alert and keep working.
- **People learning to trade** — practice the full lifecycle (research → preview → execute → manage → close) on a demo account with virtual money, with guardrails on from the start. The [getting-started guide](docs/getting-started.md) assumes zero experience.
- **Developers building on the Capital.com API** — `--json` output mirrors the real API responses, so `capctl` doubles as an interactive API explorer while you build your own integration; the risk-engine pattern (allowlist, limits, preview/confirm) is reusable as a reference.
- **Data and automation folks** — pull historical OHLC candles into CSV/pandas, log portfolio snapshots from cron, monitor markets from scripts, wire alerts into anything that can run a shell command.

See [practical use cases](docs/use-cases.md) for worked, copy-pasteable scenarios.

**Scope:** `capctl` is first and foremost a command-line application, but the same
tested broker engine is also embeddable as a Python SDK — see
[Use as a library](#use-as-a-library) and [docs/sdk.md](docs/sdk.md).
The `capital_cli.core.*` internals remain private and may change between releases.
The CLI itself is short-lived: each command runs as its own process. By default
(`CAP_PERSIST_SESSION=true`) the short-lived session tokens are cached so
back-to-back commands reuse one login instead of re-authenticating each time
(which can trip Capital.com's login-rate limit and return HTTP 429); `capctl
session login` is mainly a connectivity/account check.

## Features

- **Six command groups** covering the **full** Capital.com Open API surface — `session`, `market`, `account`, `trade`, `watchlist`, `stream` — verified by an automated [coverage matrix](docs/api-coverage.md)
- **Safety-first trading** — trading is off by default; enabling it requires an explicit EPIC allowlist, every execution goes through a two-phase *preview → execute* flow with risk checks, and mutating commands require `--yes`
- **`--json` everywhere** — every command can emit raw JSON for piping into `jq`, scripts, or CI jobs
- **Distinct exit codes per failure class** — scripts can branch on *why* a command failed (auth vs. risk-block vs. upstream error)
- **Real-time streaming** — live price tables, price-level alerts, and portfolio snapshots over WebSocket
- **Demo and live environments** — defaults to demo; live requires explicit opt-in
- **Built-in rate limiting** — client-side token buckets keep to 10 req/s and 1 login/s; the broker's own limits (20 logins per 5 minutes per API key, 1000 order creations per hour) are reported as `RATE_LIMITED` when reached
- **Session-token caching** — back-to-back commands reuse one login instead of re-authenticating (avoids HTTP 429); on by default, opt out with `CAP_PERSIST_SESSION=false`
- **Embeddable SDK** — the same broker engine ships as an async Python library with a stable 0.x surface; see [Use as a library](#use-as-a-library)

## Installation

Requires Python 3.10+.

**One-line install (recommended)** — isolated, global `capctl` command:

```bash
pipx install capitalcom-cli
```

Using [uv](https://docs.astral.sh/uv/) instead of pipx:

```bash
uv tool install capitalcom-cli
```

With [Homebrew](https://brew.sh/) (macOS/Linux):

```bash
brew install SimonTarara62/tap/capctl
```

Plain pip (into the active environment):

```bash
pip install capitalcom-cli
```

To check that a downloaded release was built by this repository's release
workflow, see [Verifying a release](SECURITY.md#verifying-a-release).

To get the latest unreleased code instead of the last published release, replace
the package name `capitalcom-cli` with
`git+https://github.com/SimonTarara62/capitalcom-cli.git` in any command above.

**From a clone (for development):**

```bash
git clone https://github.com/SimonTarara62/capitalcom-cli.git
cd capitalcom-cli
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

Verify and enable shell completion (bash/zsh/fish, provided by Typer):

```bash
capctl --version
capctl --install-completion
```

### Shell completion

capctl ships completion for bash, zsh, and fish (via Typer):

```bash
capctl --install-completion        # install for your current shell
capctl --show-completion           # print the script (to inspect or source manually)
```

Restart your shell (or `source` your rc file) after installing.

## Configuration

Generate an API key in the Capital.com platform under **Settings → API integrations**, then:

```bash
cp .env.example .env
# edit .env and fill in CAP_API_KEY, CAP_IDENTIFIER, CAP_API_PASSWORD
```

Credentials are resolved in this order:

1. `--env-file PATH` flag
2. `$CAP_ENV_FILE` environment variable
3. `./.env` in the current directory
4. `~/.config/capital-cli/.env`

Main settings and their defaults:

| Variable | Default | Purpose |
|----------|---------|---------|
| `CAP_ENV` | `demo` | `demo` or `live` |
| `CAP_API_KEY` | — | API key (required) |
| `CAP_IDENTIFIER` | — | Login email (required) |
| `CAP_API_PASSWORD` | — | API-key custom password (required) |
| `CAP_API_KEY_CMD` | (none) | Command whose stdout supplies `CAP_API_KEY` (see below) |
| `CAP_IDENTIFIER_CMD` | (none) | Command whose stdout supplies `CAP_IDENTIFIER` |
| `CAP_API_PASSWORD_CMD` | (none) | Command whose stdout supplies `CAP_API_PASSWORD` |
| `CAP_ALLOW_TRADING` | `false` | Master switch for all trade execution |
| `CAP_ALLOWED_EPICS` | (empty) | Comma-separated allowlist, or `ALL` |
| `CAP_MAX_POSITION_SIZE` | live `1.0` · demo `100000` | Per-trade size ceiling |
| `CAP_MAX_WORKING_ORDER_SIZE` | live `1.0` · demo `100000` | Per-order size ceiling |
| `CAP_MAX_OPEN_POSITIONS` | live `3` · demo `10` | Open-position cap |
| `CAP_MAX_ORDERS_PER_DAY` | live `20` · demo `200` | Daily order counter |
| `CAP_REQUIRE_EXPLICIT_CONFIRM` | `true` | Mutations need `--yes` |
| `CAP_DRY_RUN` | `false` | Block all executions regardless of other flags |
| `CAP_PREVIEW_REUSE` | `block` | `block`: a preview can be executed once · `allow`: repeatable until it expires · `ask`: reserved for interactive hosts, same as `block` |
| `CAP_DEFAULT_ACCOUNT_ID` | (none) | Account selected after login |
| `CAP_PERSIST_SESSION` | `true` | Cache short-lived session tokens in the state file so back-to-back commands reuse one login (avoids HTTP 429); set `false` to keep tokens in-process only |
| `CAP_HTTP_TIMEOUT_S` | `15` | HTTP timeout |
| `CAP_LOG_LEVEL` | `WARNING` | `DEBUG` … `CRITICAL` |
| `CAP_WS_ENABLED` | `false` | Required for `capctl stream …` |
| `CAP_AUDIT_LOG` | (none) | File path; appends one JSONL line per executed mutation (no secrets) |

Advanced/internal settings (rarely changed; safe defaults):

| Variable | Default | Purpose |
|----------|---------|---------|
| `CAP_PREVIEW_CACHE_TTL_S` | `120` | How long a `preview_id` stays valid before expiry |
| `CAP_PING_INTERVAL_S` | `480` | Reserved, no effect (the session is kept alive by logging in again when it expires; the stream sends its own keep-alive). Still accepted |

The four limit settings default by environment: an unset limit takes the value
for `CAP_ENV` (both defaults are in the table; any `CAP_ENV` other than `demo`
gets the live values), and a value you set always wins. A blank value
(`CAP_MAX_ORDERS_PER_DAY=`) counts as unset, even if a `.env` file sets one.
`capctl doctor` shows the effective value of each limit and whether it was set
by you or is the default.

#### Limits and how to change them

| Limit | Setting | What a user sees when it is hit |
|-------|---------|---------------------------------|
| Orders per day | `CAP_MAX_ORDERS_PER_DAY` | Failed preview check `daily_order_limit`: `Daily order limit reached (N/LIMIT today, resets at 00:00 UTC). The limit is set by CAP_MAX_ORDERS_PER_DAY.` |
| Open positions | `CAP_MAX_OPEN_POSITIONS` | `Open position limit reached (N/LIMIT). Close a position or raise CAP_MAX_OPEN_POSITIONS.` (`RISK_LIMIT`, exit 4) |
| Position size | `CAP_MAX_POSITION_SIZE` | Failed preview check `max_position_size`: `Size X exceeds the limit of L set by CAP_MAX_POSITION_SIZE.` |
| Working-order size | `CAP_MAX_WORKING_ORDER_SIZE` | Failed preview check `max_working_order_size`: the same message naming `CAP_MAX_WORKING_ORDER_SIZE` |

A failed preview check does not stop the preview command; executing that preview
exits 8 with `PREVIEW_CHECKS_FAILED`. The open-position limit is checked when you
execute and exits 4.

The daily count resets at 00:00 UTC. Sizes are in the market's own units, so a
foreign-exchange size is in currency units: the live default of `1.0` blocks
FX trading until you raise it (the message then adds that the broker minimum is
above the limit). To change a limit, set the variable in `.env` or the
environment, then check it with `capctl doctor`.

**Raising a limit on a live account raises your real-money exposure.** Keep the
live limits as low as your plan needs, and prove a higher value on the demo
account first.

### Credential-exec helpers (`CAP_*_CMD`)

To keep secrets out of plaintext files, source each credential from a command at
runtime — the AWS `credential_process` / git-credential-helper pattern. Set
`CAP_API_KEY_CMD`, `CAP_IDENTIFIER_CMD`, and/or `CAP_API_PASSWORD_CMD` to a
command line; its trimmed stdout becomes the corresponding secret.

```bash
export CAP_API_PASSWORD_CMD="op read op://Private/capital/api-password"
export CAP_API_KEY_CMD="pass capital/api-key"
```

Precedence (highest first): an explicit `CAP_<FIELD>` env var, then the
`CAP_<FIELD>_CMD` output, then the value in your `.env` file. Commands run with
`shell=False`, a 10-second timeout, and a non-zero exit / timeout / empty output
raises a clear configuration error (exit 3). The resolved secret is never logged
and the command's stdout/stderr is never echoed in error messages. This is
at-rest hygiene; see [SECURITY.md](SECURITY.md) for the threat model.

Trade previews and the daily order counter persist between commands in
`~/.config/capital-cli/state.json` (override with `CAPCTL_STATE_FILE`). Expired
previews are removed from the file whenever a preview is saved; previews that
were executed are kept for 24 hours so a repeat is still refused. The test
suites use a private temporary state file and never touch yours.

## Global flags

These go **before** the command group:

| Flag | Purpose |
|------|---------|
| `--json` | Emit raw JSON instead of tables |
| `--plain` | Tab-delimited rows for piping (no boxes/colors) |
| `--no-color` | Disable colored output (also honors `NO_COLOR`) |
| `--demo` / `--live` | Force environment for this invocation |
| `--env-file PATH` | Use a specific credentials file |
| `--account ID`, `-a` | Use a specific account |
| `--verbose`, `-v` | Debug logging (incl. per-command timing) |
| `--version` | Print version and exit |

## Command reference

### Session

```bash
capctl session status            # local session state (no network call)
capctl session details           # server-side session info (client/account ids, timezone)
capctl session time              # broker server time (no auth)
capctl session encryption-key    # API encryption key for encrypted-password login
capctl session login [--force] [--account ID]
capctl session ping              # keep the session alive
capctl session switch ACCOUNT_ID
capctl session logout
```

Note: commands that need authentication log in automatically; an explicit `login` is rarely required.

### Market data

```bash
capctl market search "bitcoin" [--limit 20]
capctl market search --epics GOLD,SILVER
capctl market get GOLD                          # details + dealing rules
capctl market nav-root                          # top-level categories
capctl market nav-node NODE_ID                  # drill into a category
capctl market prices GOLD --resolution HOUR --max 48
capctl market sentiment GOLD                    # client long/short %
capctl market sentiment GOLD,SILVER,BTCUSD      # batch sentiment for several markets
capctl market nav-node NODE_ID --limit 50       # cap the number of children returned
```

Price resolutions: `MINUTE`, `MINUTE_5`, `MINUTE_15`, `MINUTE_30`, `HOUR`, `HOUR_4`, `DAY`, `WEEK`.

### Account

```bash
capctl account list
capctl account prefs-get
capctl account prefs-set --hedging --yes        # risk-gated
capctl account prefs-set --leverage CRYPTOCURRENCIES=2 --leverage CURRENCIES=20 --yes
capctl account history-activity --last 3600
capctl account history-activity --from 2026-11-20 --to 2026-11-27   # windows up to 31 days
capctl account history-transactions --last 86400 [--type DEPOSIT]
capctl account topup 1000 --yes                 # demo environment only
```

History limits: `--last` is at most 86400 seconds (24 hours); a larger value is
refused locally (`INVALID_REQUEST`), so use `--from` / `--to` for older rows.
Dates are ISO 8601 and read as UTC (a bare date means midnight); with dates,
`--last` is ignored; for activity a missing `--to` is now (and a missing `--from` is a day before `--to`), for transactions a missing bound is simply not sent. Activity is served one day per
request, so a window is fetched in day-sized requests and joined (at most 31
days per call). Transactions are sent in a single request and the broker returns
at most 100 rows, newest first: narrow the window to reach older ones.

### Trading

Read-only:

```bash
capctl trade positions [--limit 10]              # -n/--limit caps rows shown
capctl trade position DEAL_ID
capctl trade orders [--limit 10]                 # -n/--limit caps rows shown
capctl trade confirm DEAL_REFERENCE [--wait --timeout 30]
```

Two-phase execution — preview first (validates against the risk policy and broker dealing rules, **creates nothing**), then execute with the returned `preview_id`:

```bash
capctl trade preview-position GOLD BUY 0.5 --stop-distance 10 --profit-distance 20
# → returns preview_id, risk-check table, estimated entry

capctl trade execute-position <preview_id> --yes
```

Working orders follow the same shape:

```bash
capctl trade preview-order GOLD BUY LIMIT 2300 0.5 --good-till 2026-07-01T00:00:00
capctl trade execute-order <preview_id> --yes
```

Closing and cancelling:

```bash
capctl trade close DEAL_ID --yes
capctl trade cancel DEAL_ID --yes
```

Amending an open position or a pending order (stops, limits, level, expiry):

```bash
capctl trade amend-position DEAL_ID --stop-level 2300 --profit-level 2450 --yes
capctl trade amend-order DEAL_ID --level 2310 --good-till 2026-08-01T00:00:00 --yes
capctl trade amend-position DEAL_ID --remove-profit --yes
```

The broker removes whatever an amend leaves out, so capctl first reads the
position (or order) and carries over the stop, take-profit, level and expiry you
did not mention: amending only the stop keeps the take-profit. What you pass
always wins; `--remove-stop` / `--remove-profit` remove that side on purpose and
cannot be combined with a new value for it. The request that was sent is
returned as `amend_request`. If the position or order cannot be read the amend is
refused with `NOT_FOUND`, and an amend with nothing to change with
`INVALID_REQUEST`. A trailing stop is carried over as a distance from the
current closing-side price, following the API's documented request shape; that
case could not be exercised on the demo account when 0.8.0 was released.

Every preview is stored, whether its checks passed or not, and the output lists
each check. The checks run in this order: `trading_enabled`, `epic_allowed`,
`exclusive_inputs` (a level cannot be combined with a distance or amount for the
same stop or take-profit), `daily_order_limit`, `market_details`, `market_open`
(positions only: a working order can be placed while the market is closed),
`size` (the broker's minimum, maximum and increment; `suggested_size` holds the
nearest valid size when only the increment failed), then the size ceiling
(`max_position_size` / `max_working_order_size`). Executing a preview that did
not pass fails with `PREVIEW_CHECKS_FAILED` and names the failed checks. A
preview is bound to the account it was created on: executing it after switching
account fails with `PREVIEW_ACCOUNT_MISMATCH`.

Previews expire after 120 seconds. A preview is single-use by default: executing the same `preview_id` again fails with `PREVIEW_ALREADY_USED` (set `CAP_PREVIEW_REUSE=allow` to change this). Execution commands wait for broker confirmation by default (`--no-wait` to skip; `--timeout` to tune).

### Watchlists

```bash
capctl watchlist list
capctl watchlist get WATCHLIST_ID
capctl watchlist create "Metals" --yes
capctl watchlist add WATCHLIST_ID GOLD --yes
capctl watchlist remove WATCHLIST_ID GOLD --yes
capctl watchlist delete WATCHLIST_ID --yes
```

### Streaming (requires `CAP_WS_ENABLED=true`)

```bash
capctl stream prices GOLD,SILVER,EURUSD --duration 120     # live updating table
capctl stream candles GOLD,BTCUSD --resolution MINUTE_5         # live OHLC candlesticks
capctl stream candles BTCUSD --resolution HOUR --type heikin-ashi
capctl stream alerts GOLD 2400 --direction ABOVE           # beep when crossed
capctl stream portfolio --duration 300 --interval 5        # snapshots for open positions
```

`stream portfolio` prints one snapshot at once, then at most one per `--interval` seconds as ticks arrive. Each snapshot re-reads your open positions, so P&L is the broker's figure. In `--json` each snapshot has `positions` (one row per position with `current_price` and `pnl`), `total_pnl`, `prices` (EPIC to the closing-side price: bid for a long, offer for a short; `null` before a price is known) and `timestamp`. With `CAP_WS_ENABLED=false` every stream command fails with `STREAMING_DISABLED` (exit 5).

Streams stop after `--duration` seconds or Ctrl-C. Capital.com allows at most 40 instruments per connection, counted separately for prices and for candles. A keep-alive ping goes out every 60 seconds, and a stream whose session ended on the broker side logs in again before it reconnects.

## Use cases

Quick recipes below; for fuller worked scenarios (paper-trading practice, data analysis, cron monitoring, safe automation, API exploration) see [docs/use-cases.md](docs/use-cases.md).

**Morning check — one screen of context:**

```bash
capctl account list && capctl trade positions && capctl trade orders
```

**Scripting with `--json` and `jq` — extract the GOLD bid:**

```bash
capctl --json market search --epics GOLD | jq -r '.markets[0].bid'
```

**Export 200 daily candles to a CSV:**

```bash
capctl --json market prices GOLD --resolution DAY --max 200 \
  | jq -r '.prices[] | [.snapshotTime, .openPrice.bid, .highPrice.bid, .lowPrice.bid, .closePrice.bid] | @csv' \
  > gold_daily.csv
```

**Safe trade in the demo environment, end to end:**

```bash
# .env: CAP_ENV=demo, CAP_ALLOW_TRADING=true, CAP_ALLOWED_EPICS=GOLD
PREVIEW=$(capctl --json trade preview-position GOLD BUY 0.5 --stop-distance 15 | jq -r .preview_id)
capctl trade execute-position "$PREVIEW" --yes
capctl trade positions
```

**Branch on failure class in a script:**

```bash
RESULT=$(capctl --json trade execute-position "$PREVIEW" --yes)
case $? in
  0) printf '%s\n' "$RESULT" | jq -r .confirmation.status ;;  # ACCEPTED, REJECTED or TIMEOUT (unknown)
  4) echo "blocked by safety policy (trading disabled / confirm / risk limit)" ;;
  5) echo "auth problem — check credentials" ;;
  7) echo "broker error — check positions and orders before you send it again" ;;
esac
```

**Watch for a breakout while you work:**

```bash
capctl stream alerts BTCUSD 75000 --direction ABOVE --duration 3600
```

**Cron-driven snapshot (JSON logs, no tables):**

```bash
*/15 * * * * capctl --json trade positions >> ~/logs/positions.jsonl 2>&1
```

## Use as a library

Beyond the CLI, the same broker engine — risk policy, two-phase preview→execute,
rate limiting, WebSocket streaming — is available as an embeddable async SDK.
**CLI** = terminal, scripts, CI; **SDK** = embed the tested engine in your own
Python (MCP servers, dashboards, n8n nodes).

```python
from capital_cli.sdk import CapitalComApp, CapitalComConfig, RiskPolicy
```

```python
import asyncio
from capital_cli.sdk import CapitalComApp

async def main():
    async with CapitalComApp() as app:
        gold = await app.markets.get("GOLD")
        print(gold["snapshot"]["bid"])

asyncio.run(main())
```

**Stability:** the documented SDK surface — `CapitalComApp`, `CapitalComConfig`,
`RiskPolicy`, the service classes, and the `capital_cli.core.models` pydantic
models — is **stable**: no breaking changes within the 0.x series without a
deprecation cycle; breaking changes are reserved for a future 1.0. The
`capital_cli.core.*` internals remain private. See [docs/sdk.md](docs/sdk.md) for
read-only, preview→execute, streaming, and risk-policy examples.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Unexpected internal error |
| 2 | Invalid input (bad parameter or failed validation) |
| 3 | Configuration error (missing/invalid credentials) |
| 4 | Safety policy block (trading disabled, dry-run, confirm required, EPIC not allowed, risk limit) |
| 5 | Authentication/session failure, or streaming disabled (`STREAMING_DISABLED`) |
| 6 | Local rate limit exceeded |
| 7 | Broker / upstream API error, including the broker's rate limit (`RATE_LIMITED`, HTTP 429) |
| 8 | Preview not found, expired, already used, failed checks, or created on another account |
| 130 | Interrupted (Ctrl-C) |

## Safety model

Trade execution must pass **all** of these gates, in order:

1. `CAP_ALLOW_TRADING=true` — master switch (default off)
2. `CAP_DRY_RUN=false` — dry-run blocks everything
3. `--yes` on the command (when `CAP_REQUIRE_EXPLICIT_CONFIRM=true`)
4. A valid, unexpired preview whose risk checks all passed:
   - EPIC is in `CAP_ALLOWED_EPICS`
   - the market is open (positions only)
   - size within `CAP_MAX_POSITION_SIZE`, normalized to the broker's min/max/increment dealing rules
   - daily order counter under `CAP_MAX_ORDERS_PER_DAY`
5. The preview has not been executed before (`CAP_PREVIEW_REUSE=block`, the default) and was created on the active account

There is no way to skip the preview step for positions and working orders — `execute-*` commands only accept a `preview_id`.

**Live trading:** keep `CAP_ENV=demo` until your workflow is proven. Switching to live requires editing `.env` (or passing `--live`) *and* having trading enabled — the defaults protect you twice.

## Architecture

```
capital_cli/
├── core/        # Capital.com services: config, HTTP client, session,
│                # rate limiter, risk engine, models, errors, WebSocket
└── cli/         # presentation: Typer apps per command group,
                 # Rich/JSON output, async runner with exit-code mapping
```

The `cli/` layer never talks to the API directly — every command parses arguments, calls a `core` service, and renders the result. All risk validation lives in `core/risk.py`, so safety rules cannot be bypassed by output or argument handling.

## Development

```bash
pip install -e ".[dev]"
pytest -q              # full test suite
ruff check capital_cli tests   # lint
mypy capital_cli       # type-check the whole package (matches CI)
```

An opt-in end-to-end suite runs against the real demo API (credentials required):

```bash
CAPCTL_E2E=1 pytest tests/e2e -m e2e -v
```

Tests mock the HTTP and WebSocket layers — no network or credentials needed.

Or use the task runner: `make check` (lint + typecheck + test), `make docs`, `make e2e`.

## Documentation

- [Full CLI reference](docs/CLI.md) — every command and option (auto-generated)
- [Using capctl as a Python SDK](docs/sdk.md) — stable async SDK, import paths, examples, versioning
- [Scripting & automation](docs/scripting.md) — CI credentials, exit codes, jq recipes
- [Getting started from zero](docs/getting-started.md) — account, API key, install, first trade
- [Practical use cases](docs/use-cases.md) — what people actually do with capctl, with copy-pasteable scenarios
- [Troubleshooting](docs/troubleshooting.md) — common errors and exit codes
- [Contributing](CONTRIBUTING.md) — dev setup and conventions

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

Licensed under the Apache License, Version 2.0. You may obtain a copy at
<http://www.apache.org/licenses/LICENSE-2.0>. Unless required by applicable law
or agreed to in writing, software distributed under the License is distributed
on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND.
