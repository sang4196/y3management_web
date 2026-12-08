"""Only composition point that attaches module-private adapters to a shared DBSession."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError

from y3management.audit.infrastructure import Audit
from y3management.audit.public import AuditPort
from y3management.config import Settings
from y3management.contracts import CommitPhase, CommitUncertain, Rejected
from y3management.database import Database
from y3management.iam.emergency import Emergency
from y3management.iam.handoff import Handoff
from y3management.iam.infrastructure import IAM
from y3management.iam.operators import OperatorRoles
from y3management.iam.password_reset import PasswordReset
from y3management.iam.passwords import Passwords
from y3management.iam.public import (
    EmergencyPort,
    HandoffPort,
    IAMPort,
    OperatorRolesPort,
    PasswordResetPort,
    SecurityPort,
    TrainerRolesPort,
)
from y3management.iam.roles import TrainerRoles
from y3management.iam.security import Security
from y3management.membership.application import Membership
from y3management.membership.infrastructure import Repository as MembershipRepository
from y3management.membership.public import MembershipPort
from y3management.organization.application import Organization
from y3management.organization.infrastructure import Organization as OrganizationRepository
from y3management.organization.public import OrganizationPort
from y3management.pt_operations.adjustment_repository import AdjustmentRepository
from y3management.pt_operations.adjustments import Adjustments
from y3management.pt_operations.application import Catalog
from y3management.pt_operations.assignment_repository import AssignmentRepository
from y3management.pt_operations.assignments import Assignments
from y3management.pt_operations.cancellation_repository import Cancellations
from y3management.pt_operations.infrastructure import Repository as CatalogRepository
from y3management.pt_operations.pass_repository import PassRepository
from y3management.pt_operations.pass_state_repository import StateRepository
from y3management.pt_operations.pass_states import PassStates
from y3management.pt_operations.passes import Passes
from y3management.pt_operations.public import (
    AdjustmentPort,
    AssignmentPort,
    CancellationPort,
    CatalogPort,
    PassPort,
    PassStatePort,
    RecordingPort,
    SupportPort,
)
from y3management.pt_operations.recording_repository import Recordings
from y3management.pt_operations.support_repository import SupportRepository
from y3management.pt_operations.supports import Supports
from y3management.settlement.infrastructure import Settlement
from y3management.settlement.public import SettlementPort
from y3management.workforce.application import Workforce
from y3management.workforce.corrections import Corrections
from y3management.workforce.infrastructure import Repository as WorkforceRepository
from y3management.workforce.performances import Performances
from y3management.workforce.public import (
    CorrectionPort,
    PerformancePort,
    SupportAmountPort,
    WorkforcePort,
)
from y3management.workforce.support_amounts import SupportAmounts


@dataclass(frozen=True)
class Work:
    iam: IAMPort
    organization: OrganizationPort
    audit: AuditPort
    security: SecurityPort
    password_reset: PasswordResetPort
    emergency: EmergencyPort
    handoff: HandoffPort
    workforce: WorkforcePort
    support_amounts: SupportAmountPort
    performances: PerformancePort
    corrections: CorrectionPort
    roles: TrainerRolesPort
    operators: OperatorRolesPort
    catalog: CatalogPort
    membership: MembershipPort
    passes: PassPort
    pass_states: PassStatePort
    adjustments: AdjustmentPort
    assignments: AssignmentPort
    supports: SupportPort
    cancellations: CancellationPort
    recordings: RecordingPort
    settlement: SettlementPort


class UnitOfWork:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings
        self._passwords = Passwords()

    @contextmanager
    def open(
        self,
        *,
        commit_denial: bool = False,
        consistent_read: bool = False,
        commit_observer: Callable[[CommitPhase], None] | None = None,
    ) -> Iterator[Work]:
        # The whole context is created, used and closed by one synchronous worker.
        try:
            with self.database.session() as session:
                if consistent_read:
                    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                iam = IAM(
                    session,
                    self._passwords,
                    self.settings.iam_key.get_secret_value(),
                    self.settings.iam_mode,
                )
                iam.policy()
                organization = Organization(OrganizationRepository(session))
                work = Work(
                    iam,
                    organization,
                    Audit(session),
                    Security(
                        session,
                        self.settings.iam_key.get_secret_value(),
                        self.settings.security_state_capacity or 0,
                        self.settings.auth_session_capacity or 0,
                    ),
                    PasswordReset(iam),
                    Emergency(iam),
                    Handoff(Emergency(iam)),
                    Workforce(WorkforceRepository(session)),
                    SupportAmounts(session),
                    Performances(session, self.settings.iam_key.get_secret_value().encode()),
                    Corrections(session),
                    TrainerRoles(iam),
                    OperatorRoles(iam),
                    Catalog(CatalogRepository(session)),
                    Membership(MembershipRepository(session), organization),
                    Passes(PassRepository(session)),
                    PassStates(StateRepository(session)),
                    Adjustments(AdjustmentRepository(session)),
                    Assignments(AssignmentRepository(session)),
                    Supports(SupportRepository(session)),
                    Cancellations(session),
                    Recordings(session),
                    Settlement(session, self.settings.iam_key.get_secret_value().encode()),
                )
                try:
                    yield work
                except Rejected as error:
                    if commit_denial and error.status == 429:
                        session.commit()
                    raise
                if commit_observer is not None:
                    commit_observer("starting")
                try:
                    session.commit()
                except IntegrityError:
                    if commit_observer is not None:
                        commit_observer("rejected")
                    raise
                except SQLAlchemyError:
                    raise CommitUncertain() from None
                if commit_observer is not None:
                    commit_observer("confirmed")
        except IntegrityError:
            raise Rejected(409, "conflict") from None
        except SQLAlchemyError as error:
            if consistent_read and isinstance(error, DBAPIError):
                if getattr(error.orig, "sqlstate", None) == "40001":
                    raise Rejected(409, "settlement_changed") from None
            raise Rejected(503, "unavailable") from None
