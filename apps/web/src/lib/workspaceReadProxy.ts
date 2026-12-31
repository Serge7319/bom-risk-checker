function apiBase(value: string | undefined, internal: boolean): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.username || url.password || url.search || url.hash) return null;
    const local = ["localhost", "127.0.0.1"].includes(url.hostname);
    if (url.protocol !== "https:" && !(url.protocol === "http:" &&
      (local || (internal && url.hostname.endsWith(".railway.internal"))))) return null;
    return value.trim().replace(/\/$/, "");
  } catch { return null; }
}

/** Proxy a fixed, caller-selected read endpoint. The upstream verifies the bearer. */
export async function workspaceRead(request: Request, path: string): Promise<Response> {
  const authorization = request.headers.get("authorization") || "";
  if (!/^Bearer [A-Za-z0-9._~-]{1,8192}$/.test(authorization)) {
    return Response.json({ detail: "Missing or invalid bearer token" }, { status: 401, headers: { "Cache-Control": "no-store" } });
  }

  const internal = apiBase(process.env.CADIVOR_INTERNAL_API_BASE, true);
  const publicBase = apiBase(process.env.NEXT_PUBLIC_API_BASE, false);
  const bases = [...new Set([internal, publicBase].filter((base): base is string => Boolean(base)))];
  for (const base of bases) {
    try {
      const started = performance.now();
      const upstream = await fetch(base + path, {
        headers: { Authorization: authorization, Accept: "application/json" },
        cache: "no-store", redirect: "error",
        signal: AbortSignal.timeout(base === internal && publicBase !== internal ? 2500 : 8000),
      });
      const headers = new Headers({ "Content-Type": "application/json", "Cache-Control": "private, no-store", Vary: "Authorization" });
      const timing = upstream.headers.get("Server-Timing");
      // This includes upstream processing and transport until response headers.
      // The route label lets release checks distinguish internal and fallback paths.
      const route = base === internal ? "internal" : "public";
      const proxyTiming = `proxy_upstream;dur=${(performance.now() - started).toFixed(1)}, proxy_route;desc="${route}"`;
      headers.set("Server-Timing", timing ? timing + ", " + proxyTiming : proxyTiming);
      return new Response(upstream.body, { status: upstream.status, headers });
    } catch { /* Try the configured public API if the internal route fails. */ }
  }
  return Response.json({ detail: "Workspace data is temporarily unavailable." }, { status: 503, headers: { "Cache-Control": "no-store" } });
}
