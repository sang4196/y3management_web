"""Typed, append-only audit for permitted Branch name edits."""

from sqlalchemy import text

from alembic import op

revision = "0030_branch_name_edit"
down_revision = "0029_individual_support"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute("LOCK TABLE iam_installation IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE alembic_version,iam_policy_transitions IN ACCESS EXCLUSIVE MODE")
    bind = op.get_bind()
    if list(bind.execute(text("SELECT version_num FROM alembic_version")).scalars()) != [expected]:
        raise ValueError("BRANCH_NAME_EDIT_SCHEMA_MISMATCH")
    if not bind.execute(
        text("""SELECT EXISTS(SELECT FROM iam_installation i JOIN iam_policy_transitions p
      ON p.id=i.policy_transition_id WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1
      AND p.to_version=2 AND p.target_schema_revision='0014_password_only')""")
    ).scalar_one():
        raise ValueError("BRANCH_NAME_EDIT_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute("SET CONSTRAINTS ALL DEFERRED")
    op.execute("""
      CREATE TABLE audit_branch_name_events(
        id uuid PRIMARY KEY, organization_id uuid NOT NULL, branch_id uuid NOT NULL,
        actor_id uuid NOT NULL, actor_role text NOT NULL, actor_branch uuid,
        before_name varchar(128) NOT NULL, after_name varchar(128) NOT NULL,
        before_version bigint NOT NULL CHECK(before_version>0), after_version bigint NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(organization_id, branch_id, after_version),
        FOREIGN KEY(organization_id,branch_id) REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
          (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=branch_id)),
        CHECK(length(after_name)>0 AND before_name<>after_name),
        CHECK(after_version>1 AND after_version-1=before_version));
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute("LOCK TABLE audit_branch_name_events IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(text("SELECT EXISTS(SELECT FROM audit_branch_name_events)")):
        raise ValueError("BRANCH_NAME_HISTORY_PRESENT")
    op.execute("DROP TABLE audit_branch_name_events")
