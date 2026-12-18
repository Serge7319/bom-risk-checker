live AS (
  SELECT r.id AS analysis_id, e.key AS identity, e.value AS evidence,
    CASE WHEN r.payload->>'supply_risk_live_evidence_updated_at' ~ '^20[0-9]{2}-[0-9]{2}-[0-9]{2}T'
      THEN (r.payload->>'supply_risk_live_evidence_updated_at')::timestamptz END AS updated_at
  FROM migration_reports r
  CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(r.payload->'supply_risk_live_evidence') = 'object'
    THEN r.payload->'supply_risk_live_evidence' ELSE '{}'::jsonb END) e
  WHERE r.workspace_id = %(workspace)s
), quotes AS (
  SELECT DISTINCT ON (analysis_id, lower(requested_mpn), lower(requested_manufacturer))
    analysis_id, lower(requested_mpn) AS mpn, lower(requested_manufacturer) AS manufacturer, payload, created_at
  FROM migration_procurement_quotes
  WHERE workspace_id = %(workspace)s AND payload->>'identity_status' = 'exact_part'
    AND (coalesce(payload->>'valid_until','') = '' OR payload->>'valid_until' >= to_char(current_date, 'YYYY-MM-DD'))
  ORDER BY analysis_id, lower(requested_mpn), lower(requested_manufacturer), created_at DESC, id DESC
), quote_activity AS (
  SELECT analysis_id, max(created_at) AS updated_at FROM migration_procurement_quotes
  WHERE workspace_id = %(workspace)s GROUP BY analysis_id
), priced_lines AS (
  SELECT p.analysis_id, p.line_no, p.mpn, p.quantity,
    coalesce(
      CASE WHEN l.updated_at > q.created_at AND l.evidence->>'supplier_data_verified' = 'true'
        AND upper(l.evidence->>'currency') = 'USD'
        THEN cadivor_portfolio_number(l.evidence->>'unit_price') END,
      qprice.price,
      CASE WHEN l.evidence->>'supplier_data_verified' = 'true' AND upper(l.evidence->>'currency') = 'USD'
        THEN cadivor_portfolio_number(l.evidence->>'unit_price') END,
      p.unit_price_usd) AS price
  FROM migration_portfolio_parts p
  LEFT JOIN live l ON l.analysis_id = p.analysis_id AND l.identity =
    regexp_replace(lower(p.mpn), '[^a-z0-9]', '', 'g') || '::' || lower(trim(coalesce(p.manufacturer,'')))
  LEFT JOIN quotes q ON q.analysis_id = p.analysis_id AND q.mpn = lower(p.mpn)
    AND q.manufacturer = lower(coalesce(p.manufacturer,''))
  LEFT JOIN LATERAL (
    SELECT cadivor_portfolio_number(b->>'unit_price') AS price
    FROM jsonb_array_elements(CASE WHEN jsonb_typeof(q.payload->'price_breaks') = 'array'
      AND q.payload->>'currency' = 'USD' AND
      coalesce(cadivor_portfolio_number(q.payload->>'minimum_order_quantity'), 1) <= p.quantity
      THEN q.payload->'price_breaks' ELSE '[]'::jsonb END) b
    WHERE cadivor_portfolio_number(b->>'quantity') <= p.quantity
      AND cadivor_portfolio_number(b->>'unit_price') > 0
    ORDER BY cadivor_portfolio_number(b->>'quantity') DESC LIMIT 1
  ) qprice ON true
  WHERE p.workspace_id = %(workspace)s
)
