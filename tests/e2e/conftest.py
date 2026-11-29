"""E2E tests hit the real demo API. The root conftest's autouse `_credentials`
fixture points config at a dummy env file (for offline isolation); for in-process
e2e (the SDK facade tests) we must instead read the real repo-root .env so the
real credentials and trading flags apply. This fixture runs after the root one
(deeper conftest) and re-points CAP_ENV_FILE accordingly. The CLI e2e
(test_demo_e2e.py) is unaffected — it passes CAP_ENV_FILE to its subprocesses
explicitly.

State isolation: e2e never reads or writes the user's state file, so it cannot
spend their daily order budget. One private state file is shared per test
session (so the cached login is reused: the broker allows 1 login/s) and is
exported as CAPCTL_STATE_FILE for both in-process tests and CLI subprocesses.

Environment guard: every e2e test fails (it is not skipped) unless the resolved
config targets the demo environment. CLI subprocesses inherit the same
environment and env file, and `run_cli` additionally forces CAP_ENV=demo."""

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENV_FILE = REPO / ".env"


@pytest.fixture(scope="session")
def e2e_state_file(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("e2e_state") / "state.json"


@pytest.fixture(autouse=True)
def _use_real_env(monkeypatch, e2e_state_file):
    from capital_cli.core.state import reset_state_store

    monkeypatch.setenv("CAPCTL_STATE_FILE", str(e2e_state_file))
    reset_state_store()
    if ENV_FILE.exists():
        monkeypatch.setenv("CAP_ENV_FILE", str(ENV_FILE))
        from capital_cli.core.config import reset_config

        reset_config()
    yield
    if ENV_FILE.exists():
        from capital_cli.core.config import reset_config

        reset_config()
    reset_state_store()


DEMO_ONLY = "e2e tests run only against the demo environment"


@pytest.fixture(autouse=True)
def _demo_only(request, _use_real_env):
    """Fail any e2e test whose resolved config is not the demo environment."""
    if request.node.get_closest_marker("e2e") is None:
        return  # offline registry checks share this directory
    from capital_cli.core.config import CapEnv, get_config, reset_config

    try:
        env = get_config().cap_env
    except Exception as exc:  # noqa: BLE001 - an unresolvable config is not demo
        pytest.fail(f"{DEMO_ONLY} (the config could not be resolved: {exc})")
    finally:
        reset_config()
    if env != CapEnv.DEMO:
        pytest.fail(f"{DEMO_ONLY} (CAP_ENV resolves to {env.value})")
