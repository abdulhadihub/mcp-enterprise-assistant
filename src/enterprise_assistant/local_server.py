"""Start the server in a subprocess for local commands."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import Settings


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tail(path: Path, lines: int = 30) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


@contextmanager
def run_local_server(settings: Settings, *, startup_timeout: float = 30.0) -> Iterator[str]:
    """Run the combined API/MCP server on a free port and yield its base URL."""

    port = _free_port()
    settings.runs_dir.mkdir(parents=True, exist_ok=True)
    log_path = settings.runs_dir / "server.log"
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    # Use only the settings passed by the caller.
    for key in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "ASSISTANT_OIDC_JWKS_URL",
        "ASSISTANT_OIDC_ISSUER",
        "ASSISTANT_OIDC_AUDIENCE",
        "ASSISTANT_OIDC_ALGORITHMS",
        "ASSISTANT_CORS_ORIGINS",
        "ASSISTANT_LLM_MAX_OUTPUT_TOKENS",
    ):
        env.pop(key, None)
    env.update(
        {
            "ASSISTANT_ENV": settings.environment,
            "ASSISTANT_HOST": "127.0.0.1",
            "ASSISTANT_PORT": str(port),
            "ASSISTANT_DATA_DIR": str(settings.data_dir),
            "ASSISTANT_RUNS_DIR": str(settings.runs_dir),
            "ASSISTANT_DATABASE_URL": settings.database_url,
            "ASSISTANT_AUTH_MODE": settings.auth_mode,
            "ASSISTANT_JWT_SECRET": settings.jwt_secret,
            "ASSISTANT_JWT_ISSUER": settings.jwt_issuer,
            "ASSISTANT_JWT_AUDIENCE": settings.jwt_audience,
            "ASSISTANT_JWT_LEEWAY_SECONDS": str(settings.jwt_leeway_seconds),
            "ASSISTANT_MCP_BASE_URL": base_url,
            "ASSISTANT_SEED_ON_EMPTY": "true" if settings.seed_on_empty else "false",
            "ASSISTANT_AUTO_CREATE_SCHEMA": (
                "true" if settings.auto_create_schema else "false"
            ),
            "ASSISTANT_LOG_LEVEL": settings.log_level,
            "ASSISTANT_LOG_JSON": "true" if settings.log_json else "false",
            "ASSISTANT_MODEL": settings.model,
            "ASSISTANT_LLM_PROVIDER": settings.llm_provider,
            "ASSISTANT_LLM_TIMEOUT_SECONDS": str(settings.llm_timeout_seconds),
            "ASSISTANT_TOOL_TIMEOUT_SECONDS": str(settings.tool_timeout_seconds),
            "ASSISTANT_RUN_TIMEOUT_SECONDS": str(settings.run_timeout_seconds),
            "ASSISTANT_LLM_MAX_RETRIES": str(settings.llm_max_retries),
            "ASSISTANT_LLM_RETRY_BASE_DELAY_SECONDS": str(
                settings.llm_retry_base_delay_seconds
            ),
            "ASSISTANT_LLM_TEMPERATURE": str(settings.llm_temperature),
            "ASSISTANT_MAX_STEPS": str(settings.max_steps),
            "ASSISTANT_MAX_TOOL_CALLS_PER_STEP": str(settings.max_tool_calls_per_step),
            "ASSISTANT_MAX_TOTAL_TOOL_CALLS": str(settings.max_total_tool_calls),
            "ASSISTANT_MAX_TOOL_RESULT_CHARS": str(settings.max_tool_result_chars),
            "ASSISTANT_MAX_REPEATED_TOOL_CALLS": str(settings.max_repeated_tool_calls),
            "ASSISTANT_MAX_HISTORY_MESSAGES": str(settings.max_history_messages),
            "ASSISTANT_MAX_COST_USD_PER_RUN": str(settings.max_cost_usd_per_run),
            "ASSISTANT_MAX_TOKENS_PER_RUN": str(settings.max_tokens_per_run),
            "ASSISTANT_MAX_MESSAGE_CHARS": str(settings.max_message_chars),
            "ASSISTANT_CHAT_RATE_LIMIT_PER_MINUTE": str(
                settings.chat_rate_limit_per_minute
            ),
            "ASSISTANT_TOOL_RATE_LIMIT_PER_MINUTE": str(
                settings.tool_rate_limit_per_minute
            ),
            "ASSISTANT_DAILY_COST_LIMIT_USD": str(settings.daily_cost_limit_usd),
            "ASSISTANT_BUDGET_RESERVATION_TTL_SECONDS": str(
                settings.budget_reservation_ttl_seconds
            ),
            "ASSISTANT_APPROVAL_TTL_MINUTES": str(settings.approval_ttl_minutes),
            "ASSISTANT_REDACT_PII": "true" if settings.redact_pii else "false",
            "ASSISTANT_METRICS_ENABLED": "true" if settings.metrics_enabled else "false",
            "ASSISTANT_MAX_REQUEST_BYTES": str(settings.max_request_bytes),
        }
    )
    if settings.oidc_jwks_url:
        env["ASSISTANT_OIDC_JWKS_URL"] = settings.oidc_jwks_url
    if settings.oidc_issuer:
        env["ASSISTANT_OIDC_ISSUER"] = settings.oidc_issuer
    if settings.oidc_audience:
        env["ASSISTANT_OIDC_AUDIENCE"] = settings.oidc_audience
    if settings.oidc_algorithms:
        env["ASSISTANT_OIDC_ALGORITHMS"] = ",".join(settings.oidc_algorithms)
    env["ASSISTANT_OIDC_SUBJECT_CLAIM"] = settings.oidc_subject_claim
    env["ASSISTANT_OIDC_EMAIL_CLAIM"] = settings.oidc_email_claim
    env["ASSISTANT_OIDC_NAME_CLAIM"] = settings.oidc_name_claim
    env["ASSISTANT_OIDC_JWKS_CACHE_SECONDS"] = str(settings.oidc_jwks_cache_seconds)
    if settings.openai_api_key:
        env["OPENAI_API_KEY"] = settings.openai_api_key
    if settings.openai_base_url:
        env["OPENAI_BASE_URL"] = settings.openai_base_url
    if settings.llm_max_output_tokens is not None:
        env["ASSISTANT_LLM_MAX_OUTPUT_TOKENS"] = str(settings.llm_max_output_tokens)
    if settings.cors_origins:
        env["ASSISTANT_CORS_ORIGINS"] = ",".join(settings.cors_origins)

    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "enterprise_assistant.server"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + startup_timeout
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(
                        f"server exited with code {process.returncode}:\n{_tail(log_path)}"
                    )
                try:
                    with urllib.request.urlopen(f"{base_url}/healthz", timeout=1) as response:
                        if response.status == 200:
                            break
                except (urllib.error.URLError, TimeoutError, ConnectionError):
                    time.sleep(0.1)
            else:
                raise RuntimeError(
                    f"server did not become healthy within {startup_timeout}s:\n{_tail(log_path)}"
                )
            yield base_url
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
