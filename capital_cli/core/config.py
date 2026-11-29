"""Configuration for the Capital.com CLI (env-file aware)."""

import logging
import os
import shlex
import subprocess
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from .errors import ConfigError, ConfigMissingError

# Secret fields that can be sourced from a command via CAP_<FIELD>_CMD.
_CREDENTIAL_FIELDS = ("CAP_API_KEY", "CAP_IDENTIFIER", "CAP_API_PASSWORD")
_CREDENTIAL_CMD_TIMEOUT_S = 10


class CapEnv(str, Enum):
    """Capital.com environment."""

    DEMO = "demo"
    LIVE = "live"


class PreviewReuse(str, Enum):
    """Policy for executing a preview that was already executed."""

    BLOCK = "block"
    ALLOW = "allow"
    ASK = "ask"


# Risk limits whose default depends on CAP_ENV. Live stays strict; demo is usable.
LIMIT_FIELDS: tuple[str, ...] = (
    "cap_max_orders_per_day",
    "cap_max_open_positions",
    "cap_max_position_size",
    "cap_max_working_order_size",
)
ENV_LIMIT_DEFAULTS: dict[CapEnv, dict[str, float]] = {
    CapEnv.LIVE: {
        "cap_max_orders_per_day": 20,
        "cap_max_open_positions": 3,
        "cap_max_position_size": 1.0,
        "cap_max_working_order_size": 1.0,
    },
    CapEnv.DEMO: {
        "cap_max_orders_per_day": 200,
        "cap_max_open_positions": 10,
        "cap_max_position_size": 100000.0,
        "cap_max_working_order_size": 100000.0,
    },
}


def _is_builtin_default(name: str, value: Any) -> bool:
    return any(value == table[name] for table in ENV_LIMIT_DEFAULTS.values())


def _resolve_env_file() -> str | None:
    """
    Resolve which .env file to load.

    Order: $CAP_ENV_FILE > ./.env > ~/.config/capital-cli/.env > None.
    """
    explicit = os.environ.get("CAP_ENV_FILE")
    if explicit:
        return explicit
    candidates = [
        Path.cwd() / ".env",
        Path.home() / ".config" / "capital-cli" / ".env",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


_ConfigT = TypeVar("_ConfigT", bound="Config")


class Config(BaseSettings):
    """Application configuration loaded from environment / .env file."""

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Required credentials
    cap_env: CapEnv = Field(default=CapEnv.DEMO, description="Environment: demo or live")
    cap_api_key: str = Field(..., description="API Key from Capital.com")
    cap_identifier: str = Field(..., description="Login email")
    cap_api_password: str = Field(..., description="API Key custom password")

    # Trading safety controls
    cap_allow_trading: bool = Field(default=False)
    cap_allowed_epics: str = Field(default="")
    # Defaults below are the strict live values (fail-safe); when unset they are
    # replaced by the CAP_ENV default via _apply_env_limit_defaults().
    cap_max_position_size: float = Field(
        default=1.0,
        gt=0,
        description="Default depends on CAP_ENV (live 1.0, demo 100000) when unset.",
    )
    cap_max_working_order_size: float = Field(
        default=1.0,
        gt=0,
        description="Default depends on CAP_ENV (live 1.0, demo 100000) when unset.",
    )
    cap_max_open_positions: int = Field(
        default=3,
        ge=0,
        description="Default depends on CAP_ENV (live 3, demo 10) when unset.",
    )
    cap_max_orders_per_day: int = Field(
        default=20,
        ge=0,
        description="Default depends on CAP_ENV (live 20, demo 200) when unset.",
    )
    cap_require_explicit_confirm: bool = Field(default=True)
    cap_dry_run: bool = Field(default=False)

    # Optional account/session
    cap_default_account_id: str | None = Field(default=None)
    cap_persist_session: bool = Field(
        default=True,
        description=(
            "Cache the short-lived session tokens in the state file (0600) so "
            "back-to-back invocations reuse them instead of re-logging in "
            "(avoids HTTP 429). Set false to disable."
        ),
    )
    cap_http_timeout_s: float = Field(default=15.0, gt=0)
    cap_log_level: str = Field(default="WARNING")
    cap_ws_enabled: bool = Field(default=False)

    # Internal defaults
    cap_preview_cache_ttl_s: int = Field(default=120)
    cap_preview_reuse: PreviewReuse = Field(
        default=PreviewReuse.BLOCK,
        description="Re-executing an already-executed preview: block (default), allow, or ask.",
    )
    cap_ping_interval_s: int = Field(
        default=480,
        description=(
            "Reserved; has no effect. The session is kept alive by logging in again "
            "when it expires, and the stream sends its own keep-alive."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_blank_limits(cls, data: Any) -> Any:
        """Normalise limit inputs before validation.

        A blank limit value (e.g. ``CAP_MAX_ORDERS_PER_DAY=``) means unset. A
        ``limit_sources`` entry (emitted by ``model_dump``) is consumed here:
        limits recorded as ``"default"`` are removed so validation re-derives
        them for the target environment instead of freezing them as explicit.
        """
        if not isinstance(data, dict):
            return data
        data = dict(data)
        drop = {k for k in LIMIT_FIELDS if isinstance(data.get(k), str) and not data[k].strip()}
        if "limit_sources" in data:
            sources = data.pop("limit_sources")
            if isinstance(sources, dict):
                for k in LIMIT_FIELDS:
                    # Only drop values that still equal a built-in default, so a
                    # hand-edited number in the dump is kept (and counts as set).
                    if (
                        sources.get(k) == "default"
                        and k in data
                        and _is_builtin_default(k, data[k])
                    ):
                        drop.add(k)
        return {k: v for k, v in data.items() if k not in drop}

    @model_serializer(mode="wrap")
    def _serialize_with_sources(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        out: dict[str, Any] = handler(self)
        out["limit_sources"] = self.limit_sources
        return out

    @field_validator("cap_preview_reuse", mode="before")
    @classmethod
    def normalize_preview_reuse(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        value = v.strip().lower()
        if value not in {m.value for m in PreviewReuse}:
            raise ValueError(f"CAP_PREVIEW_REUSE must be one of: block, allow, ask (got '{v}')")
        return value

    @field_validator("cap_log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        valid = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper_v = v.upper()
        if upper_v not in valid:
            raise ValueError(f"Invalid log level: {v}. Must be one of {valid}")
        return upper_v

    @model_validator(mode="after")
    def _env_limit_defaults(self) -> "Config":
        self._apply_env_limit_defaults()
        return self

    def _apply_env_limit_defaults(self) -> None:
        """Write the CAP_ENV default into every limit that was not set explicitly.

        Writes straight into ``__dict__`` so ``model_fields_set`` keeps meaning
        "explicitly provided".
        """
        # Same rule as base_url: only a genuine demo env gets demo defaults, so
        # a stray/unvalidated cap_env value can never leave loose limits.
        defaults = ENV_LIMIT_DEFAULTS[CapEnv.DEMO if self.cap_env == CapEnv.DEMO else CapEnv.LIVE]
        for name in LIMIT_FIELDS:
            if name not in self.model_fields_set:
                self.__dict__[name] = defaults[name]

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name == "cap_env":
            self._apply_env_limit_defaults()

    def model_copy(self: _ConfigT, *, update: Any = None, deep: bool = False) -> _ConfigT:
        copied = super().model_copy(update=update, deep=deep)
        copied._apply_env_limit_defaults()
        return copied

    @property
    def limit_sources(self) -> dict[str, str]:
        """Whether each risk limit was set explicitly or is the CAP_ENV default."""
        return {
            name: "set" if name in self.model_fields_set else "default" for name in LIMIT_FIELDS
        }

    @property
    def effective_limits(self) -> dict[str, dict[str, Any]]:
        """Each risk limit's value and where it came from."""
        sources = self.limit_sources
        return {
            name: {"value": getattr(self, name), "source": sources[name]} for name in LIMIT_FIELDS
        }

    @model_validator(mode="after")
    def validate_trading_config(self) -> "Config":
        if self.cap_allow_trading and not self.cap_allowed_epics.strip():
            raise ValueError(
                "CAP_ALLOW_TRADING is true but CAP_ALLOWED_EPICS is empty. "
                "Specify allowed EPICs (or 'ALL' for unrestricted)."
            )
        return self

    @property
    def preview_single_use(self) -> bool:
        """True unless previews may be executed more than once."""
        return self.cap_preview_reuse is not PreviewReuse.ALLOW

    @property
    def base_url(self) -> str:
        if self.cap_env == CapEnv.DEMO:
            return "https://demo-api-capital.backend-capital.com"
        return "https://api-capital.backend-capital.com"

    @property
    def api_base_url(self) -> str:
        return f"{self.base_url}/api/v1"

    @property
    def ws_url(self) -> str:
        return "wss://api-streaming-capital.backend-capital.com/connect"

    @property
    def allowed_epics_list(self) -> list[str]:
        if not self.cap_allowed_epics.strip():
            return []
        return [e.strip() for e in self.cap_allowed_epics.split(",") if e.strip()]

    def is_epic_allowed(self, epic: str) -> bool:
        if not self.cap_allow_trading:
            return False
        allowed = self.allowed_epics_list
        if not allowed:
            return False
        if allowed[0].upper() == "ALL":
            return True
        return epic.upper() in [e.upper() for e in allowed]

    def setup_logging(self) -> None:
        logging.basicConfig(
            level=getattr(logging, self.cap_log_level),
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("websockets").setLevel(logging.WARNING)


def _run_credential_cmd(field: str, command: str) -> str:
    """Run a CAP_<field>_CMD helper and return its stripped stdout.

    Uses shell=False (shlex.split) and a timeout. Raises ConfigError on a
    non-zero exit, timeout, parse failure, or empty output. The error message
    NEVER includes the command's stdout/stderr, so a secret can't leak via the
    error path.
    """
    var = f"{field}_CMD"
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ConfigError(f"{var} is not a valid command line: {exc}") from exc
    if not argv:
        raise ConfigError(f"{var} is empty.")
    # Defense in depth: strip every CAP_* var from the helper's environment so a
    # third-party/user helper (op/vault/pass/script) never inherits an unrelated
    # CAP_* secret — whether already-resolved-and-injected or merely ambient.
    # Everything else (PATH, HOME, ...) is preserved so helpers still work.
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("CAP_")}
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=_CREDENTIAL_CMD_TIMEOUT_S,
            check=False,
            env=clean_env,
        )
    except FileNotFoundError as exc:
        raise ConfigError(f"{var} command not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ConfigError(f"{var} timed out after {_CREDENTIAL_CMD_TIMEOUT_S}s.") from exc
    except OSError as exc:
        raise ConfigError(f"{var} failed to execute: {exc.strerror}") from exc
    if result.returncode != 0:
        # Do not include stdout/stderr — they may contain the secret.
        raise ConfigError(f"{var} exited with status {result.returncode}.")
    value = result.stdout.strip()
    if not value:
        raise ConfigError(f"{var} produced no output.")
    return value


def _resolve_credential_cmds() -> None:
    """Inject CAP_<FIELD>_CMD outputs into the environment before Config is built.

    Precedence (highest first):
      1. explicit CAP_<FIELD> env var  — left untouched (never overridden)
      2. CAP_<FIELD>_CMD output        — injected as an env var, so it beats .env
      3. .env file value               — read by pydantic-settings if neither above

    Injecting the resolved secret as an env var works because pydantic-settings
    ranks process env vars above the .env file, so the _CMD result overrides a
    value in .env but an explicit real env var still wins (we skip those).
    """
    # Resolve every helper first, collecting outputs locally; only inject them
    # into os.environ AFTER the loop. Injecting inside the loop would let a later
    # helper inherit an earlier-resolved secret via its subprocess environment.
    resolved: dict[str, str] = {}
    for field in _CREDENTIAL_FIELDS:
        if os.environ.get(field):
            # An explicit env value wins; don't run the command. Note: an empty
            # string is intentionally treated as unset (falsy) and falls through
            # to the _CMD helper below.
            continue
        command = os.environ.get(f"{field}_CMD")
        if not command:
            continue  # fall through to .env / pydantic default
        resolved[field] = _run_credential_cmd(field, command)
    os.environ.update(resolved)


_config: Config | None = None


def get_config() -> Config:
    """Get or lazily build the global config from the resolved env file."""
    global _config
    if _config is None:
        _resolve_credential_cmds()
        try:
            _config = Config(_env_file=_resolve_env_file())  # type: ignore[call-arg]
        except ValidationError as exc:
            missing = ", ".join(
                str(e["loc"][0]).upper() for e in exc.errors() if e.get("type") == "missing"
            )
            if missing:
                hint = (
                    f"Missing/invalid credentials: {missing}. "
                    "Set CAP_API_KEY, CAP_IDENTIFIER, CAP_API_PASSWORD (see .env.example), "
                    "or point CAP_ENV_FILE at a credentials file."
                )
                raise ConfigMissingError(hint) from exc
            hint = f"Invalid configuration: {exc.errors()[0]['msg']}"
            raise ConfigError(hint) from exc
        _config.setup_logging()
    return _config


def set_config(config: Config) -> None:
    """Inject a pre-built config (used by tests and the CLI root callback)."""
    global _config
    _config = config


def reset_config() -> None:
    """Reset the global config (forces re-read on next get_config())."""
    global _config
    _config = None
