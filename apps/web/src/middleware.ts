import { NextRequest, NextResponse } from "next/server";

/**
 * Legacy marketing links used `/?public=stress` (authenticated home + query).
 * Prefer `/public-bom-audit` directly; this redirect keeps old embeds working
 * before the signed-in workspace home gate.
 */
function routeRequest(request: NextRequest) {
  const { pathname, searchParams } = request.nextUrl;
  if (pathname !== "/") return NextResponse.next();

  // OTP / signup confirmation must reach /login before the authenticated home gate.
  const confirmMarker = (searchParams.get("cadivor_signup_confirm") || "")
    .trim()
    .toLowerCase();
  const hasTokenHash = Boolean((searchParams.get("token_hash") || "").trim());
  if (confirmMarker === "1" || confirmMarker === "true" || hasTokenHash) {
    const login = request.nextUrl.clone();
    login.pathname = "/login";
    return NextResponse.redirect(login);
  }

  // Marketing CTAs historically use `/?auth=signup|login`. Resolve those
  // intents before the authenticated home page redirects unsigned visitors,
  // preserving UTM values for attribution at account creation.
  const authIntent = (searchParams.get("auth") || "").trim().toLowerCase();
  if (authIntent === "signup" || authIntent === "login") {
    const target = request.nextUrl.clone();
    target.pathname = authIntent === "signup" ? "/signup" : "/login";
    target.searchParams.delete("auth");
    return NextResponse.redirect(target);
  }

  if ((searchParams.get("public") || "").trim().toLowerCase() !== "stress") {
    return NextResponse.next();
  }

  const target = request.nextUrl.clone();
  target.pathname = "/public-bom-audit";
  target.searchParams.delete("public");
  return NextResponse.redirect(target);
}

function secureResponse(response: NextResponse, publicAudit: boolean) {
  response.headers.set("X-Content-Type-Options", "nosniff");
  response.headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
  response.headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  if (!publicAudit) response.headers.set("X-Frame-Options", "DENY");
  response.headers.set(
    "Content-Security-Policy",
    publicAudit
      ? "frame-ancestors 'self' https://cadivor.com https://www.cadivor.com https://*.cadivor.pages.dev"
      : "frame-ancestors 'none'",
  );
  return response;
}

export function middleware(request: NextRequest) {
  const pathname = request.nextUrl.pathname.replace(/\/$/, "") || "/";
  const publicAudit = pathname === "/public-bom-audit" || pathname === "/free-audit";
  const destination = request.headers.get("sec-fetch-dest");
  if (!publicAudit && (destination === "iframe" || destination === "frame")) {
    // A workspace, login, or report must never replace the marketing audit.
    const audit = new URL("/public-bom-audit", request.url);
    audit.searchParams.set("embed", "true");
    audit.searchParams.set("source", "free-audit-page");
    return secureResponse(NextResponse.redirect(audit), false);
  }
  return secureResponse(routeRequest(request), publicAudit);
}

export const config = {
  matcher: ["/((?!api/|_next/|favicon.ico).*)"],
};
