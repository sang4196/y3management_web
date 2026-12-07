"""Version, cancel and replace a non-class performance without changing its original."""

from sqlalchemy import text

from alembic import op

revision = "0037_performance_corrections"
down_revision = "0036_additional_performance"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute(
        "LOCK TABLE iam_installation,iam_policy_transitions,alembic_version "
        "IN ACCESS EXCLUSIVE MODE"
    )
    db = op.get_bind()
    if list(db.scalars(text("SELECT version_num FROM alembic_version"))) != [expected]:
        raise ValueError("PERFORMANCE_CORRECTION_SCHEMA_MISMATCH")
    if not db.scalar(
        text("""SELECT EXISTS(SELECT FROM iam_installation i
        JOIN iam_policy_transitions p ON p.id=i.policy_transition_id
        WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1 AND p.to_version=2
        AND p.target_schema_revision='0014_password_only')""")
    ):
        raise ValueError("PERFORMANCE_CORRECTION_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("""
      ALTER TABLE workforce_additional_performances ADD CONSTRAINT performance_record_trainer_key
        UNIQUE(organization_id,id,trainer_id);
      CREATE TABLE workforce_performance_actions (
        organization_id uuid NOT NULL, id uuid NOT NULL, kind text NOT NULL,
        source_id uuid NOT NULL, source_trainer uuid NOT NULL, version bigint,
        previous_version bigint GENERATED ALWAYS AS (nullif(version-1,0)) STORED,
        previous_kind text GENERATED ALWAYS AS ('edit') STORED,
        actor_id uuid NOT NULL,actor_role text NOT NULL,actor_branch uuid,
        managed_home uuid NOT NULL,
        reason text,description text,amount_won numeric, replacement_trainer uuid,
        replacement_id uuid, destination uuid, offer_id uuid,
        prior_kind text,prior_destination uuid,recorded_at timestamptz NOT NULL,
        request_digest bytea NOT NULL,PRIMARY KEY(organization_id,id),
        UNIQUE(organization_id,source_id,version),UNIQUE(organization_id,source_id,version,kind),
        UNIQUE(organization_id,id,kind,source_id,destination),
        UNIQUE(organization_id,id,actor_id,recorded_at),UNIQUE(organization_id,replacement_id),
        UNIQUE(organization_id,offer_id),CHECK(octet_length(request_digest)=32),
        CHECK((actor_role='MASTER' AND actor_branch IS NULL) OR
          (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=managed_home)),
        CHECK((kind='claim' AND version IS NULL AND reason IS NULL) OR
          (kind='redirect' AND version IS NULL AND reason IS NOT NULL AND length(btrim(reason))>0
            AND reason !~ '[[:cntrl:]]') OR
          (kind IN ('edit','cancel','offer','replace') AND version IS NOT NULL AND version>0
             AND reason IS NOT NULL AND length(btrim(reason))>0 AND reason !~ '[[:cntrl:]]')),
        CHECK((kind='edit' AND description IS NOT NULL AND length(btrim(description))>0
          AND description !~ '[[:cntrl:]]' AND amount_won IS NOT NULL AND amount_won>0
          AND amount_won=trunc(amount_won)
          AND amount_won NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric))
          OR (kind<>'edit' AND description IS NULL AND amount_won IS NULL)),
        CHECK((kind IN ('claim','replace') AND replacement_id IS NOT NULL
          AND replacement_trainer IS NOT NULL AND replacement_id=id AND replacement_id<>source_id)
          OR (kind NOT IN ('claim','replace') AND replacement_id IS NULL
          AND replacement_trainer IS NULL)),
        CHECK((destination IS NOT NULL)=(kind IN ('claim','offer','redirect'))
          AND (offer_id IS NOT NULL)=(kind IN ('claim','redirect'))
          AND (prior_destination IS NOT NULL)=(offer_id IS NOT NULL)
          AND (prior_kind IS NOT NULL)=(offer_id IS NOT NULL)
          AND (prior_kind IS NULL OR prior_kind IN ('offer','redirect'))
          AND (kind<>'claim' OR destination=prior_destination)
          AND (kind<>'redirect' OR destination<>prior_destination)),
        FOREIGN KEY(organization_id,source_id,source_trainer) REFERENCES
          workforce_additional_performances(organization_id,id,trainer_id),
        FOREIGN KEY(organization_id,replacement_id,actor_id,replacement_trainer,recorded_at)
          REFERENCES workforce_additional_performances
            (organization_id,id,actor_id,trainer_id,recorded_at),
        FOREIGN KEY(organization_id,source_id,previous_version,previous_kind) REFERENCES
          workforce_performance_actions(organization_id,source_id,version,kind),
        FOREIGN KEY(organization_id,offer_id,prior_kind,source_id,prior_destination) REFERENCES
          workforce_performance_actions(organization_id,id,kind,source_id,destination),
        FOREIGN KEY(organization_id,destination)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,managed_home)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id));
      CREATE INDEX performance_destination_offers ON workforce_performance_actions
          (organization_id,destination,recorded_at,id) WHERE kind IN ('offer','redirect');
      CREATE TABLE audit_performance_correction_events (
        organization_id uuid NOT NULL,id uuid NOT NULL,actor_id uuid NOT NULL,
        recorded_at timestamptz NOT NULL,PRIMARY KEY(organization_id,id),
        FOREIGN KEY(organization_id,id,actor_id,recorded_at) REFERENCES
          workforce_performance_actions(organization_id,id,actor_id,recorded_at));
      ALTER TABLE workforce_performance_actions ADD CONSTRAINT performance_correction_audit
        FOREIGN KEY(organization_id,id) REFERENCES audit_performance_correction_events
          (organization_id,id) DEFERRABLE INITIALLY DEFERRED;
      CREATE TABLE workforce_closed_performance_actions(
        organization_id uuid NOT NULL,actor_id uuid NOT NULL,
        trainer_id uuid NOT NULL,id uuid NOT NULL,
        PRIMARY KEY(organization_id,actor_id,trainer_id,id),
        FOREIGN KEY(organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY(organization_id,trainer_id) REFERENCES workforce_trainers(organization_id,id));
      CREATE VIEW workforce_performance_states AS SELECT p.organization_id,p.id,p.trainer_id,
        p.occurred_on,p.month,coalesce(e.description,p.description) AS description,
        coalesce(e.amount_won,p.amount_won) AS amount_won,p.cost_branch,p.cost_branch_name,
        p.source_version,p.recorded_at,coalesce(a.version,0) AS version,
        coalesce(a.recorded_at,p.recorded_at) AS changed_at,coalesce(a.kind,'original') AS kind
        FROM workforce_additional_performances p LEFT JOIN LATERAL
        (SELECT version,kind,recorded_at FROM workforce_performance_actions a WHERE
          (a.organization_id,a.source_id)=(p.organization_id,p.id) AND version IS NOT NULL
          ORDER BY version DESC LIMIT 1) a ON true LEFT JOIN LATERAL
        (SELECT description,amount_won FROM workforce_performance_actions e WHERE
          (e.organization_id,e.source_id)=(p.organization_id,p.id) AND kind='edit'
          ORDER BY version DESC LIMIT 1) e ON true;
      CREATE OR REPLACE VIEW workforce_effective_additional_performances AS
        SELECT organization_id,trainer_id,month,cost_branch,amount_won,id AS source_id,
          'OTHER'::text AS source_kind FROM workforce_performance_states
          WHERE kind IN ('original','edit')
        UNION ALL SELECT organization_id,trainer_id,month,performed_branch,amount_won,session_id,
          'SUPPORT'::text FROM workforce_effective_support_amounts;
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute(
        "LOCK TABLE workforce_performance_actions,workforce_closed_performance_actions "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if op.get_bind().scalar(
        text("""SELECT EXISTS(SELECT FROM workforce_performance_actions)
           OR EXISTS(SELECT FROM workforce_closed_performance_actions)""")
    ):
        raise ValueError("PERFORMANCE_CORRECTION_HISTORY_PRESENT")
    op.execute("""
      CREATE OR REPLACE VIEW workforce_effective_additional_performances AS
        SELECT organization_id,trainer_id,month,cost_branch,amount_won,id AS source_id,
          'OTHER'::text AS source_kind FROM workforce_additional_performances
        UNION ALL SELECT organization_id,trainer_id,month,performed_branch,amount_won,session_id,
          'SUPPORT'::text FROM workforce_effective_support_amounts;
      DROP VIEW workforce_performance_states;
      ALTER TABLE workforce_performance_actions DROP CONSTRAINT performance_correction_audit;
      DROP TABLE audit_performance_correction_events,workforce_closed_performance_actions,
        workforce_performance_actions;
      ALTER TABLE workforce_additional_performances DROP CONSTRAINT performance_record_trainer_key;
    """)
