"""Cancel a recorded PT exactly once, restoring the original Pass at its current head."""

from sqlalchemy import text

from alembic import op

revision = "0034_pt_session_cancellation"
down_revision = "0033_pt_session_registration"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute(
        "LOCK TABLE iam_installation,alembic_version,iam_policy_transitions "
        "IN ACCESS EXCLUSIVE MODE"
    )
    conn = op.get_bind()
    if list(conn.scalars(text("SELECT version_num FROM alembic_version"))) != [expected]:
        raise ValueError("PT_CANCEL_SCHEMA_MISMATCH")
    if not conn.scalar(
        text("""SELECT EXISTS(SELECT FROM iam_installation i JOIN iam_policy_transitions p
        ON p.id=i.policy_transition_id WHERE i.id=1 AND i.auth_policy_version=2
         AND p.from_version=1 AND p.to_version=2
         AND p.target_schema_revision='0014_password_only')""")
    ):
        raise ValueError("PT_CANCEL_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute("SET CONSTRAINTS ALL DEFERRED")
    op.execute("""
      CREATE INDEX pt_sessions_performed_day ON pt_sessions
        (organization_id,performed_branch,slot_start DESC,recorded_at DESC,id);
      ALTER TABLE pt_sessions ADD CONSTRAINT pt_cancel_source_key UNIQUE
        (organization_id,id,pass_id,balance_after_version,performed_branch,recorded_at);
      CREATE TABLE pt_session_cancellations (
        organization_id uuid NOT NULL,operation_id uuid NOT NULL,session_id uuid NOT NULL,
        actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
          performed_branch uuid NOT NULL,
        pass_id uuid NOT NULL,consume_version bigint NOT NULL,restore_version bigint NOT NULL,
        recorded_at timestamptz NOT NULL,cancelled_at timestamptz NOT NULL,reason text NOT NULL,
        PRIMARY KEY(organization_id,operation_id), UNIQUE(organization_id,session_id),
        UNIQUE(organization_id,operation_id,pass_id,restore_version,cancelled_at),
        UNIQUE(organization_id,operation_id,session_id,actor_id,actor_role,performed_branch,
          reason,cancelled_at),
        CHECK(cancelled_at>=recorded_at AND restore_version>consume_version),
        CHECK(length(reason) BETWEEN 1 AND 200 AND reason=btrim(reason)
          AND reason !~ '[[:cntrl:]]'),
        CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
          (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL
          AND actor_branch=performed_branch)),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,session_id,pass_id,consume_version,performed_branch,recorded_at)
          REFERENCES pt_sessions(organization_id,id,pass_id,balance_after_version,
          performed_branch,recorded_at));
      CREATE TABLE audit_pt_cancellation_events (
        organization_id uuid NOT NULL,operation_id uuid NOT NULL,session_id uuid NOT NULL,
        actor_id uuid NOT NULL,actor_role text NOT NULL,performed_branch uuid NOT NULL,
        reason text NOT NULL,cancelled_at timestamptz NOT NULL,
        PRIMARY KEY(organization_id,operation_id),
        FOREIGN KEY(organization_id,operation_id,session_id,actor_id,actor_role,performed_branch,
          reason,cancelled_at) REFERENCES pt_session_cancellations
          (organization_id,operation_id,session_id,actor_id,actor_role,performed_branch,reason,
          cancelled_at));
      ALTER TABLE pt_session_cancellations ADD CONSTRAINT pt_cancel_audit_fk
        FOREIGN KEY(organization_id,operation_id) REFERENCES audit_pt_cancellation_events
          (organization_id,operation_id) DEFERRABLE INITIALLY DEFERRED;
      ALTER TABLE pt_pass_balance_versions ADD COLUMN source_cancellation_id uuid;
      ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_restore_key
        UNIQUE(organization_id,source_cancellation_id,pass_id,version,recorded_at);
      ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_restore_cancel_fk
        FOREIGN KEY(organization_id,source_cancellation_id,pass_id,version,recorded_at)
          REFERENCES pt_session_cancellations(organization_id,operation_id,pass_id,
          restore_version,cancelled_at)
          DEFERRABLE INITIALLY DEFERRED;
      ALTER TABLE pt_session_cancellations ADD CONSTRAINT pt_cancel_restore_fk
        FOREIGN KEY(organization_id,operation_id,pass_id,restore_version,cancelled_at)
          REFERENCES pt_pass_balance_versions(organization_id,source_cancellation_id,pass_id,
          version,recorded_at)
          DEFERRABLE INITIALLY DEFERRED;

      DO $$
      DECLARE old_shape text; old_note text; old_kind text;
      BEGIN
        SELECT pg_get_constraintdef(oid),obj_description(oid,'pg_constraint')
          INTO STRICT old_shape,old_note
          FROM pg_constraint WHERE conrelid='pt_pass_balance_versions'::regclass
          AND conname='balance_recording_shape';
        SELECT pg_get_constraintdef(oid) INTO STRICT old_kind FROM pg_constraint
          WHERE conrelid='pt_pass_balance_versions'::regclass AND conname='balance_recording_kind';
        ALTER TABLE pt_pass_balance_versions DROP CONSTRAINT balance_recording_shape,
          DROP CONSTRAINT balance_recording_kind;
        ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_cancellable_kind
          CHECK(kind IN ('issued','adjust','consume','restore'));
        EXECUTE format('ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT '
          'balance_cancellable_shape '
          'CHECK ((source_cancellation_id IS NULL AND %s) OR '
          '(kind=''restore'' AND source_cancellation_id IS NOT NULL '
          'AND source_pt_session_id IS NULL '
          'AND source_operation_id IS NULL AND before_version IS NOT NULL AND before_version>0 '
          'AND version=before_version+1 AND before_remaining IS NOT NULL '
          'AND before_hash IS NOT NULL '
          'AND delta IS NOT NULL AND delta=1 AND delta_hash IS NOT NULL '
          'AND before_recorded_at IS NOT NULL '
          'AND recorded_at>=before_recorded_at AND recorded_at>=state_recorded_at '
          'AND remaining=before_remaining+1 AND origin_quantity IS NULL '
          'AND origin_issued_at IS NULL))',
          substr(old_shape,7));
        EXECUTE format('COMMENT ON CONSTRAINT balance_cancellable_shape ON '
          'pt_pass_balance_versions IS %L',
          jsonb_build_object('shape',old_shape,'kind',old_kind,'note',old_note)::text);
      END $$;
      CREATE VIEW pt_effective_sessions AS SELECT s.* FROM pt_sessions s WHERE NOT EXISTS
        (SELECT FROM pt_session_cancellations c WHERE (c.organization_id,
          c.session_id)=(s.organization_id,s.id));
      CREATE VIEW pt_effective_session_payments AS SELECT p.* FROM pt_session_payments p JOIN
          pt_effective_sessions s
        ON (s.organization_id,s.id)=(p.organization_id,p.session_id);
      CREATE VIEW pt_pending_support_sessions AS SELECT organization_id,id,trainer_id,month,
          performed_branch
        FROM pt_effective_sessions WHERE support_pending;
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute("LOCK TABLE pt_session_cancellations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(text("SELECT EXISTS(SELECT FROM pt_session_cancellations)")):
        raise ValueError("PT_CANCELLATION_HISTORY_PRESENT")
    op.execute("""
      DROP VIEW pt_pending_support_sessions,pt_effective_session_payments,pt_effective_sessions;
      DO $$ DECLARE previous jsonb; BEGIN
        SELECT obj_description(oid,'pg_constraint')::jsonb INTO STRICT previous
          FROM pg_constraint WHERE conrelid='pt_pass_balance_versions'::regclass
          AND conname='balance_cancellable_shape';
        ALTER TABLE pt_pass_balance_versions DROP CONSTRAINT balance_cancellable_shape,
          DROP CONSTRAINT balance_cancellable_kind;
        EXECUTE format('ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT '
          'balance_recording_shape %s, '
          'ADD CONSTRAINT balance_recording_kind %s',previous->>'shape',previous->>'kind');
        EXECUTE format('COMMENT ON CONSTRAINT balance_recording_shape ON '
          'pt_pass_balance_versions IS %L',
          previous->>'note');
      END $$;
      ALTER TABLE pt_session_cancellations DROP CONSTRAINT pt_cancel_restore_fk,
        DROP CONSTRAINT pt_cancel_audit_fk;
      ALTER TABLE pt_pass_balance_versions DROP COLUMN source_cancellation_id;
      DROP TABLE audit_pt_cancellation_events,pt_session_cancellations;
      ALTER TABLE pt_sessions DROP CONSTRAINT pt_cancel_source_key;
      DROP INDEX pt_sessions_performed_day;
    """)
