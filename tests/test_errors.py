"""Expected errors must carry an actionable, CLI-phrased remediation hint."""

from capital_cli.core.errors import (
    ConfirmRequiredError,
    DryRunError,
    EpicNotAllowedError,
)


def test_confirm_required_message_has_no_cli_flag():
    assert ConfirmRequiredError().message == "Explicit confirmation required."


def test_dry_run_points_at_env_var():
    msg = DryRunError().message
    assert "CAP_DRY_RUN" in msg


def test_epic_not_allowed_points_at_allowlist():
    err = EpicNotAllowedError("GOLD", [])
    assert "CAP_ALLOWED_EPICS" in err.message


def test_preview_already_used_code_and_exit_code():
    from capital_cli.cli.runner import EXIT_CODES
    from capital_cli.core.errors import ErrorCode

    assert ErrorCode.PREVIEW_ALREADY_USED == "PREVIEW_ALREADY_USED"
    assert EXIT_CODES[ErrorCode.PREVIEW_ALREADY_USED] == 8
