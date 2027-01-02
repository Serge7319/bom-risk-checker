// This preference only chooses a requested analysis. The API still checks
// visibility and falls back to a visible analysis when the ID is unavailable.
export const PROCUREMENT_PREFERENCE = "cadivor-procurement-analysis";
type Identity = { user_id?: string; email?: string };
export function preferenceIdentity(identity: Identity) {
  return identity.user_id || (identity.email || "").trim().toLowerCase();
}
export function parseProcurementPreference(value: string | undefined, identity: string): string {
  if (!value || !identity || value.length > 1024) return "";
  try {
    let raw = value;
    try { raw = decodeURIComponent(value); } catch { /* already decoded */ }
    const item = JSON.parse(raw) as { user?: unknown; id?: unknown };
    return item.user === identity && typeof item.id === "string" && /^[A-Za-z0-9_-]{1,256}$/.test(item.id) ? item.id : "";
  } catch { return ""; }
}
export function readProcurementPreference(identity: Identity): string {
  if (typeof document === "undefined") return "";
  const value = document.cookie.split("; ").find(item => item.startsWith(PROCUREMENT_PREFERENCE + "="))?.slice(PROCUREMENT_PREFERENCE.length + 1);
  return parseProcurementPreference(value, preferenceIdentity(identity));
}
export function writeProcurementPreference(identity: Identity, id: string) {
  if (typeof document === "undefined" || !preferenceIdentity(identity) || !/^[A-Za-z0-9_-]{1,256}$/.test(id)) return;
  const value = encodeURIComponent(JSON.stringify({ user: preferenceIdentity(identity), id }));
  document.cookie = PROCUREMENT_PREFERENCE + "=" + value + "; Path=/procurement; SameSite=Strict" +
    (window.location.protocol === "https:" ? "; Secure" : "");
}
export function clearProcurementPreference() {
  if (typeof document === "undefined") return;
  document.cookie = PROCUREMENT_PREFERENCE + "=; Path=/procurement; SameSite=Strict; Max-Age=0" +
    (window.location.protocol === "https:" ? "; Secure" : "");
}
