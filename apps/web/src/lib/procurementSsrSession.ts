// The preview cookie is host-only, inaccessible to JavaScript, and never
// sufficient for access on its own. Every preview read revalidates it upstream.
export const previewCookieName = (production: boolean) =>
  production ? "__Host-cadivor-procurement-preview" : "cadivor-procurement-preview";

export function previewBearer(value: string | null | undefined): string | null {
  if (!value || value.length > 3500 || !/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(value)) return null;
  return value;
}

export function samePreviewOrigin(request: Request): boolean {
  const origin = request.headers.get("origin");
  try {
    if (!origin) return false;
    const source = new URL(origin);
    const host = request.headers.get("host") || new URL(request.url).host;
    const secure = process.env.NODE_ENV === "production";
    return source.host === host && (source.protocol === "https:" || (!secure && source.protocol === "http:")) &&
      (!request.headers.get("sec-fetch-site") || request.headers.get("sec-fetch-site") === "same-origin");
  } catch { return false; }
}

export function previewCookieOptions(production: boolean) {
  return { httpOnly: true, secure: production, sameSite: "strict" as const, path: "/" };
}
