import { workspaceRead } from "@/lib/workspaceReadProxy";
import type { ProcurementSummaryWorkspace } from "@/lib/api";

export function serverTimings(header: string | null): Record<string, number> {
  const allowed = new Set(["auth_ms", "auth_total", "auth_supabase_user", "auth_runtime_check",
    "db_query_ms", "db_checkout", "compute_ms", "compute", "app", "handler", "proxy_upstream"]);
  const result: Record<string, number> = {};
  for (const item of (header || "").split(",")) {
    const match = item.trim().match(/^([a-z_]+);dur=([\d.]+)/);
    if (match && allowed.has(match[1])) result[match[1]] = Number(match[2]);
  }
  return result;
}

export async function loadProcurementPreview(token: string, query: URLSearchParams) {
  const started = performance.now();
  const response = await workspaceRead(new Request("http://localhost", {
    headers: { Authorization: "Bearer " + token },
  }), "/tools/procurement/workspace?" + query);
  const headersAt = performance.now();
  if (!response.ok) return { ok: false as const, message: "The preview session or workspace could not be verified." };
  const body = await response.text();
  const bodyAt = performance.now();
  let data: ProcurementSummaryWorkspace;
  try { data = JSON.parse(body) as ProcurementSummaryWorkspace; }
  catch { return { ok: false as const, message: "The workspace response could not be read." }; }
  const parsedAt = performance.now();
  const server = {
    upstreamHeadersMs: Math.round(headersAt - started), bodyReadMs: Math.round(bodyAt - headersAt),
    parseMs: Math.round(parsedAt - bodyAt), responseBytes: Buffer.byteLength(body),
    ...serverTimings(response.headers.get("Server-Timing")),
  };
  return { ok: true as const, data, server };
}
