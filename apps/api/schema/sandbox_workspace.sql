-- Cadivor Next.js migration workspace schema.
-- Applied automatically by PostgresWorkspaceStore.ensure_schema(). Use only
-- with the dedicated migration Postgres database, never the existing
-- Streamlit/Supabase saved-BOM data store.

CREATE TABLE IF NOT EXISTS migration_users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  plan TEXT NOT NULL DEFAULT 'Trial',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- One row per (user, workspace). Membership here is the authoritative access
-- source for the Next app, including memberships created by invitations.
CREATE TABLE IF NOT EXISTS migration_workspace_members (
  user_id TEXT NOT NULL REFERENCES migration_users(id) ON DELETE CASCADE,
  workspace_id TEXT NOT NULL,
  workspace_name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'owner',
  trial_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  trial_ends_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '14 days'),
  subscription_status TEXT NOT NULL DEFAULT 'trialing',
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, workspace_id)
);

ALTER TABLE migration_workspace_members
  ADD COLUMN IF NOT EXISTS trial_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE migration_workspace_members
  ADD COLUMN IF NOT EXISTS trial_ends_at TIMESTAMPTZ NOT NULL
  DEFAULT (NOW() + INTERVAL '14 days');
ALTER TABLE migration_workspace_members
  ADD COLUMN IF NOT EXISTS subscription_status TEXT NOT NULL DEFAULT 'trialing';
ALTER TABLE migration_workspace_members
  ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';

-- Upgrade legacy single-workspace-per-user primary keys in place.
DO $$
DECLARE
  pk_name text;
  pk_cols int;
BEGIN
  SELECT conname, array_length(conkey, 1) INTO pk_name, pk_cols
    FROM pg_constraint
   WHERE conrelid = 'migration_workspace_members'::regclass
     AND contype = 'p';
  IF pk_name IS NOT NULL AND pk_cols = 1 THEN
    EXECUTE 'ALTER TABLE migration_workspace_members DROP CONSTRAINT '
      || quote_ident(pk_name);
    ALTER TABLE migration_workspace_members
      ADD PRIMARY KEY (user_id, workspace_id);
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS migration_ws_members_ws_idx
  ON migration_workspace_members (workspace_id);

CREATE TABLE IF NOT EXISTS migration_user_active_workspace (
  user_id TEXT PRIMARY KEY REFERENCES migration_users(id) ON DELETE CASCADE,
  workspace_id TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS migration_revoked_tokens (
  jti TEXT PRIMARY KEY,
  exp BIGINT NOT NULL,
  revoked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS migration_projects (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  name TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS migration_projects_ws_name_uidx
  ON migration_projects (workspace_id, name);

CREATE INDEX IF NOT EXISTS migration_projects_ws_idx
  ON migration_projects (workspace_id);

CREATE TABLE IF NOT EXISTS migration_boms (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES migration_projects(id) ON DELETE CASCADE,
  workspace_id TEXT NOT NULL,
  name TEXT NOT NULL,
  filename TEXT,
  latest_analysis_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS migration_boms_ws_project_name_uidx
  ON migration_boms (workspace_id, project_id, name);

CREATE INDEX IF NOT EXISTS migration_boms_ws_idx
  ON migration_boms (workspace_id);

CREATE TABLE IF NOT EXISTS migration_revisions (
  id TEXT PRIMARY KEY,
  bom_id TEXT NOT NULL REFERENCES migration_boms(id) ON DELETE CASCADE,
  workspace_id TEXT NOT NULL,
  revision TEXT NOT NULL,
  latest_analysis_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS migration_revisions_ws_bom_rev_uidx
  ON migration_revisions (workspace_id, bom_id, revision);

CREATE INDEX IF NOT EXISTS migration_revisions_ws_idx
  ON migration_revisions (workspace_id);

CREATE TABLE IF NOT EXISTS migration_analyses (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  project_id TEXT NOT NULL REFERENCES migration_projects(id) ON DELETE CASCADE,
  bom_id TEXT NOT NULL REFERENCES migration_boms(id) ON DELETE CASCADE,
  revision_id TEXT NOT NULL REFERENCES migration_revisions(id) ON DELETE CASCADE,
  project_name TEXT,
  bom_name TEXT,
  revision TEXT,
  filename TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  health_score DOUBLE PRECISION,
  health_status TEXT,
  high_risk_count INTEGER,
  medium_risk_count INTEGER,
  low_risk_count INTEGER,
  total_parts INTEGER,
  mode TEXT,
  has_hierarchy BOOLEAN DEFAULT FALSE,
  top_rolled_risk TEXT
);

CREATE INDEX IF NOT EXISTS migration_analyses_ws_idx
  ON migration_analyses (workspace_id);

CREATE INDEX IF NOT EXISTS migration_analyses_ws_created_idx
  ON migration_analyses (workspace_id, created_at DESC);

-- Workspace-scoped report and revision lookups use the migration store.
CREATE INDEX IF NOT EXISTS migration_analyses_ws_project_revision_idx
  ON migration_analyses (workspace_id, project_name, revision);

CREATE TABLE IF NOT EXISTS migration_reports (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  payload JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS migration_reports_ws_idx
  ON migration_reports (workspace_id);

-- Immutable stock-loss scenario snapshots linked to the report they model.
CREATE TABLE IF NOT EXISTS migration_supply_scenarios (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS migration_supply_scenarios_ws_analysis_created_idx
  ON migration_supply_scenarios (workspace_id, analysis_id, created_at DESC);

-- Sourcing decisions preserve the price and supplier evidence reviewed by a user.
CREATE TABLE IF NOT EXISTS migration_cost_decisions (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS migration_cost_decisions_ws_analysis_created_idx
  ON migration_cost_decisions (workspace_id, analysis_id, created_at DESC);

-- Human-authored, tenant-scoped decisions from the Next.js workspace.
-- The payload retains the comparison evidence as it appeared when recorded.
CREATE TABLE IF NOT EXISTS migration_decision_records (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  analysis_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS migration_decision_records_ws_created_idx
  ON migration_decision_records (workspace_id, created_at DESC);

CREATE INDEX IF NOT EXISTS migration_decision_records_ws_analysis_idx
  ON migration_decision_records (workspace_id, analysis_id, created_at DESC);

-- A random bearer token is returned once; only its SHA-256 hash is stored.
-- Shares are read-only and expire automatically after the configured period.
CREATE TABLE IF NOT EXISTS migration_decision_record_shares (
  token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64 AND token_hash ~ '^[0-9a-f]{64}$'),
  workspace_id TEXT NOT NULL,
  decision_record_id TEXT NOT NULL REFERENCES migration_decision_records(id) ON DELETE CASCADE,
  created_by TEXT REFERENCES migration_users(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS migration_decision_record_shares_expiry_idx
  ON migration_decision_record_shares (expires_at);

-- An approver invitation is scoped to one decision only. The raw bearer token
-- is emailed once and never stored; acceptance writes an append-only response
-- record without granting workspace access.
CREATE TABLE IF NOT EXISTS migration_decision_record_approvers (
  token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64 AND token_hash ~ '^[0-9a-f]{64}$'),
  workspace_id TEXT NOT NULL,
  decision_record_id TEXT NOT NULL REFERENCES migration_decision_records(id) ON DELETE CASCADE,
  created_by TEXT REFERENCES migration_users(id) ON DELETE SET NULL,
  email TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'revoked')),
  response_rationale TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  responded_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS migration_decision_record_approvers_expiry_idx
  ON migration_decision_record_approvers (expires_at);


-- Existing installations originally cascaded shared links when their creator
-- account was removed. Keep the workspace record and clear only its creator.
ALTER TABLE migration_decision_record_shares ALTER COLUMN created_by DROP NOT NULL;
ALTER TABLE migration_decision_record_shares
  DROP CONSTRAINT IF EXISTS migration_decision_record_shares_created_by_fkey;
ALTER TABLE migration_decision_record_shares
  ADD CONSTRAINT migration_decision_record_shares_created_by_fkey
  FOREIGN KEY (created_by) REFERENCES migration_users(id) ON DELETE SET NULL;
ALTER TABLE migration_decision_record_approvers ALTER COLUMN created_by DROP NOT NULL;
ALTER TABLE migration_decision_record_approvers
  DROP CONSTRAINT IF EXISTS migration_decision_record_approvers_created_by_fkey;
ALTER TABLE migration_decision_record_approvers
  ADD CONSTRAINT migration_decision_record_approvers_created_by_fkey
  FOREIGN KEY (created_by) REFERENCES migration_users(id) ON DELETE SET NULL;

-- Workspace-scoped outbound developer webhooks. Endpoint URLs and signing
-- secrets are encrypted by the API before insertion. Delivery payloads are
-- retained only as long as needed for bounded retries and status history.
CREATE TABLE IF NOT EXISTS migration_developer_webhooks (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  name TEXT NOT NULL,
  endpoint_ciphertext TEXT NOT NULL,
  signing_secret_ciphertext TEXT NOT NULL,
  event_types JSONB NOT NULL DEFAULT '[]'::jsonb,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  created_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS migration_developer_webhooks_workspace_active_idx
  ON migration_developer_webhooks (workspace_id, active, created_at DESC);

CREATE TABLE IF NOT EXISTS migration_developer_webhook_deliveries (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  webhook_id TEXT NOT NULL REFERENCES migration_developer_webhooks(id) ON DELETE CASCADE,
  event_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  payload JSONB NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'delivered', 'failed')),
  attempt_count INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  response_status INTEGER,
  failure_code TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  delivered_at TIMESTAMPTZ,
  UNIQUE (webhook_id, event_id)
);

CREATE INDEX IF NOT EXISTS migration_developer_webhook_deliveries_due_idx
  ON migration_developer_webhook_deliveries (status, next_attempt_at, created_at);

CREATE INDEX IF NOT EXISTS migration_developer_webhook_deliveries_workspace_idx
  ON migration_developer_webhook_deliveries (workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS migration_account_entitlement_overrides (
  user_id TEXT PRIMARY KEY,
  feature_overrides JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_by TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Immutable supplier quote snapshots tied to the exact saved BOM analysis.
CREATE TABLE IF NOT EXISTS migration_procurement_quotes (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL,
  requested_mpn TEXT NOT NULL,
  requested_manufacturer TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL,
  FOREIGN KEY (analysis_id) REFERENCES migration_reports(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS migration_procurement_quotes_ws_analysis_part_idx
  ON migration_procurement_quotes
    (workspace_id, analysis_id, LOWER(requested_mpn), LOWER(requested_manufacturer), created_at DESC);


-- Monitoring durability (tenant-scoped). Alert email delivery remains gated.
CREATE TABLE IF NOT EXISTS migration_monitoring_alerts (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  analysis_id TEXT,
  part_number TEXT,
  alert_type TEXT,
  severity TEXT,
  message TEXT,
  acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
  payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS migration_monitoring_alerts_ws_idx
  ON migration_monitoring_alerts (workspace_id, created_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS migration_monitoring_alerts_dedupe_uidx
  ON migration_monitoring_alerts (workspace_id, analysis_id, part_number, alert_type);

CREATE TABLE IF NOT EXISTS migration_notification_preferences (
  workspace_id TEXT PRIMARY KEY,
  email_alerts BOOLEAN NOT NULL DEFAULT FALSE,
  weekly_digest BOOLEAN NOT NULL DEFAULT FALSE,
  slack_alerts BOOLEAN NOT NULL DEFAULT FALSE,
  slack_webhook_ciphertext TEXT,
  lifecycle BOOLEAN NOT NULL DEFAULT TRUE,
  availability BOOLEAN NOT NULL DEFAULT TRUE,
  risk BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE migration_notification_preferences
  ADD COLUMN IF NOT EXISTS weekly_digest BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE migration_notification_preferences
  ADD COLUMN IF NOT EXISTS slack_alerts BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE migration_notification_preferences
  ADD COLUMN IF NOT EXISTS slack_webhook_ciphertext TEXT;

CREATE TABLE IF NOT EXISTS migration_workspace_monitoring_capacity (
  workspace_id TEXT PRIMARY KEY,
  max_parts INTEGER,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CHECK (max_parts IS NULL OR max_parts >= 0)
);

-- Member-level opt-in: emails always go to the verified account address
-- established by the authenticated API, never a browser-supplied recipient.
CREATE TABLE IF NOT EXISTS migration_monitoring_member_preferences (
  workspace_id TEXT NOT NULL,
  user_id TEXT NOT NULL REFERENCES migration_users(id) ON DELETE CASCADE,
  email TEXT NOT NULL,
  email_alerts BOOLEAN NOT NULL DEFAULT FALSE,
  weekly_digest BOOLEAN NOT NULL DEFAULT FALSE,
  supplier_checks BOOLEAN NOT NULL DEFAULT FALSE,
  lifecycle BOOLEAN NOT NULL DEFAULT TRUE,
  availability BOOLEAN NOT NULL DEFAULT TRUE,
  risk BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, user_id)
);
ALTER TABLE migration_monitoring_member_preferences
  ADD COLUMN IF NOT EXISTS weekly_digest BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS migration_monitoring_member_preferences_schedule_idx
  ON migration_monitoring_member_preferences (workspace_id, supplier_checks, email_alerts);

-- Most recent identity-matched live supplier evidence for each monitored part.
CREATE TABLE IF NOT EXISTS migration_monitoring_snapshots (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL,
  part_number TEXT NOT NULL,
  payload JSONB NOT NULL,
  retrieved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, analysis_id, part_number)
);

CREATE INDEX IF NOT EXISTS migration_monitoring_snapshots_ws_retrieved_idx
  ON migration_monitoring_snapshots (workspace_id, retrieved_at DESC);

-- Claims and receipts prevent overlapping scheduled cycles from emailing the
-- same active alert repeatedly. Resolved alerts clear receipts and may notify
-- again if the same condition becomes active later.
CREATE TABLE IF NOT EXISTS migration_monitoring_email_deliveries (
  workspace_id TEXT NOT NULL,
  user_id TEXT NOT NULL REFERENCES migration_users(id) ON DELETE CASCADE,
  alert_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('sending', 'sent')),
  lease_until TIMESTAMPTZ,
  sent_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, user_id, alert_id)
);

CREATE INDEX IF NOT EXISTS migration_monitoring_email_deliveries_lease_idx
  ON migration_monitoring_email_deliveries (status, lease_until);

-- Workspace-level Slack sends use short leases and retry after transient
-- delivery failures without posting the same active alert repeatedly.
CREATE TABLE IF NOT EXISTS migration_monitoring_slack_deliveries (
  workspace_id TEXT NOT NULL,
  alert_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'sending'
    CHECK (status IN ('sending', 'sent')),
  lease_until TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, alert_id)
);

CREATE INDEX IF NOT EXISTS migration_monitoring_slack_deliveries_pending_idx
  ON migration_monitoring_slack_deliveries (updated_at)
  WHERE status <> 'sent';

-- Per-member claim/receipt for weekly monitoring summaries. The scheduler may
-- run several times a day, but a successful member digest is sent at most once
-- every seven days.
CREATE TABLE IF NOT EXISTS migration_monitoring_digest_deliveries (
  workspace_id TEXT NOT NULL,
  user_id TEXT NOT NULL REFERENCES migration_users(id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
  lease_until TIMESTAMPTZ,
  sent_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, user_id)
);

CREATE INDEX IF NOT EXISTS migration_monitoring_digest_deliveries_lease_idx
  ON migration_monitoring_digest_deliveries (status, lease_until, sent_at);

CREATE TABLE IF NOT EXISTS migration_monitoring_refresh_history (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  analysis_id TEXT,
  alert_count INTEGER NOT NULL DEFAULT 0,
  mode TEXT,
  ran_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS migration_monitoring_refresh_ws_idx
  ON migration_monitoring_refresh_history (workspace_id, ran_at DESC);

-- Durable status for long-running six-hour supplier polling cycles. The cron
-- caller receives a run ID quickly and polls this row until the worker ends.
CREATE TABLE IF NOT EXISTS migration_monitoring_scheduled_runs (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'completed_with_failures', 'failed')),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  result JSONB NOT NULL DEFAULT '{}'::jsonb,
  error TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS migration_monitoring_scheduled_runs_one_active_uidx
  ON migration_monitoring_scheduled_runs (status)
  WHERE status = 'running';

CREATE INDEX IF NOT EXISTS migration_monitoring_scheduled_runs_updated_idx
  ON migration_monitoring_scheduled_runs (updated_at DESC);

CREATE TABLE IF NOT EXISTS migration_usage_events (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  quantity INTEGER NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  meta JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS migration_usage_events_ws_month_idx
  ON migration_usage_events (workspace_id, created_at DESC);
 
-- Per-user monthly AI credits for Ask Cadivor. The API reserves a credit before
-- calling an external provider and refunds it when the request fails.
CREATE TABLE IF NOT EXISTS migration_ai_credit_usage (
  user_id TEXT NOT NULL,
  usage_month TEXT NOT NULL,
  used_credits INTEGER NOT NULL DEFAULT 0 CHECK (used_credits >= 0),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, usage_month)
);

-- Workspace-scoped, reusable stakeholder report configurations.
CREATE TABLE IF NOT EXISTS migration_report_presets (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL,
  name TEXT NOT NULL,
  config JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS migration_report_presets_ws_name_uidx
  ON migration_report_presets (workspace_id, lower(name));

CREATE INDEX IF NOT EXISTS migration_report_presets_ws_updated_idx
  ON migration_report_presets (workspace_id, updated_at DESC);

-- Compact portfolio projection. Report payloads remain the source of truth.
CREATE TABLE IF NOT EXISTS migration_portfolio_parts (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  line_no BIGINT NOT NULL,
  mpn TEXT NOT NULL,
  manufacturer TEXT,
  quantity DOUBLE PRECISION,
  unit_price_usd DOUBLE PRECISION,
  risk_score DOUBLE PRECISION,
  risk_level TEXT,
  lifecycle TEXT,
  stock DOUBLE PRECISION,
  supplier_count DOUBLE PRECISION,
  lead_weeks DOUBLE PRECISION,
  PRIMARY KEY (workspace_id, analysis_id, line_no)
);
CREATE INDEX IF NOT EXISTS migration_portfolio_parts_mpn_idx
  ON migration_portfolio_parts (workspace_id, mpn, analysis_id);
CREATE INDEX IF NOT EXISTS migration_analyses_ws_project_created_idx
  ON migration_analyses (workspace_id, project_id, created_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS migration_projection_versions (
  name TEXT PRIMARY KEY
);
CREATE OR REPLACE FUNCTION cadivor_portfolio_number(value TEXT) RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN value ~ '^[0-9]{1,12}(\.[0-9]{1,8})?$' THEN value::double precision ELSE NULL END
$$;
CREATE OR REPLACE FUNCTION cadivor_project_portfolio_report(wid TEXT, aid TEXT, report JSONB)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  DELETE FROM migration_portfolio_parts WHERE workspace_id = wid AND analysis_id = aid;
  INSERT INTO migration_portfolio_parts
    (workspace_id, analysis_id, line_no, mpn, manufacturer, quantity, unit_price_usd,
     risk_score, risk_level, lifecycle, stock, supplier_count, lead_weeks)
  SELECT wid, aid, n,
    upper(trim(coalesce(nullif(p->>'mpn',''), nullif(p->>'MPN',''), nullif(p->>'Part Number',''), nullif(p->>'part_number','')))),
    coalesce(nullif(p->>'manufacturer',''), p->>'Manufacturer'),
    cadivor_portfolio_number(coalesce(p->>'quantity', p->>'qty', p->>'Quantity', p->>'required_quantity')),
    CASE WHEN upper(coalesce(p->>'unit_price_currency', p->>'currency', '')) = 'USD'
      AND coalesce(p->>'unit_price_known', 'true') <> 'false'
      THEN cadivor_portfolio_number(coalesce(p->>'unit_price', p->>'Unit Price')) END,
    CASE WHEN lower(coalesce(p->>'risk_level', p->>'Risk Level', ''))
      !~ 'needs verification|not assessed|unassessed|unknown'
      THEN cadivor_portfolio_number(coalesce(p->>'risk_score', p->>'Risk Score')) END,
    coalesce(p->>'risk_level', p->>'Risk Level'),
    coalesce(p->>'lifecycle_status', p->>'Lifecycle Status', p->>'Lifecycle'),
    cadivor_portfolio_number(coalesce(p->>'stock_available', p->>'total_market_stock', p->>'Total Market Stock', p->>'stock', p->>'Stock')),
    cadivor_portfolio_number(coalesce(p->>'supplier_count', p->>'Supplier Sources')),
    cadivor_portfolio_number(coalesce(p->>'lead_time_weeks', p->>'Lead Time Weeks', p->>'Lead Time (Weeks)'))
  FROM jsonb_array_elements(CASE WHEN jsonb_typeof(report->'parts') = 'array'
    THEN report->'parts' ELSE '[]'::jsonb END) WITH ORDINALITY AS lines(p,n)
  WHERE jsonb_typeof(p) = 'object'
    AND coalesce(nullif(trim(p->>'mpn'),''), nullif(trim(p->>'MPN'),''),
      nullif(trim(p->>'Part Number'),''), nullif(trim(p->>'part_number'),'')) IS NOT NULL;
END
$$;
CREATE OR REPLACE FUNCTION cadivor_portfolio_report_trigger() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM cadivor_project_portfolio_report(NEW.workspace_id, NEW.id, NEW.payload);
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS cadivor_portfolio_report_sync ON migration_reports;
CREATE TRIGGER cadivor_portfolio_report_sync AFTER INSERT OR UPDATE OF payload ON migration_reports
  FOR EACH ROW EXECUTE FUNCTION cadivor_portfolio_report_trigger();
-- Backfill once, under a transaction lock shared by all app replicas.
DO $$
BEGIN
  PERFORM pg_advisory_xact_lock(706274319);
  IF NOT EXISTS (SELECT 1 FROM migration_projection_versions WHERE name = 'portfolio_parts_v1') THEN
    PERFORM cadivor_project_portfolio_report(workspace_id, id, payload) FROM migration_reports;
    INSERT INTO migration_projection_versions(name) VALUES ('portfolio_parts_v1');
  END IF;
END
$$;
CREATE TABLE IF NOT EXISTS migration_portfolio_snapshots (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  internal_fixture BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (workspace_id, analysis_id)
);
CREATE OR REPLACE FUNCTION cadivor_portfolio_report_trigger() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO migration_portfolio_snapshots(workspace_id, analysis_id, internal_fixture)
  VALUES (NEW.workspace_id, NEW.id,
    coalesce(NEW.payload->>'internal_test_fixture','false') = 'true'
    OR coalesce(NEW.payload->>'is_test_fixture','false') = 'true')
  ON CONFLICT (workspace_id, analysis_id) DO UPDATE SET internal_fixture = EXCLUDED.internal_fixture;
  PERFORM cadivor_project_portfolio_report(NEW.workspace_id, NEW.id, NEW.payload);
  RETURN NEW;
END
$$;
DO $$
BEGIN
  PERFORM pg_advisory_xact_lock(706274319);
  IF NOT EXISTS (SELECT 1 FROM migration_projection_versions WHERE name = 'portfolio_snapshots_v1') THEN
    INSERT INTO migration_portfolio_snapshots(workspace_id, analysis_id, internal_fixture)
    SELECT workspace_id, id, coalesce(payload->>'internal_test_fixture','false') = 'true'
      OR coalesce(payload->>'is_test_fixture','false') = 'true' FROM migration_reports
    ON CONFLICT (workspace_id, analysis_id) DO NOTHING;
    INSERT INTO migration_projection_versions(name) VALUES ('portfolio_snapshots_v1');
  END IF;
END
$$;

CREATE INDEX IF NOT EXISTS migration_decision_records_ws_analysis_part_idx
  ON migration_decision_records (workspace_id, analysis_id, upper(payload->>'part_a'));

-- Editable display labels leave the immutable revision identifier and evidence untouched.
ALTER TABLE migration_analyses ADD COLUMN IF NOT EXISTS display_name TEXT;

-- Keep portfolio lifecycle projections in sync with saved, identity-matched
-- supplier refreshes. A conflict remains unverified until it is resolved.
CREATE OR REPLACE FUNCTION cadivor_project_portfolio_lifecycle(wid TEXT, aid TEXT, report JSONB)
RETURNS void LANGUAGE sql AS $$
  UPDATE migration_portfolio_parts p SET lifecycle = CASE
    WHEN e.value->>'lifecycle_conflict' = 'true' OR raw.part->>'lifecycle_conflict' = 'true'
      THEN 'Unverified'
    ELSE coalesce(nullif(CASE WHEN e.value->>'stock_verified' = 'true'
        OR e.value->>'supplier_data_verified' = 'true' THEN e.value->>'lifecycle_status' END, ''),
      nullif(raw.part->>'lifecycle_status',''), nullif(raw.part->>'Lifecycle Status',''),
      nullif(raw.part->>'Lifecycle',''), nullif(raw.part->>'lifecycle',''), 'Unverified')
    END
  FROM migration_portfolio_parts line
  CROSS JOIN LATERAL (SELECT report->'parts'->(line.line_no::int - 1) AS part) raw
  LEFT JOIN LATERAL (
    SELECT value FROM jsonb_each(CASE WHEN jsonb_typeof(report->'supply_risk_live_evidence') = 'object'
      THEN report->'supply_risk_live_evidence' ELSE '{}'::jsonb END)
    WHERE key = regexp_replace(lower(line.mpn), '[^a-z0-9]', '', 'g') || '::' ||
      lower(trim(coalesce(line.manufacturer,'')))
    LIMIT 1
  ) e ON true
  WHERE p.workspace_id = wid AND p.analysis_id = aid AND line.workspace_id = p.workspace_id
    AND line.analysis_id = p.analysis_id AND line.line_no = p.line_no;
$$;
CREATE OR REPLACE FUNCTION cadivor_portfolio_lifecycle_sync() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM cadivor_project_portfolio_lifecycle(NEW.workspace_id, NEW.id, NEW.payload);
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS cadivor_portfolio_report_z_lifecycle ON migration_reports;
CREATE TRIGGER cadivor_portfolio_report_z_lifecycle AFTER INSERT OR UPDATE OF payload ON migration_reports
  FOR EACH ROW EXECUTE FUNCTION cadivor_portfolio_lifecycle_sync();
DO $$
BEGIN
  PERFORM pg_advisory_xact_lock(706274319);
  IF NOT EXISTS (SELECT 1 FROM migration_projection_versions WHERE name = 'portfolio_lifecycle_v2') THEN
    PERFORM cadivor_project_portfolio_lifecycle(workspace_id, id, payload) FROM migration_reports;
    INSERT INTO migration_projection_versions(name) VALUES ('portfolio_lifecycle_v2');
  END IF;
END
$$;

-- Authenticated product activity. No request bodies, query strings or credentials.
CREATE TABLE IF NOT EXISTS migration_user_product_events (
  id BIGSERIAL PRIMARY KEY,
  user_id TEXT NOT NULL,
  workspace_id TEXT,
  event_type TEXT NOT NULL,
  page TEXT,
  session_id TEXT,
  duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (duration_ms >= 0),
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS migration_user_product_events_user_idx
  ON migration_user_product_events(user_id, created_at DESC, id DESC);

-- Saved analyses are watched by default. Explicit exclusions stop scheduled checks.
CREATE TABLE IF NOT EXISTS migration_monitoring_unwatched (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, analysis_id)
);

-- Explicit daily exceptions to the weekly monitoring cadence.
CREATE TABLE IF NOT EXISTS migration_monitoring_daily_parts (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL,
  part_number TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, analysis_id, part_number)
);

-- Cached report-directory pricing projections. A workspace generation makes
-- concurrent builds safe when saved evidence or quotes change during a read.
CREATE TABLE IF NOT EXISTS migration_report_directory_versions (
  workspace_id TEXT PRIMARY KEY,
  generation BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS migration_report_directory_metrics (
  workspace_id TEXT NOT NULL,
  generation BIGINT NOT NULL,
  as_of DATE NOT NULL,
  analysis_id TEXT NOT NULL,
  total_cost DOUBLE PRECISION,
  priced_lines BIGINT NOT NULL,
  projected_lines BIGINT NOT NULL,
  mpns TEXT[],
  exportable BOOLEAN NOT NULL,
  updated_at TIMESTAMPTZ,
  PRIMARY KEY (workspace_id, generation, as_of, analysis_id)
);

CREATE OR REPLACE FUNCTION cadivor_invalidate_report_directory() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE wid TEXT;
BEGIN
  IF TG_OP = 'DELETE' THEN wid := OLD.workspace_id; ELSE wid := NEW.workspace_id; END IF;
  INSERT INTO migration_report_directory_versions(workspace_id, generation) VALUES (wid, 1)
  ON CONFLICT (workspace_id) DO UPDATE
    SET generation = migration_report_directory_versions.generation + 1;
  RETURN NULL;
END
$$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cadivor_directory_report_dirty'
      AND tgrelid = 'migration_reports'::regclass) THEN
    CREATE TRIGGER cadivor_directory_report_dirty AFTER INSERT OR UPDATE OR DELETE ON migration_reports
      FOR EACH ROW EXECUTE FUNCTION cadivor_invalidate_report_directory();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cadivor_directory_quote_dirty'
      AND tgrelid = 'migration_procurement_quotes'::regclass) THEN
    CREATE TRIGGER cadivor_directory_quote_dirty AFTER INSERT OR UPDATE OR DELETE ON migration_procurement_quotes
      FOR EACH ROW EXECUTE FUNCTION cadivor_invalidate_report_directory();
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS migration_report_dashboard_previews (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  generation BIGINT NOT NULL,
  preview JSONB NOT NULL,
  PRIMARY KEY (workspace_id, analysis_id, generation)
);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cadivor_directory_decision_dirty'
      AND tgrelid = 'migration_decision_records'::regclass) THEN
    CREATE TRIGGER cadivor_directory_decision_dirty AFTER INSERT OR UPDATE OR DELETE ON migration_decision_records
      FOR EACH ROW EXECUTE FUNCTION cadivor_invalidate_report_directory();
  END IF;
END
$$;

-- Versioned, compact report dashboard. Invalidate only the affected analysis.
ALTER TABLE migration_analyses ADD COLUMN IF NOT EXISTS bento_summary JSONB;

CREATE OR REPLACE FUNCTION cadivor_invalidate_bento_report() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE migration_analyses SET bento_summary = NULL
  WHERE id = NEW.id AND workspace_id = NEW.workspace_id;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION cadivor_invalidate_bento_decision() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'INSERT' AND OLD.analysis_id IS NOT NULL THEN
    UPDATE migration_analyses SET bento_summary = NULL
    WHERE id = OLD.analysis_id AND workspace_id = OLD.workspace_id;
  END IF;
  IF TG_OP <> 'DELETE' AND NEW.analysis_id IS NOT NULL THEN
    UPDATE migration_analyses SET bento_summary = NULL
    WHERE id = NEW.analysis_id AND workspace_id = NEW.workspace_id;
  END IF;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION cadivor_invalidate_bento_metadata() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE migration_analyses SET bento_summary = NULL
  WHERE id = NEW.id AND workspace_id = NEW.workspace_id AND bento_summary IS NOT NULL;
  RETURN NULL;
END
$$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cadivor_bento_report_dirty'
      AND tgrelid = 'migration_reports'::regclass) THEN
    CREATE TRIGGER cadivor_bento_report_dirty AFTER INSERT OR UPDATE OF payload ON migration_reports
      FOR EACH ROW EXECUTE FUNCTION cadivor_invalidate_bento_report();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cadivor_bento_decision_dirty'
      AND tgrelid = 'migration_decision_records'::regclass) THEN
    CREATE TRIGGER cadivor_bento_decision_dirty AFTER INSERT OR UPDATE OR DELETE ON migration_decision_records
      FOR EACH ROW EXECUTE FUNCTION cadivor_invalidate_bento_decision();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cadivor_bento_metadata_dirty'
      AND tgrelid = 'migration_analyses'::regclass) THEN
    CREATE TRIGGER cadivor_bento_metadata_dirty AFTER UPDATE OF display_name, project_name, bom_name, revision
      ON migration_analyses FOR EACH ROW EXECUTE FUNCTION cadivor_invalidate_bento_metadata();
  END IF;
END
$$;

-- Procurement projections are scoped to a saved analysis. A monotonically
-- increasing generation prevents an in-flight rebuild from reviving stale data.
CREATE SEQUENCE IF NOT EXISTS migration_procurement_generation_seq;
CREATE TABLE IF NOT EXISTS migration_procurement_projection_versions (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  generation BIGINT NOT NULL,
  lease_token TEXT,
  lease_until TIMESTAMPTZ,
  retry_after TIMESTAMPTZ,
  last_attempt_at TIMESTAMPTZ,
  PRIMARY KEY (workspace_id, analysis_id)
);
CREATE TABLE IF NOT EXISTS migration_procurement_projections (
  workspace_id TEXT NOT NULL,
  analysis_id TEXT NOT NULL REFERENCES migration_reports(id) ON DELETE CASCADE,
  generation BIGINT NOT NULL,
  cache_key TEXT NOT NULL,
  valid_until TIMESTAMPTZ NOT NULL,
  payload JSONB NOT NULL,
  built_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace_id, analysis_id)
);
-- The workspace reads this smaller projection without transferring full evidence.
ALTER TABLE migration_procurement_projections ADD COLUMN IF NOT EXISTS workspace_payload JSONB;
ALTER TABLE migration_procurement_projections ADD COLUMN IF NOT EXISTS summary_payload JSONB;

CREATE OR REPLACE FUNCTION cadivor_touch_procurement_projection(wid TEXT, aid TEXT)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO migration_procurement_projection_versions (workspace_id, analysis_id, generation)
  SELECT wid, aid, nextval('migration_procurement_generation_seq')
    FROM migration_reports WHERE id=aid AND workspace_id=wid
  ON CONFLICT (workspace_id, analysis_id) DO UPDATE
    SET generation=EXCLUDED.generation, retry_after=NULL;
END
$$;
CREATE OR REPLACE FUNCTION cadivor_procurement_report_dirty() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    PERFORM cadivor_touch_procurement_projection(NEW.workspace_id, NEW.id);
  ELSIF NEW.payload IS DISTINCT FROM OLD.payload THEN
    PERFORM cadivor_touch_procurement_projection(NEW.workspace_id, NEW.id);
  END IF;
  RETURN NULL;
END
$$;
CREATE OR REPLACE FUNCTION cadivor_procurement_quote_dirty() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'INSERT' THEN
    PERFORM cadivor_touch_procurement_projection(OLD.workspace_id, OLD.analysis_id);
  END IF;
  IF TG_OP <> 'DELETE' THEN
    PERFORM cadivor_touch_procurement_projection(NEW.workspace_id, NEW.analysis_id);
  END IF;
  RETURN NULL;
END
$$;
DO $$
BEGIN
  PERFORM pg_advisory_xact_lock(706274320);
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='cadivor_procurement_report_dirty'
      AND tgrelid='migration_reports'::regclass) THEN
    CREATE TRIGGER cadivor_procurement_report_dirty AFTER INSERT OR UPDATE OF payload ON migration_reports
      FOR EACH ROW EXECUTE FUNCTION cadivor_procurement_report_dirty();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='cadivor_procurement_quote_dirty'
      AND tgrelid='migration_procurement_quotes'::regclass) THEN
    CREATE TRIGGER cadivor_procurement_quote_dirty AFTER INSERT OR UPDATE OR DELETE ON migration_procurement_quotes
      FOR EACH ROW EXECUTE FUNCTION cadivor_procurement_quote_dirty();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM migration_projection_versions WHERE name='procurement_projection_v1') THEN
    INSERT INTO migration_procurement_projection_versions (workspace_id, analysis_id, generation)
      SELECT workspace_id, id, nextval('migration_procurement_generation_seq') FROM migration_reports
      ON CONFLICT DO NOTHING;
    INSERT INTO migration_projection_versions(name) VALUES ('procurement_projection_v1');
  END IF;
END
$$;
