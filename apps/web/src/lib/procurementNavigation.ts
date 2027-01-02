import { fetchProcurementSummary, procurementSummaryPath, procurementWorkspacePath, type ProcurementSummaryWorkspace, type ProcurementWorkspace, type Session } from "@/lib/api";
import { cachedQuery } from "@/lib/queryCache";
import { readLastAnalysis } from "@/lib/session";
import { readProcurementPreference, writeProcurementPreference } from "@/lib/procurementPreference";

// Keep the last displayed plan within the current session. Never reuse it
// across token changes or workspaces.
let lastPlan: { token: string; workspace: string; id: string } | undefined;

export function rememberProcurementAnalysis(session: Session, id: string) {
  if (id) {
    lastPlan = { token: session.access_token, workspace: session.workspace_id || session.workspace, id };
    writeProcurementPreference(session, id);
  }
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
  const preferred = remembered || readProcurementPreference(session) || readLastAnalysis(session)?.analysis_id || "";
  if (!reports) return preferred;
  return reports.some(row => String(row.id || "").trim() === preferred)
    ? preferred
    : String(reports[0]?.id || "").trim();
}

export function cachedProcurementWorkspace(token: string, id?: string) {
  return cachedQuery<ProcurementWorkspace>(token, procurementWorkspacePath(id));
}

export function cachedProcurementSummary(token: string, id?: string) {
  return cachedQuery<ProcurementSummaryWorkspace>(token, procurementSummaryPath(id));
}

export async function warmDefaultProcurement(session: Session): Promise<void> {
  await fetchProcurementSummary(session.access_token, defaultProcurementAnalysis(session) || undefined);
}
