import pytest
import typer

from capital_cli.cli.output import Output
from capital_cli.cli.runner import EXIT_CODES, run
from capital_cli.core.errors import ErrorCode, SessionError, TradingDisabledError


def test_run_returns_coroutine_result():
    out = Output(json_mode=True)

    async def _do():
        return {"ok": 1}

    assert run(out, _do) == {"ok": 1}


def test_run_maps_capital_error_to_exit_code():
    out = Output(json_mode=True)

    async def _do():
        raise TradingDisabledError()

    with pytest.raises(typer.Exit) as exc:
        run(out, _do)
    assert exc.value.exit_code == EXIT_CODES[ErrorCode.TRADING_DISABLED]


def test_run_maps_session_error():
    out = Output(json_mode=True)

    async def _do():
        raise SessionError("nope", code=ErrorCode.AUTH_FAILED)

    with pytest.raises(typer.Exit) as exc:
        run(out, _do)
    assert exc.value.exit_code == EXIT_CODES[ErrorCode.AUTH_FAILED]


def test_run_maps_unknown_exception_to_one():
    out = Output(json_mode=True)

    async def _do():
        raise RuntimeError("kaboom")

    with pytest.raises(typer.Exit) as exc:
        run(out, _do)
    assert exc.value.exit_code == 1


def test_run_maps_validation_error_to_two():
    from capital_cli.core.models import PreviewPositionRequest

    out = Output(json_mode=True)

    async def _do():
        # size has gt=0; -1 raises pydantic ValidationError.
        PreviewPositionRequest(epic="GOLD", direction="BUY", size=-1)
        return {}

    with pytest.raises(typer.Exit) as exc:
        run(out, _do)
    assert exc.value.exit_code == EXIT_CODES[ErrorCode.INVALID_REQUEST]


def test_init_state_applies_env_overrides(monkeypatch, tmp_path):
    from capital_cli.cli.context import init_state

    env = tmp_path / "x.env"
    env.write_text("CAP_API_KEY=k\nCAP_IDENTIFIER=a@b.c\nCAP_API_PASSWORD=p\n")
    state = init_state(json_mode=True, env_file=env, env="live", account="ACC9", verbose=False)
    import os

    assert os.environ["CAP_ENV_FILE"] == str(env)
    assert os.environ["CAP_ENV"] == "live"
    assert os.environ["CAP_DEFAULT_ACCOUNT_ID"] == "ACC9"
    assert state.out.json_mode is True

    # init_state writes os.environ directly; scrub so later tests are unaffected.
    for var in ("CAP_ENV", "CAP_DEFAULT_ACCOUNT_ID"):
        os.environ.pop(var, None)


def test_run_adds_yes_hint_for_confirm_required(capsys):
    from capital_cli.core.errors import ConfirmRequiredError

    out = Output(json_mode=False)

    async def _do():
        raise ConfirmRequiredError()

    with pytest.raises(typer.Exit):
        run(out, _do)
    # Rich wraps at the console width (80 columns on CI), so compare ignoring line breaks.
    err = " ".join(capsys.readouterr().err.split())
    assert "Explicit confirmation required. Pass --yes to proceed." in err


def test_preview_account_mismatch_exit_code():
    from capital_cli.core.errors import PreviewError

    out = Output(json_mode=True)

    async def _do():
        raise PreviewError("wrong account", code=ErrorCode.PREVIEW_ACCOUNT_MISMATCH)

    with pytest.raises(typer.Exit) as exc:
        run(out, _do)
    assert exc.value.exit_code == 8


def test_broker_rate_limit_keeps_the_upstream_exit_code():
    """A 429 exited with 7 before it had its own error code; scripts rely on it."""
    from capital_cli.core.errors import RateLimitedError

    out = Output(json_mode=True)

    async def _do():
        raise RateLimitedError("HTTP 429: error.too-many.requests", status_code=429)

    with pytest.raises(typer.Exit) as exc:
        run(out, _do)
    assert exc.value.exit_code == 7
