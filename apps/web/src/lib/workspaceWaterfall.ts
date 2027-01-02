// Opt-in diagnostics. Never include query strings, report IDs, tokens or user data.
const serverMetrics = new Set([
  "auth_ms", "auth_supabase_user", "auth_runtime_check", "auth_identity", "auth_account_wait",
  "auth_membership", "auth_total", "db_query_ms", "db_checkout", "compute_ms", "compute",
  "app", "handler", "proxy_upstream",
]);

function phases(entry: PerformanceResourceTiming | PerformanceNavigationTiming) {
  const elapsed = (start: number, end: number) =>
    start > 0 && end >= start ? Math.round(end - start) : null;
  return {
    startMs: Math.round(entry.startTime),
    endMs: Math.round(entry.responseEnd),
    dnsMs: elapsed(entry.domainLookupStart, entry.domainLookupEnd),
    connectMs: elapsed(entry.connectStart, entry.connectEnd),
    tlsMs: elapsed(entry.secureConnectionStart, entry.connectEnd),
    requestToHeadersMs: elapsed(entry.requestStart, entry.responseStart),
    bodyMs: elapsed(entry.responseStart, entry.responseEnd),
    transferBytes: entry.transferSize,
    encodedBytes: entry.encodedBodySize,
    decodedBytes: entry.decodedBodySize,
    serverMs: Object.fromEntries((entry.serverTiming || [])
      .filter(item => serverMetrics.has(item.name)).map(item => [item.name, Math.round(item.duration * 10) / 10])),
  };
}

export function workspaceWaterfall() {
  const navigation = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
  const resources = (performance.getEntriesByType("resource") as PerformanceResourceTiming[])
    .filter(entry => {
      const url = new URL(entry.name);
      return url.origin === window.location.origin &&
        (url.pathname.startsWith("/_next/static/") || url.pathname.startsWith("/api/") ||
         url.pathname.startsWith("/cadivor-"));
    })
    .map(entry => {
      const path = new URL(entry.name).pathname;
      const asset = path.split("/").at(-1) || "";
      const label = ["/api/procurement-summary", "/api/report-directory", "/api/report-summary"].includes(path)
        ? path : path.startsWith("/api/") ? "other-api" :
          /^[a-zA-Z0-9._~-]+\.(js|css)$/.test(asset) ? asset : "asset";
      return { label, ...phases(entry) };
    });
  const paint = performance.getEntriesByName("first-contentful-paint", "paint")[0];
  return { firstContentfulPaintMs: paint ? Math.round(paint.startTime) : null,
    document: navigation ? phases(navigation) : null, resources };
}
