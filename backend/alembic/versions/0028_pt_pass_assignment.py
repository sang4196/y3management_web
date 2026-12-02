"""Current assigned Trainer and immutable causal history, separate from initial issue facts."""

from sqlalchemy import text

from alembic import op

revision = "0028_pt_pass_assignment"
down_revision = "0027_pt_pass_adjustment"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute("LOCK TABLE iam_installation IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE alembic_version,iam_policy_transitions IN ACCESS EXCLUSIVE MODE")
    bind = op.get_bind()
    if list(bind.execute(text("SELECT version_num FROM alembic_version")).scalars()) != [expected]:
        raise ValueError("PASS_ASSIGNMENT_SCHEMA_MISMATCH")
    if not bind.execute(
        text("""SELECT EXISTS(SELECT FROM iam_installation i JOIN iam_policy_transitions p
      ON p.id=i.policy_transition_id WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1
      AND p.to_version=2 AND p.target_schema_revision='0014_password_only')""")
    ).scalar_one():
        raise ValueError("PASS_ASSIGNMENT_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    # A seeded25→latest transaction must finish prior revision FK checks before ALTER.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute("SET CONSTRAINTS ALL DEFERRED")
    op.execute("""
    ALTER TABLE pt_passes ADD CONSTRAINT assignment_origin_key
      UNIQUE(organization_id,id,trainer_id,trainer_version,issued_at);
    ALTER TABLE pt_passes ADD CONSTRAINT assignment_member_key UNIQUE(organization_id,id,member_id);
    CREATE TABLE pt_pass_assignment_versions(
      organization_id uuid NOT NULL,pass_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
      trainer_id uuid NOT NULL,target_trainer_version bigint NOT NULL
      CHECK(target_trainer_version>0),
      kind text NOT NULL CHECK(kind IN ('issued','assign')),source_operation_id uuid,
      before_version bigint,before_trainer uuid,before_recorded_at timestamptz,
      recorded_at timestamptz NOT NULL,origin_trainer uuid,origin_trainer_version
      bigint,origin_issued_at timestamptz,
      changed boolean NOT NULL DEFAULT true CHECK(changed),
      PRIMARY KEY(organization_id,pass_id,version),
      UNIQUE(organization_id,pass_id,version,trainer_id,recorded_at),
      FOREIGN KEY(organization_id,pass_id) REFERENCES pt_passes(organization_id,id),
      FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id),
      FOREIGN KEY(organization_id,pass_id,origin_trainer,origin_trainer_version,origin_issued_at)
        REFERENCES pt_passes(organization_id,id,trainer_id,trainer_version,issued_at),
      FOREIGN KEY(organization_id,pass_id,before_version,before_trainer,before_recorded_at)
        REFERENCES
        pt_pass_assignment_versions(organization_id,pass_id,version,trainer_id,recorded_at),
      CHECK((kind='issued' AND version=1 AND source_operation_id IS NULL AND before_version IS NULL
          AND before_trainer IS NULL AND before_recorded_at IS NULL
          AND origin_trainer IS NOT NULL AND trainer_id=origin_trainer AND origin_trainer_version
          IS NOT NULL
          AND target_trainer_version=origin_trainer_version AND origin_issued_at IS NOT NULL AND
          recorded_at=origin_issued_at)
        OR (kind='assign' AND source_operation_id IS NOT NULL AND before_version IS NOT NULL AND
        before_version>0
          AND version=before_version+1 AND before_trainer IS NOT NULL AND trainer_id<>before_trainer
          AND before_recorded_at IS NOT NULL AND recorded_at>=before_recorded_at AND
          origin_trainer IS NULL
          AND origin_trainer_version IS NULL AND origin_issued_at IS NULL)));
    CREATE TABLE pt_pass_assignment_heads(
      organization_id uuid NOT NULL,pass_id uuid NOT NULL,current_version bigint NOT NULL
      CHECK(current_version>0),
      PRIMARY KEY(organization_id,pass_id),
      FOREIGN KEY(organization_id,pass_id) REFERENCES pt_passes(organization_id,id),
      FOREIGN KEY(organization_id,pass_id,current_version)
        REFERENCES pt_pass_assignment_versions(organization_id,pass_id,version) DEFERRABLE
        INITIALLY DEFERRED);
    CREATE TABLE pt_pass_assignment_operations(
      organization_id uuid NOT NULL,operation_id uuid NOT NULL,pass_id uuid NOT NULL,
      member_id uuid NOT NULL,member_version bigint NOT NULL
      CHECK(member_version>0),management_home uuid NOT NULL,
      actor_id uuid NOT NULL,actor_role text NOT NULL CHECK(actor_role IN
      ('MASTER','BRANCH_ADMIN')),actor_branch uuid,
      actor_branch_key uuid GENERATED ALWAYS AS
        (coalesce(actor_branch,'00000000-0000-0000-0000-000000000000'::uuid)) STORED NOT NULL,
      before_version bigint NOT NULL CHECK(before_version>0),after_version bigint NOT NULL
      CHECK(after_version>0),
      before_trainer uuid NOT NULL,after_trainer uuid NOT NULL,target_trainer_version bigint NOT
      NULL CHECK(target_trainer_version>0),
      before_recorded_at timestamptz NOT NULL,after_recorded_at timestamptz NOT NULL,recorded_at
      timestamptz NOT NULL,
      validated_at timestamptz,changed boolean NOT NULL,fingerprint bytea NOT NULL
      CHECK(octet_length(fingerprint)=32),
      PRIMARY KEY(organization_id,operation_id),
      UNIQUE(organization_id,operation_id,pass_id,after_version,after_trainer,target_trainer_version,recorded_at,changed),
      UNIQUE(organization_id,operation_id,before_version,before_trainer,before_recorded_at),
      UNIQUE(organization_id,operation_id,pass_id,member_id,member_version,management_home,actor_id,actor_role,
        actor_branch_key,before_version,after_version,before_trainer,after_trainer,target_trainer_version,before_recorded_at,recorded_at,changed),
      FOREIGN KEY(organization_id,pass_id,member_id) REFERENCES
      pt_passes(organization_id,id,member_id),
      FOREIGN KEY(organization_id,member_id,member_version,management_home)
        REFERENCES membership_member_versions(organization_id,member_id,version,home_branch_id),
      FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
      FOREIGN KEY(organization_id,after_trainer) REFERENCES workforce_trainers(organization_id,id),
      FOREIGN KEY(organization_id,pass_id,before_version,before_trainer,before_recorded_at)
        REFERENCES
        pt_pass_assignment_versions(organization_id,pass_id,version,trainer_id,recorded_at),
      FOREIGN KEY(organization_id,pass_id,after_version,after_trainer,after_recorded_at)
        REFERENCES
        pt_pass_assignment_versions(organization_id,pass_id,version,trainer_id,recorded_at)
        DEFERRABLE INITIALLY DEFERRED,
      CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
        (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=management_home)),
      CHECK(recorded_at>=before_recorded_at),
      CHECK((changed AND before_trainer<>after_trainer AND after_version=before_version+1 AND
      after_recorded_at=recorded_at)
        OR (NOT changed AND before_trainer=after_trainer AND after_version=before_version AND
        after_recorded_at=before_recorded_at)));
    ALTER TABLE pt_pass_assignment_versions ADD CONSTRAINT assignment_source_core_fk
      FOREIGN
      KEY(organization_id,source_operation_id,pass_id,version,trainer_id,target_trainer_version,recorded_at,changed)
      REFERENCES
      pt_pass_assignment_operations(organization_id,operation_id,pass_id,after_version,after_trainer,
        target_trainer_version,recorded_at,changed) DEFERRABLE INITIALLY DEFERRED;
    ALTER TABLE pt_pass_assignment_versions ADD CONSTRAINT assignment_source_before_fk
      FOREIGN
      KEY(organization_id,source_operation_id,before_version,before_trainer,before_recorded_at)
      REFERENCES
      pt_pass_assignment_operations(organization_id,operation_id,before_version,before_trainer,before_recorded_at)
      DEFERRABLE INITIALLY DEFERRED;
    CREATE TABLE audit_pass_assignment_events(
      id uuid PRIMARY KEY,organization_id uuid NOT NULL,operation_id uuid NOT NULL,pass_id uuid
      NOT NULL,
      member_id uuid NOT NULL,member_version bigint NOT NULL,management_home uuid NOT NULL,
      actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
      actor_branch_key uuid GENERATED ALWAYS AS
        (coalesce(actor_branch,'00000000-0000-0000-0000-000000000000'::uuid)) STORED NOT NULL,
      before_version bigint NOT NULL,after_version bigint NOT NULL,before_trainer uuid NOT
      NULL,after_trainer uuid NOT NULL,
      target_trainer_version bigint NOT NULL,before_recorded_at timestamptz NOT NULL,recorded_at
      timestamptz NOT NULL,
      changed boolean NOT NULL DEFAULT true CHECK(changed),
      UNIQUE(organization_id,operation_id),UNIQUE(organization_id,pass_id,after_version),
      CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
        (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=management_home)),
      CONSTRAINT audit_assignment_core_fk FOREIGN
      KEY(organization_id,operation_id,pass_id,member_id,member_version,
        management_home,actor_id,actor_role,actor_branch_key,before_version,after_version,before_trainer,after_trainer,
        target_trainer_version,before_recorded_at,recorded_at,changed)
      REFERENCES
      pt_pass_assignment_operations(organization_id,operation_id,pass_id,member_id,member_version,
        management_home,actor_id,actor_role,actor_branch_key,before_version,after_version,before_trainer,after_trainer,
        target_trainer_version,before_recorded_at,recorded_at,changed) DEFERRABLE INITIALLY
        DEFERRED);
    INSERT INTO
    pt_pass_assignment_versions(organization_id,pass_id,version,trainer_id,target_trainer_version,kind,
      recorded_at,origin_trainer,origin_trainer_version,origin_issued_at)
      SELECT
      organization_id,id,1,trainer_id,trainer_version,'issued',issued_at,trainer_id,trainer_version,issued_at
      FROM pt_passes;
    INSERT INTO pt_pass_assignment_heads(organization_id,pass_id,current_version) SELECT
    organization_id,id,1 FROM pt_passes;
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute(
        "LOCK TABLE "
        "pt_pass_assignment_heads,pt_pass_assignment_versions,pt_pass_assignment_operations,audit_pass_assignment_events"
        " IN ACCESS EXCLUSIVE MODE"
    )
    if (
        op.get_bind()
        .execute(
            text("""SELECT EXISTS(SELECT FROM pt_pass_assignment_versions WHERE version<>1 OR
            kind<>'issued')
      OR EXISTS(SELECT FROM pt_pass_assignment_operations) OR EXISTS(SELECT FROM
      audit_pass_assignment_events)""")
        )
        .scalar_one()
    ):
        raise ValueError("PASS_ASSIGNMENT_HISTORY_PRESENT")
    op.execute("DROP TABLE audit_pass_assignment_events")
    op.execute("DROP TABLE pt_pass_assignment_heads")
    op.execute("ALTER TABLE pt_pass_assignment_versions DROP CONSTRAINT assignment_source_core_fk")
    op.execute(
        "ALTER TABLE pt_pass_assignment_versions DROP CONSTRAINT assignment_source_before_fk"
    )
    op.execute("DROP TABLE pt_pass_assignment_operations")
    op.execute("DROP TABLE pt_pass_assignment_versions")
    op.execute("ALTER TABLE pt_passes DROP CONSTRAINT assignment_origin_key")
    op.execute("ALTER TABLE pt_passes DROP CONSTRAINT assignment_member_key")
