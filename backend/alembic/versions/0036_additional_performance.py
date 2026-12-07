"""Register a dated non-class additional performance with verified Home evidence."""

from sqlalchemy import text

from alembic import op

revision = "0036_additional_performance"
down_revision = "0035_support_compensation"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute(
        "LOCK TABLE iam_installation,iam_policy_transitions,alembic_version "
        "IN ACCESS EXCLUSIVE MODE"
    )
    db = op.get_bind()
    if list(db.scalars(text("SELECT version_num FROM alembic_version"))) != [expected]:
        raise ValueError("ADDITIONAL_PERFORMANCE_SCHEMA_MISMATCH")
    if not db.scalar(
        text("""SELECT EXISTS(SELECT FROM iam_installation i
        JOIN iam_policy_transitions p ON p.id=i.policy_transition_id
        WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1 AND p.to_version=2
        AND p.target_schema_revision='0014_password_only')""")
    ):
        raise ValueError("ADDITIONAL_PERFORMANCE_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("""
      ALTER TABLE workforce_trainer_home_origins ADD CONSTRAINT additional_home_origin_key
        UNIQUE(organization_id,trainer_id,trainer_version,home_branch_id,recorded_at,origin);
      ALTER TABLE workforce_trainer_home_transitions ADD CONSTRAINT additional_home_move_key
        UNIQUE(organization_id,trainer_id,operation_id,after_version,after_home_branch_id,recorded_at);
      ALTER TABLE workforce_trainer_home_transitions ADD CONSTRAINT additional_home_end_key
        UNIQUE(organization_id,trainer_id,operation_id,recorded_at);
      CREATE TABLE workforce_additional_performances (
        organization_id uuid NOT NULL,id uuid NOT NULL,trainer_id uuid NOT NULL,
        actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
        current_home uuid NOT NULL,
        occurred_on date NOT NULL,month date NOT NULL,description text NOT NULL,
        amount_won numeric NOT NULL CHECK(amount_won>0 AND amount_won=trunc(amount_won)
          AND amount_won NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)),
        cost_branch uuid NOT NULL,cost_branch_name text NOT NULL CHECK(length(cost_branch_name)>0),
        source_version bigint NOT NULL,source_at timestamptz NOT NULL,
        source_origin text,source_move uuid,known_from timestamptz NOT NULL,
        known_until timestamptz NOT NULL,recorded_at timestamptz NOT NULL,
        explicit_choice boolean NOT NULL,end_move uuid,request_digest bytea NOT NULL,
        PRIMARY KEY(organization_id,id), UNIQUE(organization_id,id,actor_id,trainer_id,recorded_at),
        CHECK(length(description)>0 AND description=btrim(description)
          AND description !~ '[[:cntrl:]]'),
        CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
          (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=current_home)),
        CHECK(EXTRACT(day FROM month)=1 AND occurred_on>=month
          AND occurred_on<(month+interval '1 month')),
        CHECK(known_from>=source_at AND known_until>known_from AND recorded_at>=known_until
          AND (known_from AT TIME ZONE 'Asia/Seoul')::date=occurred_on
          AND known_until<=((occurred_on+1)::timestamp AT TIME ZONE 'Asia/Seoul')),
        CHECK((source_origin IS NULL)<>(source_move IS NULL)),
        CHECK(octet_length(request_digest)=32),
        FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,current_home)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,trainer_id,source_version,cost_branch,source_at,source_origin)
          REFERENCES workforce_trainer_home_origins
          (organization_id,trainer_id,trainer_version,home_branch_id,recorded_at,origin),
        FOREIGN KEY(organization_id,trainer_id,end_move,known_until)
          REFERENCES workforce_trainer_home_transitions
            (organization_id,trainer_id,operation_id,recorded_at),
        FOREIGN KEY(organization_id,trainer_id,source_move,source_version,cost_branch,source_at)
          REFERENCES workforce_trainer_home_transitions
          (organization_id,trainer_id,operation_id,after_version,after_home_branch_id,recorded_at));
      CREATE INDEX workforce_performance_trainer_month ON workforce_additional_performances
        (organization_id,trainer_id,month,occurred_on DESC,recorded_at DESC,id);
      CREATE TABLE audit_additional_performance_events(
        organization_id uuid NOT NULL,id uuid NOT NULL,
        actor_id uuid NOT NULL,trainer_id uuid NOT NULL,
        recorded_at timestamptz NOT NULL,PRIMARY KEY(organization_id,id),
        FOREIGN KEY(organization_id,id,actor_id,trainer_id,recorded_at)
          REFERENCES workforce_additional_performances
            (organization_id,id,actor_id,trainer_id,recorded_at));
      ALTER TABLE workforce_additional_performances ADD CONSTRAINT additional_performance_audit
        FOREIGN KEY(organization_id,id)
          REFERENCES audit_additional_performance_events(organization_id,id)
        DEFERRABLE INITIALLY DEFERRED;
      CREATE TABLE workforce_closed_performance_requests(
        organization_id uuid NOT NULL,actor_id uuid NOT NULL,
        trainer_id uuid NOT NULL,id uuid NOT NULL,
        PRIMARY KEY(organization_id,actor_id,trainer_id,id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id));
      CREATE VIEW workforce_effective_additional_performances AS
        SELECT organization_id,trainer_id,month,cost_branch,amount_won,id AS source_id,
          'OTHER'::text AS source_kind FROM workforce_additional_performances
        UNION ALL
        SELECT organization_id,trainer_id,month,performed_branch,amount_won,session_id,
          'SUPPORT'::text FROM workforce_effective_support_amounts;
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute(
        "LOCK TABLE workforce_additional_performances,workforce_closed_performance_requests "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if op.get_bind().scalar(
        text("""SELECT EXISTS(SELECT FROM workforce_additional_performances)
         OR EXISTS(SELECT FROM workforce_closed_performance_requests)""")
    ):
        raise ValueError("ADDITIONAL_PERFORMANCE_HISTORY_PRESENT")
    op.execute("""
      DROP VIEW workforce_effective_additional_performances;
      ALTER TABLE workforce_additional_performances DROP CONSTRAINT additional_performance_audit;
      DROP TABLE audit_additional_performance_events,workforce_additional_performances,
        workforce_closed_performance_requests;
      ALTER TABLE workforce_trainer_home_origins DROP CONSTRAINT additional_home_origin_key;
      ALTER TABLE workforce_trainer_home_transitions DROP CONSTRAINT additional_home_move_key,
        DROP CONSTRAINT additional_home_end_key;
    """)
