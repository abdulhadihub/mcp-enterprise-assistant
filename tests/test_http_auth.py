from __future__ import annotations

import urllib.error
import urllib.request

import pytest

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def test_health_is_public(live):
    with urllib.request.urlopen(f"{live.mcp_base_url}/health", timeout=5) as response:
        assert response.status == 200


def test_mcp_endpoint_rejects_missing_token(live):
    request = urllib.request.Request(
        f"{live.mcp_base_url}/crm/mcp",
        data=b"{}",
        headers=MCP_HEADERS,
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(request, timeout=5)
    assert excinfo.value.code == 401


def test_mcp_endpoint_rejects_invalid_token(live):
    request = urllib.request.Request(
        f"{live.mcp_base_url}/sharepoint/mcp",
        data=b"{}",
        headers={**MCP_HEADERS, "Authorization": "Bearer not-a-real-token"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(request, timeout=5)
    assert excinfo.value.code == 401
