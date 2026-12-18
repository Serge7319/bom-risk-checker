export type HistoryBom = {
  id: string;
  kind: "bom" | "free_audit";
  workspace_id?: string;
  project_name?: string | null;
  filename?: string | null;
  total_parts?: number;
  created_at?: string;
  health_score?: number | null;
  high_risk_count?: number | null;
  available: boolean;
};

export type ActivityEvent = {
  id: number | string;
  event_type: string;
  page?: string | null;
  session_id?: string | null;
  duration_ms: number;
  metadata: Record<string, unknown>;
  created_at: string;
};

export type AdminHistory = {
  overview: {
    email: string;
    company_domain: string;
    source: string;
    utm: Record<string, string>;
    plan?: string;
    trial_ends_at?: string | null;
    last_active_at?: string | null;
    credits: number;
    supplier_lookups: number;
  };
  boms: HistoryBom[];
  decisions: Array<{ id: string; analysis_id?: string; created_at: string; decision?: string; part_a?: string; record?: Record<string, unknown> }>;
  events: ActivityEvent[];
  counts: { boms: number; free_audits: number; parts: number; exports: number; checkout: boolean };
};
