/** In-memory workspace query cache. Tokens never leave the browser through this store. */
export const QUERY_STALE_MS = 5 * 60 * 1000;
type Entry = { data?: unknown; updatedAt: number; pending?: Promise<unknown> };
const entries = new Map<string, Entry>();
let identity = "";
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
}
