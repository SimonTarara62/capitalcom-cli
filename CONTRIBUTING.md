# Contributing

Thanks for considering a contribution!

New here? See [good first issues](docs/good-first-issues.md) for small, well-scoped
starter tasks, or browse issues labelled `good first issue` on GitHub.

## Development setup

```bash
git clone https://github.com/SimonTarara62/capitalcom-cli.git
cd capitalcom-cli
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Checks to run before a PR

```bash
pytest -q              # unit tests (offline, no credentials needed)
ruff check capital_cli tests   # lint
mypy capital_cli       # type-check the whole package
```

`make check` runs all three (lint + typecheck + test). If you changed a
command, `make docs` regenerates `docs/CLI.md`.

CI runs on every pull request. The `required checks` job passes only when all
of these pass: `test` (the checks above on Python 3.10, 3.11 and 3.12, on
Linux and Windows, plus a check that `docs/CLI.md` is up to date), `zizmor`
(a lint of the workflow files), `build` (the wheel and the sdist, built with
the pinned tools in `ci/`) and `wheel smoke` (the built wheel, installed and
started on Python 3.10 and 3.12). On pull
requests, `dependency review` fails when a change adds a dependency with a
known vulnerability of moderate severity or higher. Releasing is described in
[RELEASING.md](RELEASING.md); contributors do not need it.

There is also an opt-in end-to-end suite that hits the real demo API and
needs credentials in `.env`:

```bash
CAPCTL_E2E=1 pytest tests/e2e -m e2e -v
```

It opens and closes a minimum-size BTCUSD position on the **demo** account.
The end-to-end suite uses a private temporary state file (exported as
`CAPCTL_STATE_FILE`), never your own, so it cannot spend your daily order
budget. Trading tests are gated further by `CAPCTL_E2E_TRADING=I_UNDERSTAND`,
use minimum sizes, clean up in `finally`, and must never touch an order or
position they did not create.

## Project layout

- `capital_cli/core/` — low-level primitives: API client, session, rate limiter,
  risk engine, models, streaming, state. All safety rules live here (private).
- `capital_cli/services/` — presentation-free domain services (markets, accounts,
  watchlists, trading, streaming, confirmations) composing `core`.
- `capital_cli/sdk/` — the public facade (`CapitalComApp`,
  `CapitalComConfig`, `RiskPolicy`).
- `capital_cli/cli/` — Typer commands. Thin: parse → call a service → render; the
  `cli/` layer never calls the broker API directly.
- `tests/` — offline unit tests (mocked HTTP/WS); `tests/e2e/` — opt-in live suite.

## Conventions

- Commands always go through `run()` in `cli/runner.py` (exit-code mapping).
- Human output via `Output.record`/`Output.rows`; raw payloads via `Output.raw`.
  `--json` behavior is handled by `Output`, never inside commands.
- Anything that changes state takes `--yes`.
- Keep PRs focused; add tests for behavior you add or change.
