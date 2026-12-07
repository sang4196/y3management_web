"""Durable Trainer/month state, shared by registration and future settlement writers."""

from datetime import date
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected


class Settlement:
    def __init__(self, session: Session) -> None:
        self.s = session

    def require_unfinalized_month(self, org: UUID, trainer: UUID, month: date) -> None:
        status = self.s.scalar(
            text("""SELECT status FROM settlement_months WHERE organization_id=:o
           AND trainer_id=:t AND month=:m"""),
            {"o": org, "t": trainer, "m": month},
        )
        if status is not None and status != "UNFINALIZED":
            raise Rejected(409, "settlement_finalized")

    def lock_unfinalized_month(self, org: UUID, trainer: UUID, month: date) -> None:
        args = {"o": org, "t": trainer, "m": month}
        self.s.execute(
            text("""INSERT INTO settlement_months(organization_id,trainer_id,month,status)
              VALUES(:o,:t,:m,'UNFINALIZED') ON CONFLICT DO NOTHING"""),
            args,
        )
        status = self.s.scalar(
            text("""SELECT status FROM settlement_months WHERE organization_id=:o
              AND trainer_id=:t AND month=:m FOR UPDATE"""),
            args,
        )
        if status != "UNFINALIZED":
            raise Rejected(409, "settlement_finalized")
