import { createHash } from "node:crypto";
import { workspaceRead } from "@/lib/workspaceReadProxy";
import { parseProcurementPreference, preferenceIdentity } from "@/lib/procurementPreference";
import type { ProcurementSummaryWorkspace, Session } from "@/lib/api";

export function procurementTokenFingerprint(token: string) {
  return createHash("sha256").update(token).digest("hex");
}

// Claims are used only for display and preference selection. The API must
// successfully authorize the workspace before any of them are returned.
export function procurementDisplaySession(token: string): Session {
  let claims: { sub?: unknown; email?: unknown } = {};
  try {
    const parsed: unknown = JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString("utf8"));
    if (parsed && typeof parsed === "object") claims = parsed;
  } catch { /* generic shell */ }
  return {
    access_token: "", user_id: typeof claims.sub === "string" ? claims.sub : undefined,
    email: typeof claims.email === "string" ? claims.email : "", workspace: "Engineering workspace",
    plan: "Loading", mode: "session",
  };
}

export async function loadProcurementSsr(token: string, requested: string, preference?: string) {
  const displaySession = procurementDisplaySession(token);
  const preferred = parseProcurementPreference(preference, preferenceIdentity(displaySession));
  const query = new URLSearchParams({ view: "summary" });
  const id = requested || preferred;
  if (id && id.length <= 256) query.set("analysis_id", id);
  try {
    const response = await workspaceRead(new Request("http://localhost", {
      headers: { Authorization: "Bearer " + token },
    }), "/tools/procurement/workspace?" + query);
    if (!response.ok) return null;
    const data = await response.json() as ProcurementSummaryWorkspace;
    if (!data.ok || !data.summary || data.summary.requires_full) return null;
    return { data, displaySession, fingerprint: procurementTokenFingerprint(token) };
  } catch { return null; }
}
