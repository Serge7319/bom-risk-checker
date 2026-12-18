/** In-memory workspace query cache. Tokens never leave the browser through this store. */
export const QUERY_STALE_MS = 5 * 60 * 1000;
type Entry = { data?: unknown; updatedAt: number; pending?: Promise<unknown> };
const entries = new Map<string, Entry>();
let identity = "";
if (typeof window !== "undefined") {
  window.addEventListener("storage", event => {
    if (event.key === "cadivor-workspace-change") entries.clear();
  });
}
function key(token: string, path: string) {
  if (identity !== token) {
    entries.clear();
    identity = token;
  }
  return path;
}
export function cachedQuery<T>(token: string, path: string): T | undefined {
  return entries.get(key(token, path))?.data as T | undefined;
}
export function cachedRequest<T>(token: string, path: string, fetcher: () => Promise<T>): Promise<T> {
  const k = key(token, path);
  const entry = entries.get(k);
  if (entry?.data !== undefined && Date.now() - entry.updatedAt < QUERY_STALE_MS) return Promise.resolve(entry.data as T);
  if (entry?.pending) return entry.pending as Promise<T>;
  const next: Entry = entry || { updatedAt: 0 };
  const pending = fetcher().then(data => {
    if (entries.get(k) === next) {
      next.data = data;
      next.updatedAt = Date.now();
    }
    return data;
  }).finally(() => { if (next.pending === pending) next.pending = undefined; });
  next.pending = pending;
  entries.set(k, next);
  return pending;
}
export function invalidateWorkspaceQueries() {
  entries.clear();
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event("cadivor-workspace-changed"));
    try { window.localStorage.setItem("cadivor-workspace-change", String(Date.now())); } catch { /* storage may be disabled */ }
  }
}

export function watchWorkspaceQuery<T>(token: string, path: string, fetcher: (token: string) => Promise<T>, update: (data: T) => void) {
  if (typeof window === "undefined") return () => {};
  let active = true;
  const refresh = () => {
    if (document.visibilityState !== "visible") return;
    invalidateWorkspaceQuery(token, path);
    void fetcher(token).then(data => { if (active) update(data); }).catch(() => undefined);
  };
  const storage = (event: StorageEvent) => {
    if (event.key === "cadivor-workspace-change") { entries.clear(); refresh(); }
  };
  window.addEventListener("cadivor-workspace-changed", refresh);
  window.addEventListener("storage", storage);
  window.addEventListener("focus", refresh);
  return () => {
    active = false;
    window.removeEventListener("cadivor-workspace-changed", refresh);
    window.removeEventListener("storage", storage);
    window.removeEventListener("focus", refresh);
  };
}

export function invalidateWorkspaceQuery(token: string, path: string) {
  entries.delete(key(token, path));
}
