// The fingerprint binds hydration to the same browser session. It is never
// accepted as a credential by the server.
export async function procurementBrowserFingerprint(token: string): Promise<string | null> {
  try {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
    return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  } catch { return null; }
}

export function markProcurementSsrAvailable() {
  try { window.sessionStorage.setItem("cadivor-procurement-ssr-ready", "1"); } catch { /* storage is optional */ }
}

const pending = new Map<string, { promise: Promise<void>; controller: AbortController }>();
export function syncProcurementSsrSession(token: string): Promise<void> {
  const existing = pending.get(token);
  if (existing) return existing.promise;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 8000);
  const promise = fetch("/api/procurement-ssr-session", {
    method: "POST", credentials: "same-origin", headers: { Authorization: "Bearer " + token },
    signal: controller.signal,
  }).then(response => { if (response.ok && !controller.signal.aborted) markProcurementSsrAvailable(); })
    .catch(() => undefined).finally(() => {
      window.clearTimeout(timer);
      if (pending.get(token)?.controller === controller) pending.delete(token);
    });
  pending.set(token, { promise, controller });
  return promise;
}

export async function clearProcurementSsrSession(): Promise<void> {
  for (const entry of pending.values()) entry.controller.abort();
  pending.clear();
  try { window.sessionStorage.removeItem("cadivor-procurement-ssr-ready"); } catch { /* storage is optional */ }
  await fetch("/api/procurement-ssr-session", {
    method: "DELETE", credentials: "same-origin", keepalive: true, signal: AbortSignal.timeout(1500),
  }).catch(() => undefined);
}
