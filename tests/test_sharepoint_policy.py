from __future__ import annotations

import pytest

from enterprise_assistant.config import load_settings
from enterprise_assistant.crm import NotFound
from enterprise_assistant.sharepoint import SharePointStore


@pytest.fixture
def store() -> SharePointStore:
    return SharePointStore.from_file(load_settings().sharepoint_seed_path)


def test_search_excludes_documents_outside_the_users_acl(store, users):
    alice_titles = {d["title"] for d in store.search_documents(users["u_alice"], "Acme")}
    bob_titles = {d["title"] for d in store.search_documents(users["u_bob"], "Acme")}

    assert alice_titles == {"Acme renewal proposal", "Acme security review"}
    assert bob_titles == {"Acme renewal proposal"}


def test_explicit_document_access_is_denied_for_other_users(store, users):
    with pytest.raises(NotFound) as excinfo:
        store.get_document(users["u_bob"], "doc_3002")
    assert excinfo.value.reason == "not_visible"

    assert "data residency" in store.get_document(users["u_alice"], "doc_3002")["content"]
    assert "data residency" in store.get_document(users["u_carol"], "doc_3002")["content"]


def test_role_groups_gate_restricted_documents(store, users):
    with pytest.raises(NotFound):
        store.get_document(users["u_alice"], "doc_3006")

    assert store.get_document(users["u_carol"], "doc_3006")["title"] == "Compensation review 2027"
    assert store.search_documents(users["u_dave"], "compensation") == []
    assert store.get_document(users["u_dave"], "doc_3007")["title"] == "Support escalation matrix"
