"""Completed PT, frozen payment, and the linked Pass ledger change."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime
from itertools import pairwise
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import HistoryFact, Rejected
from y3management.pt_operations.public import (
    ClosingTraining,
    FixedEvidence,
    OrdinaryPayment,
    PaymentPage,
    PriorTraining,
    RateEvidence,
    RecordingPass,
    TrainingReceipt,
    TrainingRecord,
)


class Recordings:
    def has_effective_training(self, org: UUID, trainer: UUID, month: date) -> bool:
        return bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM pt_effective_sessions
           WHERE organization_id=:o AND trainer_id=:t AND month=:m)"""),
                {"o": org, "t": trainer, "m": month},
            )
        )

    def __init__(self, session: Session) -> None:
        self.s = session

    def closing_training(
        self, org: UUID, trainer: UUID, month: date
    ) -> tuple[ClosingTraining, ...]:
        rows = self.s.execute(
            text("""SELECT s.id,s.slot_start,s.start_from,s.start_before,
          s.trainer_home,s.performed_branch,s.support_pending,s.recorded_at,
          encode(s.timing_digest,'hex'),s.pass_id,p.product_id,p.product_version,s.compensation_version
          FROM pt_effective_sessions s JOIN pt_passes p
            ON (p.organization_id,p.id)=(s.organization_id,s.pass_id)
          WHERE s.organization_id=:o AND s.trainer_id=:t AND s.month=:m ORDER BY s.id"""),
            {"o": org, "t": trainer, "m": month},
        )
        return tuple(ClosingTraining(*r) for r in rows)

    def monthly_payments(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> PaymentPage | None:
        # Only the type actually used for this payment crosses the PT boundary.
        shared = """ FROM pt_effective_sessions s
          LEFT JOIN pt_session_payments p
            ON (p.organization_id,p.session_id)=(s.organization_id,s.id)
          LEFT JOIN pt_passes b ON (b.organization_id,b.id)=(s.organization_id,s.pass_id)
          WHERE s.organization_id=:o AND s.trainer_id=:t AND s.month=:m AND NOT s.support_pending"""
        args = {"o": org, "t": trainer, "m": month, "offset": offset, "limit": limit}
        totals = self.s.execute(
            text(
                """SELECT count(*) AS n,coalesce(sum(p.amount_won),0)::text AS won,
          count(*) FILTER(WHERE p.session_id IS NULL OR b.id IS NULL
            OR b.payment_type<>p.payment_type
            OR p.amount_won<>CASE p.payment_type WHEN 'FIXED_AMOUNT' THEN s.fixed_amount_won
              ELSE 1000*div(b.price_won*s.rate_percent+b.purchased_sessions::numeric*100000-1,
                            b.purchased_sessions::numeric*100000) END) AS missing,
          encode(sha256(convert_to(coalesce(string_agg(s.id::text,',' ORDER BY s.id),''),'UTF8')),
            'hex') AS fingerprint"""
                + shared
            ),
            args,
        ).one()
        if totals.missing:
            return None
        pending = self.s.execute(
            text("""SELECT count(*) FROM pt_pending_support_sessions
          WHERE organization_id=:o AND trainer_id=:t AND month=:m"""),
            args,
        ).scalar_one()
        rows = self.s.execute(
            text(
                """SELECT s.id,s.slot_start,p.payment_type,p.amount_won::text AS won,
          CASE WHEN p.payment_type='RATE' THEN b.price_won::text END AS price,
          CASE WHEN p.payment_type='RATE' THEN b.purchased_sessions::text END AS sessions,
          CASE WHEN p.payment_type='RATE' THEN s.rate_percent END AS rate,
          CASE WHEN p.payment_type='FIXED_AMOUNT' THEN s.fixed_amount_won::text END AS fixed"""
                + shared
                + " ORDER BY s.slot_start DESC,s.id LIMIT :limit OFFSET :offset"
            ),
            args,
        )
        items = tuple(
            OrdinaryPayment(
                r.id,
                r.slot_start.astimezone(ZoneInfo("Asia/Seoul")),
                r.payment_type,
                RateEvidence(r.price, r.sessions, r.rate)
                if r.payment_type == "RATE"
                else FixedEvidence(r.fixed),
                r.won,
            )
            for r in rows
        )
        return PaymentPage(totals.n, totals.won, pending, totals.fingerprint, items)

    def operation_closed(self, org: UUID, actor: UUID, trainer: UUID, operation: UUID) -> bool:
        return bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM pt_training_closed_operations
              WHERE organization_id=:o AND actor_id=:a AND trainer_id=:t AND operation_id=:i)"""),
                {"o": org, "a": actor, "t": trainer, "i": operation},
            )
        )

    def close_operation(self, org: UUID, actor: UUID, trainer: UUID, operation: UUID) -> bool:
        return (
            self.s.scalar(
                text("""INSERT INTO pt_training_closed_operations
              (organization_id,actor_id,trainer_id,operation_id) VALUES(:o,:a,:t,:i)
              ON CONFLICT DO NOTHING RETURNING operation_id"""),
                {"o": org, "a": actor, "t": trainer, "i": operation},
            )
            is not None
        )

    def receipt(
        self, org: UUID, actor: UUID, trainer: UUID, operation: UUID, digest: bytes | None
    ) -> TrainingReceipt | None:
        row = self.s.execute(
            text("""SELECT id,slot_start,performed_branch,request_digest FROM pt_sessions
              WHERE organization_id=:o AND actor_id=:a AND trainer_id=:t AND id=:i"""),
            {"o": org, "a": actor, "t": trainer, "i": operation},
        ).first()
        if row is None:
            return None
        if digest is not None and digest != bytes(row.request_digest):
            raise Rejected(409, "operation_conflict")
        return TrainingReceipt(
            row.id, row.slot_start.astimezone(ZoneInfo("Asia/Seoul")), row.performed_branch
        )

    def prior_training(
        self, org: UUID, trainer: UUID, member: UUID, branch: UUID, slot: datetime
    ) -> PriorTraining | None:
        row = self.s.execute(
            text("""SELECT count(*) AS n, max(recorded_at) AS latest,
                sha256(convert_to(
                    string_agg(confirmation_nonce::text,',' ORDER BY id),'UTF8')) AS digest
              FROM pt_effective_sessions WHERE organization_id=:org AND trainer_id=:trainer
                AND member_id=:member AND performed_branch=:branch AND slot_start=:slot"""),
            {"org": org, "trainer": trainer, "member": member, "branch": branch, "slot": slot},
        ).one()
        if not row.n:
            return None
        return PriorTraining(
            row.n, row.latest.astimezone(ZoneInfo("Asia/Seoul")), bytes(row.digest)
        )

    def passes_for_training(
        self, org: UUID, member: UUID, start: datetime, end: datetime
    ) -> tuple[RecordingPass, ...]:
        args = {"o": org, "m": member, "start": start, "end": end}
        count = self.s.scalar(
            text("""SELECT count(*) FROM pt_passes WHERE organization_id=:o AND member_id=:m
              AND issued_at<:end"""),
            args,
        )
        headlines = self.s.execute(
            text("""SELECT p.id,p.issued_at,p.payment_type,p.price_won,p.purchased_sessions,
                     s.current_version AS state_version,b.current_version AS balance_version
              FROM pt_passes p
              JOIN pt_pass_state_heads s ON (s.organization_id,s.pass_id)=(p.organization_id,p.id)
              JOIN pt_pass_balance_heads b ON (b.organization_id,b.pass_id)=(p.organization_id,p.id)
              JOIN pt_pass_assignment_heads a
                ON (a.organization_id,a.pass_id)=(p.organization_id,p.id)
              WHERE p.organization_id=:o AND p.member_id=:m AND p.issued_at<:end
              ORDER BY p.id FOR UPDATE OF s,b,a"""),
            args,
        ).all()
        if count != len(headlines):
            raise Rejected(409, "history_unconfirmed")
        if not headlines:
            return ()
        ids = [row.id for row in headlines]
        assignment = self._history(org, ids, start, end, "assignment", "v.trainer_id", UUID)
        status = self._history(
            org, ids, start, end, "state", "v.manual_expired", lambda value: value == "true"
        )
        balance = self._history(org, ids, start, end, "balance", "trunc(v.remaining)", int)
        return tuple(
            RecordingPass(
                row.id,
                row.issued_at,
                row.payment_type,
                int(row.price_won),
                row.purchased_sessions,
                assignment[row.id],
                status[row.id],
                balance[row.id],
                row.state_version,
                row.balance_version,
            )
            for row in headlines
        )

    def _history[T](
        self,
        org: UUID,
        ids: list[UUID],
        start: datetime,
        end: datetime,
        kind: Literal["assignment", "state", "balance"],
        value: str,
        convert: Callable[[str], T],
    ) -> dict[UUID, tuple[HistoryFact[T], ...]]:
        # The table names and value expressions are fixed at the three module-owned call sites.
        versions = f"pt_pass_{kind}_versions"
        rows = self.s.execute(
            text(f"""SELECT h.pass_id,v.version,v.recorded_at,{value}::text AS value
              FROM pt_pass_{kind}_heads h
              JOIN {versions} v ON (v.organization_id,v.pass_id)=(h.organization_id,h.pass_id)
                AND v.version<=h.current_version
              WHERE h.organization_id=:o AND h.pass_id=ANY(CAST(:ids AS uuid[]))
                AND (v.version=h.current_version OR (v.recorded_at>=:start AND v.recorded_at<:end)
                  OR v.version=(SELECT prior.version FROM {versions} prior
                    WHERE (prior.organization_id,prior.pass_id)=(h.organization_id,h.pass_id)
                      AND prior.recorded_at<:start AND prior.version<=h.current_version
                    ORDER BY prior.version DESC LIMIT 1))
              ORDER BY h.pass_id,v.version"""),
            {"o": org, "ids": ids, "start": start, "end": end},
        )
        grouped: dict[UUID, list[HistoryFact[T]]] = {}
        for row in rows:
            grouped.setdefault(row.pass_id, []).append(
                HistoryFact(row.recorded_at, f"{row.pass_id}:{row.version}", convert(row.value))
            )
        if any(
            ident not in grouped
            or any(left.at > right.at for left, right in pairwise(grouped[ident]))
            for ident in ids
        ):
            raise Rejected(409, "history_unconfirmed")
        return {ident: tuple(facts) for ident, facts in grouped.items()}

    def support_for_training(
        self, org: UUID, member: UUID, trainer: UUID
    ) -> tuple[HistoryFact[bool], ...]:
        rows = self.s.execute(
            text("""SELECT v.recorded_at,v.source_operation_id,v.granted
              FROM pt_member_support_heads h
              JOIN pt_member_support_versions v ON (v.organization_id,v.member_id,v.trainer_id)=
                (h.organization_id,h.member_id,h.trainer_id) AND v.version<=h.current_version
              WHERE h.organization_id=:o AND h.member_id=:m AND h.trainer_id=:t AND v.version>0
              ORDER BY v.version"""),
            {"o": org, "m": member, "t": trainer},
        )
        return tuple(
            HistoryFact(row.recorded_at, str(row.source_operation_id), row.granted) for row in rows
        )

    def record(
        self, command: TrainingRecord, selected: RecordingPass, amount_won: int | None
    ) -> TrainingReceipt:
        args = {
            **asdict(command),
            "pass_id": selected.id,
            "balance_version": selected.current_balance_version,
            "state_version": selected.current_state_version,
            "after_version": selected.current_balance_version + 1,
            "support_pending": amount_won is None,
            "payment_id": None if amount_won is None else command.operation_id,
        }
        inserted = self.s.scalar(
            text("""INSERT INTO pt_sessions
              (id,organization_id,actor_id,trainer_id,member_id,member_version,trainer_home,
               member_home,performed_branch,pass_id,balance_after_version,month,slot_start,
               start_from,start_before,timing_evidence,timing_digest,recorded_at,request_digest,
               confirmed_prior_count,confirmed_prior_digest,compensation_version,rate_percent,
               fixed_amount_won,payment_id,support_pending)
              VALUES (:operation_id,:organization_id,:actor_id,:trainer_id,:member_id,
               :member_version,:trainer_home,:member_home,:performed_branch,:pass_id,:after_version,
               :month,:slot_start,:start_from,:start_before,CAST(:timing_evidence AS jsonb),
               sha256(convert_to(CAST(:timing_evidence AS jsonb)::text,'UTF8')),:recorded_at,
               :request_digest,:confirmed_prior_count,:confirmed_prior_digest,
               :compensation_version,:rate_percent,
               CAST(:fixed_amount_won AS numeric),:payment_id,:support_pending)
              ON CONFLICT (id) DO NOTHING RETURNING id"""),
            args,
        )
        if inserted is None:
            raise Rejected(404, "not_found")
        consumed = self.s.scalar(
            text("""INSERT INTO pt_pass_balance_versions
              (organization_id,pass_id,version,remaining,remaining_hash,kind,source_pt_session_id,
               before_version,before_remaining,before_hash,delta,delta_hash,before_recorded_at,
               state_version,manual_expired,state_recorded_at,recorded_at)
              SELECT b.organization_id,b.pass_id,:after_version,b.remaining-1,
                sha256(convert_to(trunc(b.remaining-1)::text,'UTF8')),'consume',:operation_id,
                b.version,b.remaining,b.remaining_hash,-1,sha256(convert_to('-1','UTF8')),
                b.recorded_at,v.version,v.manual_expired,v.recorded_at,:recorded_at
              FROM pt_pass_balance_heads h
              JOIN pt_pass_balance_versions b ON (b.organization_id,b.pass_id,b.version)=
                (h.organization_id,h.pass_id,h.current_version)
              JOIN pt_pass_state_heads s
                ON (s.organization_id,s.pass_id)=(h.organization_id,h.pass_id)
              JOIN pt_pass_state_versions v ON (v.organization_id,v.pass_id,v.version)=
                (s.organization_id,s.pass_id,s.current_version)
              WHERE h.organization_id=:organization_id AND h.pass_id=:pass_id
                AND h.current_version=:balance_version AND s.current_version=:state_version
                AND b.remaining>0 RETURNING version"""),
            args,
        )
        if consumed is None:
            raise Rejected(409, "conflict")
        head = self.s.scalar(
            text("""UPDATE pt_pass_balance_heads SET current_version=:after_version
              WHERE organization_id=:organization_id AND pass_id=:pass_id
                AND current_version=:balance_version RETURNING current_version"""),
            args,
        )
        if head is None:
            raise Rejected(409, "conflict")
        if amount_won is not None:
            self.s.execute(
                text("""INSERT INTO pt_session_payments
                  (organization_id,session_id,payment_type,amount_won)
                  VALUES(:organization_id,:operation_id,:payment_type,CAST(:amount AS numeric))"""),
                {**args, "payment_type": selected.payment_type, "amount": str(amount_won)},
            )
        return TrainingReceipt(command.operation_id, command.slot_start, command.performed_branch)
