"""Immutable amendments and scoped, single-use replacement offers."""

import json
import unicodedata
from dataclasses import asdict, replace
from datetime import date, datetime
from decimal import Decimal, localcontext
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.orm import Session

from y3management.contracts import Rejected
from y3management.iam.public import Caller
from y3management.workforce.performances import SEOUL
from y3management.workforce.public import (
    ActionReceipt,
    AdditionalAmounts,
    ClosingPerformance,
    ClosingSupport,
    OfferSource,
    PerformanceAction,
    PerformanceEvent,
    PerformanceLink,
    PerformanceOffer,
    PerformanceReceipt,
    PerformanceState,
    TrainerIdentityFact,
)
from y3management.workforce.validation import exact_won


def content(value: str) -> str:
    if not value.strip() or any(unicodedata.category(c) in {"Cc", "Cs"} for c in value):
        raise Rejected(422, "invalid_request")
    return value.strip()


def record(r: Row[Any]) -> PerformanceReceipt:
    return PerformanceReceipt(
        r.id,
        r.trainer_id,
        r.occurred_on,
        r.month,
        r.description,
        r.won,
        r.cost_branch,
        r.cost_branch_name,
        r.recorded_at.astimezone(SEOUL),
    )


def state(r: Row[Any]) -> PerformanceState:
    return PerformanceState(
        record(r), r.version, r.kind, r.source_version, r.changed_at.astimezone(SEOUL)
    )


_COLUMNS = """id,trainer_id,occurred_on,month,description,amount_won::text AS won,
             cost_branch,cost_branch_name,recorded_at"""
_STATE = (
    "SELECT "
    + _COLUMNS
    + ",version,kind,source_version,changed_at FROM workforce_performance_states"
)


class Corrections:
    def __init__(self, session: Session) -> None:
        self.s = session

    def closing_additional(
        self, org: UUID, trainer: UUID, month: date
    ) -> tuple[tuple[ClosingSupport, ...], tuple[ClosingPerformance, ...]]:
        args = {"o": org, "t": trainer, "m": month}
        support = self.s.execute(
            text("""SELECT e.session_id,e.version,v.operation_id,
            e.amount_won::text,e.performed_branch,e.recorded_at,v.reason
          FROM workforce_effective_support_amounts e JOIN workforce_support_amount_versions v
          USING(organization_id,session_id,version)
          WHERE e.organization_id=:o AND e.trainer_id=:t AND e.month=:m ORDER BY e.session_id"""),
            args,
        )
        others = self.s.execute(
            text("""SELECT e.id,e.occurred_on,e.amount_won::text,e.description,
            e.cost_branch,e.version,coalesce(a.id,e.id),e.changed_at,p.known_from,p.known_until,
            e.source_version,p.source_at,p.source_move,p.source_origin,p.end_move,a.reason
          FROM workforce_performance_states e JOIN workforce_additional_performances p
            USING(organization_id,id) LEFT JOIN workforce_performance_actions a
            ON (a.organization_id,a.source_id,a.version)=(e.organization_id,e.id,e.version)
          WHERE e.organization_id=:o AND e.trainer_id=:t AND e.month=:m
            AND e.kind IN ('original','edit') ORDER BY e.id"""),
            args,
        )
        return tuple(ClosingSupport(*r) for r in support), tuple(
            ClosingPerformance(*r) for r in others
        )

    def monthly_amounts(self, org: UUID, trainer: UUID, month: date) -> AdditionalAmounts:
        # NUMERIC permits 131072 integer digits per entry. Two SUMs over 32-digit
        # limbs fit even at PostgreSQL's bigint row-count limit; the total may not.
        rows = self.s.execute(
            text("""SELECT source_kind,count(*) AS n,
          sum(div(amount_won,1e32::numeric))::text AS high,
          sum(mod(amount_won,1e32::numeric))::text AS low
          FROM workforce_effective_additional_performances
          WHERE organization_id=:o AND trainer_id=:t AND month=:m GROUP BY source_kind"""),
            {"o": org, "t": trainer, "m": month},
        )
        groups = {"SUPPORT": (0, "0"), "OTHER": (0, "0")}
        for row in rows:
            with localcontext() as context:
                context.prec = max(len(row.high) + 32, len(row.low)) + 1
                amount = Decimal(row.high).scaleb(32) + Decimal(row.low)
            groups[row.source_kind] = (row.n, format(amount, "f"))
        return AdditionalAmounts(*groups["SUPPORT"], *groups["OTHER"])

    def has_effective_performance(self, org: UUID, trainer: UUID, month: date) -> bool:
        return bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM workforce_effective_additional_performances
            WHERE organization_id=:o AND trainer_id=:t AND month=:m)"""),
                {"o": org, "t": trainer, "m": month},
            )
        )

    def canonical(self, cmd: PerformanceAction) -> PerformanceAction:
        kind = cmd.kind
        if (
            kind not in {"edit", "cancel", "offer", "replace", "claim", "redirect"}
            or (cmd.source_id is not None) != (kind != "claim")
            or (cmd.expected_version is not None) != (kind not in {"claim", "redirect"})
            or (cmd.expected_version is not None and not 0 <= cmd.expected_version < 2**63 - 1)
            or (cmd.reason is not None) != (kind != "claim")
            or (cmd.description is not None) != (kind in {"edit", "replace", "claim"})
            or (cmd.amount_won is not None) != (kind in {"edit", "replace", "claim"})
            or (cmd.replacement_trainer is not None) != (kind == "replace")
            or (cmd.occurred_on is not None) != (kind in {"replace", "claim"})
            or (cmd.destination is not None) != (kind in {"offer", "redirect"})
            or (cmd.offer_id is not None) != (kind in {"claim", "redirect"})
            or (cmd.choice is not None and kind not in {"replace", "claim"})
        ):
            raise Rejected(422, "invalid_request")
        if cmd.amount_won is not None and exact_won(cmd.amount_won) == "0":
            raise Rejected(422, "invalid_request")
        return replace(
            cmd,
            description=content(cmd.description) if cmd.description is not None else None,
            reason=content(cmd.reason) if cmd.reason is not None else None,
        )

    def digest(self, cmd: PerformanceAction, trainer: UUID) -> bytes:
        return sha256(
            json.dumps(
                [str(trainer), asdict(cmd)],
                sort_keys=True,
                default=str,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).digest()

    def state(self, org: UUID, trainer: UUID, record: UUID) -> PerformanceState:
        r = self.s.execute(
            text(_STATE + " WHERE organization_id=:o AND trainer_id=:t AND id=:id"),
            {"o": org, "t": trainer, "id": record},
        ).first()
        if r is None:
            raise Rejected(404, "not_found")
        return state(r)

    def original(self, org: UUID, trainer: UUID, record_id: UUID) -> PerformanceReceipt:
        r = self.s.execute(
            text(
                "SELECT "
                + _COLUMNS
                + """ FROM workforce_additional_performances
                WHERE organization_id=:o AND trainer_id=:t AND id=:id"""
            ),
            {"o": org, "t": trainer, "id": record_id},
        ).one()
        return record(r)

    def month(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[PerformanceState, ...]:
        rows = self.s.execute(
            text(
                _STATE
                + """ WHERE organization_id=:o AND trainer_id=:t AND month=:m
             ORDER BY occurred_on DESC,recorded_at DESC,id LIMIT :n OFFSET :start"""
            ),
            {"o": org, "t": trainer, "m": month, "n": limit, "start": offset},
        )
        return tuple(state(r) for r in rows)

    def events(
        self, org: UUID, source: UUID, offset: int, limit: int
    ) -> tuple[PerformanceEvent, ...]:
        rows = self.s.execute(
            text("""SELECT a.version,a.kind,a.description,a.amount_won::text AS won,
             coalesce(previous.description,p.description) AS before_description,
             coalesce(previous.amount_won,p.amount_won)::text AS before_won,a.reason,
             a.destination,a.prior_destination,a.actor_id,a.recorded_at
             FROM workforce_performance_actions a JOIN workforce_additional_performances p
               ON (p.organization_id,p.id)=(a.organization_id,a.source_id)
             LEFT JOIN LATERAL (SELECT e.description,e.amount_won
                FROM workforce_performance_actions e
                WHERE (e.organization_id,e.source_id)=(a.organization_id,a.source_id)
                  AND e.kind='edit' AND (a.version IS NULL OR e.version<a.version)
                ORDER BY e.version DESC LIMIT 1) previous ON true
             WHERE a.organization_id=:o AND a.source_id=:id AND a.kind<>'claim'
             ORDER BY a.recorded_at DESC,a.version DESC NULLS FIRST,a.id LIMIT :n OFFSET :start"""),
            {"o": org, "id": source, "n": limit, "start": offset},
        )
        return tuple(
            PerformanceEvent(
                r.version,
                r.kind,
                r.before_description,
                r.before_won,
                r.description,
                r.won,
                r.reason,
                r.destination,
                r.prior_destination,
                r.actor_id,
                r.recorded_at.astimezone(SEOUL),
            )
            for r in rows
        )

    def links(
        self, org: UUID, record: UUID
    ) -> tuple[str | None, tuple[PerformanceLink, ...], PerformanceOffer | None]:
        rows = self.s.execute(
            text("""SELECT a.kind,a.source_id,a.source_trainer,a.id,a.destination,
               NOT EXISTS(SELECT FROM workforce_performance_actions c WHERE
               (c.organization_id,c.offer_id)=(a.organization_id,a.id)) AS unused,
             a.replacement_id,a.replacement_trainer FROM workforce_performance_actions a
             WHERE a.organization_id=:o AND (a.source_id=:r OR a.replacement_id=:r)
               AND a.kind IN ('offer','redirect','replace','claim') ORDER BY a.recorded_at,a.id"""),
            {"o": org, "r": record},
        ).all()
        links = []
        status = None
        offer = None
        for r in rows:
            if r.source_id == record:
                if r.replacement_id is not None:
                    status = "replaced"
                    links.append(PerformanceLink(r.replacement_trainer, r.replacement_id))
                elif r.unused:
                    status = "pending"
                    offer = PerformanceOffer(r.id, r.destination)
            elif r.replacement_id == record:
                status = status or "replacement"
                links.append(PerformanceLink(r.source_trainer, r.source_id))
        return status, tuple(links), offer

    def offers(
        self, org: UUID, branch: UUID | None, offset: int, limit: int
    ) -> tuple[PerformanceOffer, ...]:
        rows = self.s.execute(
            text("""SELECT a.id,a.destination FROM workforce_performance_actions a
            WHERE a.organization_id=:o AND a.kind IN ('offer','redirect')
             AND (CAST(:b AS uuid) IS NULL OR a.destination=:b)
             AND NOT EXISTS (SELECT FROM workforce_performance_actions c
                 WHERE (c.organization_id,c.offer_id)=(a.organization_id,a.id))
            ORDER BY a.recorded_at,a.id LIMIT :n OFFSET :start"""),
            {"o": org, "b": branch, "n": limit, "start": offset},
        )
        return tuple(PerformanceOffer(r.id, r.destination) for r in rows)

    def offer(
        self, org: UUID, ident: UUID, *, dest: UUID | None = None, source: UUID | None = None
    ) -> OfferSource:
        r = self.s.execute(
            text("""SELECT a.id,a.source_id,a.source_trainer,a.destination,a.recorded_at,a.kind,
            EXISTS(SELECT FROM workforce_performance_actions c
              WHERE (c.organization_id,c.offer_id)=(a.organization_id,a.id)) AS used
            FROM workforce_performance_actions a WHERE a.organization_id=:o AND a.id=:id
              AND a.kind IN ('offer','redirect')
              AND (CAST(:dest AS uuid) IS NULL OR a.destination=:dest)
              AND (CAST(:source AS uuid) IS NULL OR a.source_id=:source) FOR UPDATE OF a"""),
            {"o": org, "id": ident, "dest": dest, "source": source},
        ).first()
        if r is None or r.used:
            raise Rejected(404, "not_found")
        return OfferSource(
            r.id, r.source_id, r.source_trainer, r.destination, r.recorded_at, r.kind
        )

    def receipt(
        self, caller: Caller, trainer: UUID, op: UUID, digest: bytes | None = None
    ) -> ActionReceipt | None:
        r = self.s.execute(
            text("""SELECT id,kind,request_digest FROM workforce_performance_actions
            WHERE organization_id=:o AND actor_id=:actor AND id=:id
              AND CASE WHEN kind='claim' THEN replacement_trainer ELSE source_trainer END=:t"""),
            {"o": caller.organization_id, "actor": caller.account_id, "id": op, "t": trainer},
        ).first()
        if r is None:
            return None
        if digest is not None and bytes(r.request_digest) != digest:
            raise Rejected(409, "operation_conflict")
        return ActionReceipt(r.id, r.kind)

    def closed(self, caller: Caller, trainer: UUID, op: UUID) -> bool:
        return bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM workforce_closed_performance_actions
            WHERE organization_id=:o AND actor_id=:a AND trainer_id=:t AND id=:op)"""),
                {"o": caller.organization_id, "a": caller.account_id, "t": trainer, "op": op},
            )
        )

    def close(self, caller: Caller, trainer: UUID, op: UUID) -> bool:
        return (
            self.s.scalar(
                text("""INSERT INTO workforce_closed_performance_actions
            (organization_id,actor_id,trainer_id,id) VALUES(:o,:a,:t,:op)
            ON CONFLICT DO NOTHING RETURNING id"""),
                {"o": caller.organization_id, "a": caller.account_id, "t": trainer, "op": op},
            )
            is not None
        )

    def append(
        self,
        caller: Caller,
        fact: TrainerIdentityFact,
        cmd: PerformanceAction,
        source: UUID,
        source_trainer: UUID,
        at: datetime,
        digest: bytes,
        prior: OfferSource | None,
    ) -> ActionReceipt:
        kind = cmd.kind
        result = self.s.scalar(
            text("""INSERT INTO workforce_performance_actions
             (organization_id,id,kind,source_id,source_trainer,version,actor_id,actor_role,actor_branch,
              managed_home,reason,description,amount_won,replacement_trainer,replacement_id,
              destination,offer_id,prior_kind,prior_destination,recorded_at,request_digest)
             VALUES(:o,:id,:k,:source,:source_t,:v,:actor,:role,:ctx,:home,:reason,:description,
              CAST(:won AS numeric),:new_t,:new_id,:dest,:offer,:prior_kind,
              :prior_destination,:at,:digest)
              ON CONFLICT DO NOTHING RETURNING id"""),
            {
                "o": caller.organization_id,
                "id": cmd.operation_id,
                "k": kind,
                "source": source,
                "source_t": source_trainer,
                "v": cmd.expected_version + 1 if cmd.expected_version is not None else None,
                "actor": caller.account_id,
                "role": "MASTER" if caller.master else "BRANCH_ADMIN",
                "ctx": None if caller.master else caller.branch_id,
                "home": fact.home_branch_id,
                "reason": cmd.reason,
                "description": cmd.description if kind == "edit" else None,
                "won": cmd.amount_won if kind == "edit" else None,
                "new_t": fact.trainer_id if kind == "claim" else cmd.replacement_trainer,
                "new_id": cmd.operation_id if kind in {"replace", "claim"} else None,
                "dest": fact.home_branch_id if kind == "claim" else cmd.destination,
                "offer": cmd.offer_id,
                "prior_kind": prior.kind if prior else None,
                "prior_destination": prior.destination if prior else None,
                "at": at,
                "digest": digest,
            },
        )
        if result is None:
            raise Rejected(409, "operation_conflict")
        return ActionReceipt(cmd.operation_id, kind)
