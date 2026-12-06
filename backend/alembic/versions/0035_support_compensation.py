"""Store Workforce-owned compensation for a completed cross-branch class."""

from sqlalchemy import text

from alembic import op

revision = "0035_support_compensation"
down_revision = "0034_pt_session_cancellation"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute(
        "LOCK TABLE iam_installation,iam_policy_transitions,alembic_version "
        "IN ACCESS EXCLUSIVE MODE"
    )
    db = op.get_bind()
    if list(db.scalars(text("SELECT version_num FROM alembic_version"))) != [expected]:
        raise ValueError("SUPPORT_AMOUNT_SCHEMA_MISMATCH")
    if not db.scalar(
        text("""SELECT EXISTS(SELECT FROM iam_installation i
        JOIN iam_policy_transitions p ON p.id=i.policy_transition_id
        WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1 AND p.to_version=2
          AND p.target_schema_revision='0014_password_only')""")
    ):
        raise ValueError("SUPPORT_AMOUNT_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("""
      ALTER TABLE pt_sessions ADD CONSTRAINT pt_support_amount_source UNIQUE
        (organization_id,id,trainer_id,month,performed_branch,support_pending,recorded_at);
      ALTER TABLE pt_session_cancellations ADD CONSTRAINT pt_support_amount_cancel UNIQUE
        (organization_id,session_id,operation_id,cancelled_at);
      CREATE INDEX pt_support_compensation_period ON pt_sessions
        (organization_id,trainer_id,month,slot_start DESC,id) WHERE support_pending;
      CREATE TABLE workforce_support_amount_versions (
        organization_id uuid NOT NULL,session_id uuid NOT NULL,version bigint NOT NULL,
        operation_id uuid NOT NULL,trainer_id uuid NOT NULL,month date NOT NULL,
        performed_branch uuid NOT NULL,source_support boolean NOT NULL DEFAULT true
          CHECK(source_support),
        actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,home_branch uuid NOT NULL,
        requested_version bigint NOT NULL CHECK(requested_version>=0),prior_version bigint,
        amount_won numeric NOT NULL CHECK(amount_won=trunc(amount_won) AND amount_won>=0
          AND amount_won NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)),
        reason text NOT NULL CHECK(length(reason)<=200 AND reason=btrim(reason)
          AND reason !~ '[[:cntrl:]]'),
        recorded_at timestamptz NOT NULL,prior_at timestamptz,source_at timestamptz NOT NULL,
        CHECK(recorded_at>=source_at),
        request_digest bytea NOT NULL CHECK(octet_length(request_digest)=32),
        PRIMARY KEY(organization_id,session_id,version), UNIQUE(organization_id,operation_id),
        UNIQUE(organization_id,session_id,version,recorded_at),
        UNIQUE(organization_id,session_id,version,operation_id,actor_id,recorded_at),
        CHECK(version>0 AND requested_version=version-1),
        CHECK((version=1 AND prior_version IS NULL AND prior_at IS NULL)
          OR (version>1 AND prior_version IS NOT NULL AND prior_version=requested_version
              AND prior_at IS NOT NULL AND recorded_at>=prior_at)),
        CHECK((amount_won>0 AND version=1) OR length(reason)>0),
        CHECK((actor_role='MASTER' AND actor_branch IS NULL)
          OR (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=home_branch)),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,home_branch)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,session_id,trainer_id,month,performed_branch,
          source_support,source_at)
          REFERENCES pt_sessions(organization_id,id,trainer_id,month,performed_branch,
          support_pending,recorded_at),
        FOREIGN KEY(organization_id,session_id,prior_version,prior_at)
          REFERENCES workforce_support_amount_versions(organization_id,session_id,
          version,recorded_at));
      CREATE TABLE audit_support_amount_events (
        organization_id uuid NOT NULL,session_id uuid NOT NULL,version bigint NOT NULL,
        operation_id uuid NOT NULL,actor_id uuid NOT NULL,recorded_at timestamptz NOT NULL,
        PRIMARY KEY(organization_id,operation_id),
        FOREIGN KEY(organization_id,session_id,version,operation_id,actor_id,recorded_at)
          REFERENCES workforce_support_amount_versions
          (organization_id,session_id,version,operation_id,actor_id,recorded_at));
      ALTER TABLE workforce_support_amount_versions ADD CONSTRAINT support_amount_audit
        FOREIGN KEY(organization_id,operation_id) REFERENCES audit_support_amount_events
          (organization_id,operation_id) DEFERRABLE INITIALLY DEFERRED;
      CREATE TABLE workforce_support_amount_voids (
        organization_id uuid NOT NULL,session_id uuid NOT NULL,version bigint NOT NULL,
        recorded_at timestamptz NOT NULL,cancellation_id uuid NOT NULL,
          cancelled_at timestamptz NOT NULL,
        PRIMARY KEY(organization_id,session_id),CHECK(cancelled_at>=recorded_at),
        FOREIGN KEY(organization_id,session_id,version,recorded_at)
          REFERENCES workforce_support_amount_versions(organization_id,session_id,
          version,recorded_at),
        FOREIGN KEY(organization_id,session_id,cancellation_id,cancelled_at)
          REFERENCES pt_session_cancellations(organization_id,session_id,operation_id,
          cancelled_at));
      CREATE VIEW workforce_current_support_amounts AS
        SELECT DISTINCT ON (organization_id,session_id) organization_id,session_id,version,
               trainer_id,month,performed_branch,amount_won,recorded_at
        FROM workforce_support_amount_versions ORDER BY organization_id,session_id,version DESC;
      CREATE VIEW workforce_effective_support_amounts AS SELECT a.*
        FROM workforce_current_support_amounts a JOIN pt_effective_sessions s
          ON (s.organization_id,s.id)=(a.organization_id,a.session_id)
        WHERE NOT EXISTS (SELECT FROM workforce_support_amount_voids v
          WHERE (v.organization_id,v.session_id)=(a.organization_id,a.session_id));
      CREATE OR REPLACE VIEW pt_pending_support_sessions AS
        SELECT organization_id,id,trainer_id,month,performed_branch FROM pt_effective_sessions s
        WHERE support_pending AND NOT EXISTS (SELECT FROM workforce_current_support_amounts a
          WHERE (a.organization_id,a.session_id)=(s.organization_id,s.id));
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute("LOCK TABLE workforce_support_amount_versions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(text("SELECT EXISTS(SELECT FROM workforce_support_amount_versions)")):
        raise ValueError("SUPPORT_COMPENSATION_HISTORY_PRESENT")
    op.execute("""
      CREATE OR REPLACE VIEW pt_pending_support_sessions AS
        SELECT organization_id,id,trainer_id,month,performed_branch FROM pt_effective_sessions
        WHERE support_pending;
      DROP VIEW workforce_effective_support_amounts,workforce_current_support_amounts;
      ALTER TABLE workforce_support_amount_versions DROP CONSTRAINT support_amount_audit;
      DROP TABLE workforce_support_amount_voids,audit_support_amount_events,
          workforce_support_amount_versions;
      ALTER TABLE pt_session_cancellations DROP CONSTRAINT pt_support_amount_cancel;
      DROP INDEX pt_support_compensation_period;
      ALTER TABLE pt_sessions DROP CONSTRAINT pt_support_amount_source;
    """)
