"""Environment-aware risk-limit defaults and their value sources."""

import json

import pytest
from pydantic import ValidationError

from capital_cli.core.config import ENV_LIMIT_DEFAULTS, LIMIT_FIELDS, CapEnv, Config
from capital_cli.sdk import CapitalComConfig
from capital_cli.sdk.risk_policy import RiskPolicy

LIVE = {
    "cap_max_orders_per_day": 20,
    "cap_max_open_positions": 3,
    "cap_max_position_size": 1.0,
    "cap_max_working_order_size": 1.0,
}
DEMO = {
    "cap_max_orders_per_day": 200,
    "cap_max_open_positions": 10,
    "cap_max_position_size": 100000.0,
    "cap_max_working_order_size": 100000.0,
}


@pytest.fixture(autouse=True)
def _clean_limit_env(monkeypatch):
    for name in (*LIMIT_FIELDS, "cap_env"):
        monkeypatch.delenv(name.upper(), raising=False)


def make(**kw) -> Config:
    return Config(_env_file=None, cap_api_key="k", cap_identifier="i", cap_api_password="p", **kw)


def values(cfg: Config) -> dict:
    return {name: getattr(cfg, name) for name in LIMIT_FIELDS}


def all_default(cfg: Config) -> bool:
    return all(v == "default" for v in cfg.limit_sources.values())


def test_constants():
    assert ENV_LIMIT_DEFAULTS[CapEnv.LIVE] == LIVE
    assert ENV_LIMIT_DEFAULTS[CapEnv.DEMO] == DEMO
    assert set(LIMIT_FIELDS) == set(LIVE)


def test_demo_defaults_when_nothing_set():
    cfg = make(cap_env="demo")
    assert values(cfg) == DEMO
    assert set(cfg.limit_sources) == set(LIMIT_FIELDS)
    assert all_default(cfg)


def test_live_defaults_when_nothing_set():
    cfg = make(cap_env="live")
    assert values(cfg) == LIVE
    assert all_default(cfg)


def test_default_env_is_demo():
    cfg = make()
    assert cfg.cap_env is CapEnv.DEMO
    assert values(cfg) == DEMO


@pytest.mark.parametrize("env", ["demo", "live"])
def test_explicit_kwarg_wins_on_demo_and_live(env):
    cfg = make(cap_env=env, cap_max_position_size=5)
    assert cfg.cap_max_position_size == 5.0
    assert cfg.limit_sources["cap_max_position_size"] == "set"
    defaults = ENV_LIMIT_DEFAULTS[CapEnv(env)]
    for name in LIMIT_FIELDS:
        if name != "cap_max_position_size":
            assert getattr(cfg, name) == defaults[name]
            assert cfg.limit_sources[name] == "default"


@pytest.mark.parametrize("env", ["demo", "live"])
def test_env_var_wins(monkeypatch, env):
    monkeypatch.setenv("CAP_MAX_ORDERS_PER_DAY", "7")
    cfg = make(cap_env=env)
    assert cfg.cap_max_orders_per_day == 7
    assert cfg.limit_sources["cap_max_orders_per_day"] == "set"
    assert cfg.limit_sources["cap_max_open_positions"] == "default"


def test_env_file_wins(tmp_path):
    f = tmp_path / "x.env"
    f.write_text("CAP_MAX_OPEN_POSITIONS=1\n")
    cfg = Config(_env_file=str(f), cap_api_key="k", cap_identifier="i", cap_api_password="p")
    assert cfg.cap_max_open_positions == 1
    assert cfg.limit_sources["cap_max_open_positions"] == "set"
    assert cfg.cap_max_orders_per_day == 200
    assert cfg.limit_sources["cap_max_orders_per_day"] == "default"


def test_explicit_value_equal_to_live_default_is_set():
    cfg = make(cap_env="demo", cap_max_position_size=1.0)
    assert cfg.cap_max_position_size == 1.0
    assert cfg.limit_sources["cap_max_position_size"] == "set"


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_env_var_means_unset(monkeypatch, blank):
    monkeypatch.setenv("CAP_MAX_ORDERS_PER_DAY", blank)
    cfg = make()
    assert cfg.cap_max_orders_per_day == 200
    assert cfg.limit_sources["cap_max_orders_per_day"] == "default"


def test_unparsable_value_fails(monkeypatch):
    monkeypatch.setenv("CAP_MAX_ORDERS_PER_DAY", "abc")
    with pytest.raises(ValidationError):
        make()


def test_switching_env_attribute_to_live_restores_strict_defaults():
    cfg = make(cap_env="demo")
    assert values(cfg) == DEMO
    cfg.cap_env = CapEnv.LIVE
    assert values(cfg) == LIVE
    assert all_default(cfg)
    cfg.cap_env = CapEnv.DEMO
    assert values(cfg) == DEMO


def test_model_copy_to_live_restores_strict_defaults():
    cfg = make(cap_env="demo")
    live = cfg.model_copy(update={"cap_env": CapEnv.LIVE})
    assert values(live) == LIVE
    assert all_default(live)
    assert values(cfg) == DEMO  # original untouched


def test_switch_to_live_keeps_explicit_values():
    cfg = make(cap_env="demo", cap_max_position_size=5)
    cfg.cap_env = CapEnv.LIVE
    assert cfg.cap_max_position_size == 5.0
    assert cfg.limit_sources["cap_max_position_size"] == "set"
    assert cfg.cap_max_orders_per_day == 20

    cfg2 = make(cap_env="demo", cap_max_position_size=5)
    live = cfg2.model_copy(update={"cap_env": CapEnv.LIVE})
    assert live.cap_max_position_size == 5.0
    assert live.limit_sources["cap_max_position_size"] == "set"
    assert live.cap_max_orders_per_day == 20


def test_assigning_a_limit_marks_it_set():
    cfg = make()
    assert cfg.limit_sources["cap_max_position_size"] == "default"
    cfg.cap_max_position_size = 9
    assert cfg.cap_max_position_size == 9
    assert cfg.limit_sources["cap_max_position_size"] == "set"


def test_effective_limits_shape():
    cfg = make()
    eff = cfg.effective_limits
    assert eff == {name: {"value": DEMO[name], "source": "default"} for name in LIMIT_FIELDS}
    assert eff["cap_max_orders_per_day"] == {"value": 200, "source": "default"}


def test_capitalcomconfig_from_env_keeps_sources(monkeypatch, tmp_path):
    from capital_cli.core.config import reset_config

    env = tmp_path / "e.env"
    env.write_text("CAP_API_KEY=k\nCAP_IDENTIFIER=i\nCAP_API_PASSWORD=p\n")
    monkeypatch.setenv("CAP_ENV_FILE", str(env))
    monkeypatch.setenv("CAP_MAX_OPEN_POSITIONS", "4")
    reset_config()
    try:
        cfg = CapitalComConfig.from_env()
        assert cfg.cap_max_open_positions == 4
        assert cfg.limit_sources["cap_max_open_positions"] == "set"
        for name in LIMIT_FIELDS:
            if name != "cap_max_open_positions":
                assert cfg.limit_sources[name] == "default"
                assert getattr(cfg, name) == DEMO[name]

        monkeypatch.delenv("CAP_MAX_OPEN_POSITIONS")
        monkeypatch.setenv("CAP_ENV", "live")
        reset_config()
        live = CapitalComConfig.from_env()
        assert values(live) == LIVE
        assert all_default(live)
    finally:
        reset_config()


def test_risk_policy_limit_sources():
    cfg = make(cap_max_position_size=5)
    policy = RiskPolicy.from_config(cfg)
    assert policy.limit_sources == {
        "max_orders_per_day": "default",
        "max_open_positions": "default",
        "max_position_size": "set",
        "max_working_order_size": "default",
    }
    assert policy.max_orders_per_day == 200
    assert policy.max_open_positions == 10
    assert policy.max_position_size == 5.0
    assert policy.max_working_order_size == 100000.0


def test_risk_policy_default_limit_sources_empty():
    policy = RiskPolicy(
        allow_trading=False,
        allowed_epics=[],
        max_position_size=1.0,
        max_working_order_size=1.0,
        max_open_positions=1,
        max_orders_per_day=1,
        require_explicit_confirm=True,
        dry_run=False,
    )
    assert policy.limit_sources == {}


def test_revalidated_dump_on_live_is_never_looser():
    demo_cfg = make(cap_env="demo")
    data = {**demo_cfg.model_dump(exclude=set(LIMIT_FIELDS)), "cap_env": "live"}
    live = Config.model_validate(data)
    assert values(live) == LIVE


@pytest.mark.parametrize("bad", ["LIVE", "Live", "garbage"])
def test_non_enum_cap_env_assignment_gets_strict_limits(bad):
    cfg = make(cap_env="demo")
    cfg.cap_env = bad
    assert values(cfg) == LIVE
    keep = make(cap_env="demo", cap_max_position_size=5)
    keep.cap_env = bad
    assert keep.cap_max_position_size == 5.0
    assert keep.cap_max_orders_per_day == 20


@pytest.mark.parametrize("bad", ["LIVE", "Live", "garbage"])
def test_non_enum_cap_env_via_model_copy_gets_strict_limits(bad):
    cfg = make(cap_env="demo")
    copied = cfg.model_copy(update={"cap_env": bad})
    assert values(copied) == LIVE
    assert values(cfg) == DEMO


def test_round_trip_to_live_gives_live_table():
    demo_cfg = make(cap_env="demo")
    live = Config.model_validate({**demo_cfg.model_dump(), "cap_env": "live"})
    assert values(live) == LIVE
    assert all_default(live)


def test_round_trip_keeps_explicit_limit_on_live():
    demo_cfg = make(cap_env="demo", cap_max_position_size=5)
    live = Config.model_validate({**demo_cfg.model_dump(), "cap_env": "live"})
    assert live.cap_max_position_size == 5.0
    assert live.limit_sources["cap_max_position_size"] == "set"
    assert live.cap_max_orders_per_day == 20
    assert live.limit_sources["cap_max_orders_per_day"] == "default"


def test_same_env_round_trip_is_identical():
    for kw in ({}, {"cap_max_open_positions": 2}):
        cfg = make(**kw)
        again = Config.model_validate(cfg.model_dump())
        assert again.model_dump() == cfg.model_dump()
        assert again.limit_sources == cfg.limit_sources


def test_dump_keeps_numeric_values_and_adds_sources():
    cfg = make()
    d = cfg.model_dump()
    for name in LIMIT_FIELDS:
        assert d[name] == DEMO[name]
    assert d["limit_sources"] == cfg.limit_sources
    assert json.loads(cfg.model_dump_json())["limit_sources"] == cfg.limit_sources


def test_limit_sources_env_var_is_not_read(monkeypatch):
    monkeypatch.setenv("CAP_LIMIT_SOURCES", "x")
    monkeypatch.setenv("LIMIT_SOURCES", "x")
    cfg = make(cap_env="live")
    assert values(cfg) == LIVE
    assert all_default(cfg)


def test_dump_include_exclude_still_work():
    cfg = make()
    assert "cap_api_key" not in cfg.model_dump(exclude={"cap_api_key"})
    assert set(cfg.model_dump(include={"cap_env"})) <= {"cap_env", "limit_sources"}


def test_edited_default_valued_limit_in_dump_is_kept():
    d = make().model_dump()
    d["cap_max_position_size"] = 7.0
    cfg = Config.model_validate(d)
    assert cfg.cap_max_position_size == 7.0
    assert cfg.limit_sources["cap_max_position_size"] == "set"


def test_malformed_limit_sources_is_ignored():
    d = {**make().model_dump(), "limit_sources": "nonsense"}
    cfg = Config.model_validate(d)
    assert cfg.cap_max_position_size == 100000.0


def test_model_copy_keeps_subclass_type():
    cfg = CapitalComConfig(
        _env_file=None, cap_api_key="k", cap_identifier="i", cap_api_password="p"
    )
    assert type(cfg.model_copy()) is CapitalComConfig


def test_ping_interval_is_still_accepted_and_reserved(monkeypatch):
    monkeypatch.setenv("CAP_PING_INTERVAL_S", "120")
    cfg = make()
    assert cfg.cap_ping_interval_s == 120
    assert make(cap_ping_interval_s=60).cap_ping_interval_s == 60
    description = Config.model_fields["cap_ping_interval_s"].description or ""
    assert "no effect" in description
