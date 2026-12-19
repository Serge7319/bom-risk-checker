-- Saved line evidence, overlaid with applicable current exact-part quotes.
WITH /* REPORT_PRICING */, costs AS (
  SELECT analysis_id,
    sum(quantity * price) FILTER (WHERE quantity > 0 AND price > 0) AS total_cost,
    count(*) FILTER (WHERE quantity > 0 AND price > 0) AS priced_lines,
    count(*) AS projected_lines, array_agg(DISTINCT mpn) AS mpns
  FROM priced_lines GROUP BY analysis_id
)
SELECT a.id, a.project_id, p.name AS project_name, a.bom_id, b.name AS bom_name,
  a.revision, a.display_name, a.filename, a.created_at,
  greatest(a.updated_at, qa.updated_at) AS updated_at,
  rev.created_at AS revision_created_at,
  a.health_score, a.health_status, a.high_risk_count, a.medium_risk_count,
  CASE WHEN jsonb_typeof(report.payload->'parts') = 'array'
    THEN jsonb_array_length(report.payload->'parts') > 0 ELSE false END AS exportable,
  a.low_risk_count, a.total_parts, c.total_cost, coalesce(c.priced_lines, 0) AS priced_lines,
  coalesce(c.projected_lines, 0) AS projected_lines, c.mpns
FROM migration_analyses a
JOIN migration_portfolio_snapshots s ON s.workspace_id = a.workspace_id
  AND s.analysis_id = a.id AND NOT s.internal_fixture
JOIN migration_projects p ON p.workspace_id = a.workspace_id AND p.id = a.project_id
JOIN migration_boms b ON b.workspace_id = a.workspace_id AND b.id = a.bom_id
JOIN migration_revisions rev ON rev.workspace_id = a.workspace_id AND rev.id = a.revision_id
LEFT JOIN migration_reports report ON report.workspace_id = a.workspace_id AND report.id = a.id
LEFT JOIN costs c ON c.analysis_id = a.id
LEFT JOIN quote_activity qa ON qa.analysis_id = a.id
WHERE a.workspace_id = %(workspace)s
ORDER BY a.created_at DESC, a.id DESC
