import { NextRequest, NextResponse } from "next/server";

export async function proxyAdminHistory(request: NextRequest, userId: string, reportId?: string) {
  const authorization = request.headers.get("authorization") || "";
  if (!/^Bearer\s+\S+/i.test(authorization)) return NextResponse.json({ detail: "Unauthorized" }, { status: 401 });
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  if (!uuid.test(userId) || (reportId && !uuid.test(reportId))) return NextResponse.json({ detail: "Not found" }, { status: 404 });
  const base = (process.env.CADIVOR_API_BASE || process.env.NEXT_PUBLIC_API_BASE || "").trim().replace(/\/$/, "");
  if (!base) return NextResponse.json({ detail: "API unavailable" }, { status: 503 });
  const suffix = reportId ? `reports/${reportId}?kind=${encodeURIComponent(request.nextUrl.searchParams.get("kind") || "")}` : "history";
  try {
    const response = await fetch(`${base}/admin/users/${userId}/${suffix}`, {
      headers: { Authorization: authorization }, cache: "no-store",
    });
    return new NextResponse(await response.text(), { status: response.status,
      headers: { "Content-Type": "application/json", "Cache-Control": "private, no-store" } });
  } catch {
    return NextResponse.json({ detail: "History is unavailable." }, { status: 503 });
  }
}
