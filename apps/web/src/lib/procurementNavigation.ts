import { fetchProcurement, listProcurementAnalyses, type Session } from "@/lib/api";
import { cachedQuery } from "@/lib/queryCache";
import { readLastAnalysis } from "@/lib/session";

type ReportDirectory = { reports: Array<Record<string, unknown>> };

// Keep the last displayed plan within the current session. Never reuse it
// across token changes or workspaces.
let lastPlan: { token: string; workspace: string; id: string } | undefined;

export function rememberProcurementAnalysis(session: Session, id: string) {
  if (id) lastPlan = { token: session.access_token, workspace: session.workspace_id || session.workspace, id };
}

/** Resolve the same default before rendering and when warming the sidebar. */
export function defaultProcurementAnalysis(
  session: Session,
  reports?: Array<Record<string, unknown>>,
  requestedId = "",
): string {
  if (requestedId) return requestedId;
  const remembered = lastPlan?.token === session.access_token &&
    lastPlan.workspace === (session.workspace_id || session.workspace) ? lastPlan.id : "";
  const preferred = remembered || readLastAnalysis(session)?.analysis_id || "";
  if (!reports) return preferred;
  return reports.some(row => String(row.id || "").trim() === preferred)
    ? preferred
    : String(reports[0]?.id || "").trim();
}

export function cachedProcurementDirectory(token: string) {
  return cachedQuery<ReportDirectory>(token, "/reports?view=selector")?.reports;
}

export function cachedProcurementAnalysis(session: Session, id: string) {
  return id ? cachedQuery<Record<string, unknown>>(session.access_token,
    `/tools/procurement?analysis_id=${encodeURIComponent(id)}`) : undefined;
}

export async function warmDefaultProcurement(session: Session): Promise<void> {
  const { reports } = await listProcurementAnalyses(session.access_token);
  const id = defaultProcurementAnalysis(session, reports);
  if (id) await fetchProcurement(session.access_token, id);
}
