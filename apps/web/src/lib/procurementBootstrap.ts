type SummaryBootstrap = { token: string; analysisId: string; startedAt: number; response: Promise<Response | null> };

declare global {
  interface Window { __cadivorProcurementSummary?: SummaryBootstrap; __cadivorWorkspaceBootstrapConsumed?: boolean }
}

/** Start the signed-in summary request before the page JavaScript hydrates. */

export function takeProcurementSummaryBootstrap(token: string, analysisId: string): Promise<Response | null> | null {
  if (typeof window === "undefined") return null;
  window.__cadivorWorkspaceBootstrapConsumed = true;
  const entry = window.__cadivorProcurementSummary;
  delete window.__cadivorProcurementSummary;
  if (!entry || entry.token !== token || entry.analysisId !== analysisId || Date.now() - entry.startedAt > 15_000) return null;
  return entry.response;
}
