WITH version AS (
  SELECT coalesce((SELECT generation FROM migration_report_directory_versions
                   WHERE workspace_id=%(workspace)s), 0) AS generation
)
SELECT a.id, a.project_id, p.name AS project_name, a.bom_id, b.name AS bom_name,
  a.revision, a.display_name, a.filename, a.created_at,
  greatest(a.updated_at, c.updated_at) AS updated_at,
  rev.created_at AS revision_created_at,
  a.health_score, a.health_status, a.high_risk_count, a.medium_risk_count,
  c.exportable, a.low_risk_count, a.total_parts, c.total_cost, c.priced_lines,
  c.projected_lines, c.mpns, c.analysis_id AS cached_id, v.generation AS _generation
FROM migration_analyses a CROSS JOIN version v
JOIN migration_portfolio_snapshots s ON s.workspace_id = a.workspace_id
  AND s.analysis_id = a.id AND NOT s.internal_fixture
JOIN migration_projects p ON p.workspace_id = a.workspace_id AND p.id = a.project_id
JOIN migration_boms b ON b.workspace_id = a.workspace_id AND b.id = a.bom_id
JOIN migration_revisions rev ON rev.workspace_id = a.workspace_id AND rev.id = a.revision_id
LEFT JOIN migration_report_directory_metrics c ON c.workspace_id = a.workspace_id
  AND c.analysis_id = a.id AND c.generation = v.generation AND c.as_of = current_date
WHERE a.workspace_id = %(workspace)s
ORDER BY a.created_at DESC, a.id DESC
