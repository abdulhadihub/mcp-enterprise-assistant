from __future__ import annotations

import pytest

from enterprise_assistant.crm import CrmStore, InvalidStage, NotFound


def test_search_contacts_is_filtered_by_ownership(services, users):
    store = services.crm
    alice = store.search_contacts(users["u_alice"], "Acme")[0]
    bob = store.search_contacts(users["u_bob"], "Acme")[0]
    carol = store.search_contacts(users["u_carol"], "Acme")[0]
    admin = store.search_contacts(users["u_admin"], "Acme")[0]

    assert {row["id"] for row in alice} == {"ct_1001", "ct_1002"}
    assert bob == []
    assert {row["id"] for row in carol} == {"ct_1001", "ct_1002"}
    assert admin == []


def test_search_contacts_is_paginated_and_counts_total(services, users):
    items, total = services.crm.search_contacts(users["u_alice"], "Acme", limit=1, offset=1)
    assert total == 2
    assert len(items) == 1
    assert items[0]["id"] == "ct_1002"


def test_search_treats_like_wildcards_as_literal(services, users):
    items, total = services.crm.search_contacts(users["u_alice"], "%")
    assert items == []
    assert total == 0


def test_hidden_contact_looks_not_found(services, users):
    with pytest.raises(NotFound) as excinfo:
        services.crm.get_contact(users["u_bob"], "ct_1001")
    assert excinfo.value.reason == "not_visible"

    assert services.crm.get_contact(users["u_alice"], "ct_1001")["name"] == "Camille Rousseau"
    assert services.crm.get_contact(users["u_carol"], "ct_1001")["name"] == "Camille Rousseau"
    with pytest.raises(NotFound):
        services.crm.get_contact(users["u_alice"], "ct_missing")


def test_funding_is_filtered_by_ownership(services, users):
    assert services.crm.list_funding_opportunities(users["u_alice"])[1] == 3
    assert services.crm.list_funding_opportunities(users["u_bob"])[1] == 2
    assert services.crm.list_funding_opportunities(users["u_carol"])[1] == 7
    assert services.crm.list_funding_opportunities(users["u_dave"])[1] == 0
    assert services.crm.list_funding_opportunities(users["u_admin"])[1] == 0


def test_listing_filters_stage_and_active_only(services, users):
    active_items, active_total = services.crm.list_funding_opportunities(
        users["u_carol"], active_only=True
    )
    assert active_total == 6
    assert all(item["is_active"] for item in active_items)

    awarded_items, awarded_total = services.crm.list_funding_opportunities(
        users["u_carol"], stage="awarded"
    )
    assert awarded_total == 1
    assert awarded_items[0]["id"] == "fo_2005"


def test_list_funding_opportunities_is_paginated(services, users):
    items, total = services.crm.list_funding_opportunities(
        users["u_carol"], limit=2, offset=1
    )
    assert total == 7
    assert len(items) == 2


def test_listing_a_hidden_organisation_is_not_found(services, users):
    with pytest.raises(NotFound) as excinfo:
        services.crm.list_funding_opportunities(users["u_bob"], "org_acme")
    assert excinfo.value.reason == "not_visible"


def test_invalid_stage_is_rejected(services, users):
    with pytest.raises(InvalidStage):
        services.crm.list_funding_opportunities(users["u_alice"], stage="imaginary")


def test_stage_changes_are_not_available_from_the_read_store(services, users):
    assert not hasattr(CrmStore, "update_funding_stage")
    # The proposal/approval service is the only write path.
    assert not hasattr(services.crm, "update_funding_stage")
