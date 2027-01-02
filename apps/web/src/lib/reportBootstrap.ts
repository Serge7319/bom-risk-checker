// Start protected report reads during document parsing. The API verifies the bearer.
type ReportBootstrap = { token: string; path: string; startedAt: number; response: Promise<Response | null> };
declare global {
  interface Window { __cadivorReportBootstrap?: ReportBootstrap }
}
export function takeReportBootstrap(token: string, path: string): Promise<Response | null> | null {
  if (typeof window === "undefined") return null;
  window.__cadivorWorkspaceBootstrapConsumed = true;
  const entry = window.__cadivorReportBootstrap;
  delete window.__cadivorReportBootstrap;
  if (!entry || entry.token !== token || entry.path !== path || Date.now() - entry.startedAt > 15000) return null;
  return entry.response;
}
