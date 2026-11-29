def test_offline_suite_uses_a_private_state_file(tmp_path):
    from pathlib import Path

    from capital_cli.core.state import get_state_store

    path = get_state_store().path
    assert path != Path.home() / ".config" / "capital-cli" / "state.json"
    assert tmp_path in path.parents
