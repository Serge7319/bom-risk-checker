/** Same-origin transport for the initial Home request. The API verifies the JWT. */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

function apiBase(value: string | undefined, internal: boolean): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.username || url.password || url.search || url.hash) return null;
    const local = ["localhost", "127.0.0.1"].includes(url.hostname);
    const railwayInternal = url.hostname.endsWith(".railway.internal");
    if (url.protocol !== "https:" && !(url.protocol === "http:" && (local || (internal && railwayInternal)))) return null;
    return value.trim().replace(/\/$/, "");
  } catch { return null; }
}

export async function GET(request: Request): Promise<Response> {
  const authorization = request.headers.get("authorization") || "";
  if (!/^Bearer [A-Za-z0-9._~-]{1,8192}$/.test(authorization)) {
    return Response.json({ detail: "Missing or invalid bearer token" }, { status: 401, headers: { "Cache-Control": "no-store" } });
  }
  const internal = apiBase(process.env.CADIVOR_INTERNAL_API_BASE, true);
  const publicBase = apiBase(process.env.NEXT_PUBLIC_API_BASE, false);
  const view = new URL(request.url).searchParams.get("view") === "summary" ? "summary" : "dashboard";
  const bases = [...new Set([internal, publicBase].filter((base): base is string => Boolean(base)))];
  for (const base of bases) {
    try {
      const upstream = await fetch(base + "/workspace/home?view=" + view, {
        headers: { Authorization: authorization, Accept: "application/json" },
        cache: "no-store", redirect: "error",
        signal: AbortSignal.timeout(base === internal && publicBase !== internal ? 2500 : 5000),
      });
      const headers = new Headers({ "Content-Type": "application/json", "Cache-Control": "no-store", Vary: "Authorization" });
      const timing = upstream.headers.get("Server-Timing");
      if (timing) headers.set("Server-Timing", timing);
      return new Response(upstream.body, {
        status: upstream.status,
        headers,
      });
    } catch {
      // Only retry a network failure against the configured public API.
    }
  }
  return Response.json({ detail: "Home is temporarily unavailable." }, { status: 503, headers: { "Cache-Control": "no-store" } });
}
