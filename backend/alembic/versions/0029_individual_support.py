"""Individual Trainer/Member support permission, independent of Pass assignment."""

from sqlalchemy import text

from alembic import op

revision = "0029_individual_support"
down_revision = "0028_pt_pass_assignment"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute("LOCK TABLE iam_installation IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE alembic_version,iam_policy_transitions IN ACCESS EXCLUSIVE MODE")
    bind = op.get_bind()
    if list(bind.execute(text("SELECT version_num FROM alembic_version")).scalars()) != [expected]:
        raise ValueError("INDIVIDUAL_SUPPORT_SCHEMA_MISMATCH")
    if not bind.execute(
        text("""SELECT EXISTS(SELECT FROM iam_installation i JOIN iam_policy_transitions p
      ON p.id=i.policy_transition_id WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1
      AND p.to_version=2 AND p.target_schema_revision='0014_password_only')""")
    ).scalar_one():
        raise ValueError("INDIVIDUAL_SUPPORT_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    # Preserve seeded25→head compound upgrades without queued old FK events at DDL.
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    op.execute("SET CONSTRAINTS ALL DEFERRED")
    op.execute("""
CREATE TABLE pt_member_support_versions(
 organization_id uuid NOT NULL,member_id uuid NOT NULL,trainer_id uuid NOT NULL,
 version bigint NOT NULL CHECK(version>=0),granted boolean NOT NULL,
 source_operation_id uuid,before_version bigint,before_granted boolean,
 recorded_at timestamptz,changed boolean NOT NULL DEFAULT true CHECK(changed),
 PRIMARY KEY(organization_id,member_id,trainer_id,version),
 UNIQUE(organization_id,member_id,trainer_id,version,granted),
 FOREIGN KEY(organization_id,member_id) REFERENCES membership_members(organization_id,id),
 FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id),
 FOREIGN KEY(organization_id,member_id,trainer_id,before_version,before_granted)
 REFERENCES pt_member_support_versions(organization_id,member_id,trainer_id,version,granted),
 CHECK((version=0 AND NOT granted AND source_operation_id IS NULL AND before_version IS NULL
  AND before_granted IS NULL AND recorded_at IS NULL)
 OR(version>0 AND source_operation_id IS NOT NULL AND before_version IS NOT NULL
  AND before_version>=0 AND version=before_version+1 AND before_granted IS NOT NULL
  AND granted<>before_granted AND recorded_at IS NOT NULL)));
CREATE TABLE pt_member_support_heads(
 organization_id uuid NOT NULL,member_id uuid NOT NULL,trainer_id uuid NOT NULL,
 current_version bigint NOT NULL CHECK(current_version>=0),
 PRIMARY KEY(organization_id,member_id,trainer_id),
 FOREIGN KEY(organization_id,member_id,trainer_id,current_version)
 REFERENCES pt_member_support_versions(organization_id,member_id,trainer_id,version)
 DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE pt_member_support_operations(
 organization_id uuid NOT NULL,operation_id uuid NOT NULL,member_id uuid NOT NULL,trainer_id uuid
 NOT NULL,
 member_version bigint NOT NULL CHECK(member_version>0),management_home uuid NOT NULL,
 actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
 actor_branch_key uuid GENERATED ALWAYS AS
 (coalesce(actor_branch,'00000000-0000-0000-0000-000000000000'::uuid)) STORED NOT NULL,
 before_version bigint NOT NULL CHECK(before_version>=0),after_version bigint NOT NULL
 CHECK(after_version>=0),
 before_granted boolean NOT NULL,after_granted boolean NOT NULL,
 recorded_at timestamptz NOT NULL,validated_at timestamptz,changed boolean NOT NULL,
 fingerprint bytea NOT NULL CHECK(octet_length(fingerprint)=32),
 PRIMARY KEY(organization_id,operation_id),
 UNIQUE(organization_id,operation_id,member_id,trainer_id,after_version,after_granted,recorded_at,changed),
 UNIQUE(organization_id,operation_id,before_version,before_granted),
 UNIQUE(organization_id,operation_id,member_id,trainer_id,member_version,management_home,
 actor_id,actor_role,actor_branch_key,before_version,after_version,before_granted,after_granted,recorded_at,changed),
 FOREIGN KEY(organization_id,member_id,member_version,management_home)
 REFERENCES membership_member_versions(organization_id,member_id,version,home_branch_id),
 FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
 FOREIGN KEY(organization_id,member_id,trainer_id,before_version,before_granted)
 REFERENCES pt_member_support_versions(organization_id,member_id,trainer_id,version,granted),
 FOREIGN KEY(organization_id,member_id,trainer_id,after_version,after_granted)
 REFERENCES pt_member_support_versions(organization_id,member_id,trainer_id,version,granted)
 DEFERRABLE INITIALLY DEFERRED,
 CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
 (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=management_home)),
 CHECK((changed AND after_version=before_version+1 AND before_granted<>after_granted)
 OR(NOT changed AND after_version=before_version AND before_granted=after_granted)));
ALTER TABLE pt_member_support_versions ADD CONSTRAINT support_source_core_fk
 FOREIGN
 KEY(organization_id,source_operation_id,member_id,trainer_id,version,granted,recorded_at,changed)
 REFERENCES
 pt_member_support_operations(organization_id,operation_id,member_id,trainer_id,after_version,after_granted,recorded_at,changed)
 DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE pt_member_support_versions ADD CONSTRAINT support_source_before_fk
 FOREIGN KEY(organization_id,source_operation_id,before_version,before_granted)
 REFERENCES pt_member_support_operations(organization_id,operation_id,before_version,before_granted)
 DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE audit_member_support_events(
 id uuid PRIMARY KEY,organization_id uuid NOT NULL,operation_id uuid NOT NULL,
 member_id uuid NOT NULL,trainer_id uuid NOT NULL,member_version bigint NOT NULL,management_home
 uuid NOT NULL,
 actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
 actor_branch_key uuid GENERATED ALWAYS AS
 (coalesce(actor_branch,'00000000-0000-0000-0000-000000000000'::uuid)) STORED NOT NULL,
 before_version bigint NOT NULL,after_version bigint NOT NULL,before_granted boolean NOT NULL,
 after_granted boolean NOT NULL,recorded_at timestamptz NOT NULL,
 changed boolean NOT NULL DEFAULT true CHECK(changed),
 UNIQUE(organization_id,operation_id),UNIQUE(organization_id,member_id,trainer_id,after_version),
 CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
 (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=management_home)),
 CONSTRAINT audit_support_core_fk FOREIGN
 KEY(organization_id,operation_id,member_id,trainer_id,member_version,
 management_home,actor_id,actor_role,actor_branch_key,before_version,after_version,before_granted,after_granted,recorded_at,changed)
 REFERENCES
 pt_member_support_operations(organization_id,operation_id,member_id,trainer_id,member_version,
 management_home,actor_id,actor_role,actor_branch_key,before_version,after_version,before_granted,after_granted,recorded_at,changed)
 DEFERRABLE INITIALLY DEFERRED);
""")


def downgrade() -> None:
    preflight(revision)
    op.execute(
        "LOCK TABLE pt_member_support_heads,pt_member_support_versions,"
        "pt_member_support_operations,audit_member_support_events IN ACCESS EXCLUSIVE MODE"
    )
    if (
        op.get_bind()
        .execute(
            text(
                "SELECT EXISTS(SELECT FROM pt_member_support_versions) OR "
                "EXISTS(SELECT FROM pt_member_support_operations) OR EXISTS(SELECT FROM "
                "audit_member_support_events)"
            )
        )
        .scalar_one()
    ):
        raise ValueError("INDIVIDUAL_SUPPORT_HISTORY_PRESENT")
    op.execute("DROP TABLE audit_member_support_events")
    op.execute("DROP TABLE pt_member_support_heads")
    op.execute("ALTER TABLE pt_member_support_versions DROP CONSTRAINT support_source_core_fk")
    op.execute("ALTER TABLE pt_member_support_versions DROP CONSTRAINT support_source_before_fk")
    op.execute("DROP TABLE pt_member_support_operations")
    op.execute("DROP TABLE pt_member_support_versions")
