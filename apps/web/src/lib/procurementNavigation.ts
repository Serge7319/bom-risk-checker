import { fetchProcurement, listReports, type Session } from "@/lib/api";
import { cachedQuery } from "@/lib/queryCache";
import { readLastAnalysis } from "@/lib/session";

type ReportDirectory = { reports: Array<Record<string, unknown>> };

/** Resolve the same default before rendering and when warming the sidebar. */
export function defaultProcurementAnalysis(
  session: Session,
  reports?: Array<Record<string, unknown>>,
  requestedId = "",
): string {
  if (requestedId) return requestedId;
  const preferred = readLastAnalysis(session)?.analysis_id || "";
  if (!reports) return preferred;
  return reports.some(row => String(row.id || "").trim() === preferred)
    ? preferred
    : String(reports[0]?.id || "").trim();
}

export function cachedProcurementDirectory(token: string) {
  return cachedQuery<ReportDirectory>(token, "/reports")?.reports;
}

export async function warmDefaultProcurement(session: Session): Promise<void> {
  const { reports } = await listReports(session.access_token);
  const id = defaultProcurementAnalysis(session, reports);
  if (id) await fetchProcurement(session.access_token, id);
}
