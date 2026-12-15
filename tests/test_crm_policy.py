from __future__ import annotations

import pytest

from enterprise_assistant.config import load_settings
from enterprise_assistant.crm import CrmStore, InvalidStage, NotFound


@pytest.fixture
def store() -> CrmStore:
    return CrmStore.from_file(load_settings().crm_seed_path)


def test_search_contacts_is_filtered_by_ownership(store, users):
    alice_ids = {row["id"] for row in store.search_contacts(users["u_alice"], "Acme")}
    bob_ids = {row["id"] for row in store.search_contacts(users["u_bob"], "Acme")}
    carol_ids = {row["id"] for row in store.search_contacts(users["u_carol"], "Acme")}

    assert alice_ids == {"ct_1001", "ct_1002"}
    assert bob_ids == set()
    assert carol_ids == {"ct_1001", "ct_1002"}


def test_hidden_contact_looks_not_found(store, users):
    with pytest.raises(NotFound) as excinfo:
        store.get_contact(users["u_bob"], "ct_1001")
    assert excinfo.value.reason == "not_visible"

    # The same record is visible to its owner and to a manager.
    assert store.get_contact(users["u_alice"], "ct_1001")["name"] == "Camille Rousseau"
    assert store.get_contact(users["u_carol"], "ct_1001")["name"] == "Camille Rousseau"


def test_opportunities_are_filtered_by_ownership(store, users):
    assert len(store.list_opportunities(users["u_alice"])) == 3
    assert len(store.list_opportunities(users["u_bob"])) == 2
    assert len(store.list_opportunities(users["u_carol"])) == 6
    assert store.list_opportunities(users["u_dave"]) == []


def test_listing_a_hidden_account_is_not_found(store, users):
    with pytest.raises(NotFound):
        store.list_opportunities(users["u_bob"], "acc_acme")


def test_update_stage_requires_visibility_and_ownership(store, users):
    with pytest.raises(NotFound):
        store.update_opportunity_stage(users["u_bob"], "op_2001", "negotiation")

    updated = store.update_opportunity_stage(users["u_alice"], "op_2001", "negotiation")
    assert updated["stage"] == "negotiation"

    # A sales manager can update an opportunity they do not own.
    assert store.update_opportunity_stage(users["u_carol"], "op_2001", "won")["stage"] == "won"


def test_invalid_stage_is_rejected(store, users):
    with pytest.raises(InvalidStage):
        store.update_opportunity_stage(users["u_alice"], "op_2001", "imaginary")
