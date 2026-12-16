"""Environment settings for the app."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_CHECKOUT_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = _CHECKOUT_ROOT if (_CHECKOUT_ROOT / "pyproject.toml").exists() else Path.cwd()
ENVIRONMENTS = ("development", "test", "production")


class ConfigError(RuntimeError):
    """Configuration is missing or invalid."""


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def _load_dotenv(repo_root: Path) -> None:
    """Load repo-root ``.env`` without overriding explicit environment values."""

    for key, value in _parse_dotenv(repo_root / ".env").items():
        os.environ.setdefault(key, value)


def _as_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(name: str, raw: str | None, default: int) -> int:
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _as_float(name: str, raw: str | None, default: float) -> float:
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _generate_dev_secret(path: Path) -> str:
    """Create a per-checkout development secret once, owner-readable only."""

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text(encoding="utf-8").strip()
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        secret = secrets.token_urlsafe(48)
        handle.write(secret + "\n")
    return secret


def _default_database_url(runs_dir: Path) -> str:
    return f"sqlite:///{runs_dir / 'assistant.db'}"


@dataclass(frozen=True)
class Settings:
    environment: str
    repo_root: Path
    data_dir: Path
    runs_dir: Path
    database_url: str
    auth_mode: str
    jwt_secret: str
    jwt_issuer: str
    jwt_audience: str
    jwt_leeway_seconds: int
    oidc_jwks_url: str | None
    oidc_issuer: str | None
    oidc_audience: str | None
    oidc_algorithms: tuple[str, ...]
    oidc_subject_claim: str
    oidc_email_claim: str
    oidc_name_claim: str
    oidc_jwks_cache_seconds: int
    mcp_base_url: str
    host: str
    port: int
    seed_on_empty: bool
    auto_create_schema: bool
    model: str
    llm_provider: str
    openai_api_key: str | None
    openai_base_url: str | None
    llm_timeout_seconds: float
    tool_timeout_seconds: float
    run_timeout_seconds: float
    llm_max_retries: int
    llm_retry_base_delay_seconds: float
    llm_temperature: float
    llm_max_output_tokens: int | None
    max_steps: int
    max_tool_calls_per_step: int
    max_total_tool_calls: int
    max_tool_result_chars: int
    max_repeated_tool_calls: int
    max_history_messages: int
    max_cost_usd_per_run: float
    max_tokens_per_run: int
    max_message_chars: int
    chat_rate_limit_per_minute: int
    tool_rate_limit_per_minute: int
    daily_cost_limit_usd: float
    budget_reservation_ttl_seconds: int
    approval_ttl_minutes: int
    trace_retention_days: int
    audit_retention_days: int
    redact_pii: bool
    log_level: str
    log_json: bool
    metrics_enabled: bool
    max_request_bytes: int
    cors_origins: tuple[str, ...]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def users_path(self) -> Path:
        return self.data_dir / "users.json"

    @property
    def crm_seed_path(self) -> Path:
        return self.data_dir / "crm_seed.json"

    @property
    def sharepoint_seed_path(self) -> Path:
        return self.data_dir / "sharepoint_seed.json"

    @property
    def pricing_path(self) -> Path:
        return self.data_dir / "pricing.json"


def _build_values(overrides: dict[str, Any]) -> dict[str, Any]:
    env = os.environ
    _load_dotenv(REPO_ROOT)

    environment = str(
        overrides.get(
            "environment",
            env.get("ASSISTANT_ENV", env.get("APP_ENV", "development")),
        )
    ).strip().lower()
    if environment not in ENVIRONMENTS:
        raise ConfigError(
            f"ASSISTANT_ENV must be one of {', '.join(ENVIRONMENTS)}, got {environment!r}"
        )

    runs_dir_raw = overrides.get("runs_dir", env.get("ASSISTANT_RUNS_DIR", REPO_ROOT / "runs"))
    data_dir_raw = overrides.get("data_dir", env.get("ASSISTANT_DATA_DIR", REPO_ROOT / "data"))
    runs_dir = Path(runs_dir_raw).expanduser().resolve()
    data_dir = Path(data_dir_raw).expanduser().resolve()

    auth_mode = str(
        overrides.get(
            "auth_mode",
            env.get("ASSISTANT_AUTH_MODE", "oidc" if environment == "production" else "dev"),
        )
    ).strip().lower()
    if auth_mode not in {"dev", "oidc"}:
        raise ConfigError("ASSISTANT_AUTH_MODE must be 'dev' or 'oidc'")

    if environment == "production" and auth_mode != "oidc":
        raise ConfigError(
            "production requires ASSISTANT_AUTH_MODE=oidc; dev HMAC tokens are not allowed"
        )

    secret = overrides.get("jwt_secret", env.get("ASSISTANT_JWT_SECRET"))
    if not secret:
        if auth_mode == "dev":
            if environment == "production":
                raise ConfigError("ASSISTANT_JWT_SECRET is required in production")
            secret = _generate_dev_secret(runs_dir / ".dev-jwt-secret")
        else:
            secret = ""
    if auth_mode == "dev" and len(str(secret)) < 32:
        raise ConfigError("ASSISTANT_JWT_SECRET must be at least 32 characters in dev mode")

    oidc_jwks_url = overrides.get("oidc_jwks_url", env.get("ASSISTANT_OIDC_JWKS_URL"))
    oidc_issuer = overrides.get("oidc_issuer", env.get("ASSISTANT_OIDC_ISSUER"))
    oidc_audience = overrides.get("oidc_audience", env.get("ASSISTANT_OIDC_AUDIENCE"))
    if auth_mode == "oidc":
        missing = [
            name
            for name, value in (
                ("ASSISTANT_OIDC_JWKS_URL", oidc_jwks_url),
                ("ASSISTANT_OIDC_ISSUER", oidc_issuer),
                ("ASSISTANT_OIDC_AUDIENCE", oidc_audience),
            )
            if not value
        ]
        if missing:
            raise ConfigError("OIDC mode requires " + ", ".join(missing))

    algorithms = overrides.get(
        "oidc_algorithms",
        tuple(
            item.strip()
            for item in env.get("ASSISTANT_OIDC_ALGORITHMS", "RS256").split(",")
            if item.strip()
        ),
    )
    if not algorithms:
        raise ConfigError("ASSISTANT_OIDC_ALGORITHMS must list at least one algorithm")

    host = str(overrides.get("host", env.get("ASSISTANT_HOST", "127.0.0.1")))
    port = int(overrides.get("port", _as_int("ASSISTANT_PORT", env.get("ASSISTANT_PORT"), 8000)))
    if not (1 <= port <= 65535):
        raise ConfigError("ASSISTANT_PORT must be between 1 and 65535")

    database_url = overrides.get("database_url", env.get("ASSISTANT_DATABASE_URL"))
    if not database_url:
        database_url = _default_database_url(runs_dir)

    web_origins = env.get("ASSISTANT_CORS_ORIGINS", "")
    cors_origins = overrides.get(
        "cors_origins",
        tuple(origin.strip() for origin in web_origins.split(",") if origin.strip()),
    )

    max_output_raw = overrides.get(
        "llm_max_output_tokens",
        env.get("ASSISTANT_LLM_MAX_OUTPUT_TOKENS"),
    )
    llm_max_output_tokens = (
        int(max_output_raw) if max_output_raw not in (None, "") else None
    )

    values: dict[str, Any] = {
        "environment": environment,
        "repo_root": REPO_ROOT,
        "data_dir": data_dir,
        "runs_dir": runs_dir,
        "database_url": str(database_url),
        "auth_mode": auth_mode,
        "jwt_secret": str(secret),
        "jwt_issuer": overrides.get(
            "jwt_issuer", env.get("ASSISTANT_JWT_ISSUER", "enterprise-assistant")
        ),
        "jwt_audience": overrides.get(
            "jwt_audience", env.get("ASSISTANT_JWT_AUDIENCE", "enterprise-assistant")
        ),
        "jwt_leeway_seconds": int(
            overrides.get(
                "jwt_leeway_seconds",
                _as_int("ASSISTANT_JWT_LEEWAY_SECONDS", env.get("ASSISTANT_JWT_LEEWAY_SECONDS"), 30),
            )
        ),
        "oidc_jwks_url": oidc_jwks_url,
        "oidc_issuer": oidc_issuer,
        "oidc_audience": oidc_audience,
        "oidc_algorithms": tuple(algorithms),
        "oidc_subject_claim": overrides.get(
            "oidc_subject_claim", env.get("ASSISTANT_OIDC_SUBJECT_CLAIM", "sub")
        ),
        "oidc_email_claim": overrides.get(
            "oidc_email_claim", env.get("ASSISTANT_OIDC_EMAIL_CLAIM", "email")
        ),
        "oidc_name_claim": overrides.get(
            "oidc_name_claim", env.get("ASSISTANT_OIDC_NAME_CLAIM", "name")
        ),
        "oidc_jwks_cache_seconds": int(
            overrides.get(
                "oidc_jwks_cache_seconds",
                _as_int(
                    "ASSISTANT_OIDC_JWKS_CACHE_SECONDS",
                    env.get("ASSISTANT_OIDC_JWKS_CACHE_SECONDS"),
                    3600,
                ),
            )
        ),
        "mcp_base_url": overrides.get(
            "mcp_base_url", env.get("ASSISTANT_MCP_BASE_URL", f"http://127.0.0.1:{port}")
        ),
        "host": host,
        "port": port,
        "seed_on_empty": bool(
            overrides.get(
                "seed_on_empty",
                _as_bool(env.get("ASSISTANT_SEED_ON_EMPTY"), environment != "production"),
            )
        ),
        "auto_create_schema": bool(
            overrides.get(
                "auto_create_schema",
                _as_bool(env.get("ASSISTANT_AUTO_CREATE_SCHEMA"), environment != "production"),
            )
        ),
        "model": overrides.get(
            "model",
            env.get(
                "ASSISTANT_MODEL",
                "deepseek-chat"
                if overrides.get("llm_provider", env.get("ASSISTANT_LLM_PROVIDER", "openai"))
                == "deepseek"
                else "gpt-4o-mini",
            ),
        ),
        "llm_provider": overrides.get(
            "llm_provider", env.get("ASSISTANT_LLM_PROVIDER", "openai")
        ),
        "openai_api_key": overrides.get(
            "openai_api_key",
            env.get("OPENAI_API_KEY")
            or (
                env.get("DEEPSEEK_API_KEY")
                if overrides.get("llm_provider", env.get("ASSISTANT_LLM_PROVIDER", "openai"))
                == "deepseek"
                else None
            ),
        ),
        "openai_base_url": overrides.get(
            "openai_base_url",
            env.get("OPENAI_BASE_URL")
            or (
                env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
                if overrides.get("llm_provider", env.get("ASSISTANT_LLM_PROVIDER", "openai"))
                == "deepseek"
                else None
            ),
        ),
        "llm_timeout_seconds": float(
            overrides.get(
                "llm_timeout_seconds",
                _as_float("ASSISTANT_LLM_TIMEOUT_SECONDS", env.get("ASSISTANT_LLM_TIMEOUT_SECONDS"), 60.0),
            )
        ),
        "tool_timeout_seconds": float(
            overrides.get(
                "tool_timeout_seconds",
                _as_float(
                    "ASSISTANT_TOOL_TIMEOUT_SECONDS",
                    env.get("ASSISTANT_TOOL_TIMEOUT_SECONDS"),
                    30.0,
                ),
            )
        ),
        "run_timeout_seconds": float(
            overrides.get(
                "run_timeout_seconds",
                _as_float(
                    "ASSISTANT_RUN_TIMEOUT_SECONDS",
                    env.get("ASSISTANT_RUN_TIMEOUT_SECONDS"),
                    300.0,
                ),
            )
        ),
        "llm_max_retries": int(
            overrides.get(
                "llm_max_retries",
                _as_int("ASSISTANT_LLM_MAX_RETRIES", env.get("ASSISTANT_LLM_MAX_RETRIES"), 2),
            )
        ),
        "llm_retry_base_delay_seconds": float(
            overrides.get(
                "llm_retry_base_delay_seconds",
                _as_float(
                    "ASSISTANT_LLM_RETRY_BASE_DELAY_SECONDS",
                    env.get("ASSISTANT_LLM_RETRY_BASE_DELAY_SECONDS"),
                    0.5,
                ),
            )
        ),
        "llm_temperature": float(
            overrides.get(
                "llm_temperature",
                _as_float(
                    "ASSISTANT_LLM_TEMPERATURE",
                    env.get("ASSISTANT_LLM_TEMPERATURE"),
                    0.0,
                ),
            )
        ),
        "llm_max_output_tokens": llm_max_output_tokens,
        "max_steps": int(
            overrides.get(
                "max_steps",
                _as_int("ASSISTANT_MAX_STEPS", env.get("ASSISTANT_MAX_STEPS"), 8),
            )
        ),
        "max_tool_calls_per_step": int(
            overrides.get(
                "max_tool_calls_per_step",
                _as_int(
                    "ASSISTANT_MAX_TOOL_CALLS_PER_STEP",
                    env.get("ASSISTANT_MAX_TOOL_CALLS_PER_STEP"),
                    4,
                ),
            )
        ),
        "max_total_tool_calls": int(
            overrides.get(
                "max_total_tool_calls",
                _as_int(
                    "ASSISTANT_MAX_TOTAL_TOOL_CALLS",
                    env.get("ASSISTANT_MAX_TOTAL_TOOL_CALLS"),
                    12,
                ),
            )
        ),
        "max_tool_result_chars": int(
            overrides.get(
                "max_tool_result_chars",
                _as_int(
                    "ASSISTANT_MAX_TOOL_RESULT_CHARS",
                    env.get("ASSISTANT_MAX_TOOL_RESULT_CHARS"),
                    12000,
                ),
            )
        ),
        "max_repeated_tool_calls": int(
            overrides.get(
                "max_repeated_tool_calls",
                _as_int(
                    "ASSISTANT_MAX_REPEATED_TOOL_CALLS",
                    env.get("ASSISTANT_MAX_REPEATED_TOOL_CALLS"),
                    2,
                ),
            )
        ),
        "max_history_messages": int(
            overrides.get(
                "max_history_messages",
                _as_int(
                    "ASSISTANT_MAX_HISTORY_MESSAGES",
                    env.get("ASSISTANT_MAX_HISTORY_MESSAGES"),
                    12,
                ),
            )
        ),
        "max_cost_usd_per_run": float(
            overrides.get(
                "max_cost_usd_per_run",
                _as_float(
                    "ASSISTANT_MAX_COST_USD_PER_RUN",
                    env.get("ASSISTANT_MAX_COST_USD_PER_RUN"),
                    0.50,
                ),
            )
        ),
        "max_tokens_per_run": int(
            overrides.get(
                "max_tokens_per_run",
                _as_int(
                    "ASSISTANT_MAX_TOKENS_PER_RUN",
                    env.get("ASSISTANT_MAX_TOKENS_PER_RUN"),
                    100000,
                ),
            )
        ),
        "max_message_chars": int(
            overrides.get(
                "max_message_chars",
                _as_int(
                    "ASSISTANT_MAX_MESSAGE_CHARS",
                    env.get("ASSISTANT_MAX_MESSAGE_CHARS"),
                    4000,
                ),
            )
        ),
        "chat_rate_limit_per_minute": int(
            overrides.get(
                "chat_rate_limit_per_minute",
                _as_int(
                    "ASSISTANT_CHAT_RATE_LIMIT_PER_MINUTE",
                    env.get("ASSISTANT_CHAT_RATE_LIMIT_PER_MINUTE"),
                    20,
                ),
            )
        ),
        "tool_rate_limit_per_minute": int(
            overrides.get(
                "tool_rate_limit_per_minute",
                _as_int(
                    "ASSISTANT_TOOL_RATE_LIMIT_PER_MINUTE",
                    env.get("ASSISTANT_TOOL_RATE_LIMIT_PER_MINUTE"),
                    120,
                ),
            )
        ),
        "daily_cost_limit_usd": float(
            overrides.get(
                "daily_cost_limit_usd",
                _as_float(
                    "ASSISTANT_DAILY_COST_LIMIT_USD",
                    env.get("ASSISTANT_DAILY_COST_LIMIT_USD"),
                    5.0,
                ),
            )
        ),
        "budget_reservation_ttl_seconds": int(
            overrides.get(
                "budget_reservation_ttl_seconds",
                _as_int(
                    "ASSISTANT_BUDGET_RESERVATION_TTL_SECONDS",
                    env.get("ASSISTANT_BUDGET_RESERVATION_TTL_SECONDS"),
                    3600,
                ),
            )
        ),
        "approval_ttl_minutes": int(
            overrides.get(
                "approval_ttl_minutes",
                _as_int(
                    "ASSISTANT_APPROVAL_TTL_MINUTES",
                    env.get("ASSISTANT_APPROVAL_TTL_MINUTES"),
                    30,
                ),
            )
        ),
        "trace_retention_days": int(
            overrides.get(
                "trace_retention_days",
                _as_int(
                    "ASSISTANT_TRACE_RETENTION_DAYS",
                    env.get("ASSISTANT_TRACE_RETENTION_DAYS"),
                    30,
                ),
            )
        ),
        "audit_retention_days": int(
            overrides.get(
                "audit_retention_days",
                _as_int(
                    "ASSISTANT_AUDIT_RETENTION_DAYS",
                    env.get("ASSISTANT_AUDIT_RETENTION_DAYS"),
                    180,
                ),
            )
        ),
        "redact_pii": bool(
            overrides.get(
                "redact_pii",
                _as_bool(env.get("ASSISTANT_REDACT_PII"), True),
            )
        ),
        "log_level": overrides.get(
            "log_level", env.get("ASSISTANT_LOG_LEVEL", "INFO")
        ).upper(),
        "log_json": bool(
            overrides.get(
                "log_json",
                _as_bool(env.get("ASSISTANT_LOG_JSON"), environment == "production"),
            )
        ),
        "metrics_enabled": bool(
            overrides.get(
                "metrics_enabled",
                _as_bool(env.get("ASSISTANT_METRICS_ENABLED"), True),
            )
        ),
        "max_request_bytes": int(
            overrides.get(
                "max_request_bytes",
                _as_int(
                    "ASSISTANT_MAX_REQUEST_BYTES",
                    env.get("ASSISTANT_MAX_REQUEST_BYTES"),
                    1_000_000,
                ),
            )
        ),
        "cors_origins": tuple(cors_origins),
    }
    return values


def load_settings(**overrides: object) -> Settings:
    """Build and validate Settings from the environment, then explicit overrides."""

    values = _build_values(dict(overrides))
    return Settings(**values)  # type: ignore[arg-type]
