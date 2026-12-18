-- All aggregates operate on the latest visible analysis per distinct project.
WITH /* REPORT_PRICING */, history AS (
  SELECT a.id, a.project_id, a.bom_id, a.revision, a.created_at, a.health_score,
    a.health_status, a.total_parts, a.high_risk_count, a.filename, a.bom_name,
    rev.created_at AS revision_created_at,
    coalesce(p.name, a.project_name, 'Unassigned project') AS project
  FROM migration_analyses a
  JOIN migration_revisions rev ON rev.workspace_id = a.workspace_id AND rev.id = a.revision_id
  JOIN migration_portfolio_snapshots s ON s.workspace_id = a.workspace_id
    AND s.analysis_id = a.id AND NOT s.internal_fixture
  LEFT JOIN migration_projects p ON p.id = a.project_id AND p.workspace_id = a.workspace_id
  WHERE a.workspace_id = %(workspace)s
), latest AS (
  SELECT DISTINCT ON (project_id) * FROM history
  ORDER BY project_id, revision_created_at DESC, created_at DESC, id DESC
), lines AS (
  SELECT l.project_id, l.project, p.*
  FROM latest l JOIN migration_portfolio_parts p
    ON p.workspace_id = %(workspace)s AND p.analysis_id = l.id
  WHERE p.mpn NOT IN ('UNKNOWN','N/A','NAN','')
), parts AS (
  SELECT mpn, min(manufacturer) AS manufacturer, count(DISTINCT project_id) AS projects,
    sum(quantity) AS quantity, max(risk_score) AS risk_score,
    bool_or(lower(coalesce(lifecycle,'')) ~ 'obsolete|eol|discontinued') AS obsolete,
    bool_or(lower(coalesce(lifecycle,'')) ~ 'nrnd|not recommended') AS nrnd,
    bool_and(lower(coalesce(lifecycle,'')) ~ '^(active|in production)([^a-z]|$)') AS active,
    min(stock) AS stock, min(supplier_count) AS sources, max(lead_weeks) AS lead_weeks,
    jsonb_agg(DISTINCT jsonb_build_object('project_id', project_id, 'analysis_id', analysis_id,
      'project', project)) AS affected
  FROM lines GROUP BY mpn
), metrics AS (
  SELECT count(*) AS unique_parts,
    count(*) FILTER (WHERE risk_score IS NOT NULL) AS assessed,
    count(*) FILTER (WHERE risk_score >= 60) AS high,
    count(*) FILTER (WHERE risk_score >= 30 AND risk_score < 60) AS medium,
    count(*) FILTER (WHERE risk_score < 30) AS low,
    count(*) FILTER (WHERE active AND NOT obsolete AND NOT nrnd) AS active,
    count(*) FILTER (WHERE nrnd AND NOT obsolete) AS nrnd,
    count(*) FILTER (WHERE obsolete) AS obsolete,
    count(*) FILTER (WHERE NOT active AND NOT nrnd AND NOT obsolete) AS lifecycle_unknown,
    count(*) FILTER (WHERE stock = 0) AS zero_stock,
    count(*) FILTER (WHERE sources = 1) AS single_source,
    max(lead_weeks) AS worst_lead
  FROM parts
), spend AS (
  SELECT sum(l.quantity * pr.price) FILTER (WHERE l.quantity > 0 AND pr.price > 0) AS total,
    count(*) FILTER (WHERE l.quantity > 0 AND pr.price > 0) AS priced, count(*) AS lines
  FROM lines l LEFT JOIN priced_lines pr ON pr.analysis_id = l.analysis_id AND pr.line_no = l.line_no
), shared AS (
  SELECT * FROM parts WHERE projects >= 2 ORDER BY quantity DESC NULLS LAST, projects DESC, mpn
), decisions AS (
  SELECT count(*) FILTER (WHERE coalesce(d.payload->>'decision', d.payload->>'decision_type') = 'approve_alternate') AS approved,
    count(*) AS recorded
  FROM migration_decision_records d JOIN latest l ON l.id = d.analysis_id
  WHERE d.workspace_id = %(workspace)s
), gates AS (
  SELECT count(*) AS open FROM (
    SELECT DISTINCT l.analysis_id, l.mpn FROM lines l
    WHERE (l.risk_score >= 60 OR lower(coalesce(l.lifecycle,'')) ~ 'obsolete|eol')
      AND NOT EXISTS (SELECT 1 FROM migration_decision_records d
        WHERE d.workspace_id = %(workspace)s AND d.analysis_id = l.analysis_id
          AND upper(d.payload->>'part_a') = l.mpn
          AND coalesce(d.payload->>'decision', d.payload->>'decision_type') = 'approve_alternate')
  ) unresolved
), alerts AS (
  SELECT count(*) FILTER (WHERE a.created_at >= now() - interval '7 days') AS weekly,
    count(*) FILTER (WHERE NOT a.acknowledged AND lower(a.severity) = 'high') AS blockers
  FROM migration_monitoring_alerts a JOIN latest l ON l.id = a.analysis_id
  WHERE a.workspace_id = %(workspace)s
)
SELECT jsonb_build_object(
  'metrics', (SELECT to_jsonb(metrics) FROM metrics),
  'spend', (SELECT to_jsonb(spend) FROM spend),
  'decisions', (SELECT to_jsonb(decisions) || jsonb_build_object(
    'open', (SELECT open FROM gates),
    'recent', coalesce((SELECT jsonb_agg(to_jsonb(d)) FROM (
      SELECT r.id, l.project, r.payload->>'part_a' AS part_a, r.payload->>'part_b' AS part_b,
        coalesce(r.payload->>'decision_label', r.payload->>'decision') AS decision
      FROM migration_decision_records r JOIN latest l ON l.id = r.analysis_id
      WHERE r.workspace_id = %(workspace)s ORDER BY r.created_at DESC LIMIT 3
    ) d), '[]'::jsonb)) FROM decisions),
  'alerts', (SELECT to_jsonb(alerts) FROM alerts),
  'projects', coalesce((SELECT jsonb_agg(to_jsonb(l) ORDER BY project) FROM latest l), '[]'::jsonb),
  'history', coalesce((SELECT jsonb_agg(to_jsonb(h) ORDER BY created_at DESC) FROM history h), '[]'::jsonb),
  'shared', coalesce((SELECT jsonb_agg(to_jsonb(s)) FROM shared s), '[]'::jsonb),
  'blockers', coalesce((SELECT jsonb_agg(to_jsonb(b)) FROM (
    SELECT * FROM shared WHERE risk_score >= 60 OR obsolete ORDER BY projects DESC, risk_score DESC NULLS LAST LIMIT 3
  ) b), '[]'::jsonb),
  'monitoring', jsonb_build_object('enabled_projects', (
    SELECT count(DISTINCT l.project_id) FROM latest l WHERE EXISTS (
      SELECT 1 FROM migration_monitoring_member_preferences m
      WHERE m.workspace_id = %(workspace)s AND m.supplier_checks
    )
  ))
) AS summary;
