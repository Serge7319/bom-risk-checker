export type PortfolioProject = {
  id: string; project_id: string; bom_id: string; project: string; revision?: string;
  created_at?: string; health_score: number | null; health_status?: string; total_parts?: number;
  high_risk_count?: number; filename?: string; bom_name?: string;
};
export type PortfolioPart = {
  mpn: string; manufacturer?: string; projects: number; quantity: number | null;
  risk_score: number | null; obsolete: boolean; nrnd: boolean; active: boolean;
  stock: number | null; sources: number | null; lead_weeks: number | null;
  lifecycle_status?: string; datasheet_urls?: string[];
  pooling_opportunity?: { supplier: string; currency: string; savings: number } | null;
  affected: Array<{ project_id: string; analysis_id: string; project: string }>;
};
export type PortfolioSummary = {
  ok: boolean;
  metrics: { unique_parts: number; assessed: number; high: number; medium: number; low: number;
    active: number; nrnd: number; obsolete: number; lifecycle_unknown: number;
    zero_stock: number | null; single_source: number | null; worst_lead: number | null };
  spend: { total: number | null; priced: number; lines: number };
  projects: PortfolioProject[]; history: PortfolioProject[]; shared: PortfolioPart[]; blockers: PortfolioPart[];
  decisions: { approved?: number; recorded?: number; open?: number; recent?: Array<{ id: string; project: string; part_a: string; part_b: string; decision: string }> };
  alerts: { weekly?: number; blockers?: number };
  monitoring: { enabled_projects?: number };
};
