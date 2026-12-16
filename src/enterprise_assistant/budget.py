"""Daily model cost budget with reservations."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text

from .config import Settings
from .db import Database
from .schema import CostReservation, Run

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reservation_id: str | None
    spent_usd: float
    reserved_usd: float
    limit_usd: float
    remaining_usd: float
    run_cost_limit_usd: float


class BudgetGuard:
    def __init__(self, database: Database, settings: Settings) -> None:
        self._database = database
        self._settings = settings

    def reserve(self, user_id: str, requested_usd: float) -> BudgetDecision:
        limit = self._settings.daily_cost_limit_usd
        now = datetime.now(UTC)
        with self._database.session() as session:
            # Lock the user row for this transaction.
            locked = session.execute(
                text("UPDATE users SET id = id WHERE id = :user_id"), {"user_id": user_id}
            )
            if locked.rowcount != 1:
                return BudgetDecision(False, None, 0.0, 0.0, max(0.0, limit), 0.0, 0.0)

            session.execute(
                delete(CostReservation).where(CostReservation.expires_at < now)
            )
            if limit <= 0:
                session.commit()
                return BudgetDecision(True, None, 0.0, 0.0, 0.0, float("inf"), 0.0)

            since = now - timedelta(days=1)
            spent = float(
                session.scalar(
                    select(func.coalesce(func.sum(Run.cost_usd), 0.0)).where(
                        Run.user_id == user_id, Run.created_at >= since
                    )
                )
                or 0.0
            )
            reserved = float(
                session.scalar(
                    select(func.coalesce(func.sum(CostReservation.amount_usd), 0.0)).where(
                        CostReservation.user_id == user_id,
                        CostReservation.expires_at > now,
                    )
                )
                or 0.0
            )
            remaining = max(0.0, limit - spent - reserved)
            if remaining <= 0:
                session.commit()
                return BudgetDecision(False, None, spent, reserved, limit, 0.0, 0.0)

            desired = requested_usd if requested_usd > 0 else remaining
            amount = min(desired, remaining)
            reservation = CostReservation(
                id=str(uuid.uuid4()),
                user_id=user_id,
                amount_usd=amount,
                created_at=now,
                expires_at=now
                + timedelta(seconds=max(1, self._settings.budget_reservation_ttl_seconds)),
            )
            session.add(reservation)
            session.commit()
            return BudgetDecision(
                True,
                reservation.id,
                spent,
                reserved,
                limit,
                remaining - amount,
                amount,
            )

    def release(self, reservation_id: str | None) -> None:
        if not reservation_id:
            return
        try:
            with self._database.session() as session:
                session.execute(
                    delete(CostReservation).where(CostReservation.id == reservation_id)
                )
                session.commit()
        except Exception:  # pragma: no cover - release is best-effort on shutdown
            logger.exception(
                "failed to release budget reservation",
                extra={"reservation_id": reservation_id},
            )
