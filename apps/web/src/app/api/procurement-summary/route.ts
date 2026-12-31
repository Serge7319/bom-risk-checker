/** Same-origin transport for the initial Procurement summary. The API verifies the bearer. */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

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

export async function GET(request: Request): Promise<Response> {
  const authorization = request.headers.get("authorization") || "";
  if (!/^Bearer [A-Za-z0-9._~-]{1,8192}$/.test(authorization)) {
    return Response.json({ detail: "Missing or invalid bearer token" }, { status: 401, headers: { "Cache-Control": "no-store" } });
  }
  const id = new URL(request.url).searchParams.get("analysis_id") || "";
  if (id.length > 256) return Response.json({ detail: "Invalid analysis identifier" }, { status: 400 });
  const internal = apiBase(process.env.CADIVOR_INTERNAL_API_BASE, true);
  const publicBase = apiBase(process.env.NEXT_PUBLIC_API_BASE, false);
  const bases = [...new Set([internal, publicBase].filter((base): base is string => Boolean(base)))];
  const query = new URLSearchParams({ view: "summary" });
  if (id) query.set("analysis_id", id);
  for (const base of bases) {
    try {
      const upstream = await fetch(base + "/tools/procurement/workspace?" + query, {
        headers: { Authorization: authorization, Accept: "application/json" },
        cache: "no-store", redirect: "error",
        signal: AbortSignal.timeout(base === internal && publicBase !== internal ? 2500 : 8000),
      });
      const headers = new Headers({ "Content-Type": "application/json", "Cache-Control": "private, no-store", Vary: "Authorization" });
      const timing = upstream.headers.get("Server-Timing");
      if (timing) headers.set("Server-Timing", timing);
      return new Response(upstream.body, { status: upstream.status, headers });
    } catch { /* Try the configured public API if the internal route fails. */ }
  }
  return Response.json({ detail: "Procurement is temporarily unavailable." }, { status: 503, headers: { "Cache-Control": "no-store" } });
}
