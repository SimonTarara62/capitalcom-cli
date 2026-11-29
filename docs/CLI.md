# `capctl`

capctl — unofficial command-line client for the Capital.com Open API (not affiliated with Capital.com).

**Usage**:

```console
$ capctl [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--json`: Emit raw JSON instead of tables.
* `--env-file <path>`: Path to a .env credentials file.
* `--demo`: Force the demo environment.
* `--live`: Force the live environment.
* `-a, --account <str>`: Account ID to use for this invocation.
* `-v, --verbose`: Enable debug logging.
* `--no-color`: Disable colored output (also honors NO_COLOR).
* `--plain`: Tab-delimited rows for piping (no boxes/colors).
* `--version`: Show version and exit.
* `--install-completion`: Install completion for the current shell.
* `--show-completion`: Show completion for the current shell, to copy it or customize the installation.
* `--help`: Show this message and exit.

Getting started:
  capctl doctor          # check env, credentials, and trading status
  capctl session login   # create a session and store auth tokens

**Commands**:

* `doctor`: Check env, credentials, and trading status...
* `session`: Session lifecycle: login, ping, logout.
* `market`: Market data: search, prices, sentiment.
* `account`: Accounts: list, preferences, history.
* `trade`: Trading: positions, orders, preview, execute.
* `watchlist`: Watchlists: list, create, add, remove.
* `stream`: Real-time streaming: prices, alerts,...

## `capctl doctor`

Check env, credentials, and trading status (no secrets in output).

Run this first to confirm capctl is wired up correctly before trading.

**Usage**:

```console
$ capctl doctor [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

## `capctl session`

Session lifecycle: login, ping, logout.

**Usage**:

```console
$ capctl session [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `status`: Show current session status (no network...
* `login`: Create (or verify) a session and store...
* `ping`: Keep the session alive.
* `logout`: End the session and clear tokens.
* `switch`: Switch the active account.
* `time`: Show the broker&#x27;s current server time (no...
* `details`: Show server-side session details (client...
* `encryption-key`: Fetch the API encryption key and timestamp...

### `capctl session status`

Show current session status (no network call).

**Usage**:

```console
$ capctl session status [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl session login`

Create (or verify) a session and store auth tokens.

**Usage**:

```console
$ capctl session login [OPTIONS]
```

**Options**:

* `--force`: Re-login even if a session is valid.
* `-a, --account <str>`: Account ID to switch to after login.
* `--help`: Show this message and exit.

### `capctl session ping`

Keep the session alive.

**Usage**:

```console
$ capctl session ping [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl session logout`

End the session and clear tokens.

**Usage**:

```console
$ capctl session logout [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl session switch`

Switch the active account.

**Usage**:

```console
$ capctl session switch [OPTIONS] {account_id}
```

**Arguments**:

* `account_id <str>`: Target account ID.  [required]

**Options**:

* `--help`: Show this message and exit.

### `capctl session time`

Show the broker&#x27;s current server time (no authentication required).

**Usage**:

```console
$ capctl session time [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl session details`

Show server-side session details (client id, account id, currency, timezone).

**Usage**:

```console
$ capctl session details [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl session encryption-key`

Fetch the API encryption key and timestamp (used for encrypted-password login).

**Usage**:

```console
$ capctl session encryption-key [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

## `capctl market`

Market data: search, prices, sentiment.

**Usage**:

```console
$ capctl market [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `search`: Search markets by term or EPICs.
* `get`: Get full market details and dealing rules.
* `nav-root`: Get the root market-navigation tree.
* `nav-node`: Get child nodes/markets under a navigation...
* `prices`: Get historical OHLC prices.
* `sentiment`: Get client sentiment (long vs short %) for...

### `capctl market search`

Search markets by term or EPICs.

**Usage**:

```console
$ capctl market search [OPTIONS] [term]
```

**Arguments**:

* `term <str>`: Search term, e.g. &#x27;Bitcoin&#x27;.

**Options**:

* `--epics <str>`: Comma-separated EPICs to filter.
* `--limit <int>`: Max results.  [default: 50]
* `--help`: Show this message and exit.

### `capctl market get`

Get full market details and dealing rules.

**Usage**:

```console
$ capctl market get [OPTIONS] {epic}
```

**Arguments**:

* `epic <str>`: Market EPIC.  [required]

**Options**:

* `--help`: Show this message and exit.

### `capctl market nav-root`

Get the root market-navigation tree.

**Usage**:

```console
$ capctl market nav-root [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl market nav-node`

Get child nodes/markets under a navigation node.

**Usage**:

```console
$ capctl market nav-node [OPTIONS] {node_id}
```

**Arguments**:

* `node_id <str>`: Navigation node ID.  [required]

**Options**:

* `--limit <int>`: Max child nodes/markets (&lt;=500).
* `--help`: Show this message and exit.

### `capctl market prices`

Get historical OHLC prices.

**Usage**:

```console
$ capctl market prices [OPTIONS] {epic}
```

**Arguments**:

* `epic <str>`: Market EPIC.  [required]

**Options**:

* `--resolution <str>`: MINUTE, MINUTE_5, MINUTE_15, MINUTE_30, HOUR, HOUR_4, DAY, WEEK.  [default: MINUTE_15]
* `--max <int>`: Max candles (&lt;=1000).  [default: 200]
* `--from <str>`: Start date ISO 8601.
* `--to <str>`: End date ISO 8601.
* `--help`: Show this message and exit.

### `capctl market sentiment`

Get client sentiment (long vs short %) for one or several markets.

**Usage**:

```console
$ capctl market sentiment [OPTIONS] {market_ids}
```

**Arguments**:

* `market_ids <str>`: Market ID, or comma-separated IDs for a batch (e.g. &#x27;GOLD,SILVER&#x27;).  [required]

**Options**:

* `--help`: Show this message and exit.

## `capctl account`

Accounts: list, preferences, history.

**Usage**:

```console
$ capctl account [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `list`: List all trading accounts.
* `prefs-get`: Get account preferences (hedging, leverage).
* `prefs-set`: Set account preferences: hedging mode...
* `history-activity`: Get account activity history.
* `history-transactions`: Get transaction history.
* `topup`: Top up the demo account balance (demo...

### `capctl account list`

List all trading accounts.

**Usage**:

```console
$ capctl account list [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl account prefs-get`

Get account preferences (hedging, leverage).

**Usage**:

```console
$ capctl account prefs-get [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl account prefs-set`

Set account preferences: hedging mode and/or per-asset-class leverage (risk-gated).

**Usage**:

```console
$ capctl account prefs-set [OPTIONS]
```

**Options**:

* `--hedging / --no-hedging`: Enable/disable hedging mode.
* `--leverage <list[str]>`: Per asset class, e.g. --leverage CRYPTOCURRENCIES=2 (repeatable). Asset classes: SHARES, CURRENCIES, INDICES, CRYPTOCURRENCIES, COMMODITIES.
* `-y, --yes`: Confirm this risk-gated change.
* `--help`: Show this message and exit.

### `capctl account history-activity`

Get account activity history.

**Usage**:

```console
$ capctl account history-activity [OPTIONS]
```

**Options**:

* `--last <int>`: Last N seconds (max 86400).  [default: 600]
* `--from <str>`: Start, ISO 8601 in UTC (a bare date means midnight).
* `--to <str>`: End, ISO 8601 in UTC (a bare date means midnight).
* `--detailed`: Include full activity details.
* `--deal-id <str>`: Filter to a single deal ID.
* `--help`: Show this message and exit.

### `capctl account history-transactions`

Get transaction history.

**Usage**:

```console
$ capctl account history-transactions [OPTIONS]
```

**Options**:

* `--last <int>`: Last N seconds (max 86400).  [default: 600]
* `--type <str>`: Transaction type filter.
* `--from <str>`: Start, ISO 8601 in UTC (a bare date means midnight).
* `--to <str>`: End, ISO 8601 in UTC (a bare date means midnight).
* `--help`: Show this message and exit.

### `capctl account topup`

Top up the demo account balance (demo environment only).

**Usage**:

```console
$ capctl account topup [OPTIONS] {amount}
```

**Arguments**:

* `amount <float>`: Amount to add to the demo balance.  [required]

**Options**:

* `-y, --yes`: Confirm the top-up.
* `--help`: Show this message and exit.

## `capctl trade`

Trading: positions, orders, preview, execute.

**Usage**:

```console
$ capctl trade [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `positions`: List open positions.
* `position`: Get a single position by deal ID.
* `orders`: List working orders.
* `confirm`: Get (or wait for) a deal confirmation.
* `preview-position`: Validate a position against risk policy...
* `preview-order`: Validate a working order and return a...
* `execute-position`: Execute a previewed position (SIDE EFFECT).
* `execute-order`: Execute a previewed working order (SIDE...
* `close`: Close an open position (SIDE EFFECT).
* `cancel`: Cancel a working order (SIDE EFFECT).
* `amend-position`: Amend the stop-loss / take-profit on an...
* `amend-order`: Amend a working order&#x27;s level, expiry, or...

### `capctl trade positions`

List open positions.

**Usage**:

```console
$ capctl trade positions [OPTIONS]
```

**Options**:

* `-n, --limit <int range>`: Show at most N positions.  [x&gt;=1]
* `--help`: Show this message and exit.

Examples:
  # List open positions as JSON and sum unrealised P&L with jq
  capctl --json trade positions | jq '[.positions[].position.upl] | add'

### `capctl trade position`

Get a single position by deal ID.

**Usage**:

```console
$ capctl trade position [OPTIONS] {deal_id}
```

**Arguments**:

* `deal_id <str>`: Position deal ID.  [required]

**Options**:

* `--help`: Show this message and exit.

### `capctl trade orders`

List working orders.

**Usage**:

```console
$ capctl trade orders [OPTIONS]
```

**Options**:

* `-n, --limit <int range>`: Show at most N orders.  [x&gt;=1]
* `--help`: Show this message and exit.

### `capctl trade confirm`

Get (or wait for) a deal confirmation.

**Usage**:

```console
$ capctl trade confirm [OPTIONS] {deal_reference}
```

**Arguments**:

* `deal_reference <str>`: Deal reference (e.g. o_...).  [required]

**Options**:

* `--wait`: Poll until ACCEPTED/REJECTED.
* `--timeout <float>`: Polling timeout in seconds.  [default: 15.0]
* `--help`: Show this message and exit.

### `capctl trade preview-position`

Validate a position against risk policy and return a preview_id (no trade).

**Usage**:

```console
$ capctl trade preview-position [OPTIONS] {epic} {direction} {size}
```

**Arguments**:

* `epic <str>`: Market EPIC.  [required]
* `direction <str>`: BUY or SELL.  [required]
* `size <float>`: Position size.  [required]

**Options**:

* `--stop-level <float>`
* `--stop-distance <float>`
* `--profit-level <float>`
* `--profit-distance <float>`
* `--guaranteed-stop`
* `--trailing-stop`
* `--auto-normalize-size`: Round size to the broker increment instead of failing.
* `--help`: Show this message and exit.

Examples:
  # 1) Preview, capturing the preview_id
  PV=$(capctl --json trade preview-position GOLD BUY 1 | jq -r .preview_id)
  # 2) Execute that preview (requires --yes)
  capctl --json trade execute-position "$PV" --yes

### `capctl trade preview-order`

Validate a working order and return a preview_id (no order created).

**Usage**:

```console
$ capctl trade preview-order [OPTIONS] {epic} {direction} {order_type} {level} {size}
```

**Arguments**:

* `epic <str>`: Market EPIC.  [required]
* `direction <str>`: BUY or SELL.  [required]
* `order_type <str>`: LIMIT or STOP.  [required]
* `level <float>`: Trigger level.  [required]
* `size <float>`: Order size.  [required]

**Options**:

* `--stop-level <float>`
* `--profit-level <float>`
* `--good-till <str>`: Expiry ISO 8601.
* `--auto-normalize-size`: Round size to the broker increment instead of failing.
* `--help`: Show this message and exit.

Examples:
  # 1) Preview a LIMIT working order, capturing the preview_id
  PV=$(capctl --json trade preview-order GOLD BUY LIMIT 1900 1 | jq -r .preview_id)
  # 2) Execute that preview (requires --yes)
  capctl --json trade execute-order "$PV" --yes

### `capctl trade execute-position`

Execute a previewed position (SIDE EFFECT).

**Usage**:

```console
$ capctl trade execute-position [OPTIONS] {preview_id}
```

**Arguments**:

* `preview_id <str>`: Preview ID from preview-position.  [required]

**Options**:

* `-y, --yes`: Confirm execution (creates a real trade).
* `--wait / --no-wait`: Wait for broker confirmation.  [default: wait]
* `--timeout <float>`: [default: 15.0]
* `--help`: Show this message and exit.

Examples:
  # Execute a previewed position; a TIMEOUT confirmation is ambiguous —
  # reconcile with 'trade positions' before retrying.
  capctl --json trade execute-position "$PREVIEW_ID" --yes

### `capctl trade execute-order`

Execute a previewed working order (SIDE EFFECT).

**Usage**:

```console
$ capctl trade execute-order [OPTIONS] {preview_id}
```

**Arguments**:

* `preview_id <str>`: Preview ID from preview-order.  [required]

**Options**:

* `-y, --yes`: Confirm execution (creates a real order).
* `--wait / --no-wait`: Wait for broker confirmation.  [default: wait]
* `--timeout <float>`: [default: 15.0]
* `--help`: Show this message and exit.

Examples:
  # Execute a previewed working order; reconcile via 'trade orders' on TIMEOUT.
  capctl --json trade execute-order "$PREVIEW_ID" --yes

### `capctl trade close`

Close an open position (SIDE EFFECT).

**Usage**:

```console
$ capctl trade close [OPTIONS] {deal_id}
```

**Arguments**:

* `deal_id <str>`: Position deal ID to close.  [required]

**Options**:

* `-y, --yes`: Confirm closing the position.
* `--wait / --no-wait`: Wait for broker confirmation.  [default: wait]
* `--timeout <float>`: [default: 15.0]
* `--help`: Show this message and exit.

Examples:
  # Close a position by deal ID (requires --yes)
  capctl --json trade close DIAAAAA... --yes

### `capctl trade cancel`

Cancel a working order (SIDE EFFECT).

**Usage**:

```console
$ capctl trade cancel [OPTIONS] {deal_id}
```

**Arguments**:

* `deal_id <str>`: Working order deal ID to cancel.  [required]

**Options**:

* `-y, --yes`: Confirm cancelling the order.
* `--wait / --no-wait`: Wait for broker confirmation.  [default: wait]
* `--timeout <float>`: [default: 15.0]
* `--help`: Show this message and exit.

### `capctl trade amend-position`

Amend the stop-loss / take-profit on an open position (SIDE EFFECT).

**Usage**:

```console
$ capctl trade amend-position [OPTIONS] {deal_id}
```

**Arguments**:

* `deal_id <str>`: Deal ID of the open position to amend.  [required]

**Options**:

* `--stop-level <float>`
* `--stop-distance <float>`
* `--profit-level <float>`
* `--profit-distance <float>`
* `--guaranteed-stop / --no-guaranteed-stop`: Toggle guaranteed stop.
* `--trailing-stop / --no-trailing-stop`: Toggle trailing stop.
* `--remove-stop`: Remove the stop.
* `--remove-profit`: Remove the take-profit.
* `-y, --yes`: Confirm the amendment.
* `--wait / --no-wait`: Wait for broker confirmation.  [default: wait]
* `--timeout <float>`: [default: 15.0]
* `--help`: Show this message and exit.

### `capctl trade amend-order`

Amend a working order&#x27;s level, expiry, or stops/limits (SIDE EFFECT).

**Usage**:

```console
$ capctl trade amend-order [OPTIONS] {deal_id}
```

**Arguments**:

* `deal_id <str>`: Deal ID of the working order to amend.  [required]

**Options**:

* `--level <float>`: New trigger level.
* `--good-till <str>`: New expiry ISO 8601.
* `--stop-level <float>`
* `--stop-distance <float>`
* `--profit-level <float>`
* `--profit-distance <float>`
* `--remove-stop`: Remove the stop.
* `--remove-profit`: Remove the take-profit.
* `-y, --yes`: Confirm the amendment.
* `--wait / --no-wait`: Wait for broker confirmation.  [default: wait]
* `--timeout <float>`: [default: 15.0]
* `--help`: Show this message and exit.

## `capctl watchlist`

Watchlists: list, create, add, remove.

**Usage**:

```console
$ capctl watchlist [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `list`: List all watchlists.
* `get`: Get a watchlist and its markets.
* `create`: Create a new watchlist.
* `add`: Add a market to a watchlist.
* `remove`: Remove a market from a watchlist.
* `delete`: Delete a watchlist.

### `capctl watchlist list`

List all watchlists.

**Usage**:

```console
$ capctl watchlist list [OPTIONS]
```

**Options**:

* `--help`: Show this message and exit.

### `capctl watchlist get`

Get a watchlist and its markets.

**Usage**:

```console
$ capctl watchlist get [OPTIONS] {watchlist_id}
```

**Arguments**:

* `watchlist_id <str>`: Watchlist ID.  [required]

**Options**:

* `--help`: Show this message and exit.

### `capctl watchlist create`

Create a new watchlist.

**Usage**:

```console
$ capctl watchlist create [OPTIONS] {name}
```

**Arguments**:

* `name <str>`: Watchlist name.  [required]

**Options**:

* `-y, --yes`: Confirm creation.
* `--help`: Show this message and exit.

### `capctl watchlist add`

Add a market to a watchlist.

**Usage**:

```console
$ capctl watchlist add [OPTIONS] {watchlist_id} {epic}
```

**Arguments**:

* `watchlist_id <str>`: Watchlist ID.  [required]
* `epic <str>`: Market EPIC to add.  [required]

**Options**:

* `-y, --yes`: Confirm.
* `--help`: Show this message and exit.

### `capctl watchlist remove`

Remove a market from a watchlist.

**Usage**:

```console
$ capctl watchlist remove [OPTIONS] {watchlist_id} {epic}
```

**Arguments**:

* `watchlist_id <str>`: Watchlist ID.  [required]
* `epic <str>`: Market EPIC to remove.  [required]

**Options**:

* `-y, --yes`: Confirm.
* `--help`: Show this message and exit.

### `capctl watchlist delete`

Delete a watchlist.

**Usage**:

```console
$ capctl watchlist delete [OPTIONS] {watchlist_id}
```

**Arguments**:

* `watchlist_id <str>`: Watchlist ID.  [required]

**Options**:

* `-y, --yes`: Confirm deletion.
* `--help`: Show this message and exit.

## `capctl stream`

Real-time streaming: prices, alerts, portfolio.

**Usage**:

```console
$ capctl stream [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `prices`: Stream live bid/offer prices.
* `alerts`: Trigger an alert when a market crosses a...
* `portfolio`: Stream live price snapshots for currently...
* `candles`: Stream live OHLC candlesticks.

### `capctl stream prices`

Stream live bid/offer prices.

With --json, emits NDJSON: one compact JSON object per tick to stdout as it
arrives (flushed per line), suitable for an agent/script watch-loop.

**Usage**:

```console
$ capctl stream prices [OPTIONS] {epics}
```

**Arguments**:

* `epics <str>`: Comma-separated EPICs (max 40).  [required]

**Options**:

* `--duration <float>`: Stream duration in seconds.  [default: 300.0]
* `--interval <float>`: Min seconds between recorded updates.  [default: 1.0]
* `--help`: Show this message and exit.

### `capctl stream alerts`

Trigger an alert when a market crosses a price level.

**Usage**:

```console
$ capctl stream alerts [OPTIONS] {epic} {level}
```

**Arguments**:

* `epic <str>`: Market EPIC to watch.  [required]
* `level <float>`: Trigger price level.  [required]

**Options**:

* `--direction <str>`: ABOVE or BELOW.  [default: ABOVE]
* `--duration <float>`: Max monitoring seconds.  [default: 300.0]
* `--auto-close / --keep-open`: Stop after first trigger.  [default: auto-close]
* `--help`: Show this message and exit.

### `capctl stream portfolio`

Stream live price snapshots for currently open positions.

With --json, emits NDJSON: one compact JSON object per snapshot to stdout as
it arrives (flushed per line).

**Usage**:

```console
$ capctl stream portfolio [OPTIONS]
```

**Options**:

* `--duration <float>`: Stream duration in seconds.  [default: 300.0]
* `--interval <float>`: Recording interval in seconds.  [default: 5.0]
* `--help`: Show this message and exit.

### `capctl stream candles`

Stream live OHLC candlesticks.

With --json, emits NDJSON: one compact JSON object per bar to stdout as it
arrives (flushed per line).

**Usage**:

```console
$ capctl stream candles [OPTIONS] {epics}
```

**Arguments**:

* `epics <str>`: Comma-separated EPICs (max 40).  [required]

**Options**:

* `--resolution <str>`: MINUTE, MINUTE_5, MINUTE_15, MINUTE_30, HOUR, HOUR_4, DAY, WEEK.  [default: MINUTE]
* `--type <str>`: classic or heikin-ashi.  [default: classic]
* `--duration <float>`: Stream duration in seconds.  [default: 300.0]
* `--interval <float>`: Min seconds between recorded bars (0 = every update).  [default: 0.0]
* `--help`: Show this message and exit.
