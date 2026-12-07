"""Only this module queries organization-owned tables."""

from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from y3management.contracts import HistoryFact, Rejected
from y3management.iam.public import Caller
from y3management.organization.public import (
    AssignmentCandidate,
    Branch,
    BranchNameState,
    BranchPage,
    BranchProfile,
    MemberBranchFact,
    ScopedBranchFact,
)


class Organization:
    def __init__(self, session: Session) -> None:
        self.s = session

    def create_initial(self, name: str) -> UUID:
        if self.s.execute(text("SELECT 1 FROM organization_organizations LIMIT 1")).first():
            raise Rejected(409, "already_installed")
        ident = uuid4()
        self.s.execute(
            text("INSERT INTO organization_organizations VALUES(:id,:name)"),
            {"id": ident, "name": name},
        )
        return ident

    def create_branch(self, organization_id: UUID, code: str, name: str) -> Branch:
        ident = uuid4()
        self.s.execute(
            text(
                "INSERT INTO organization_branches(id, organization_id, code, name) "
                "VALUES(:id, :org, :code, :name)"
            ),
            {"id": ident, "org": organization_id, "code": code, "name": name},
        )
        return Branch(ident, code, name)

    def historical_branch_names(self, org: UUID, ids: set[UUID]) -> dict[UUID, str]:
        rows = self.s.execute(
            text("""SELECT id,name FROM organization_branches
          WHERE organization_id=:org AND id=ANY(CAST(:ids AS uuid[]))"""),
            {"org": org, "ids": list(ids)},
        )
        return {r.id: r.name for r in rows}

    def recording_branches(self, org: UUID) -> tuple[Branch, ...]:
        rows = self.s.execute(
            text("""SELECT id,code,name FROM organization_branches
              WHERE organization_id=:o ORDER BY code,id"""),
            {"o": org},
        )
        return tuple(Branch(*row) for row in rows)

    def operating_origin(self, org: UUID, branch: UUID) -> HistoryFact[bool] | None:
        row = self.s.execute(
            text("""SELECT observed_at,active FROM organization_branch_operating_origins
              WHERE organization_id=:o AND branch_id=:i"""),
            {"o": org, "i": branch},
        ).first()
        if row is None:
            return None
        return HistoryFact(row.observed_at, str(branch), row.active)

    def require_branch(self, organization_id: UUID, branch_id: UUID) -> None:
        row = self.s.execute(
            text(
                "SELECT id FROM organization_branches WHERE organization_id=:o AND id=:b FOR SHARE"
            ),
            {"o": organization_id, "b": branch_id},
        ).first()
        if row is None:
            raise Rejected(404, "not_found")

    def list_branches(
        self, organization_id: UUID, branch_id: UUID | None, offset: int, limit: int
    ) -> BranchPage:
        where = "organization_id=:org" + (" AND id=:branch" if branch_id else "")
        args = {"org": organization_id, "branch": branch_id, "offset": offset, "limit": limit}
        total = int(
            self.s.execute(
                text(f"SELECT count(*) FROM organization_branches WHERE {where}"), args
            ).scalar_one()
        )
        rows = self.s.execute(
            text(
                f"SELECT id,code,name FROM organization_branches WHERE {where} "
                "ORDER BY id OFFSET :offset LIMIT :limit"
            ),
            args,
        )
        return BranchPage(tuple(Branch(*row) for row in rows), total)

    def get_branch(self, organization_id: UUID, scope: UUID | None, branch_id: UUID) -> Branch:
        if scope is not None and scope != branch_id:
            raise Rejected(404, "not_found")
        row = self.s.execute(
            text(
                "SELECT id,code,name FROM organization_branches WHERE organization_id=:o AND id=:b"
            ),
            {"o": organization_id, "b": branch_id},
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        return Branch(*row)

    def branch_name(self, org: UUID, ident: UUID, *, lock: bool = False) -> BranchNameState:
        row = self.s.execute(
            text(
                "SELECT id,code,name,row_version FROM organization_branches "
                "WHERE organization_id=:o AND id=:i" + (" FOR UPDATE" if lock else "")
            ),
            {"o": org, "i": ident},
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        return BranchNameState(*row)

    def rename_branch(self, org: UUID, before: BranchNameState, name: str) -> BranchNameState:
        row = self.s.execute(
            text(
                "UPDATE organization_branches SET name=:name,row_version=row_version+1 "
                "WHERE organization_id=:o AND id=:i AND row_version=:v "
                "RETURNING id,code,name,row_version"
            ),
            {"o": org, "i": before.id, "v": before.version, "name": name},
        ).first()
        if row is None:
            raise Rejected(409, "conflict")
        return BranchNameState(*row)

    def branch_profile(self, org: UUID, ident: UUID, *, lock: bool = False) -> BranchProfile:
        row = self.s.execute(
            text(
                "SELECT b.id,b.code,b.name,b.row_version,c.representative_contact,b.active "
                "FROM organization_branches b LEFT JOIN organization_branch_contacts c "
                "ON c.organization_id=b.organization_id AND c.branch_id=b.id "
                "WHERE b.organization_id=:o AND b.id=:i" + (" FOR UPDATE OF b" if lock else "")
            ),
            {"o": org, "i": ident},
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        return BranchProfile(*row)

    def set_branch_contact(
        self, org: UUID, before: BranchProfile, contact: str | None
    ) -> BranchProfile:
        row = self.s.execute(
            text(
                "UPDATE organization_branches SET row_version=row_version+1 "
                "WHERE organization_id=:o AND id=:i AND row_version=:v "
                "RETURNING id,code,name,row_version"
            ),
            {"o": org, "i": before.id, "v": before.version},
        ).first()
        if row is None:
            raise Rejected(409, "conflict")
        if contact is None:
            self.s.execute(
                text(
                    "DELETE FROM organization_branch_contacts "
                    "WHERE organization_id=:o AND branch_id=:i"
                ),
                {"o": org, "i": before.id},
            )
        else:
            self.s.execute(
                text(
                    "INSERT INTO organization_branch_contacts "
                    "(organization_id,branch_id,representative_contact) VALUES(:o,:i,:contact) "
                    "ON CONFLICT(organization_id,branch_id) DO UPDATE SET "
                    "representative_contact=EXCLUDED.representative_contact"
                ),
                {"o": org, "i": before.id, "contact": contact},
            )
        return BranchProfile(
            id=row.id,
            code=row.code,
            name=row.name,
            version=row.row_version,
            representative_contact=contact,
            active=before.active,
        )

    def lock_scoped_branch(
        self, org: UUID, ident: UUID, *, exclusive: bool = False
    ) -> ScopedBranchFact:
        row = self.s.execute(
            text(
                "SELECT organization_id,id,active,row_version FROM organization_branches "
                "WHERE organization_id=:o AND id=:i"
                + (" FOR UPDATE" if exclusive else " FOR SHARE")
            ),
            {"o": org, "i": ident},
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        return ScopedBranchFact(*row)

    def set_branch_state(self, before: ScopedBranchFact, active: bool) -> ScopedBranchFact:
        row = self.s.execute(
            text(
                "UPDATE organization_branches SET active=:active,row_version=row_version+1 "
                "WHERE organization_id=:o AND id=:i AND row_version=:v "
                "RETURNING organization_id,id,active,row_version"
            ),
            {
                "o": before.organization_id,
                "i": before.branch_id,
                "v": before.version,
                "active": active,
            },
        ).first()
        if row is None:
            raise Rejected(409, "conflict")
        return ScopedBranchFact(*row)

    def assignment_candidates(
        self, org: UUID, branch: UUID | None, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        rows = self.s.execute(
            text(
                "SELECT id, code, name, row_version FROM organization_branches WHERE "
                "organization_id=:o AND active AND (CAST(:b AS uuid) IS NULL OR id=:b) "
                "ORDER BY id OFFSET :off LIMIT :lim"
            ),
            {"o": org, "b": branch, "off": offset, "lim": limit},
        )
        return tuple(AssignmentCandidate(*row) for row in rows)

    def member_branch(self, org: UUID, ident: UUID) -> MemberBranchFact:
        row = self.s.execute(
            text("""SELECT organization_id,id,active,row_version,name
          FROM organization_branches WHERE organization_id=:o AND id=:i FOR SHARE"""),
            {"o": org, "i": ident},
        ).first()
        if row is None:
            raise Rejected(404, "not_found")
        return MemberBranchFact(*row)

    def member_candidates(
        self, caller: Caller, offset: int, limit: int
    ) -> tuple[AssignmentCandidate, ...]:
        rows = self.s.execute(
            text("""SELECT id,code,name,row_version FROM organization_branches
          WHERE organization_id=:o AND active AND (:master OR id=CAST(:ba AS uuid)
          OR id=CAST(:op AS uuid)) ORDER BY id OFFSET :off LIMIT :lim"""),
            {
                "o": caller.organization_id,
                "master": caller.master,
                "ba": caller.branch_id,
                "op": caller.operator.branch_id if caller.operator else None,
                "off": offset,
                "lim": limit,
            },
        )
        return tuple(AssignmentCandidate(*row) for row in rows)
