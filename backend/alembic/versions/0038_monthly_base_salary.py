"""Manual base salary for one Trainer and one settlement month."""

from sqlalchemy import text

from alembic import op

revision = "0038_monthly_base_salary"
down_revision = "0037_performance_corrections"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute(
        "LOCK TABLE iam_installation,iam_policy_transitions,alembic_version "
        "IN ACCESS EXCLUSIVE MODE"
    )
    db = op.get_bind()
    if list(db.scalars(text("SELECT version_num FROM alembic_version"))) != [expected]:
        raise ValueError("MONTHLY_BASE_SCHEMA_MISMATCH")
    if not db.scalar(
        text("""SELECT EXISTS(SELECT FROM iam_installation i
       JOIN iam_policy_transitions p ON p.id=i.policy_transition_id
       WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1 AND p.to_version=2
         AND p.target_schema_revision='0014_password_only')""")
    ):
        raise ValueError("MONTHLY_BASE_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("""
      CREATE TABLE settlement_monthly_base_versions (
        organization_id uuid NOT NULL,trainer_id uuid NOT NULL,month date NOT NULL,
        revision bigint NOT NULL CHECK(revision>0),id uuid NOT NULL,kind text NOT NULL,
        previous_revision bigint GENERATED ALWAYS AS (nullif(revision-1,0)) STORED,
        manual_before numeric,manual_after numeric,general_id uuid,general_revision bigint,
        general_start date,general_won numeric,applied_before numeric,applied_after numeric,
        actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
        current_home uuid NOT NULL,
        reason text NOT NULL CHECK(length(btrim(reason))>0 AND reason !~ '[[:cntrl:]]'),
        recorded_at timestamptz NOT NULL,request_digest bytea NOT NULL
          CHECK(octet_length(request_digest)=32),
        PRIMARY KEY(organization_id,trainer_id,month,revision),UNIQUE(organization_id,id),
        UNIQUE(organization_id,id,actor_id,trainer_id,month,revision,recorded_at),
        CHECK(EXTRACT(day FROM month)=1 AND (revision>1 OR kind='set')),
        CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
          (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=current_home)),
        CHECK((general_id IS NULL)=(general_revision IS NULL) AND
              (general_id IS NULL)=(general_start IS NULL)
              AND (general_id IS NULL)=(general_won IS NULL)
              AND (general_id IS NULL OR (general_revision>0 AND general_start<=month))),
        CHECK((kind='set' AND manual_before IS NULL AND manual_after IS NOT NULL) OR
              (kind='edit' AND manual_before IS NOT NULL AND manual_after IS NOT NULL
                AND manual_before<>manual_after) OR
              (kind='release' AND manual_before IS NOT NULL AND manual_after IS NULL)),
        CHECK(applied_before IS NOT DISTINCT FROM coalesce(manual_before,general_won)
          AND applied_after IS NOT DISTINCT FROM coalesce(manual_after,general_won)),
        CHECK(manual_before IS NULL OR (manual_before>=0 AND manual_before=trunc(manual_before)
          AND manual_before NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))),
        CHECK(manual_after IS NULL OR (manual_after>=0 AND manual_after=trunc(manual_after)
          AND manual_after NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))),
        CHECK(general_won IS NULL OR (general_won>=0 AND general_won=trunc(general_won)
          AND general_won NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))),
        FOREIGN KEY(organization_id,trainer_id,month,previous_revision)
          REFERENCES settlement_monthly_base_versions(organization_id,trainer_id,month,revision),
        FOREIGN KEY(organization_id,trainer_id,month)
          REFERENCES settlement_months(organization_id,trainer_id,month),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,current_home)
          REFERENCES organization_branches(organization_id,id));
      CREATE FUNCTION check_monthly_base_predecessor() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF NEW.revision>1 AND NOT EXISTS(SELECT FROM settlement_monthly_base_versions p
          WHERE (p.organization_id,p.trainer_id,p.month,p.revision)=
            (NEW.organization_id,NEW.trainer_id,NEW.month,NEW.revision-1)
            AND p.manual_after IS NOT DISTINCT FROM NEW.manual_before
            AND p.recorded_at<=NEW.recorded_at) THEN
            RAISE EXCEPTION 'MONTHLY_BASE_PREDECESSOR_CONFLICT' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
      END $$;
      CREATE TRIGGER monthly_base_predecessor BEFORE INSERT ON settlement_monthly_base_versions
        FOR EACH ROW EXECUTE FUNCTION check_monthly_base_predecessor();
      CREATE TABLE audit_monthly_base_events (
        organization_id uuid NOT NULL,id uuid NOT NULL,actor_id uuid NOT NULL,
        trainer_id uuid NOT NULL,month date NOT NULL,revision bigint NOT NULL,
        recorded_at timestamptz NOT NULL,
        PRIMARY KEY(organization_id,id),
        FOREIGN KEY(organization_id,id,actor_id,trainer_id,month,revision,recorded_at)
          REFERENCES settlement_monthly_base_versions
          (organization_id,id,actor_id,trainer_id,month,revision,recorded_at));
      ALTER TABLE settlement_monthly_base_versions ADD CONSTRAINT monthly_base_audit
        FOREIGN KEY(organization_id,id) REFERENCES audit_monthly_base_events(organization_id,id)
        DEFERRABLE INITIALLY DEFERRED;
      CREATE TABLE settlement_closed_base_requests (
        organization_id uuid NOT NULL,actor_id uuid NOT NULL,trainer_id uuid NOT NULL,
        month date NOT NULL CHECK(EXTRACT(day FROM month)=1),id uuid NOT NULL,
        PRIMARY KEY(organization_id,actor_id,trainer_id,month,id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id));
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute(
        "LOCK TABLE settlement_monthly_base_versions,settlement_closed_base_requests "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if op.get_bind().scalar(
        text("""SELECT EXISTS(SELECT FROM settlement_monthly_base_versions)
          OR EXISTS(SELECT FROM settlement_closed_base_requests)""")
    ):
        raise ValueError("MONTHLY_BASE_HISTORY_PRESENT")
    op.execute("""
      ALTER TABLE settlement_monthly_base_versions DROP CONSTRAINT monthly_base_audit;
      DROP TABLE audit_monthly_base_events,settlement_closed_base_requests,
        settlement_monthly_base_versions;
      DROP FUNCTION check_monthly_base_predecessor();
    """)
