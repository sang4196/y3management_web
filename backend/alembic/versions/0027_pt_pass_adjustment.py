"""Exact manual balance adjustments, preserving every original issuance/expiration fact."""

from sqlalchemy import text

from alembic import op

revision = "0027_pt_pass_adjustment"
down_revision = "0026_pt_pass_expiration"
branch_labels = None
depends_on = None


def integer(column: str, nonnegative: bool = True) -> str:
    return (
        f"{column} NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric) "
        f"AND {column}=trunc({column})" + (f" AND {column}>=0" if nonnegative else "")
    )


def hashed(column: str, hash_column: str) -> str:
    return (
        f"octet_length({hash_column})=32 AND "
        f"{hash_column}=sha256(convert_to(trunc({column})::text,'UTF8'))"
    )


def preflight(expected: str) -> None:
    op.execute("LOCK TABLE iam_installation IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE alembic_version,iam_policy_transitions IN ACCESS EXCLUSIVE MODE")
    bind = op.get_bind()
    if list(bind.execute(text("SELECT version_num FROM alembic_version")).scalars()) != [expected]:
        raise ValueError("PASS_ADJUSTMENT_SCHEMA_MISMATCH")
    if not bind.execute(
        text("""SELECT EXISTS(SELECT FROM iam_installation i JOIN
      iam_policy_transitions p
      ON p.id=i.policy_transition_id WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1
      AND p.to_version=2 AND p.target_schema_revision='0014_password_only')""")
    ).scalar_one():
        raise ValueError("PASS_ADJUSTMENT_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    # A multi-revision transaction can retain26 backfill FK events on tables we ALTER.
    # Validate them now, then restore the schema's initially-deferred FK timing.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute("SET CONSTRAINTS ALL DEFERRED")
    op.execute(f"""
    ALTER TABLE pt_passes ADD CONSTRAINT balance_origin_key
      UNIQUE(organization_id,id,initial_remaining_sessions,issued_at);
    CREATE TABLE pt_pass_balance_versions(
      organization_id uuid NOT NULL,pass_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
      remaining numeric NOT NULL CHECK({integer("remaining")}),remaining_hash bytea NOT NULL,
      kind text NOT NULL CHECK(kind IN ('issued','adjust')),source_operation_id uuid,
      before_version bigint,before_remaining numeric,before_hash bytea,delta numeric,delta_hash
        bytea,
      before_recorded_at timestamptz,state_version bigint NOT NULL,manual_expired boolean NOT NULL,
      state_recorded_at timestamptz NOT NULL,recorded_at timestamptz NOT NULL,
      origin_quantity bigint,origin_issued_at timestamptz,changed boolean NOT NULL DEFAULT true
        CHECK(changed),
      PRIMARY KEY(organization_id,pass_id,version),
      UNIQUE(organization_id,pass_id,version,remaining_hash),
      UNIQUE(organization_id,pass_id,version,remaining_hash,recorded_at),
      CHECK({hashed("remaining", "remaining_hash")}),
      CHECK(before_remaining IS NULL OR ({integer("before_remaining")})),
      CHECK(delta IS NULL OR ({integer("delta", False)})),
      CHECK(before_hash IS NULL OR ({hashed("before_remaining", "before_hash")})),
      CHECK(delta_hash IS NULL OR ({hashed("delta", "delta_hash")})),
      FOREIGN KEY(organization_id,pass_id) REFERENCES pt_passes(organization_id,id),
      FOREIGN KEY(organization_id,pass_id,origin_quantity,origin_issued_at)
        REFERENCES pt_passes(organization_id,id,initial_remaining_sessions,issued_at),
      FOREIGN KEY(organization_id,pass_id,before_version,before_hash,before_recorded_at)
        REFERENCES
          pt_pass_balance_versions(organization_id,pass_id,version,remaining_hash,recorded_at),
      FOREIGN KEY(organization_id,pass_id,state_version,manual_expired,state_recorded_at)
        REFERENCES
          pt_pass_state_versions(organization_id,pass_id,version,manual_expired,recorded_at),
      CHECK((kind='issued' AND version=1 AND source_operation_id IS NULL AND before_version IS NULL
          AND before_remaining IS NULL AND before_hash IS NULL AND delta IS NULL AND delta_hash
            IS NULL
          AND before_recorded_at IS NULL AND origin_quantity IS NOT NULL AND
            remaining=origin_quantity
          AND origin_issued_at IS NOT NULL AND recorded_at=origin_issued_at
          AND state_version=1 AND NOT manual_expired AND state_recorded_at=origin_issued_at)
        OR (kind='adjust' AND source_operation_id IS NOT NULL AND before_version IS NOT NULL
          AND before_version>0 AND version=before_version+1 AND before_remaining IS NOT NULL
          AND before_hash IS NOT NULL AND delta IS NOT NULL AND delta<>0 AND delta_hash IS NOT NULL
          AND before_recorded_at IS NOT NULL AND recorded_at>=before_recorded_at
          AND recorded_at>=state_recorded_at AND remaining=before_remaining+delta
          AND origin_quantity IS NULL AND origin_issued_at IS NULL)));
    CREATE TABLE pt_pass_balance_heads(
      organization_id uuid NOT NULL,pass_id uuid NOT NULL,current_version bigint NOT NULL
        CHECK(current_version>0),
      PRIMARY KEY(organization_id,pass_id),
      FOREIGN KEY(organization_id,pass_id) REFERENCES pt_passes(organization_id,id),
      FOREIGN KEY(organization_id,pass_id,current_version)
        REFERENCES pt_pass_balance_versions(organization_id,pass_id,version) DEFERRABLE
          INITIALLY DEFERRED);
    CREATE TABLE pt_pass_adjustment_operations(
      organization_id uuid NOT NULL,operation_id uuid NOT NULL,pass_id uuid NOT NULL,
      issued_branch_id uuid NOT NULL,actor_id uuid NOT NULL,
      actor_role text NOT NULL CHECK(actor_role IN ('MASTER','BRANCH_ADMIN')),actor_branch uuid,
      actor_branch_key uuid GENERATED ALWAYS AS
        (coalesce(actor_branch,'00000000-0000-0000-0000-000000000000'::uuid)) STORED NOT NULL,
      reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 200 AND reason=btrim(reason)
        AND length(btrim(reason))>0 AND reason !~ '[[:cntrl:]]'),
      before_version bigint NOT NULL CHECK(before_version>0),after_version bigint NOT NULL
        CHECK(after_version>0),
      before_remaining numeric NOT NULL CHECK({integer("before_remaining")}),
      delta numeric NOT NULL CHECK({integer("delta", False)}),
      after_remaining numeric NOT NULL CHECK({integer("after_remaining")}),
      before_hash bytea NOT NULL,delta_hash bytea NOT NULL,after_hash bytea NOT NULL,
      state_version bigint NOT NULL,manual_expired boolean NOT NULL,state_recorded_at
        timestamptz NOT NULL,
      before_recorded_at timestamptz NOT NULL,after_recorded_at timestamptz NOT NULL,
      recorded_at timestamptz NOT NULL,validated_at timestamptz,changed boolean NOT NULL,
      fingerprint bytea NOT NULL CHECK(octet_length(fingerprint)=32),
      PRIMARY KEY(organization_id,operation_id),
      CHECK({hashed("before_remaining", "before_hash")}),
      CHECK({hashed("delta", "delta_hash")}),CHECK({hashed("after_remaining", "after_hash")}),
      CHECK(after_remaining=before_remaining+delta),
      CHECK(recorded_at>=before_recorded_at AND recorded_at>=state_recorded_at),
      CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
        (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=issued_branch_id)),
      CHECK((changed AND delta<>0 AND after_version=before_version+1 AND
        after_recorded_at=recorded_at)
        OR (NOT changed AND delta=0 AND after_version=before_version AND
          after_recorded_at=before_recorded_at)),
      UNIQUE(organization_id,operation_id,pass_id,after_version,after_hash,recorded_at,changed),
      UNIQUE(organization_id,operation_id,before_version,before_hash,delta_hash,before_recorded_at,
        state_version,manual_expired,state_recorded_at),
UNIQUE(organization_id,operation_id,pass_id,issued_branch_id,actor_id,actor_role,actor_branch_key,
reason,before_version,after_version,before_hash,delta_hash,after_hash,state_version,manual_expired,
        state_recorded_at,before_recorded_at,recorded_at,changed),
      FOREIGN KEY(organization_id,pass_id,issued_branch_id) REFERENCES
        pt_passes(organization_id,id,issued_branch_id),
      FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
      FOREIGN KEY(organization_id,pass_id,before_version,before_hash,before_recorded_at)
        REFERENCES
          pt_pass_balance_versions(organization_id,pass_id,version,remaining_hash,recorded_at),
      FOREIGN KEY(organization_id,pass_id,after_version,after_hash,after_recorded_at)
        REFERENCES
          pt_pass_balance_versions(organization_id,pass_id,version,remaining_hash,recorded_at)
        DEFERRABLE INITIALLY DEFERRED,
      FOREIGN KEY(organization_id,pass_id,state_version,manual_expired,state_recorded_at)
        REFERENCES
          pt_pass_state_versions(organization_id,pass_id,version,manual_expired,recorded_at));
    ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_source_core_fk
      FOREIGN
        KEY(organization_id,source_operation_id,pass_id,version,remaining_hash,recorded_at,changed)
      REFERENCES pt_pass_adjustment_operations(organization_id,operation_id,pass_id,after_version,
        after_hash,recorded_at,changed) DEFERRABLE INITIALLY DEFERRED;
    ALTER TABLE pt_pass_balance_versions ADD CONSTRAINT balance_source_before_fk
      FOREIGN
        KEY(organization_id,source_operation_id,before_version,before_hash,delta_hash,before_recorded_at,
        state_version,manual_expired,state_recorded_at)
      REFERENCES
        pt_pass_adjustment_operations(organization_id,operation_id,before_version,before_hash,
        delta_hash,before_recorded_at,state_version,manual_expired,state_recorded_at) DEFERRABLE
          INITIALLY DEFERRED;
    CREATE TABLE audit_pass_adjustment_events(
      id uuid PRIMARY KEY,organization_id uuid NOT NULL,operation_id uuid NOT NULL,pass_id uuid
        NOT NULL,
      issued_branch_id uuid NOT NULL,actor_id uuid NOT NULL,actor_role text NOT
        NULL,actor_branch uuid,
      actor_branch_key uuid GENERATED ALWAYS AS
        (coalesce(actor_branch,'00000000-0000-0000-0000-000000000000'::uuid)) STORED NOT NULL,
      reason text NOT NULL,before_version bigint NOT NULL,after_version bigint NOT NULL,
      before_remaining numeric NOT NULL CHECK({integer("before_remaining")}),
      delta numeric NOT NULL CHECK({integer("delta", False)}),
      after_remaining numeric NOT NULL CHECK({integer("after_remaining")}),
      before_hash bytea NOT NULL,delta_hash bytea NOT NULL,after_hash bytea NOT NULL,
      state_version bigint NOT NULL,manual_expired boolean NOT NULL,state_recorded_at
        timestamptz NOT NULL,
      before_recorded_at timestamptz NOT NULL,recorded_at timestamptz NOT NULL,
      changed boolean NOT NULL DEFAULT true CHECK(changed),
      CHECK({hashed("before_remaining", "before_hash")}),CHECK({hashed("delta", "delta_hash")}),
      CHECK({
        hashed("after_remaining", "after_hash")
    }),CHECK(after_remaining=before_remaining+delta),
      CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
        (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=issued_branch_id)),
      UNIQUE(organization_id,operation_id),UNIQUE(organization_id,pass_id,after_version),
      CONSTRAINT audit_adjustment_core_fk FOREIGN
        KEY(organization_id,operation_id,pass_id,issued_branch_id,
actor_id,actor_role,actor_branch_key,reason,before_version,after_version,before_hash,delta_hash,
after_hash,state_version,manual_expired,state_recorded_at,before_recorded_at,recorded_at,changed)
      REFERENCES
        pt_pass_adjustment_operations(organization_id,operation_id,pass_id,issued_branch_id,
actor_id,actor_role,actor_branch_key,reason,before_version,after_version,before_hash,delta_hash,
after_hash,state_version,manual_expired,state_recorded_at,before_recorded_at,recorded_at,changed)
      DEFERRABLE INITIALLY DEFERRED);
    INSERT INTO pt_pass_balance_versions(organization_id,pass_id,version,remaining,remaining_hash,
kind,state_version,manual_expired,state_recorded_at,recorded_at,origin_quantity,origin_issued_at)
      SELECT organization_id,id,1,initial_remaining_sessions,
sha256(convert_to(initial_remaining_sessions::text,'UTF8')),'issued',1,false,issued_at,issued_at,
      initial_remaining_sessions,issued_at FROM pt_passes;
    INSERT INTO pt_pass_balance_heads(organization_id,pass_id,current_version)
      SELECT organization_id,id,1 FROM pt_passes;
    """)
    # Add snapshots without changing any original26 column or constraint.
    for table in ["pt_pass_state_versions", "pt_pass_state_operations", "audit_pass_state_events"]:
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN remaining_snapshot numeric, "
            "ADD COLUMN balance_version bigint, ADD COLUMN remaining_hash bytea"
        )
        op.execute(f"""UPDATE {table} s SET
          remaining_snapshot=p.initial_remaining_sessions,balance_version=1,
          remaining_hash=sha256(convert_to(p.initial_remaining_sessions::text,'UTF8'))
          FROM pt_passes p WHERE (p.organization_id,p.id)=(s.organization_id,s.pass_id)""")
        op.execute(f"""ALTER TABLE {table} ALTER COLUMN remaining_snapshot SET NOT NULL,
          ALTER COLUMN balance_version SET NOT NULL,ALTER COLUMN remaining_hash SET NOT NULL,
          ADD CONSTRAINT {table}_snapshot_check CHECK(balance_version>0 AND
            {integer("remaining_snapshot")} AND {
            hashed("remaining_snapshot", "remaining_hash")
        })""")
    op.execute("""
    ALTER TABLE pt_pass_state_operations ADD CONSTRAINT state_operations_balance_key
      UNIQUE(organization_id,operation_id,balance_version,remaining_hash);
    ALTER TABLE pt_pass_state_versions ADD CONSTRAINT state_initial_balance_version
      CHECK(kind<>'issued' OR balance_version=1);
    ALTER TABLE pt_pass_state_versions ADD CONSTRAINT state_versions_balance_fk
      FOREIGN KEY(organization_id,pass_id,balance_version,remaining_hash)
      REFERENCES pt_pass_balance_versions(organization_id,pass_id,version,remaining_hash)
        DEFERRABLE INITIALLY DEFERRED;
    ALTER TABLE pt_pass_state_versions ADD CONSTRAINT state_versions_operation_balance_fk
      FOREIGN KEY(organization_id,source_operation_id,balance_version,remaining_hash)
      REFERENCES
        pt_pass_state_operations(organization_id,operation_id,balance_version,remaining_hash)
        DEFERRABLE INITIALLY DEFERRED;
    ALTER TABLE pt_pass_state_operations ADD CONSTRAINT state_ops_balance_fk
      FOREIGN KEY(organization_id,pass_id,balance_version,remaining_hash)
      REFERENCES pt_pass_balance_versions(organization_id,pass_id,version,remaining_hash);
    ALTER TABLE audit_pass_state_events ADD CONSTRAINT state_audit_balance_fk
      FOREIGN KEY(organization_id,operation_id,balance_version,remaining_hash)
      REFERENCES
        pt_pass_state_operations(organization_id,operation_id,balance_version,remaining_hash)
        DEFERRABLE INITIALLY DEFERRED;
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute(
        "LOCK TABLE pt_pass_balance_heads,pt_pass_balance_versions,"
        "pt_pass_adjustment_operations,audit_pass_adjustment_events IN ACCESS EXCLUSIVE MODE"
    )
    if (
        op.get_bind()
        .execute(
            text("""SELECT EXISTS(SELECT FROM pt_pass_balance_versions WHERE
      version<>1 OR kind<>'issued')
      OR EXISTS(SELECT FROM pt_pass_adjustment_operations) OR EXISTS(SELECT FROM
        audit_pass_adjustment_events)""")
        )
        .scalar_one()
    ):
        raise ValueError("PASS_ADJUSTMENT_HISTORY_PRESENT")
    for table, constraints in {
        "pt_pass_state_versions": [
            "state_versions_balance_fk",
            "state_versions_operation_balance_fk",
            "state_initial_balance_version",
        ],
        "pt_pass_state_operations": ["state_ops_balance_fk"],
        "audit_pass_state_events": ["state_audit_balance_fk"],
    }.items():
        for constraint in constraints:
            op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}")
    op.execute("ALTER TABLE pt_pass_state_operations DROP CONSTRAINT state_operations_balance_key")
    op.execute("DROP TABLE audit_pass_adjustment_events")
    op.execute("DROP TABLE pt_pass_balance_heads")
    op.execute("ALTER TABLE pt_pass_balance_versions DROP CONSTRAINT balance_source_core_fk")
    op.execute("ALTER TABLE pt_pass_balance_versions DROP CONSTRAINT balance_source_before_fk")
    op.execute("DROP TABLE pt_pass_adjustment_operations")
    op.execute("DROP TABLE pt_pass_balance_versions")
    for table in ["pt_pass_state_versions", "pt_pass_state_operations", "audit_pass_state_events"]:
        op.execute(
            f"ALTER TABLE {table} DROP COLUMN remaining_snapshot,"
            "DROP COLUMN balance_version,DROP COLUMN remaining_hash"
        )
    op.execute("ALTER TABLE pt_passes DROP CONSTRAINT balance_origin_key")
