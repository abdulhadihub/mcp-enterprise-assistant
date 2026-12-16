from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from enterprise_assistant.budget import BudgetGuard
from enterprise_assistant.schema import CostReservation


def test_budget_reservation_is_released_and_blocks_when_exhausted(settings, services):
    guard = BudgetGuard(
        services.database,
        replace(
            settings,
            daily_cost_limit_usd=1.0,
            max_cost_usd_per_run=0.6,
            budget_reservation_ttl_seconds=60,
        ),
    )
    first = guard.reserve("u_alice", 0.6)
    assert first.allowed and first.reservation_id
    assert first.run_cost_limit_usd == 0.6

    second = guard.reserve("u_alice", 0.6)
    assert second.allowed
    assert second.run_cost_limit_usd == 0.4

    denied = guard.reserve("u_alice", 0.6)
    assert not denied.allowed

    guard.release(second.reservation_id)
    third = guard.reserve("u_alice", 0.6)
    assert third.allowed
    assert third.run_cost_limit_usd == 0.4

    guard.release(first.reservation_id)
    guard.release(third.reservation_id)
    with services.database.session() as session:
        assert session.query(CostReservation).count() == 0


def test_concurrent_reservations_never_exceed_the_limit(settings, services):
    guard = BudgetGuard(
        services.database,
        replace(
            settings,
            daily_cost_limit_usd=1.0,
            max_cost_usd_per_run=0.25,
            budget_reservation_ttl_seconds=60,
        ),
    )

    def attempt(_: int) -> bool:
        return guard.reserve("u_alice", 0.25).allowed

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sum(results) == 4
    with services.database.session() as session:
        reserved = sum(row.amount_usd for row in session.query(CostReservation))
    assert reserved == 1.0
