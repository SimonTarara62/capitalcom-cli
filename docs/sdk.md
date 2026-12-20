# Using capctl as a Python SDK

> **Stable surface (pre-1.0).** The documented import paths
> (`capital_cli.sdk.{CapitalComApp, CapitalComConfig, RiskPolicy}`), the service
> classes, and the pydantic models in `capital_cli.core.models` are **stable**:
> no breaking changes within the 0.x series without a deprecation cycle. The
> `capital_cli.core.*` internals remain private. Breaking changes are reserved
> for a future 1.0.

`capctl` is first and foremost a CLI, but the same tested broker engine — the
risk policy, the two-phase preview→execute flow, the rate limiter, the
WebSocket streaming — is available as an embeddable async Python SDK. Use the
CLI for the terminal, scripts, and CI; use the SDK to embed the engine in your
own Python (MCP servers, dashboards, n8n nodes, bots).

## Import paths

```python
from capital_cli.sdk import CapitalComApp, CapitalComConfig, RiskPolicy
```

- `CapitalComApp` — the async facade. Wire it up with `async with`, then reach
  the domain services through its attributes.
- `CapitalComConfig` — the public settings type; `CapitalComConfig.from_env()`
  reads credentials and safety settings from the environment / `.env` /
  `CAP_*_CMD` helpers exactly as the CLI does.
- `RiskPolicy` — a read-only snapshot of the risk limits in effect.

`CapitalComApp()` exposes these service attributes:

| Attribute | Service |
|-----------|---------|
| `app.markets` | market search, details, prices, sentiment, navigation |
| `app.accounts` | accounts, preferences, history, demo top-up |
| `app.watchlists` | list/get/create/add/remove/delete watchlists |
| `app.trading` | positions, orders, previews, guarded execution |
| `app.stream` | async iterators over the WebSocket stream |
| `app.session` | the session manager (login is handled for you) |
| `app.config` | the `CapitalComConfig` in effect |
| `app.risk_policy` | the `RiskPolicy` snapshot |

## Read-only example

`async with CapitalComApp() as app:` logs in (reusing a cached session when
available) and closes the shared HTTP client on exit. None of the methods below
have side effects.

```python
import asyncio

from capital_cli.sdk import CapitalComApp


async def main() -> None:
    async with CapitalComApp() as app:
        accounts = await app.accounts.list()
        print("active account:", accounts.get("active_account_id"))

        gold = await app.markets.get("GOLD")
        print("GOLD:", gold.get("snapshot", {}).get("bid"))

        positions = await app.trading.list_positions(limit=10)
        print("open positions:", len(positions.get("positions", [])))


asyncio.run(main())
```

Read methods return parsed JSON (`dict`) mirroring the Capital.com API
responses — the same payloads the CLI renders with `--json`.

### Account history

`app.accounts.history_activity(...)` and `history_transactions(...)` take
`last_period` (seconds, at most 86400; a larger value raises `INVALID_REQUEST`
locally) or `from_date` / `to_date` (ISO 8601, read as UTC; a bare date is
midnight, a trailing `Z` or an offset is converted). With dates, `last_period`
is ignored. For activity, a missing `to_date` is now and a missing `from_date`
is one day before `to_date`; the broker serves one day per request, so the SDK
fetches the window in consecutive day-sized requests (newest first, at most 31
days, otherwise `INVALID_REQUEST`) and concatenates `activities`. A window where
`from_date` is after `to_date` is refused. Transactions go out in one request;
the broker returns at most 100 rows, newest first, so narrow the window to reach
older rows.

### Selected account

`app.session.switch_account(account_id)` (or `login(account_id=...)`) records the
choice in `app.session.selected_account_id`, and it is re-applied after every
re-login (and, with `CAP_PERSIST_SESSION=true`, across processes) until
`logout()`. The choice belongs to one environment and one Capital.com login
(`CAP_IDENTIFIER`): demo and live each keep their own, and a new API key does not
change it. Precedence: an explicit argument, then `CAP_DEFAULT_ACCOUNT_ID`, then
the remembered selection. A switch that fails is not remembered.

Only an explicit choice is remembered. A pinned account (`CAP_DEFAULT_ACCOUNT_ID`;
the CLI's global `--account` option sets it for one invocation) is applied but
not remembered: `selected_account_id` stays what it was, in memory and in the
state file. A later run without the pin returns to the remembered selection.
When there is no remembered selection, the cached session stays on the pinned
account until it expires (then the broker's default account applies) or until
the account is switched. `capctl session
login --account ID` and `capctl session switch ID` are explicit choices.
Switching to the account that is already active is not an error: the broker
refuses it with `error.not-different.accountId`, and the switch returns `{}`
and counts as done.

### Sessions, re-login and errors

- **A session that ended on the broker side.** A `GET` that is answered with 401
  or 403 logs in again and is sent once more. Since 0.8.1 a request that changes
  something (`POST`, `PUT`, `DELETE`, so every trade call) does the same on a
  401, under one condition: a new session starts on the default account, so the
  account that was active before is selected again and read back from the broker
  first. If that cannot be done or confirmed, the call raises `SessionError`
  with code `AUTH_FAILED` and the request is not sent again — a retried trade
  never lands on another account. `/session` itself (login, switch, logout) is
  never retried. If the account was switched meanwhile, the call raises
  `AccountChangedError` (code `PREVIEW_ACCOUNT_MISMATCH`) instead.
- **Concurrent requests.** While a login or an account switch is in flight, other
  requests wait, so nothing is sent on a session that is not on its account yet.
  A switch first waits until requests that change something and are already on
  their way have been answered. Requests that fail together share one new session
  instead of logging in once each.
- **A switch without a clear answer.** When a switch fails with a timeout, a
  dropped connection or a server error, or is cancelled, the broker may have
  switched. The session is then not used any more: the next service call logs in
  again and selects the pinned or remembered account. To repeat the switch, call
  `app.session.ensure_logged_in()` first.
- **Login failures** keep the broker's code: the message ends with it, and
  `exc.details["broker_error_code"]` holds it (`error.invalid.api.key`: the key
  does not exist or is paused, and a rejected key is not checked again for up to
  a minute; `error.invalid.details`: wrong identifier or password).
- **The broker's rate limit** (HTTP 429 or `error.too-many.requests`) raises
  `RateLimitedError` — a subclass of `UpstreamError` with code `RATE_LIMITED`
  and the broker code in the message and in `exc.details["broker_error_code"]`.
  It is never retried automatically, and it keeps this code when it happens
  during a re-login. With a 4xx status the broker refused the request. With a 5xx
  status that is not certain: the message of a request that changes something then
  says that the broker may have processed it. `RATE_LIMITED_LOCAL` remains the code of the local limiter. Broker limits: logins 1 per second and 20 per 5 minutes per
  API key (shared by everything that uses the key) and 500 per 5 minutes per IP
  address; order creation 1000 per hour on live and demo, amends of pending
  orders included; otherwise 10 requests per second per endpoint.
- **Identifiers that go into a request path** (EPICs, deal IDs, deal references,
  watchlist, market and navigation node IDs) must be text, as the broker gives them.
  One that is empty, is `.` or `..`, is longer than 1000 characters, or contains a
  slash, a backslash, a percent sign or an invisible character raises
  `CapitalCLIError` with code `INVALID_REQUEST`; the message names the argument.
  Nothing is sent for it and no order is counted. Other special characters are
  encoded, so do not encode an identifier yourself. Identifiers in lists of
  several, filters and request bodies are not checked this way.
- **Lists longer than 50.** `app.markets.sentiment(market_ids)` and
  `app.markets.search(epics=...)` send at most 50 items per request (the broker's
  limit) and merge the results in order.
- `app.session.ensure_logged_in(force=True)` starts a new session even when the
  cached one still looks valid locally.

## Preview → execute (places a real demo order)

Trade execution goes through the same two-phase flow and the same safety gates
as the CLI. You must first build a `PreviewPositionRequest`, preview it, check
that every risk check passed, and only then execute the returned `preview_id`.

> **This places a real order.** Even in the demo environment it hits the live
> broker. Trading also requires `CAP_ALLOW_TRADING=true`, the target EPIC in
> `CAP_ALLOWED_EPICS`, a size within your limits, and (by default)
> `confirm=True`. Keep `CAP_ENV=demo` until your workflow is proven.

```python
import asyncio

from capital_cli.core.models import Direction, PreviewPositionRequest
from capital_cli.sdk import CapitalComApp


async def main() -> None:
    async with CapitalComApp() as app:
        if not app.risk_policy.allow_trading:
            print("trading disabled — set CAP_ALLOW_TRADING=true to proceed")
            return

        req = PreviewPositionRequest(
            epic="GOLD",
            direction=Direction.BUY,
            size=0.5,
            stop_distance=15,
        )
        preview = await app.trading.preview_position(req)

        if not preview.all_checks_passed:
            for check in preview.checks:
                print(check.check, "->", "ok" if check.passed else check.message)
            return

        result = await app.trading.execute_position(
            preview.preview_id,
            confirm=True,
        )
        print("deal reference:", result.get("dealReference"))
        print("confirmation:", result.get("confirmation"))


asyncio.run(main())
```

Every preview, passed or not, is stored and returned. Its checks run in this
order: `trading_enabled`, `epic_allowed`, `exclusive_inputs` (a level cannot be
combined with a distance or amount for the same stop or take-profit),
`daily_order_limit`, `market_details`, `market_open` (positions only; working
orders can be placed on a closed market), `size` (broker minimum, maximum and
increment), then the size ceiling (`max_position_size` or
`max_working_order_size`). A check that stops the run is the last one listed.
`normalized_request` is always filled, with the effective size once known (a
failed size check also keeps `requested_size`). `suggested_size` is the nearest
valid size when only the increment failed, and `account_id` is the account the
preview was created on.

Executing a preview that did not pass raises `PreviewError` with code
`PREVIEW_CHECKS_FAILED`; its message lists the failed checks and
`details["failed_checks"]` holds them as `{"check", "message"}` dicts.
Executing on another account than the preview's raises `PreviewError` with code
`PREVIEW_ACCOUNT_MISMATCH`.

Every request that changes something belongs to the account that was active when
you made it; an execute belongs to its preview's account. If your program switches
account before the request is sent, it is refused with the same code
(`AccountChangedError`, a `PreviewError`). The broker did not process it, and a
preview can be executed after switching back.

Both checks use the account this process believes is active: a process that shares
a cached session with another process that switches account cannot see that switch,
so re-check the account (for example with `app.session.details()`) before
executing.

Expired previews are pruned from the state file whenever a preview is saved;
executed ones are kept for 24 hours (or the preview lifetime, if that is longer).

Working orders follow the same shape with `PreviewWorkingOrderRequest` →
`app.trading.preview_working_order(...)` → `app.trading.execute_working_order(preview_id, confirm=True)`.

A preview is single-use by default. Calling `execute_position` or
`execute_working_order` a second time with the same `preview_id` raises
`PreviewError` with code `PREVIEW_ALREADY_USED`, without sending an order.
After an execute, the engine's stored copy of the preview (in the state file /
internal cache) carries `executed_at` (UTC time of the claim) and
`deal_reference` (the `dealReference` the broker returned for the order; `None`
until then). The `PreviewResult` object you received from `preview_position()` /
`preview_working_order()` is not updated. Set `CAP_PREVIEW_REUSE=allow` to
restore the old repeatable behaviour.

## Amending positions and orders

`app.trading.amend_position(deal_id, body={...}, confirm=True)` and
`amend_order(...)` read the current position (or working order) first, then send
a complete request, because the broker removes whatever an amend leaves out. The
stop, take-profit, level and good-till date that `body` does not mention are
carried over; what `body` contains wins. Pass `remove_stop=True` or
`remove_profit=True` to remove that side on purpose (not together with a new
value for it). The request that was sent is returned as `amend_request`.

- A position or order that cannot be read raises `CapitalCLIError` with code
  `NOT_FOUND`; an amend with nothing to change raises `INVALID_REQUEST`.
- A trailing stop that is not being changed is re-sent as `trailingStop` plus a
  `stopDistance` equal to its *current* distance from the closing-side price,
  which can be tighter than the trail originally configured. When the current
  price is not available, and always on working orders, it becomes a fixed stop
  at its current level. This path follows the API's documented request shape
  but is not yet verified against the broker.
- A good-till-date working order whose expiry the broker did not report in UTC
  is refused with `UPSTREAM_ERROR` before anything is sent, unless `body` gives
  `goodTillDate`.

In long-lived async hosts, note that state-file updates are synchronous and take a
short lock: under contention from another process a call can block briefly (up
to the 10 s lock timeout in the worst case).

A `{"status": "TIMEOUT"}` confirmation is **ambiguous** — the order may have
landed. There is no broker idempotency key, so never blindly re-run
`execute_position` on a TIMEOUT; reconcile via `app.trading.list_positions()` /
`app.trading.list_orders()` first.

Once the broker took a request (`execute_*`, `close_position`, `cancel_order`,
`amend_*`), the call returns a result and does not raise. If the confirmation or the
broker's answer cannot be read, or the answer has no deal reference, the confirmation's
status is `TIMEOUT` as well, with the reason in `confirmation["error"]` (`code`,
`message`).

Only cancelling the task still ends the call without a result. If the answer had
arrived, an error in the log says that the request was sent and names the deal
reference, and the audit log (`CAP_AUDIT_LOG`) has it too. If not, the error in the log
says that the broker may have processed the request.

When no complete answer arrives, or the broker answers with an HTTP 5xx, the call raises
`UpstreamError`, and the message says that the broker may have processed the request.

## Streaming

`app.stream.prices(...)` is an async generator that yields typed `PriceTick`
models until `duration` seconds elapse, then closes the WebSocket. Streaming
requires `CAP_WS_ENABLED=true`; without it every stream method raises
`SessionError` with code `STREAMING_DISABLED` (before 0.8.0 the code was
`SESSION_EXPIRED`).

```python
import asyncio

from capital_cli.sdk import CapitalComApp


async def main() -> None:
    async with CapitalComApp() as app:
        async for tick in app.stream.prices(["BTCUSD"], duration=10):
            print(tick.epic, tick.bid, tick.offer)


asyncio.run(main())
```

Other stream iterators: `app.stream.candles(epics, resolutions, ...)` (yields
`OHLCBar`), `app.stream.alerts(epic, level, direction=..., ...)` (yields
`StreamAlert`), and `app.stream.portfolio(epics, ...)` (yields `PriceTick`).

`app.stream.portfolio_snapshots(duration=300.0, interval=5.0)` yields
`PortfolioSnapshot` models with price and P&L per open position:

```python
async for snap in app.stream.portfolio_snapshots(duration=60, interval=5):
    print(snap.timestamp, snap.total_pnl)
    for row in snap.positions:
        print(row["epic"], row["direction"], row["current_price"], row["pnl"])
```

- `snap.positions` is a list of rows with `deal_id`, `epic`, `direction`, `size`,
  `open_level`, `current_price`, `pnl` and `currency`; `snap.total_pnl` is the sum
  of the known `pnl` values and `snap.timestamp` is UTC ISO 8601.
- `current_price` is the closing-side price (bid for a long, offer for a short),
  from the latest tick, else from the position's market data, else `None`. `pnl`
  is the broker's own figure (`upl`), or `None` when it is not reported.
- The first snapshot is yielded at once; later ones at most once per `interval`
  seconds, as ticks arrive. Each snapshot re-reads the open positions, so an
  error from that read ends the stream, and positions opened or closed meanwhile
  appear or disappear.
- It ends at once, yielding nothing, when there are no open positions, and
  subscribes to at most 40 EPICs.

Connection rules (all stream methods):

- A keep-alive ping is sent every 60 seconds; the broker closes a connection
  after 5 minutes without messages. Only this ping or a REST request keeps the
  session active; other WebSocket messages do not.
- On a disconnect the stream reconnects and repeats its subscriptions, up to 3
  times. If the broker says the session ended — close code 1008, reason
  `session revoked`, or a message with `error.invalid.session.token` — a new
  session is started first. Other close codes (4500, 1006) reuse the current
  one.
- The limit of 40 instruments per connection is counted separately for prices
  and for candles.
- Switching to an account of another type removes the subscriptions of every
  connection of the session, while the connections stay open. After each
  completed `switch_account` the SDK repeats the price and candle subscriptions
  of its connection, so a stream that outlives a switch keeps running.

## Risk policy

`app.risk_policy` is a frozen snapshot of the limits the engine is enforcing —
useful for guarding your own code before you attempt a trade:

```python
policy = app.risk_policy

policy.allow_trading             # bool — master switch (CAP_ALLOW_TRADING)
policy.allowed_epics             # list[str] — EPIC allowlist (CAP_ALLOWED_EPICS)
policy.max_position_size         # float — per-trade size ceiling
policy.max_working_order_size    # float — per-order size ceiling
policy.max_open_positions        # int — open-position cap
policy.max_orders_per_day        # int — daily order counter ceiling
policy.require_explicit_confirm  # bool — mutations need confirm=True
policy.dry_run                   # bool — blocks all executions when true
policy.preview_reuse             # str — "block" (default), "allow" or "ask" (CAP_PREVIEW_REUSE)
policy.limit_sources             # dict — "set" or "default" per limit, keyed max_position_size, ...
```

The four limits default by environment when unset: live `1.0` / `1.0` size, `3`
open positions, `20` orders a day; demo `100000` / `100000`, `10`, `200`. Any
`cap_env` other than `demo` gets the live values, and a value you set always
wins (a blank value counts as unset). `policy.limit_sources` says which limits
you set. On the config, `app.config.limit_sources` and `app.config.effective_limits`
(`{name: {"value", "source"}}`) give the same view, `LIMIT_FIELDS` and
`ENV_LIMIT_DEFAULTS` in `capital_cli.core.config` list the limits and their
defaults, and `app.config.model_dump()` carries a `limit_sources` key so a dump
can be validated again for another environment without taking demo defaults to
live. To copy a config or move it to another environment, use
`app.config.model_copy(update={...})`, or `model_dump()` followed by
`model_validate()`; a config rebuilt from raw attribute values (or built with
`model_construct`) treats every limit as explicitly set. Raising a limit on a
live account raises your real-money exposure.

The snapshot is read-only; it reflects the config, not live counters. The
authoritative checks still run inside the engine on every preview/execute, so a
trade can be blocked even if your pre-check passed (e.g. the daily counter or
open-position limit is reached).

## Structured models

Consumers can rely on the pydantic models in `capital_cli.core.models`. The most
relevant ones:

- `PreviewPositionRequest`, `PreviewWorkingOrderRequest` — inputs to the preview
  methods.
- `PreviewResult` — returned by the preview methods (`preview_id`, `checks`,
  `all_checks_passed`, `estimated_entry`, `normalized_request`, `suggested_size`,
  `account_id`, `executed_at`, `deal_reference`, `is_expired()`).
- `RiskCheck` — a single named check (`check`, `passed`, `message`).
- `Direction`, `WorkingOrderType`, `PriceResolution` — enums for request fields.
- `PriceTick`, `OHLCBar`, `StreamAlert`, `PortfolioSnapshot` — yielded by the streaming iterators.

The read methods (`app.markets.*`, `app.accounts.*`, `app.watchlists.*`,
`app.trading.list_*`) return parsed JSON `dict`s rather than models, matching the
raw API responses.

## Limitations

- **One `CapitalComApp` per process.** The underlying services use
  process-global singletons (config, HTTP client, session manager, risk engine,
  rate limiter, state store), so constructing a second `CapitalComApp` with a
  different config in the same process is not supported yet.
- **A custom `CapitalComConfig` is installed process-wide.** Passing
  `CapitalComApp(config=...)` makes that config the global the services and risk
  engine read, and rebuilds the dependent singletons against it. It is not
  scoped to that one instance.
- **One running event loop at a time.** Calling `asyncio.run()` several times in a
  row is fine; using the app from several threads with a loop each is not.
- `__aexit__` closes the shared HTTP client but deliberately does **not** log
  out, so the cached session can be reused across back-to-back runs.

## Versioning

The documented SDK surface (`capital_cli.sdk.{CapitalComApp, CapitalComConfig,
RiskPolicy}`, the service classes, and the `capital_cli.core.models` models) is
**stable within 0.x** — no breaking changes without a deprecation cycle. From 1.0:
- Breaking changes to the SDK/service layer only in **major** versions.
- CLI UX may evolve in minors independently of the SDK contract.
- The `capital_cli.core.*` internals remain private (no compatibility promise);
  depend on `capital_cli.sdk` and `capital_cli.services` instead.
