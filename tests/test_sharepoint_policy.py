from __future__ import annotations

import pytest

from enterprise_assistant.crm import NotFound
from enterprise_assistant.sharepoint import UnknownPrincipal


def test_search_excludes_documents_outside_the_users_acl(services, users):
    store = services.sharepoint
    alice = {d["id"] for d in store.search_documents(users["u_alice"], "Acme")[0]}
    bob = {d["id"] for d in store.search_documents(users["u_bob"], "Acme")[0]}
    admin = store.search_documents(users["u_admin"], "Acme")[0]

    assert alice == {"doc_3001", "doc_3002", "doc_3008"}
    assert bob == {"doc_3001", "doc_3008"}
    assert admin == []


def test_search_is_paginated_and_counts_total(services, users):
    items, total = services.sharepoint.search_documents(
        users["u_alice"], "Acme", limit=1, offset=1
    )
    assert total == 3
    assert len(items) == 1


def test_explicit_document_access_is_denied_for_other_users(services, users):
    with pytest.raises(NotFound) as excinfo:
        services.sharepoint.get_document(users["u_bob"], "doc_3002")
    assert excinfo.value.reason == "not_visible"

    assert "data residency" in services.sharepoint.get_document(users["u_alice"], "doc_3002")["content"]
    assert "data residency" in services.sharepoint.get_document(users["u_carol"], "doc_3002")["content"]


def test_role_groups_gate_restricted_documents(services, users):
    with pytest.raises(NotFound):
        services.sharepoint.get_document(users["u_alice"], "doc_3006")

    assert services.sharepoint.get_document(users["u_carol"], "doc_3006")["title"] == "Compensation review 2027"
    assert services.sharepoint.search_documents(users["u_dave"], "compensation")[0] == []
    assert services.sharepoint.get_document(users["u_dave"], "doc_3007")["title"] == "Support escalation matrix"


def test_document_content_is_truncated_when_longer_than_limit(services, users):
    result = services.sharepoint.get_document(users["u_alice"], "doc_3002", max_chars=20)
    assert result["truncated"] is True
    assert len(result["content"]) == 20


def test_acl_grant_and_revoke_take_effect(services, users):
    store = services.sharepoint
    assert store.grant_access("doc_3006", "user:u_bob") is True
    assert store.grant_access("doc_3006", "user:u_bob") is False
    assert "compensation" in store.get_document(users["u_bob"], "doc_3006")["title"].lower()

    assert store.revoke_access("doc_3006", "user:u_bob") is True
    with pytest.raises(NotFound):
        store.get_document(users["u_bob"], "doc_3006")


def test_acl_rejects_unknown_principals_and_documents(services):
    with pytest.raises(UnknownPrincipal):
        services.sharepoint.grant_access("doc_3006", "user:nobody")
    with pytest.raises(NotFound):
        services.sharepoint.grant_access("doc_missing", "group:research")
    with pytest.raises(ValueError):
        services.sharepoint.grant_access("doc_3006", "not-a-principal")
