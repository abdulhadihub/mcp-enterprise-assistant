from __future__ import annotations

from enterprise_assistant.directory import Directory
from enterprise_assistant.services import build_services


def test_data_survives_a_new_process_bound_database(settings, services, users):
    alice = users["u_alice"]
    proposal = services.approvals.propose(
        alice, funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )

    # Simulate a fresh worker/process opening the same database file.
    restarted = build_services(settings, seed=False)
    try:
        alice_after = Directory(restarted.database).get("u_alice")
        approvals = restarted.approvals.list_for_user(alice_after, status="pending")
        assert [approval["id"] for approval in approvals] == [proposal["id"]]
        executed = restarted.approvals.approve(alice_after, proposal["id"])
        assert executed["status"] == "executed"
        with restarted.database.session() as session:
            from enterprise_assistant.schema import FundingOpportunity

            assert session.get(FundingOpportunity, "fo_2001").stage == "submitted"
    finally:
        restarted.database.dispose()
