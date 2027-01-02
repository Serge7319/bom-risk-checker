import { NextResponse } from "next/server";
import { previewBearer, previewCookieName, previewCookieOptions, samePreviewOrigin } from "@/lib/procurementSsrSession";
import { workspaceRead } from "@/lib/workspaceReadProxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
const production = process.env.NODE_ENV === "production";
const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  if (!samePreviewOrigin(request)) return NextResponse.json({ detail: "Invalid origin" }, { status: 403, headers });
  const authorization = request.headers.get("authorization") || "";
  const token = previewBearer(authorization.startsWith("Bearer ") ? authorization.slice(7) : "");
  if (!token) return NextResponse.json({ detail: "Invalid session" }, { status: 401, headers });
  // Check the existing API session, MFA and account controls before issuing
  // the cookie. The actual workspace read independently checks them again.
  const verified = await workspaceRead(request, "/auth/me");
  if (!verified.ok) return NextResponse.json({ detail: "Session could not be verified" }, { status: verified.status, headers });
  const identity = await verified.json().catch(() => null);
  if (!identity?.ok || !identity?.user_id) return NextResponse.json({ detail: "Invalid session" }, { status: 401, headers });
  const response = NextResponse.json({ ok: true }, { headers });
  response.cookies.set(previewCookieName(production), token, previewCookieOptions(production));
  return response;
}

export async function DELETE(request: Request) {
  if (!samePreviewOrigin(request)) return NextResponse.json({ detail: "Invalid origin" }, { status: 403, headers });
  const response = NextResponse.json({ ok: true }, { headers });
  response.cookies.set(previewCookieName(production), "", { ...previewCookieOptions(production), maxAge: 0 });
  return response;
}
