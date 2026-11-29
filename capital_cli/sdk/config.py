"""Public configuration type for the Capital.com SDK (stable within 0.x)."""

from __future__ import annotations

from capital_cli.core.config import LIMIT_FIELDS, Config, get_config


class CapitalComConfig(Config):
    """Stable public alias of the internal settings model.

    Reads credentials and safety settings from environment / .env / CAP_*_CMD
    helpers exactly as the CLI does. Field names match the CAP_* env vars.
    """

    @classmethod
    def from_env(cls) -> CapitalComConfig:
        base = get_config()
        # Leave out limits that were not set explicitly, so they keep following
        # the environment default (and their "default" source) in the copy.
        unset = {name for name in LIMIT_FIELDS if name not in base.model_fields_set}
        return cls.model_validate(base.model_dump(exclude=unset))
