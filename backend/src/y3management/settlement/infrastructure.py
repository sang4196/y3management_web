"""Durable Trainer/month state, shared by registration and future settlement writers."""

import hmac
import json
from datetime import date, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.settlement.monthly_base import MonthlyBases
from y3management.settlement.public import ClosingReview


class Settlement(MonthlyBases):
    def __init__(self, session: Session, key: bytes) -> None:
        super().__init__(session)
        self.key = key

    def review_token(
        self, caller: Caller, home: UUID, t: UUID, m: date, facts: dict[str, Any]
    ) -> str:
        data = json.dumps(
            [
                "first-monthly-close-v1",
                str(caller.organization_id),
                str(caller.account_id),
                "MASTER" if caller.master else "BRANCH_ADMIN",
                str(home),
                str(t),
                m.isoformat(),
                facts,
            ],
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        return hmac.digest(self.key, data, "sha256").hex()

    def original(self, org: UUID, t: UUID, m: date) -> ClosingReview | None:
        r = self.s.execute(
            text("""SELECT facts,operation_id,actor_id,confirmed_at,review_token
          FROM settlement_initial_confirmations
          WHERE organization_id=:o AND trainer_id=:t AND month=:m"""),
            {"o": org, "t": t, "m": m},
        ).first()
        return (
            ClosingReview(
                "finalized",
                facts=r.facts,
                operation_id=r.operation_id,
                actor_id=r.actor_id,
                confirmed_at=r.confirmed_at.astimezone(ZoneInfo("Asia/Seoul")),
                review_token=r.review_token,
            )
            if r
            else None
        )

    def seal(
        self,
        caller: Caller,
        home: UUID,
        t: UUID,
        m: date,
        op: UUID,
        token: str,
        facts: dict[str, Any],
        at: datetime,
    ) -> ClosingReview:
        args = {
            "o": caller.organization_id,
            "t": t,
            "m": m,
            "op": op,
            "actor": caller.account_id,
            "role": "MASTER" if caller.master else "BRANCH_ADMIN",
            "branch": None if caller.master else caller.branch_id,
            "home": home,
            "at": at,
            "token": token,
            "facts": json.dumps(facts, ensure_ascii=False),
        }
        self.s.execute(
            text("""INSERT INTO settlement_initial_confirmations
          (organization_id,trainer_id,month,operation_id,actor_id,actor_role,actor_branch,current_home,
          confirmed_at,review_token,facts) VALUES(:o,:t,:m,:op,:actor,:role,:branch,:home,:at,
          :token,CAST(:facts AS jsonb))"""),
            args,
        )
        self.s.execute(
            text("""UPDATE settlement_months SET status='FINALIZED'
          WHERE organization_id=:o AND trainer_id=:t AND month=:m"""),
            args,
        )
        return ClosingReview(
            "finalized",
            facts=facts,
            operation_id=op,
            actor_id=caller.account_id,
            confirmed_at=at.astimezone(ZoneInfo("Asia/Seoul")),
            review_token=token,
        )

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
