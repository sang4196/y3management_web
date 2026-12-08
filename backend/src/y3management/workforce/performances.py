"""Dated non-class additional performance and evidence for the cost branch."""

import hashlib
import hmac
import json
import unicodedata
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import HistoryFact, Rejected
from y3management.iam.public import Caller
from y3management.workforce.public import (
    HomeEvidence,
    PerformanceChoiceRequired,
    PerformanceCommand,
    PerformanceInterval,
    PerformanceOption,
    PerformanceReceipt,
    TrainerIdentityFact,
)
from y3management.workforce.validation import exact_won

SEOUL = ZoneInfo("Asia/Seoul")


class Performances:
    def __init__(self, session: Session, key: bytes) -> None:
        self.s = session
        self.key = key

    def canonical(self, cmd: PerformanceCommand) -> PerformanceCommand:
        description = cmd.description.strip()
        if not description or any(unicodedata.category(c) in {"Cc", "Cs"} for c in cmd.description):
            raise Rejected(422, "invalid_request")
        exact_won(cmd.amount_won)
        if cmd.amount_won == "0":
            raise Rejected(422, "invalid_request")
        return replace(cmd, description=description)

    def digest(self, cmd: PerformanceCommand, trainer: UUID) -> bytes:
        return hashlib.sha256(
            json.dumps(
                [
                    1,
                    str(trainer),
                    cmd.occurred_on.isoformat(),
                    cmd.description,
                    cmd.amount_won,
                    cmd.choice,
                ],
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode()
        ).digest()

    def state_evidence(
        self,
        fact: TrainerIdentityFact,
        audited: set[tuple[UUID, datetime, UUID, UUID]],
        now: datetime,
    ) -> tuple[HistoryFact[bool], ...]:
        args = {"o": fact.organization_id, "t": fact.trainer_id}
        initial = self.s.execute(
            text("""SELECT b.origin,b.active,b.recorded_at,b.trainer_version,
          b.registration_operation_id,r.operation_id,s.created_at
          FROM workforce_trainer_state_origins b
          JOIN workforce_registration_operations r USING(organization_id,trainer_id)
          JOIN workforce_initial_snapshots s USING(organization_id,trainer_id)
          WHERE b.organization_id=:o AND b.trainer_id=:t"""),
            args,
        ).first()
        if (
            initial is None
            or not initial.created_at <= initial.recorded_at <= now
            or initial.trainer_version > fact.version
            or (
                initial.origin == "registered"
                and (
                    initial.registration_operation_id != initial.operation_id
                    or initial.recorded_at != initial.created_at
                )
            )
        ):
            raise Rejected(409, "history_unconfirmed")
        states = [
            HistoryFact(
                initial.recorded_at,
                str(initial.registration_operation_id or fact.trainer_id),
                bool(initial.active),
            )
        ]
        rows = self.s.execute(
            text("""SELECT o.operation_id,o.recorded_at,o.actor_id,o.target_home,
          o.before_active,o.committed_active,t.recorded_at AS corroborated,
          o.before_version,o.committed_trainer_version
          FROM workforce_trainer_state_operations o LEFT JOIN workforce_trainer_state_transitions t
          USING(organization_id,operation_id,trainer_id)
          WHERE o.organization_id=:o AND o.trainer_id=:t
          AND o.changed ORDER BY o.committed_trainer_version"""),
            args,
        ).all()
        if audited != {(r.operation_id, r.recorded_at, r.actor_id, r.target_home) for r in rows}:
            raise Rejected(409, "history_unconfirmed")
        v = initial.trainer_version
        for r in rows:
            if (
                r.corroborated != r.recorded_at
                or r.before_active != states[-1].value
                or not states[-1].at <= r.recorded_at <= now
                or not v <= r.before_version < r.committed_trainer_version <= fact.version
            ):
                raise Rejected(409, "history_unconfirmed")
            states.append(HistoryFact(r.recorded_at, str(r.operation_id), r.committed_active))
            v = r.committed_trainer_version
        if states[-1].value != fact.active:
            raise Rejected(409, "history_unconfirmed")
        return tuple(states)

    def home_evidence(
        self,
        fact: TrainerIdentityFact,
        audit_moves: set[UUID],
        audit_registration: tuple[UUID, UUID, UUID] | None,
        now: datetime,
    ) -> tuple[HomeEvidence, ...]:
        args = {"org": fact.organization_id, "t": fact.trainer_id}
        origin = self.s.execute(
            text("""SELECT o.origin,o.home_branch_id,o.trainer_version,o.recorded_at,
          o.registration_operation_id AS origin_op,t.created_at,s.home_branch_id AS registered_home,
          s.created_at AS initial_at,r.operation_id AS registration,r.creator_account_id AS creator
          FROM workforce_trainer_home_origins o JOIN workforce_trainers t
            ON (t.organization_id,t.id)=(o.organization_id,o.trainer_id)
          JOIN workforce_initial_snapshots s
            ON (s.organization_id,s.trainer_id)=(o.organization_id,o.trainer_id)
          JOIN workforce_registration_operations r
            ON (r.organization_id,r.trainer_id)=(o.organization_id,o.trainer_id)
          WHERE o.organization_id=:org AND o.trainer_id=:t"""),
            args,
        ).first()
        if (
            origin is None
            or (origin.registration, origin.creator, origin.registered_home) != audit_registration
            or origin.created_at != origin.initial_at
            or not origin.created_at <= origin.recorded_at <= now
            or origin.trainer_version > fact.version
            or (
                origin.origin == "registered"
                and (
                    origin.origin_op != origin.registration
                    or origin.trainer_version != 1
                    or origin.home_branch_id != origin.registered_home
                    or origin.recorded_at != origin.created_at
                )
            )
        ):
            raise Rejected(409, "history_unconfirmed")
        evidence = [
            HomeEvidence(
                origin.recorded_at,
                origin.trainer_version,
                origin.home_branch_id,
                origin.origin,
                None,
            )
        ]
        moves = self.s.execute(
            text("""SELECT o.operation_id,o.before_home_branch_id,o.after_home_branch_id,
          o.before_version,o.after_version,o.recorded_at,t.operation_id AS corroborated
          FROM workforce_trainer_home_operations o LEFT JOIN workforce_trainer_home_transitions t
            ON (t.organization_id,t.operation_id)=(o.organization_id,o.operation_id)
          WHERE o.organization_id=:org AND o.trainer_id=:t AND o.changed
          ORDER BY o.after_version"""),
            args,
        ).all()
        if audit_moves != {r.operation_id for r in moves}:
            raise Rejected(409, "history_unconfirmed")
        # Trainer row_version advances only on a Home or a workforce-state transition.
        # A missing move pair can otherwise go unnoticed after returning to the same Home.
        state_versions = list(
            self.s.scalars(
                text("""SELECT after_version
            FROM workforce_trainer_state_transitions WHERE organization_id=:org AND trainer_id=:t
              AND after_version>:origin"""),
                {**args, "origin": origin.trainer_version},
            )
        )
        versions = sorted([r.after_version for r in moves] + state_versions)
        if len(versions) != fact.version - origin.trainer_version or any(
            v != origin.trainer_version + i for i, v in enumerate(versions, 1)
        ):
            raise Rejected(409, "history_unconfirmed")
        for r in moves:
            previous = evidence[-1]
            if (
                r.corroborated is None
                or r.before_home_branch_id != previous.branch
                or r.before_version < previous.version
                or not previous.at <= r.recorded_at <= now
                or r.after_version > fact.version
            ):
                raise Rejected(409, "history_unconfirmed")
            evidence.append(
                HomeEvidence(
                    r.recorded_at, r.after_version, r.after_home_branch_id, None, r.operation_id
                )
            )
        if evidence[-1].branch != fact.home_branch_id:
            raise Rejected(409, "history_unconfirmed")
        return tuple(evidence)

    def decide(
        self,
        caller: Caller,
        trainer: UUID,
        cmd: PerformanceCommand,
        history: tuple[HomeEvidence, ...],
        names: dict[UUID, str],
        now: datetime,
        binding: bytes = b"",
    ) -> PerformanceInterval | PerformanceChoiceRequired:
        today = now.astimezone(SEOUL).date()
        if cmd.occurred_on > today:
            raise Rejected(422, "future_performance")
        start = datetime.combine(cmd.occurred_on, time.min, SEOUL)
        day_end = start + timedelta(days=1)
        end = min(now, day_end)
        intervals = []
        for i, source in enumerate(history):
            following = history[i + 1] if i + 1 < len(history) else None
            left = max(start, source.at)
            right = min(end, following.at) if following else end
            if left < right:
                boundary = (
                    following.movement
                    if following and following.at == right and right < day_end
                    else None
                )
                if source.branch not in names:
                    raise Rejected(409, "history_unconfirmed")
                intervals.append(
                    PerformanceInterval(source, left, right, boundary, False, names[source.branch])
                )
        if not intervals:
            raise Rejected(409, "history_unconfirmed")
        uncertain = intervals[0].begin > start
        if len(intervals) == 1 and not uncertain:
            if cmd.choice is not None:
                raise Rejected(409, "performance_history_changed")
            return intervals[0]
        # A moving 'now' is deliberately absent from the challenge. A new same-day
        # transition, including a return to a previous branch, changes the entire menu.
        sources = [
            (
                r.source.version,
                str(r.source.branch),
                r.source.at.isoformat(),
                str(r.source.movement),
                r.source.origin,
                str(r.end_move),
            )
            for r in intervals
        ]
        shared = json.dumps(
            [
                "performance-home-v1",
                str(caller.organization_id),
                str(caller.account_id),
                str(cmd.operation_id),
                self.digest(replace(cmd, choice=None), trainer).hex(),
                sources,
            ]
            + ([binding.hex()] if binding else []),
            separators=(",", ":"),
        ).encode()
        options = []
        for index, interval in enumerate(intervals):
            token = hmac.new(
                self.key, shared + b":" + str(index).encode(), hashlib.sha256
            ).hexdigest()
            if cmd.choice == token:
                return replace(interval, explicit=True)
            branch = interval.source.branch
            options.append(
                PerformanceOption(
                    token,
                    branch,
                    names[branch],
                    interval.begin.astimezone(SEOUL),
                    interval.end.astimezone(SEOUL),
                    interval.source.origin or "move",
                )
            )
        return PerformanceChoiceRequired(tuple(options))

    def receipt(
        self, caller: Caller, trainer: UUID, op: UUID, digest: bytes | None = None
    ) -> PerformanceReceipt | None:
        row = self.s.execute(
            text("""SELECT id,trainer_id,occurred_on,month,description,amount_won::text AS won,
          cost_branch,cost_branch_name,recorded_at,request_digest
          FROM workforce_additional_performances
          WHERE organization_id=:org AND actor_id=:actor AND trainer_id=:t AND id=:op"""),
            {"org": caller.organization_id, "actor": caller.account_id, "t": trainer, "op": op},
        ).first()
        if row is None:
            return None
        if digest is not None and bytes(row.request_digest) != digest:
            raise Rejected(409, "operation_conflict")
        return PerformanceReceipt(
            row.id,
            row.trainer_id,
            row.occurred_on,
            row.month,
            row.description,
            row.won,
            row.cost_branch,
            row.cost_branch_name,
            row.recorded_at.astimezone(SEOUL),
        )

    def closed(self, caller: Caller, trainer: UUID, op: UUID) -> bool:
        return bool(
            self.s.scalar(
                text("""SELECT EXISTS(SELECT FROM workforce_closed_performance_requests
            WHERE organization_id=:org AND actor_id=:actor AND trainer_id=:t AND id=:op)"""),
                {"org": caller.organization_id, "actor": caller.account_id, "t": trainer, "op": op},
            )
        )

    def close(self, caller: Caller, trainer: UUID, op: UUID) -> bool:
        return (
            self.s.scalar(
                text("""INSERT INTO workforce_closed_performance_requests
            (organization_id,actor_id,trainer_id,id) VALUES(:org,:actor,:t,:op)
            ON CONFLICT DO NOTHING RETURNING id"""),
                {"org": caller.organization_id, "actor": caller.account_id, "t": trainer, "op": op},
            )
            is not None
        )

    def save(
        self,
        caller: Caller,
        fact: TrainerIdentityFact,
        cmd: PerformanceCommand,
        interval: PerformanceInterval,
        digest: bytes,
        at: datetime,
    ) -> PerformanceReceipt:
        if at < interval.end:
            raise Rejected(409, "clock_conflict")
        s = interval.source
        month = cmd.occurred_on.replace(day=1)
        result = self.s.scalar(
            text("""INSERT INTO workforce_additional_performances
          (organization_id,id,trainer_id,actor_id,actor_role,actor_branch,current_home,
           occurred_on,month,description,amount_won,cost_branch,cost_branch_name,source_version,source_at,
           source_origin,source_move,known_from,known_until,recorded_at,explicit_choice,end_move,request_digest)
          VALUES(:org,:id,:trainer,:actor,:role,:ctx,:home,:day,:month,:description,
            CAST(:won AS numeric),:branch,:name,:version,:source_at,:origin,:move,:begin,:end,
            :at,:explicit,:end_move,:digest) ON CONFLICT DO NOTHING RETURNING id"""),
            {
                "org": caller.organization_id,
                "id": cmd.operation_id,
                "trainer": fact.trainer_id,
                "actor": caller.account_id,
                "role": "MASTER" if caller.master else "BRANCH_ADMIN",
                "ctx": None if caller.master else caller.branch_id,
                "home": fact.home_branch_id,
                "day": cmd.occurred_on,
                "month": month,
                "description": cmd.description,
                "won": cmd.amount_won,
                "branch": s.branch,
                "name": interval.branch_name,
                "version": s.version,
                "source_at": s.at,
                "origin": s.origin,
                "move": s.movement,
                "begin": interval.begin,
                "end": interval.end,
                "at": at,
                "explicit": interval.explicit,
                "end_move": interval.end_move,
                "digest": digest,
            },
        )
        if result is None:
            raise Rejected(404, "not_found")
        return PerformanceReceipt(
            cmd.operation_id,
            fact.trainer_id,
            cmd.occurred_on,
            month,
            cmd.description,
            cmd.amount_won,
            s.branch,
            interval.branch_name,
            at.astimezone(SEOUL),
        )

    def month(
        self, org: UUID, trainer: UUID, month: date, offset: int, limit: int
    ) -> tuple[PerformanceReceipt, ...]:
        rows = self.s.execute(
            text("""SELECT id,trainer_id,occurred_on,month,description,
           amount_won::text AS won,cost_branch,cost_branch_name,recorded_at
           FROM workforce_performance_states
           WHERE organization_id=:org AND trainer_id=:t AND month=:m AND kind IN ('original','edit')
           ORDER BY occurred_on DESC,recorded_at DESC,id LIMIT :n OFFSET :off"""),
            {"org": org, "t": trainer, "m": month, "n": limit, "off": offset},
        )
        return tuple(
            PerformanceReceipt(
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
            for r in rows
        )
