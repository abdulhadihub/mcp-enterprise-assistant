from __future__ import annotations

import httpx
import pytest

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def test_health_and_readiness_are_public(live):
    with httpx.Client(base_url=live.mcp_base_url, timeout=5) as client:
        health = client.get("/healthz")
        ready = client.get("/readyz")
        metrics = client.get("/metrics")
    assert health.status_code == 200
    assert ready.status_code == 200 and ready.json()["status"] == "ready"
    assert metrics.status_code == 200
    assert "assistant_runs_recorded" in metrics.text


@pytest.mark.parametrize("path", ["/crm/mcp", "/sharepoint/mcp"])
def test_mcp_endpoint_rejects_missing_or_invalid_token(live, path):
    with httpx.Client(base_url=live.mcp_base_url, timeout=5) as client:
        missing = client.post(path, content=b"{}", headers=MCP_HEADERS)
        invalid = client.post(
            path,
            content=b"{}",
            headers={**MCP_HEADERS, "Authorization": "Bearer not-a-real-token"},
        )
    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert "request_id" not in missing.text  # MCP boundary returns a minimal error


def test_api_requires_a_bearer_token_and_returns_db_roles(live, token_for):
    with httpx.Client(base_url=live.mcp_base_url, timeout=5) as client:
        missing = client.get("/api/v1/me")
        invalid = client.get("/api/v1/me", headers={"Authorization": "Bearer nope"})
        valid = client.get(
            "/api/v1/me", headers={"Authorization": f"Bearer {token_for('u_alice')}"}
        )
    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert valid.status_code == 200
    body = valid.json()
    assert body["id"] == "u_alice"
    assert body["roles"] == ["researcher"]
    assert body["groups"] == ["emea", "research"]
    assert "external_id" in body


def test_api_responses_carry_security_headers_and_request_id(live, token_for):
    with httpx.Client(base_url=live.mcp_base_url, timeout=5) as client:
        response = client.get(
            "/api/v1/me",
            headers={
                "Authorization": f"Bearer {token_for('u_alice')}",
                "X-Request-ID": "test-request-1",
            },
        )
    assert response.headers["x-request-id"] == "test-request-1"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_validation_errors_have_a_stable_shape(live, token_for):
    with httpx.Client(base_url=live.mcp_base_url, timeout=5) as client:
        response = client.post(
            "/api/v1/chat",
            headers={"Authorization": f"Bearer {token_for('u_alice')}"},
            json={"message": ""},
        )
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "validation_error"
    assert body["request_id"]


def test_request_body_limit_applies_to_declared_and_chunked_bodies(server_factory, token_for):
    with server_factory(max_request_bytes=100) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=5) as client:
            headers = {"Authorization": f"Bearer {token_for('u_alice')}"}
            declared = client.post(
                "/api/v1/chat", headers=headers, content=b"x" * 200
            )
            chunked = client.post(
                "/api/v1/chat",
                headers=headers,
                content=(chunk for chunk in (b"x" * 60 for _ in range(5))),
            )
    assert declared.status_code == 413
    assert declared.json()["error"] == "request_too_large"
    assert chunked.status_code == 413
    assert chunked.json()["error"] == "request_too_large"
