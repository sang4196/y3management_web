"""Record completed PT, its balance consumption, and the locked settlement month."""

from sqlalchemy import text

from alembic import op

revision = "0033_pt_session_registration"
down_revision = "0032_branch_operating_state"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute("LOCK TABLE iam_installation IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE alembic_version,iam_policy_transitions IN ACCESS EXCLUSIVE MODE")
    bind = op.get_bind()
    if list(bind.execute(text("SELECT version_num FROM alembic_version")).scalars()) != [expected]:
        raise ValueError("PT_RECORDING_SCHEMA_MISMATCH")
    if not bind.execute(
        text("""SELECT EXISTS(SELECT FROM iam_installation i JOIN iam_policy_transitions p
      ON p.id=i.policy_transition_id WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1
      AND p.to_version=2 AND p.target_schema_revision='0014_password_only')""")
    ).scalar_one():
        raise ValueError("PT_RECORDING_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute("SET CONSTRAINTS ALL DEFERRED")
    op.execute("""
      CREATE TABLE organization_branch_operating_origins (
        organization_id uuid NOT NULL, branch_id uuid NOT NULL,
        active boolean NOT NULL, branch_version bigint NOT NULL CHECK(branch_version>0),
        observed_at timestamptz NOT NULL,
        PRIMARY KEY(organization_id,branch_id),
        FOREIGN KEY(organization_id,branch_id) REFERENCES
          organization_branches(organization_id,id));
      INSERT INTO organization_branch_operating_origins
        SELECT b.organization_id,b.id,b.active,b.row_version,statement_timestamp()
        FROM organization_branches b
        WHERE NOT EXISTS (SELECT FROM audit_events a
          WHERE a.organization_id=b.organization_id AND a.target_id=b.id
            AND a.action='branch_create' AND a.success AND a.after_state='OPERATING_AT_CREATION');
      CREATE TABLE settlement_months (
        organization_id uuid NOT NULL, trainer_id uuid NOT NULL, month date NOT NULL,
        status text NOT NULL CHECK(status IN ('UNFINALIZED','FINALIZED')),
        PRIMARY KEY(organization_id,trainer_id,month),
        FOREIGN KEY(organization_id,trainer_id)
          REFERENCES workforce_trainers(organization_id,id),
        CHECK(extract(day FROM month)=1));
      CREATE TABLE pt_training_closed_operations (
        organization_id uuid NOT NULL, actor_id uuid NOT NULL, trainer_id uuid NOT NULL,
        operation_id uuid NOT NULL, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(organization_id,actor_id,trainer_id,operation_id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id));
      ALTER TABLE pt_passes ADD CONSTRAINT pt_recording_pass_member_key
        UNIQUE(organization_id,id,member_id);
      CREATE TABLE pt_sessions (
        id uuid PRIMARY KEY, organization_id uuid NOT NULL, actor_id uuid NOT NULL,
        trainer_id uuid NOT NULL, member_id uuid NOT NULL, member_version bigint NOT NULL,
        trainer_home uuid NOT NULL, member_home uuid NOT NULL, performed_branch uuid NOT NULL,
        pass_id uuid NOT NULL, balance_after_version bigint NOT NULL,
        month date NOT NULL, slot_start timestamptz NOT NULL, start_from timestamptz NOT NULL,
        start_before timestamptz NOT NULL, timing_evidence jsonb NOT NULL,
        timing_digest bytea NOT NULL
          CHECK(timing_digest=sha256(convert_to(timing_evidence::text,'UTF8'))),
        recorded_at timestamptz NOT NULL, request_digest bytea NOT NULL,
        confirmation_nonce uuid NOT NULL DEFAULT gen_random_uuid(),
        confirmed_prior_count bigint NOT NULL CHECK(confirmed_prior_count>=0),
        confirmed_prior_digest bytea,
        CHECK((confirmed_prior_count=0 AND confirmed_prior_digest IS NULL)
          OR (confirmed_prior_count>0 AND confirmed_prior_digest IS NOT NULL
            AND octet_length(confirmed_prior_digest)=32)),
        compensation_version bigint NOT NULL CHECK(compensation_version>0),
        rate_percent integer NOT NULL CHECK(rate_percent BETWEEN 0 AND 100),
        fixed_amount_won numeric NOT NULL CHECK(fixed_amount_won>=0
          AND fixed_amount_won NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)
          AND fixed_amount_won=trunc(fixed_amount_won) AND length(fixed_amount_won::text)<=1024),
        payment_id uuid, support_pending boolean NOT NULL,
        UNIQUE(organization_id,id), UNIQUE(organization_id,id,pass_id,balance_after_version),
        UNIQUE(organization_id,payment_id),
        UNIQUE(organization_id,id,actor_id,trainer_id,performed_branch,recorded_at,timing_digest),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,trainer_id,month)
          REFERENCES settlement_months(organization_id,trainer_id,month),
        FOREIGN KEY(organization_id,member_id,member_version,member_home)
          REFERENCES membership_member_versions(organization_id,member_id,version,home_branch_id),
        FOREIGN KEY(organization_id,trainer_home)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,performed_branch)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,pass_id,member_id)
          REFERENCES pt_passes(organization_id,id,member_id),
        CHECK(month=date_trunc('month',timezone('Asia/Seoul',slot_start))::date),
        CHECK(extract(minute FROM timezone('Asia/Seoul',slot_start)) IN (0,30)
          AND extract(second FROM slot_start)=0),
        CHECK(slot_start<=start_from AND start_from<start_before
          AND start_before<=slot_start+interval '30 minutes' AND start_before<=recorded_at),
        CHECK(octet_length(request_digest)=32 AND jsonb_typeof(timing_evidence)='array'),
        CHECK((support_pending AND trainer_home<>performed_branch AND payment_id IS NULL)
          OR (NOT support_pending AND trainer_home=performed_branch AND payment_id=id
              AND payment_id IS NOT NULL)));
      CREATE INDEX pt_sessions_performance_slot ON pt_sessions
        (organization_id,trainer_id,member_id,performed_branch,slot_start);
      CREATE TABLE pt_session_payments (
        organization_id uuid NOT NULL, session_id uuid NOT NULL,
        payment_type text NOT NULL CHECK(payment_type IN ('RATE','FIXED_AMOUNT')),
        amount_won numeric NOT NULL CHECK(amount_won>=0 AND amount_won=trunc(amount_won)
          AND amount_won NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric)
          AND length(amount_won::text)<=1025),
        PRIMARY KEY(organization_id,session_id),
        FOREIGN KEY(organization_id,session_id) REFERENCES pt_sessions(organization_id,payment_id)
          DEFERRABLE INITIALLY DEFERRED);
      ALTER TABLE pt_sessions ADD CONSTRAINT pt_session_payment_fk
        FOREIGN KEY(organization_id,payment_id)
        REFERENCES pt_session_payments(organization_id,session_id) DEFERRABLE INITIALLY DEFERRED;
      CREATE TABLE audit_pt_session_events (
        organization_id uuid NOT NULL, session_id uuid NOT NULL, actor_id uuid NOT NULL,
        trainer_id uuid NOT NULL, performed_branch uuid NOT NULL, recorded_at timestamptz NOT NULL,
        timing_evidence jsonb NOT NULL CHECK(jsonb_typeof(timing_evidence)='array'),
        timing_digest bytea NOT NULL
          CHECK(timing_digest=sha256(convert_to(timing_evidence::text,'UTF8'))),
        PRIMARY KEY(organization_id,session_id),
        FOREIGN KEY(organization_id,session_id,actor_id,trainer_id,performed_branch,
          recorded_at,timing_digest) REFERENCES pt_sessions
          (organization_id,id,actor_id,trainer_id,performed_branch,recorded_at,timing_digest));
      ALTER TABLE pt_sessions ADD CONSTRAINT pt_session_audit_fk
        FOREIGN KEY(organization_id,id) REFERENCES
        audit_pt_session_events(organization_id,session_id)
        DEFERRABLE INITIALLY DEFERRED;
      ALTER TABLE pt_pass_balance_versions ADD COLUMN source_pt_session_id uuid;
      ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_pt_key
        UNIQUE(organization_id,pass_id,version,source_pt_session_id);
      ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_pt_session_fk
        FOREIGN KEY(organization_id,source_pt_session_id,pass_id,version)
        REFERENCES pt_sessions(organization_id,id,pass_id,balance_after_version)
        DEFERRABLE INITIALLY DEFERRED;
      ALTER TABLE pt_sessions ADD CONSTRAINT pt_session_balance_fk
        FOREIGN KEY(organization_id,pass_id,balance_after_version,id)
        REFERENCES pt_pass_balance_versions(organization_id,pass_id,version,source_pt_session_id)
        DEFERRABLE INITIALLY DEFERRED;
    """)
    op.execute("""
      DO $$
      DECLARE old_shape pg_constraint%ROWTYPE;
        old_kind pg_constraint%ROWTYPE;
        old_shape_definition text;
        old_kind_definition text;
      BEGIN
        SELECT * INTO STRICT old_shape FROM pg_constraint
          WHERE conrelid='pt_pass_balance_versions'::regclass AND contype='c'
            AND pg_get_constraintdef(oid) LIKE '%origin_quantity%'
            AND pg_get_constraintdef(oid) LIKE '%source_operation_id%';
        SELECT * INTO STRICT old_kind FROM pg_constraint
          WHERE conrelid='pt_pass_balance_versions'::regclass AND contype='c'
            AND conname='pt_pass_balance_versions_kind_check';
        old_shape_definition := pg_get_constraintdef(old_shape.oid);
        old_kind_definition := pg_get_constraintdef(old_kind.oid);
        EXECUTE format('ALTER TABLE pt_pass_balance_versions DROP CONSTRAINT %I, '
          'DROP CONSTRAINT %I',old_shape.conname,old_kind.conname);
        ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_recording_kind
          CHECK(kind IN ('issued','adjust','consume'));
        EXECUTE format('ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT '
          'balance_recording_shape CHECK ((source_pt_session_id IS NULL AND %s) OR '
          '(kind=''consume'' AND source_pt_session_id IS NOT NULL AND source_operation_id IS NULL '
          'AND before_version IS NOT NULL AND before_version>0 AND version=before_version+1 '
          'AND before_remaining IS NOT NULL AND before_hash IS NOT NULL AND delta IS NOT NULL '
          'AND delta=-1 AND delta_hash IS NOT NULL AND before_recorded_at IS NOT NULL '
          'AND recorded_at>=before_recorded_at AND recorded_at>=state_recorded_at '
          'AND remaining=before_remaining+delta AND origin_quantity IS NULL '
          'AND origin_issued_at IS NULL))', substr(old_shape_definition,7));
        EXECUTE format('COMMENT ON CONSTRAINT balance_recording_shape ON '
          'pt_pass_balance_versions IS %L',jsonb_build_object('shape_name',old_shape.conname,
          'shape',old_shape_definition,'kind_name',old_kind.conname,
          'kind',old_kind_definition)::text);
      END $$;
    """)


def downgrade() -> None:
    preflight(revision)
    bind = op.get_bind()
    op.execute(
        "LOCK TABLE pt_sessions,settlement_months,pt_training_closed_operations "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if bind.scalar(
        text("""SELECT EXISTS(SELECT FROM pt_sessions) OR
          EXISTS(SELECT FROM settlement_months) OR
          EXISTS(SELECT FROM pt_training_closed_operations)""")
    ):
        raise ValueError("PT_RECORDING_HISTORY_PRESENT")
    op.execute("""
      DO $$
      DECLARE previous jsonb;
      BEGIN
        SELECT obj_description(oid,'pg_constraint')::jsonb INTO STRICT previous
          FROM pg_constraint WHERE conrelid='pt_pass_balance_versions'::regclass
            AND conname='balance_recording_shape';
        ALTER TABLE pt_pass_balance_versions DROP CONSTRAINT balance_recording_shape,
          DROP CONSTRAINT balance_recording_kind;
        EXECUTE format('ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT %I %s, '
          'ADD CONSTRAINT %I %s',previous->>'shape_name',previous->>'shape',
          previous->>'kind_name',previous->>'kind');
      END $$;
      ALTER TABLE pt_sessions DROP CONSTRAINT pt_session_balance_fk,
        DROP CONSTRAINT pt_session_payment_fk,DROP CONSTRAINT pt_session_audit_fk;
      ALTER TABLE pt_pass_balance_versions DROP COLUMN source_pt_session_id;
      DROP TABLE audit_pt_session_events,pt_session_payments,pt_sessions,settlement_months,
        organization_branch_operating_origins,pt_training_closed_operations;
      ALTER TABLE pt_passes DROP CONSTRAINT pt_recording_pass_member_key;
    """)
