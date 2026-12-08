"""Immutable first monthly settlement and its required audit."""

from sqlalchemy import text

from alembic import op

revision = "0039_initial_monthly_settlement"
down_revision = "0038_monthly_base_salary"
branch_labels = None
depends_on = None


def preflight(expected: str) -> None:
    op.execute(
        "LOCK TABLE iam_installation,iam_policy_transitions,alembic_version "
        "IN ACCESS EXCLUSIVE MODE"
    )
    db = op.get_bind()
    if list(db.scalars(text("SELECT version_num FROM alembic_version"))) != [expected]:
        raise ValueError("SETTLEMENT_CLOSE_SCHEMA_MISMATCH")
    if not db.scalar(
        text("""SELECT EXISTS(SELECT FROM iam_installation i
       JOIN iam_policy_transitions p ON p.id=i.policy_transition_id
       WHERE i.id=1 AND i.auth_policy_version=2 AND p.from_version=1 AND p.to_version=2
         AND p.target_schema_revision='0014_password_only')""")
    ):
        raise ValueError("SETTLEMENT_CLOSE_POLICY_MISMATCH")


def upgrade() -> None:
    preflight(down_revision)
    op.execute("""
      CREATE FUNCTION settlement_valid_original(f jsonb,t uuid,m date) RETURNS boolean
        LANGUAGE plpgsql IMMUTABLE STRICT AS $$
        DECLARE line jsonb; k text; base_count integer:=0; n integer; idx integer;
          high numeric[]:=ARRAY[0,0,0,0,0]::numeric[];
          low numeric[]:=ARRAY[0,0,0,0,0]::numeric[]; amount numeric;
          keys text[]:=ARRAY['base_won','ordinary_won','support_won','other_won','total_won'];
          rendered text; radix numeric:=1e32::numeric;
        BEGIN
          IF (jsonb_typeof(f)='object' AND f->>'trainer_id'=t::text AND
              f->>'month'=to_char(m,'YYYY-MM-DD') AND f->'version'='1'::jsonb AND
              jsonb_typeof(f->'items')='array') IS NOT TRUE THEN RETURN false; END IF;
          FOREACH k IN ARRAY keys LOOP
            IF (jsonb_typeof(f->k)='string' AND (f->>k) ~ '^(0|[1-9][0-9]*)$') IS NOT TRUE
              THEN RETURN false; END IF;
          END LOOP;
          FOR line IN SELECT value FROM jsonb_array_elements(f->'items') LOOP
            IF (jsonb_typeof(line)='object'
              AND line->>'kind' IN ('base','ordinary','support','other')
              AND length(line->>'id')=36 AND length(line->>'cost_branch')=36
              AND jsonb_typeof(line->'cost_branch_name')='string'
              AND length(line->>'cost_branch_name')>0
              AND jsonb_typeof(line->'amount_won')='string'
              AND (line->>'amount_won') ~ '^(0|[1-9][0-9]*)$'
              AND jsonb_typeof(line->'revision')='number'
              AND (line->>'revision') ~ '^(0|[1-9][0-9]*)$')
              IS NOT TRUE THEN RETURN false; END IF;
            IF line->>'kind'='base' THEN
              base_count:=base_count+1;
              IF line->>'amount_won'<>f->>'base_won' THEN RETURN false; END IF;
            END IF;
            IF length(line->>'amount_won')>131072 THEN RETURN false; END IF;
            idx:=array_position(keys,(line->>'kind')||'_won');
            amount:=(line->>'amount_won')::numeric;
            -- A total may exceed NUMERIC even though each payment fits.
            FOREACH n IN ARRAY ARRAY[idx,5] LOOP
              high[n]:=high[n]+div(amount,radix);
              low[n]:=low[n]+mod(amount,radix);
            END LOOP;
          END LOOP;
          FOR n IN 1..5 LOOP
            rendered:=ltrim((high[n]+div(low[n],radix))::text ||
              lpad(mod(low[n],radix)::text,32,'0'),'0');
            IF coalesce(nullif(rendered,''),'0')<>f->>keys[n] THEN RETURN false; END IF;
          END LOOP;
          RETURN base_count=1;
        END $$;
      CREATE TABLE settlement_initial_confirmations (
        organization_id uuid NOT NULL, trainer_id uuid NOT NULL, month date NOT NULL,
        operation_id uuid NOT NULL, actor_id uuid NOT NULL, actor_role text NOT NULL,
        actor_branch uuid, current_home uuid NOT NULL, confirmed_at timestamptz NOT NULL,
        review_token text NOT NULL CHECK(review_token ~ '^[0-9a-f]{64}$'),
        facts jsonb NOT NULL CHECK(settlement_valid_original(facts,trainer_id,month)),
        PRIMARY KEY (organization_id,trainer_id,month), UNIQUE (organization_id,operation_id),
        UNIQUE (organization_id,operation_id,actor_id,trainer_id,month,confirmed_at),
        CHECK ((actor_role='MASTER' AND actor_branch IS NULL) OR
          (actor_role='BRANCH_ADMIN' AND actor_branch IS NOT NULL AND actor_branch=current_home)),
        CHECK (month < date_trunc('month',timezone('Asia/Seoul',confirmed_at))::date),
        FOREIGN KEY (organization_id,actor_id) REFERENCES iam_accounts(organization_id,id),
        FOREIGN KEY (organization_id,current_home)
          REFERENCES organization_branches(organization_id,id),
        FOREIGN KEY (organization_id,trainer_id,month)
          REFERENCES settlement_months(organization_id,trainer_id,month));
      CREATE TABLE audit_initial_settlement_events(
        organization_id uuid NOT NULL, operation_id uuid NOT NULL, actor_id uuid NOT NULL,
        trainer_id uuid NOT NULL, month date NOT NULL, confirmed_at timestamptz NOT NULL,
        PRIMARY KEY(organization_id,operation_id),
        FOREIGN KEY (organization_id,operation_id,actor_id,trainer_id,month,confirmed_at)
          REFERENCES settlement_initial_confirmations
          (organization_id,operation_id,actor_id,trainer_id,month,confirmed_at));
      ALTER TABLE settlement_initial_confirmations ADD CONSTRAINT settlement_initial_audit
        FOREIGN KEY (organization_id,operation_id)
        REFERENCES audit_initial_settlement_events(organization_id,operation_id)
        DEFERRABLE INITIALLY DEFERRED;
      CREATE FUNCTION settlement_immutable_confirmation() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'immutable settlement original' USING ERRCODE='23514'; END $$;
      CREATE TRIGGER settlement_original_immutable BEFORE UPDATE OR DELETE ON
        settlement_initial_confirmations FOR EACH ROW
          EXECUTE FUNCTION settlement_immutable_confirmation();
      CREATE TRIGGER settlement_initial_audit_immutable BEFORE UPDATE OR DELETE ON
        audit_initial_settlement_events FOR EACH ROW
          EXECUTE FUNCTION settlement_immutable_confirmation();
      CREATE FUNCTION settlement_check_confirmed_month() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF EXISTS (SELECT FROM settlement_initial_confirmations i
          JOIN settlement_months m USING (organization_id,trainer_id,month)
          WHERE (i.organization_id,i.trainer_id,i.month)
            =(NEW.organization_id,NEW.trainer_id,NEW.month)
          AND m.status<>'FINALIZED') THEN
          RAISE EXCEPTION 'settlement month state mismatch' USING ERRCODE='23514';
        END IF;
        RETURN NULL;
      END $$;
      CREATE CONSTRAINT TRIGGER settlement_initial_month_state AFTER INSERT
        ON settlement_initial_confirmations DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION settlement_check_confirmed_month();
      CREATE CONSTRAINT TRIGGER settlement_month_original AFTER UPDATE ON settlement_months
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION settlement_check_confirmed_month();
    """)


def downgrade() -> None:
    preflight(revision)
    op.execute("LOCK TABLE settlement_initial_confirmations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(text("SELECT EXISTS(SELECT FROM settlement_initial_confirmations)")):
        raise ValueError("SETTLEMENT_CONFIRMATION_HISTORY_PRESENT")
    op.execute("""
      DROP TRIGGER settlement_month_original ON settlement_months;
      ALTER TABLE settlement_initial_confirmations DROP CONSTRAINT settlement_initial_audit;
      DROP TABLE audit_initial_settlement_events,settlement_initial_confirmations;
      DROP FUNCTION settlement_check_confirmed_month(),settlement_immutable_confirmation(),
        settlement_valid_original(jsonb,uuid,date);
    """)
