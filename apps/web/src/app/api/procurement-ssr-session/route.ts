import { NextResponse } from "next/server";
import { legacyProcurementCookieName, procurementBearer, procurementCookieName, procurementCookieOptions, sameProcurementOrigin } from "@/lib/procurementSsrSession";
import { workspaceRead } from "@/lib/workspaceReadProxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
const production = process.env.NODE_ENV === "production";
const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  if (!sameProcurementOrigin(request)) return NextResponse.json({ detail: "Invalid origin" }, { status: 403, headers });
  const authorization = request.headers.get("authorization") || "";
  const token = procurementBearer(authorization.startsWith("Bearer ") ? authorization.slice(7) : "");
  if (!token) return NextResponse.json({ detail: "Invalid session" }, { status: 401, headers });
  // Check the existing API session, MFA and account controls before issuing
  // the cookie. The actual workspace read independently checks them again.
  const verified = await workspaceRead(request, "/auth/me");
  if (!verified.ok) return NextResponse.json({ detail: "Session could not be verified" }, { status: verified.status, headers });
  const identity = await verified.json().catch(() => null);
  if (!identity?.ok || !identity?.user_id) return NextResponse.json({ detail: "Invalid session" }, { status: 401, headers });
  const response = NextResponse.json({ ok: true }, { headers });
  response.cookies.set(procurementCookieName(production), token, procurementCookieOptions(production));
  response.cookies.set(legacyProcurementCookieName(production), "", { ...procurementCookieOptions(production), maxAge: 0 });
  return response;
}

export async function DELETE(request: Request) {
  if (!sameProcurementOrigin(request)) return NextResponse.json({ detail: "Invalid origin" }, { status: 403, headers });
  const response = NextResponse.json({ ok: true }, { headers });
  for (const name of [procurementCookieName(production), legacyProcurementCookieName(production)]) {
    response.cookies.set(name, "", { ...procurementCookieOptions(production), maxAge: 0 });
  }
  return response;
}
