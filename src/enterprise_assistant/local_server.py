"""Start the FastAPI/MCP server in a subprocess for a self-contained demo.

The server keeps its CRM state in memory, so every launch starts from the
seed files. Agent commands use this helper to run the whole stack with one
command; you can also run ``python -m enterprise_assistant.server`` yourself.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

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
def run_local_server(settings: Settings, *, startup_timeout: float = 20.0) -> Iterator[str]:
    """Run the server on a free port and yield its base URL."""

    port = _free_port()
    settings.runs_dir.mkdir(parents=True, exist_ok=True)
    log_path = settings.runs_dir / "server.log"

    env = os.environ.copy()
    env.update(
        {
            "ASSISTANT_HOST": "127.0.0.1",
            "ASSISTANT_PORT": str(port),
            "ASSISTANT_DATA_DIR": str(settings.data_dir),
            "ASSISTANT_RUNS_DIR": str(settings.runs_dir),
            "ASSISTANT_JWT_SECRET": settings.jwt_secret,
            "ASSISTANT_JWT_ISSUER": settings.jwt_issuer,
            "ASSISTANT_JWT_AUDIENCE": settings.jwt_audience,
        }
    )

    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "enterprise_assistant.server"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        base_url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + startup_timeout
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(
                        f"server exited with code {process.returncode}:\n{_tail(log_path)}"
                    )
                try:
                    with urllib.request.urlopen(f"{base_url}/health", timeout=1) as response:
                        if response.status == 200:
                            break
                except (urllib.error.URLError, TimeoutError, ConnectionError):
                    time.sleep(0.15)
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
