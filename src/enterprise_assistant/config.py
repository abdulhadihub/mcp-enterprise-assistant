"""Runtime configuration, read from the environment with sane demo defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Deliberately insecure: used only to mint demo tokens locally. Override with
# ASSISTANT_JWT_SECRET; in production the token is signed by the identity provider.
DEV_JWT_SECRET = "dev-only-secret-change-me-0123456789abcdef"


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    data_dir: Path
    runs_dir: Path
    jwt_secret: str
    jwt_issuer: str
    jwt_audience: str
    mcp_base_url: str
    model: str
    openai_api_key: str | None
    openai_base_url: str | None
    max_steps: int = 8
    host: str = "127.0.0.1"
    port: int = 8000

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

    @property
    def trace_path(self) -> Path:
        return self.runs_dir / "traces.jsonl"

    @property
    def audit_path(self) -> Path:
        return self.runs_dir / "audit.jsonl"


def load_settings(**overrides: object) -> Settings:
    """Build Settings from the environment, then apply explicit overrides."""

    env = os.environ
    values: dict[str, object] = {
        "repo_root": REPO_ROOT,
        "data_dir": Path(env.get("ASSISTANT_DATA_DIR", REPO_ROOT / "data")),
        "runs_dir": Path(env.get("ASSISTANT_RUNS_DIR", REPO_ROOT / "runs")),
        "jwt_secret": env.get("ASSISTANT_JWT_SECRET", DEV_JWT_SECRET),
        "jwt_issuer": env.get("ASSISTANT_JWT_ISSUER", "enterprise-assistant-demo"),
        "jwt_audience": env.get("ASSISTANT_JWT_AUDIENCE", "enterprise-assistant"),
        "mcp_base_url": env.get("ASSISTANT_MCP_BASE_URL", "http://127.0.0.1:8000"),
        "model": env.get("ASSISTANT_MODEL", "gpt-4o-mini"),
        "openai_api_key": env.get("OPENAI_API_KEY"),
        "openai_base_url": env.get("OPENAI_BASE_URL"),
        "max_steps": int(env.get("ASSISTANT_MAX_STEPS", "8")),
        "host": env.get("ASSISTANT_HOST", "127.0.0.1"),
        "port": int(env.get("ASSISTANT_PORT", "8000")),
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]
