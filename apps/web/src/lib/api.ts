import { loadSupabaseBrowserClient } from "@/lib/supabaseLoader";
import { userFacingError } from "@/lib/display";
import { cachedRequest, invalidateWorkspaceQueries } from "@/lib/queryCache";
import type { AdminHistory, HistoryBom } from "@/lib/adminIntelligence";
import { takeHomeBootstrap, takeHomeSummaryBootstrap } from "@/lib/homeBootstrap";
import { takeReportBootstrap } from "@/lib/reportBootstrap";
import { takeProcurementSummaryBootstrap } from "@/lib/procurementBootstrap";

/** The deployed web service must set its matching API endpoint explicitly. */
const API_BASE = (process.env.NEXT_PUBLIC_API_BASE || "").trim().replace(/\/$/, "");

/** Local API hosts are blocked in production builds; allow only for explicit local/dev use. */
function allowLocalApiBase(): boolean {
  if (process.env.NODE_ENV === "development") return true;
  return (process.env.NEXT_PUBLIC_ALLOW_LOCAL_API || "").trim() === "1";
}

function assertApiBaseConfigured(): void {
  if (!API_BASE) {
    throw new Error("Cadivor could not connect. Refresh the page or contact support.");
  }
  const isLocal = /localhost|127\.0\.0\.1/i.test(API_BASE);
  if (isLocal && !allowLocalApiBase()) {
    throw new Error("Cadivor could not connect. Refresh the page or contact support.");
  }
}

export type Session = {
  access_token: string;
  /** Used once to seed Supabase JS; never copied to Cadivor's session record. */
  refresh_token?: string;
  email: string;
  workspace: string;
  workspace_id?: string;
  user_id?: string;
  plan: string;
  mode: string;
  platform_role?: string;
  trial_started_at?: string;
  trial_ends_at?: string;
  trial_status?: string;
  trial_days_remaining?: number;
};

export type PendingMfaSession = {
  mfa_required: true;
  access_token: string;
  refresh_token?: string;
  email: string;
  user_id: string;
  mode: string;
  mfa_factors: Array<{
    id: string;
    factor_type: string;
    status: string;
    friendly_name: string;
  }>;
};

export type AnalyzeSummary = {
  analysis_id: string;
  total_parts: number;
  health_score: number | null;
  health_status: string;
  assessment_coverage?: number | null;
  needs_verification_count?: number;
  high_risk_count: number;
  medium_risk_count: number;
  low_risk_count: number;
  mode: string;
  project_id?: string;
  project_name?: string;
  bom_id?: string;
  bom_name?: string;
  revision?: string;
  persisted?: boolean;
  has_hierarchy?: boolean;
  top_rolled_risk?: string;
  derived_from_analysis_id?: string;
  applied_decision_ids?: string[];
  used_decision_ids?: string[];
};

export type Report = AnalyzeSummary & {
  id: string;
  filename: string;
  created_at: string;
  summary_message?: string;
  parts: Array<Record<string, unknown>>;
  dashboard_preview?: boolean;
  bento_summary?: {
    version: number;
    lifecycle: { active: number; nrnd: number; obsolete: number; unknown: number };
    compliance: Record<string, { pass_count: number; warning: number; unknown: number }>;
    cost: { total: number; priced: number; currency: string; complete: boolean };
    stock: { longest: number | null; zeroStock: number; singleSource: number };
    stock_bars: number[];
    top_risk_parts: Array<Record<string, unknown>>;
    row_count: number;
  };
  cost_decisions?: Array<{
    id: string;
    analysis_id: string;
    created_at: string;
    title?: string;
    reviewer?: string;
    rationale?: string;
    status?: string;
    part_number?: string;
    current_supplier?: string;
    recommended_supplier?: string;
    currency?: string;
    estimated_net_savings?: number;
  }>;
  supply_scenarios?: Array<{
    id: string;
    analysis_id: string;
    created_at: string;
    title?: string;
    parameters?: Record<string, unknown>;
    summary?: Record<string, unknown>;
  }>;
  supplier_pipeline?: {
    stage_ms: Record<string, number>;
    primary_bom?: { rows: number; unique_identities: number; duplicate_rows: number };
    deferred_requests?: number;
    provider_quota_resets?: Record<string, {
      reset_at: string;
      observed_at: string;
      window: string;
      source: string;
    }>;
    providers: Record<string, Record<string, {
      http_requests?: number;
      cache_hit?: number;
      cache_miss?: number;
      rate_limited?: number;
      locally_deferred?: number;
      transport_errors?: number;
      responses?: number;
      lookup_started?: number;
      lookup_available?: number;
      lookup_part_not_found?: number;
      lookup_not_configured?: number;
      lookup_provider_error?: number;
      lookup_timeout?: number;
      lookup_rate_limited?: number;
      lookup_skipped_by_policy?: number;
      lookup_local_cooldown?: number;
      lookup_local_queue?: number;
      deferred_queue_timeout?: number;
      deferred_shared_wait?: number;
      deferred_cooldown?: number;
      deferred_daily_budget?: number;
      deferred_provider_quota?: number;
      http_status?: Record<string, number>;
    }>>;
  };
  supplier_runtime?: {
    digikey?: {
      retry_at?: string | null;
      cooldown_until?: string | null;
      reset_at?: string | null;
      observed_at?: string | null;
      window?: string | null;
      source?: string | null;
    };
  };
  primary_recovery?: {
    status: "queued" | "waiting" | "complete" | "unavailable";
    pending_identities?: number;
    retry_at?: string;
    report_id?: string;
    source_report_id?: string;
  };
  alternate_discovery?: {
    status: "pending" | "running" | "waiting" | "complete" | "partial" | "unavailable";
    total: number;
    processed: number;
    retry_at?: string;
  };
  evidence_summary?: {
    live_count?: number;
    synthetic_count?: number;
    missing_count?: number;
    unverified_count?: number;
    live_lookups_enabled?: boolean;
  };
  hierarchy?: {
    has_hierarchy?: boolean;
    assemblies?: Array<Record<string, unknown>>;
    top_level?: Record<string, unknown>;
    priority_contributors?: Array<Record<string, unknown>>;
  } | null;
};

export class ApiError extends Error {
  status: number;
  payload: Record<string, unknown>;

  constructor(message: string, status: number, payload: Record<string, unknown>) {
    super(userFacingError(message, "The request could not be completed."));
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

export type OneTimeReportOrder = {
  id: string;
  status: string;
  created_at?: string | null;
  paid_at?: string | null;
  analysis_id?: string | null;
  tier?: "standard" | "large";
  failed?: boolean;
};

export type OneTimeReportStatus = {
  ok: boolean;
  enabled: boolean;
  price?: { amount: number; currency: string };
  available_credit: boolean;
  analysis_in_progress: boolean;
  checkout?: { state: string; url?: string } | null;
  orders: OneTimeReportOrder[];
  max_components: number;
  large_enabled?: boolean;
  large_price?: { amount: number; currency: string };
  upgrade_available?: boolean;
  pricing_ready?: boolean;
};

export const SESSION_KEY = "cadivor_next_session";
export const LEGACY_SESSION_KEY = "cadivor_next_sandbox_session";
let refreshInFlight: Promise<string | null> | null = null;

function sessionMatchesSupabaseUser(
  appSession: Session | null,
  authUser: { id: string; email?: string | null } | null | undefined,
): boolean {
  if (!appSession || !authUser) return false;
  if (appSession.user_id) return appSession.user_id === authUser.id;
  return Boolean(
    appSession.email &&
      authUser.email &&
      appSession.email.trim().toLowerCase() === authUser.email.trim().toLowerCase(),
  );
}

function tokenBelongsToSession(token: string, session: Session): boolean {
  try {
    const segment = token.split(".")[1];
    if (!segment) return true;
    const base64 = segment.replace(/-/g, "+").replace(/_/g, "/");
    const payload = JSON.parse(atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="))) as {
      sub?: string;
    };
    return !session.user_id || !payload.sub || session.user_id === payload.sub;
  } catch {
    return true;
  }
}

function persistAccessToken(accessToken: string) {
  const current = getSession();
  if (!current || typeof window === "undefined") return;
  const canonicalSession = window.localStorage.getItem(SESSION_KEY);
  if (current.access_token === accessToken && canonicalSession) return;
  window.localStorage.setItem(
    SESSION_KEY,
    JSON.stringify({ ...current, access_token: accessToken }),
  );
  window.dispatchEvent(new Event("cadivor-session-updated"));
}

async function refreshSupabaseAccessToken(): Promise<string | null> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const client = await loadSupabaseBrowserClient();
        const appSession = getSession();
        if (!client || !appSession) return null;

        const { data: current, error: currentError } = await client.auth.getSession();
        if (
          currentError ||
          !current.session ||
          !sessionMatchesSupabaseUser(appSession, current.session.user)
        ) {
          return null;
        }

        const { data, error } = await client.auth.refreshSession();
        if (
          error ||
          !data.session ||
          !sessionMatchesSupabaseUser(appSession, data.session.user)
        ) {
          return null;
        }

        persistAccessToken(data.session.access_token);
        return data.session.access_token;
      } catch {
        return null;
      }
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

export async function refreshCadivorSession(): Promise<string | null> {
  return refreshSupabaseAccessToken();
}

async function currentSupabaseAccessToken(fallback: string): Promise<string> {
  try {
    const client = await loadSupabaseBrowserClient();
    const appSession = getSession();
    if (!client || !appSession) return fallback;
    if (!tokenBelongsToSession(fallback, appSession)) {
      throw new ApiError(
        "Your Cadivor account changed in another tab. Refresh this page before continuing.",
        409,
        { code: "session_account_mismatch" },
      );
    }

    const { data, error } = await client.auth.getSession();
    const authSession = data.session;
    if (error || !authSession || !sessionMatchesSupabaseUser(appSession, authSession.user)) {
      return fallback;
    }

    const expiresSoon =
      authSession.expires_at != null &&
      authSession.expires_at <= Math.floor(Date.now() / 1000) + 45;
    if (expiresSoon) {
      return (await refreshSupabaseAccessToken()) || fallback;
    }

    persistAccessToken(authSession.access_token);
    return authSession.access_token;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    return fallback;
  }
}

function redirectToLoginAfterAuthFailure() {
  if (typeof window === "undefined") return;
  clearSession();
  if (!window.location.pathname.startsWith("/login")) {
    window.location.assign("/login?reason=session-refresh");
  }
}

const workspaceQueryPaths = ["/tools/procurement", "/tools/procurement/workspace", "/workspace/home", "/reports", "/projects", "/tools/monitoring", "/api/portfolio/summary", "/api/portfolio/details", "/report-directory"];
async function apiJson<T>(path: string, init: RequestInit & { token?: string } = {}): Promise<T> {
  const method = (init.method || "GET").toUpperCase();
  const cacheable = Boolean(init.token && method === "GET" &&
    workspaceQueryPaths.some(p => path === p || path.startsWith(p + "?")));
  if (cacheable && init.token) return cachedRequest(init.token, path, () => apiJsonNetwork<T>(path, init));
  const result = await apiJsonNetwork<T>(path, init);
  if (method !== "GET" && init.token && path !== "/tools/supply-risk") invalidateWorkspaceQueries();
  return result;
}

async function apiJsonNetwork<T>(
  path: string,
  init: RequestInit & { token?: string } = {},
): Promise<T> {
  assertApiBaseConfigured();
  let timingStart: number | null = null;
  if (typeof window !== "undefined" && path.split("?")[0] === "/tools/procurement/workspace") {
    try {
      const choice = new URLSearchParams(window.location.search).get("releaseTiming");
      if (choice === "1" || (choice !== "0" && window.sessionStorage.getItem("cadivor-release-timing") === "1")) {
        timingStart = performance.now();
      }
    } catch { /* Diagnostics must never prevent a request. */ }
  }
  const { token: initialToken, ...requestInit } = init;
  const send = (token?: string) => {
    const headers = new Headers(requestInit.headers || {});
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (
      requestInit.body &&
      !(requestInit.body instanceof FormData) &&
      !headers.has("Content-Type")
    ) {
      headers.set("Content-Type", "application/json");
    }
    return fetch(`${API_BASE}${path}`, { ...requestInit, headers });
  };

  // The bootstrap token belongs to the current Cadivor session and was
  // checked for expiry before dispatch. The API still verifies it. Avoid
  // loading the Auth SDK before consuming this already-running request.
  const bootstrap = initialToken && getSession()?.access_token === initialToken
    ? (path === "/report-directory" || /^\/reports\/[A-Za-z0-9_-]{1,256}\/summary$/.test(path)) ? takeReportBootstrap(initialToken, path)
      : path === "/workspace/home?view=dashboard" ? takeHomeBootstrap(initialToken)
      : path === "/workspace/home?view=summary" ? takeHomeSummaryBootstrap(initialToken)
      : path.startsWith("/tools/procurement/workspace?") && new URLSearchParams(path.split("?")[1]).get("view") === "summary"
        ? takeProcurementSummaryBootstrap(initialToken, new URLSearchParams(path.split("?")[1]).get("analysis_id") || "") : null
    : null;
  const earlyResponse = bootstrap ? await bootstrap : null;
  const token = earlyResponse ? initialToken : initialToken
    ? await currentSupabaseAccessToken(initialToken) : undefined;
  let res = earlyResponse || await send(token);
  if (!res.ok) {
    if (res.status === 401 && initialToken) {
      const refreshedToken = await refreshSupabaseAccessToken();
      if (refreshedToken && refreshedToken !== token) {
        res = await send(refreshedToken);
      }
      if (res.status === 401) {
        redirectToLoginAfterAuthFailure();
      }
    }
  }
  if (!res.ok) {
    const payload = (await res.json().catch(() => ({}))) as Record<string, unknown>;
    const detail = typeof payload.detail === "string" ? payload.detail : `Request failed (${res.status})`;
    throw new ApiError(detail, res.status, payload);
  }
  const headersAt = timingStart === null ? 0 : performance.now();
  let bodyMs = 0, parseMs = 0;
  let result: T;
  if (timingStart !== null) {
    const body = await res.text();
    const bodyAt = performance.now();
    result = JSON.parse(body) as T;
    bodyMs = Math.round(bodyAt - headersAt);
    parseMs = Math.round(performance.now() - bodyAt);
  } else {
    result = await res.json() as T;
  }
  if (timingStart !== null) {
    console.info("[cadivor-procurement-timing]", JSON.stringify({
      fetchAndParseMs: Math.round(performance.now() - timingStart),
      headersMs: Math.round(headersAt - timingStart), bodyMs, parseMs,
      serverTiming: res.headers.get("Server-Timing") || "",
    }));
  }
  if (path === "/workspace/home?view=dashboard" && typeof performance !== "undefined") {
    performance.mark("cadivor:home-data-parsed");
  }
  return result;
}

export function getSession(): Session | null {
  if (typeof window === "undefined") return null;
  try {
    const raw =
      window.localStorage.getItem(SESSION_KEY) ||
      window.localStorage.getItem(LEGACY_SESSION_KEY);
    return raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    return null;
  }
}

export async function setSession(session: Session): Promise<void> {
  // A new login must not inherit a preview credential from a previous account.
  await fetch("/api/procurement-ssr-session", { method: "DELETE", credentials: "same-origin", signal: AbortSignal.timeout(1500) }).catch(() => undefined);
  let storedSession = session;
  const client = await loadSupabaseBrowserClient();
  if (client && !session.refresh_token) {
    throw new Error("Sign-in did not return a refresh session. Please try again or contact support.");
  }
  if (client) {
    const { data, error } = await client.auth.setSession({
      access_token: session.access_token,
      refresh_token: session.refresh_token as string,
    });
    if (error || !data.session) {
      void client.auth.signOut({ scope: "local" }).catch(() => undefined);
      throw new Error("Sign-in succeeded, but Cadivor could not keep the session active. Please sign in again.");
    }
    storedSession = { ...session, access_token: data.session.access_token };
  }
  const safeSession = { ...storedSession };
  delete safeSession.refresh_token;
  window.localStorage.setItem(SESSION_KEY, JSON.stringify(safeSession));
  window.localStorage.removeItem(LEGACY_SESSION_KEY);
  window.dispatchEvent(new Event("cadivor-session-updated"));
}

/** Seed Supabase Auth during MFA without creating a Cadivor app session yet. */
export async function stageSupabaseSession(
  session: Pick<PendingMfaSession, "access_token" | "refresh_token">,
): Promise<void> {
  const client = await loadSupabaseBrowserClient();
  if (!client || !session.refresh_token) {
    throw new Error("Multi-factor sign-in could not start. Please try again or contact support.");
  }
  const { data, error } = await client.auth.setSession({
    access_token: session.access_token,
    refresh_token: session.refresh_token,
  });
  if (error || !data.session) {
    void client.auth.signOut({ scope: "local" }).catch(() => undefined);
    throw new Error("Multi-factor sign-in could not start. Please try again or contact support.");
  }
}

export function clearSession() {
  // Remove the optional SSR preview credential on sign-out, including navigation away.
  void fetch("/api/procurement-ssr-session", { method: "DELETE", credentials: "same-origin", keepalive: true }).catch(() => undefined);
  window.localStorage.removeItem(SESSION_KEY);
  window.localStorage.removeItem(LEGACY_SESSION_KEY);
  void loadSupabaseBrowserClient().then(client => {
    // Do not sign out a new session established while the SDK was loading.
    if (client && !getSession()) return client.auth.signOut({ scope: "local" });
  }).catch(() => undefined);
}

export async function login(
  email: string,
  password: string,
  inviteToken?: string,
): Promise<Session | PendingMfaSession> {
  return apiJson<Session | PendingMfaSession>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password, invite_token: inviteToken }),
  });
}

export async function completeMfaLogin(
  accessToken: string,
  inviteToken?: string,
): Promise<Session | PendingMfaSession> {
  return apiJson<Session | PendingMfaSession>("/auth/login/complete", {
    method: "POST",
    token: accessToken,
    body: JSON.stringify({ invite_token: inviteToken }),
  });
}

export async function downloadReportCsv(analysisId: string, initialToken: string): Promise<void> {
  assertApiBaseConfigured();
  const send = (token: string) =>
    fetch(`${API_BASE}/reports/${encodeURIComponent(analysisId)}/export.csv`, {
      headers: { Authorization: `Bearer ${token}` },
    });

  let token = await currentSupabaseAccessToken(initialToken);
  let response = await send(token);
  if (response.status === 401) {
    const refreshedToken = await refreshSupabaseAccessToken();
    if (refreshedToken && refreshedToken !== token) {
      token = refreshedToken;
      response = await send(token);
    }
    if (response.status === 401) redirectToLoginAfterAuthFailure();
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(userFacingError(detail.detail, `Request failed (${response.status})`));
  }

  const blob = await response.blob();
  const objectUrl = window.URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = "cadivor-report.csv";
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => window.URL.revokeObjectURL(objectUrl), 1000);
}

export async function fetchAuthConfig() {
  return apiJson<{
    signup_enabled: boolean;
    trial_length_days: number;
    invitations_enabled?: boolean;
  }>("/auth/config");
}

export async function lookupInvitation(token: string) {
  return apiJson<{
    email: string;
    workspace_name: string;
    role: string;
    expires_at?: string;
    invited_by_name?: string;
  }>(`/invitations/lookup?token=${encodeURIComponent(token)}`);
}

export async function registerFromInvitation(body: {
  token: string;
  email: string;
  password: string;
  accepted_terms: boolean;
  terms_version?: string;
  privacy_version?: string;
}) {
  return apiJson<{
    ok: boolean;
    email: string;
    user_id?: string;
    message?: string;
    accepted?: Array<Record<string, unknown>>;
  }>("/invitations/register", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function signup(
  email: string,
  password: string,
  workspaceName: string,
  captchaToken?: string,
  acceptedTerms = false,
  versions?: { terms_version?: string; privacy_version?: string },
  marketingAttribution?: Record<string, string>,
) {
  return apiJson<{ accepted: boolean; message: string }>("/auth/signup", {
    method: "POST",
    body: JSON.stringify({
      email,
      password,
      workspace_name: workspaceName,
      captcha_token: captchaToken,
      accepted_terms: acceptedTerms,
      terms_version: versions?.terms_version,
      privacy_version: versions?.privacy_version,
      marketing_attribution: marketingAttribution,
    }),
  });
}

export async function logout(token: string): Promise<void> {
  await apiJson("/auth/logout", { method: "POST", token });
}

export async function fetchMe(token: string) {
  return apiJson<{
    ok: boolean;
    email: string;
    user_id: string;
    workspace: string;
    workspace_id: string;
    plan: string;
    mode: string;
    platform_role?: string;
    client_workspace_id_trusted: boolean;
    trial_started_at?: string;
    trial_ends_at?: string;
    trial_status?: string;
    trial_days_remaining?: number;
  }>("/auth/me", { token });
}

export type BomIntakeSeverity = "error" | "warning" | "info";

export type BomIntakeIssue = {
  code: string;
  severity: BomIntakeSeverity;
  message: string;
  field?: string | null;
};

/** A column role the user can assign. `requirement` drives the UI wording. */
export type BomIntakeField = {
  id: string;
  label: string;
  requirement: "required" | "recommended" | "supplier_specific" | "optional";
  help: string;
};

export type BomIntakeColumn = {
  index: number;
  source: string;
  suggested_field: string | null;
  assigned_field: string;
  /** recognized | confirm | choose | not-used | supplier-export | user */
  confidence: string;
  candidates: string[];
  note: string;
  sample: string[];
};

export type BomIntakeRow = {
  row_number: number;
  status: "ok" | "warning" | "error" | "excluded";
  /** Values exactly as uploaded, keyed by column role. */
  raw: Record<string, string>;
  /** Values that will be used for analysis. */
  normalized: Record<string, string | number | null>;
  source: Record<string, string>;
  corrections?: Record<string, { original: string; corrected: string }>;
  issues: BomIntakeIssue[];
};

/** The user's explicit intake choices. Nothing here is ever inferred. */
export type BomIntakeOptions = {
  /** Zero-based column index -> role id, or "ignore". null = use detected mapping. */
  columnMapping: Record<string, string> | null;
  /** Spreadsheet row number -> corrected values by role id. */
  rowCorrections: Record<string, Record<string, string>>;
  supplierSpecific: boolean;
  defaultSupplier: string;
  excludeInvalidRows: boolean;
};

export const DEFAULT_BOM_INTAKE_OPTIONS: BomIntakeOptions = {
  columnMapping: null,
  rowCorrections: {},
  supplierSpecific: false,
  defaultSupplier: "",
  excludeInvalidRows: false,
};

export type BomValidationPreview = {
  ok: boolean;
  can_analyze: boolean;
  filename: string;
  detected_columns: Array<{ source: string; normalized: string }>;
  required_columns: string[];
  missing_required: string[];
  row_count: number;
  unique_part_count: number;
  parsed_row_count?: number;
  errors: string[];
  warnings: string[];
  has_hierarchy_columns?: boolean;
  workspace_id?: string;
  // Intake review (absent on drafts saved before the intake review existed).
  format?: string;
  sheet?: string;
  header_row?: number;
  supplier_profile?: { id: string; label: string; evidence: string[] };
  fields?: BomIntakeField[];
  columns?: BomIntakeColumn[];
  applied_mapping?: Record<string, string>;
  mapping_source?: "auto" | "user";
  rows?: BomIntakeRow[];
  rows_total?: number;
  rows_shown?: number;
  rows_truncated?: boolean;
  issues?: BomIntakeIssue[];
  counts?: Record<string, number>;
  supplier_specific?: boolean;
  default_supplier?: string;
  exclude_invalid_rows?: boolean;
  corrections_applied?: number;
  blank_rows_skipped?: number;
  total_quantity?: number;
};

export type BomAnalyzeProgress = {
  job_id: string;
  status: "running" | "succeeded" | "failed";
  stage: "normalizing" | "suppliers" | "finalizing" | "complete" | string;
  processed: number;
  total: number;
  percent: number;
  active_count?: number;
  status_message: string;
  eta_seconds?: number | null;
  report_url?: string | null;
  result?: AnalyzeSummary;
  error_payload?: Record<string, unknown> | null;
  error_status?: number | null;
};

export async function getBomAnalyzeJob(
  token: string,
  jobId: string,
): Promise<BomAnalyzeProgress> {
  return apiJson("/boms/jobs/" + encodeURIComponent(jobId), { token, cache: "no-store" });
}

/** Send only the choices the user actually made. */
function appendIntakeOptions(body: FormData, options?: BomIntakeOptions) {
  if (!options) return;
  if (options.columnMapping) {
    body.append("column_mapping", JSON.stringify(options.columnMapping));
  }
  if (Object.keys(options.rowCorrections).length) {
    body.append("row_corrections", JSON.stringify(options.rowCorrections));
  }
  if (options.supplierSpecific) {
    body.append("supplier_specific", "true");
    if (options.defaultSupplier.trim()) {
      body.append("default_supplier", options.defaultSupplier.trim());
    }
  }
  if (options.excludeInvalidRows) body.append("exclude_invalid_rows", "true");
}

export async function validateBom(
  file: File,
  token: string,
  options?: BomIntakeOptions,
): Promise<BomValidationPreview> {
  const body = new FormData();
  body.append("file", file);
  appendIntakeOptions(body, options);
  return apiJson("/boms/validate", { method: "POST", token, body });
}

export async function checkBomRevision(
  token: string,
  projectName: string,
  bomName: string,
  revision: string,
): Promise<{ available: boolean; suggested_revision: string; detail?: string }> {
  return apiJson("/boms/revision-preflight", {
    method: "POST",
    token,
    body: JSON.stringify({ project_name: projectName, bom_name: bomName, revision }),
  });
}

export async function analyzeBom(
  file: File,
  token: string,
  meta?: {
    projectName?: string;
    bomName?: string;
    revision?: string;
    sourceAnalysisId?: string;
    forceSupplierRefresh?: boolean;
    appliedDecisionIds?: string[];
    usedDecisionIds?: string[];
    intake?: BomIntakeOptions;
  },
  jobId?: string,
  onProgress?: (progress: BomAnalyzeProgress) => void,
): Promise<AnalyzeSummary> {
  const body = new FormData();
  body.append("file", file);
  if (meta?.projectName) body.append("project_name", meta.projectName);
  if (meta?.bomName) body.append("bom_name", meta.bomName);
  if (meta?.revision) body.append("revision", meta.revision);
  if (meta?.sourceAnalysisId) body.append("source_analysis_id", meta.sourceAnalysisId);
  if (meta?.forceSupplierRefresh) body.append("force_supplier_refresh", "true");
  if (meta?.appliedDecisionIds?.length) {
    body.append("applied_decision_ids", JSON.stringify(meta.appliedDecisionIds));
  }
  if (meta?.usedDecisionIds?.length) {
    body.append("used_decision_ids", JSON.stringify(meta.usedDecisionIds));
  }
  appendIntakeOptions(body, meta?.intake);

  const accepted = await apiJson<AnalyzeSummary | { job_id: string; status: string }>(
    "/boms/analyze",
    {
      method: "POST",
      token,
      body,
      headers: jobId ? { "X-Cadivor-Analysis-Job-ID": jobId } : undefined,
    },
  );
  if (!jobId || !("job_id" in accepted)) {
    const summary = accepted as AnalyzeSummary;
    if (jobId && onProgress) {
      onProgress({
        job_id: jobId,
        status: "succeeded",
        stage: "complete",
        processed: summary.total_parts,
        total: summary.total_parts,
        percent: 100,
        status_message: "Analysis complete. Opening your saved report.",
        eta_seconds: 0,
        report_url: "/reports/" + encodeURIComponent(summary.analysis_id),
        result: summary,
      });
    }
    return summary;
  }
  if (accepted.job_id !== jobId) {
    throw new Error("Cadivor returned a different BOM analysis job.");
  }

  let consecutivePollFailures = 0;
  while (true) {
    let progress: BomAnalyzeProgress;
    try {
      progress = await getBomAnalyzeJob(token, jobId);
      consecutivePollFailures = 0;
    } catch (error) {
      consecutivePollFailures += 1;
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        throw error;
      }
      if (consecutivePollFailures >= 20) {
        throw new Error(
          "Could not retrieve BOM analysis progress. Reopen BOM Analyzer or check Reports before retrying.",
        );
      }
      await new Promise((resolve) => window.setTimeout(resolve, 1_000));
      continue;
    }

    onProgress?.(progress);
    if (progress.status === "succeeded") {
      if (!progress.result) {
        throw new Error(
          "Analysis finished, but its summary is unavailable. Open Reports to find the saved report.",
        );
      }
      return progress.result;
    }
    if (progress.status === "failed") {
      const rawPayload = progress.error_payload;
      const payload =
        rawPayload && typeof rawPayload === "object" && !Array.isArray(rawPayload)
          ? rawPayload
          : {};
      const message = String(
        payload.detail || progress.status_message || "BOM analysis could not be completed.",
      );
      const status =
        typeof progress.error_status === "number" ? progress.error_status : 500;
      throw new ApiError(message, status, payload);
    }

    await new Promise((resolve) => window.setTimeout(resolve, 1_000));
  }
}


export async function fetchWorkspaceHomeSummary(token: string) {
  return apiJson<{
    ok: boolean;
    metrics: Record<string, number>;
    recent_analyses: Array<Record<string, unknown>>;
  }>("/workspace/home?view=summary", { token });
}

export async function fetchWorkspaceHome(token: string) {
  return apiJson<{
    ok: boolean;
    gap?: string;
    metrics: Record<string, number>;
    projects: Array<Record<string, unknown>>;
    recent_analyses: Array<Record<string, unknown>>;
    priority_risks: Array<Record<string, unknown>>;
    priority_severity_counts?: Record<string, number>;
    next_actions: Array<Record<string, unknown>>;
  }>("/workspace/home?view=dashboard", { token });
}

export async function fetchWorkspacePriorityQueue(token: string, offset = 0) {
  const query = new URLSearchParams({ offset: String(Math.max(0, offset)) });
  return apiJson<{
    ok: boolean;
    items: Array<Record<string, unknown>>;
    reports_total: number;
    reports_loaded: number;
    reports_scanned: number;
    next_offset: number;
    has_more: boolean;
  }>(`/workspace/priority-queue?${query.toString()}`, { token });
}

export type DirectoryRun = {
  id: string; project_id: string; project_name: string; bom_id: string; bom_name: string;
  revision?: string | null; display_name?: string | null; filename?: string | null;
  created_at: string; updated_at?: string; revision_created_at?: string; health_score?: number | null; health_status?: string | null;
  high_risk_count?: number | null; medium_risk_count?: number | null; low_risk_count?: number | null;
  total_parts?: number | null; total_cost?: number | null; priced_lines: number;
  projected_lines: number; exportable: boolean; mpns?: string[] | null;
};

export async function fetchReportDirectory(token: string) {
  return apiJson<{ ok: boolean; runs: DirectoryRun[] }>("/report-directory", { token });
}

export async function renameReportDisplay(token: string, id: string, name: string) {
  return apiJson<{ ok: boolean; report: { id: string; display_name: string } }>(
    `/reports/${encodeURIComponent(id)}`, { method: "PATCH", token, body: JSON.stringify({ name }) },
  );
}

export async function listProjects(token: string) {
  return apiJson<{
    ok: boolean;
    projects: Array<Record<string, unknown>>;
  }>("/projects", { token });
}

export async function renameProject(token: string, projectId: string, name: string) {
  return apiJson<{ ok: boolean; project: Record<string, unknown> }>(
    `/projects/${encodeURIComponent(projectId)}`,
    { method: "PATCH", token, body: JSON.stringify({ name }) },
  );
}

export async function renameBom(
  token: string,
  bomId: string,
  name: string,
  projectId?: string,
) {
  return apiJson<{ ok: boolean; bom: Record<string, unknown> }>(
    `/boms/${encodeURIComponent(bomId)}`,
    {
      method: "PATCH",
      token,
      body: JSON.stringify({ name, ...(projectId ? { project_id: projectId } : {}) }),
    },
  );
}

export async function moveBom(token: string, bomId: string, projectId: string) {
  return apiJson<{ ok: boolean; bom: Record<string, unknown> }>(
    `/boms/${encodeURIComponent(bomId)}`,
    { method: "PATCH", token, body: JSON.stringify({ project_id: projectId }) },
  );
}

export async function deleteProject(token: string, id: string) {
  return apiJson<{ ok: boolean }>(`/projects/${encodeURIComponent(id)}`, { method: "DELETE", token });
}

export async function deleteBom(token: string, bomId: string) {
  return apiJson<{
    ok: boolean;
    deleted: string;
    deleted_analysis_count: number;
  }>(`/boms/${encodeURIComponent(bomId)}`, { method: "DELETE", token });
}

export async function deleteReport(token: string, analysisId: string) {
  return apiJson<{ ok: boolean; deleted: string }>(
    `/reports/${encodeURIComponent(analysisId)}`,
    { method: "DELETE", token },
  );
}

export async function fetchDiscoveryStatus(analysisId: string, token: string): Promise<NonNullable<Report["alternate_discovery"]> | Record<string, never>> {
  return apiJson(`/reports/${encodeURIComponent(analysisId)}/discovery-status`, { token });
}

export async function fetchReport(analysisId: string, token: string): Promise<Report> {
  return apiJson(`/reports/${encodeURIComponent(analysisId)}`, { token });
}

export async function fetchReportDashboard(analysisId: string, token: string): Promise<Report> {
  return apiJson(`/reports/${encodeURIComponent(analysisId)}/summary`, { token });
}

export type ReportExportFormat = "pdf" | "csv" | "xlsx" | "plm-csv";

export type GuidedReportTemplate = "executive" | "engineering" | "procurement" | "compliance" | "full";
export type GuidedReportScope = "single" | "compare" | "rollup";
export type GuidedReportFormat = "pdf" | "csv" | "xlsx";
export type GuidedReportFilters = {
  high_eol: boolean;
  medium_long_lead: boolean;
  low_active: boolean;
  needs_verification: boolean;
};
export type GuidedReportConfig = {
  template: GuidedReportTemplate;
  scope: GuidedReportScope;
  format: GuidedReportFormat;
  filters: GuidedReportFilters;
  columns: string[];
};
export type ReportPreset = {
  id: string;
  name: string;
  config: GuidedReportConfig;
  created_at?: string;
  updated_at?: string;
};
export type ReportRevisionSummary = {
  id: string;
  revision: string;
  created_at?: string;
  project_name?: string;
  bom_name?: string;
  health_score?: number | null;
  health_status?: string | null;
  total_parts?: number | null;
  has_hierarchy?: boolean;
};

export async function fetchReportRevisions(
  analysisId: string,
  token: string,
): Promise<ReportRevisionSummary[]> {
  const result = await apiJson<{ revisions: ReportRevisionSummary[] }>(
    `/reports/${encodeURIComponent(analysisId)}/revisions`,
    { token },
  );
  return result.revisions || [];
}

export async function listReportPresets(token: string): Promise<ReportPreset[]> {
  const result = await apiJson<{ presets: ReportPreset[] }>("/report-presets", { token });
  return result.presets || [];
}

export async function saveReportPreset(
  token: string,
  name: string,
  config: GuidedReportConfig,
): Promise<ReportPreset> {
  const result = await apiJson<{ preset: ReportPreset }>("/report-presets", {
    method: "POST",
    token,
    body: JSON.stringify({ name, config }),
  });
  return result.preset;
}

export async function deleteReportPreset(token: string, presetId: string): Promise<void> {
  await apiJson(`/report-presets/${encodeURIComponent(presetId)}`, {
    method: "DELETE",
    token,
  });
}

export async function downloadGuidedReport(
  analysisId: string,
  token: string,
  options: GuidedReportConfig & {
    source_analysis_id?: string;
    comparison_analysis_id?: string;
    report_title?: string;
  },
): Promise<void> {
  assertApiBaseConfigured();
  const path = `/reports/${encodeURIComponent(analysisId)}/build`;
  const send = (accessToken: string) => fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(options),
  });
  const activeToken = await currentSupabaseAccessToken(token);
  let response = await send(activeToken);
  if (response.status === 401) {
    const refreshedToken = await refreshSupabaseAccessToken();
    if (refreshedToken && refreshedToken !== activeToken) response = await send(refreshedToken);
    if (response.status === 401) redirectToLoginAfterAuthFailure();
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(userFacingError(detail.detail, `Report generation failed (${response.status})`));
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") || "";
  const requestedTitle = options.report_title?.trim() || `cadivor-${options.template}-report`;
  const fallbackStem = requestedTitle
    .replace(/[^A-Za-z0-9._-]+/g, "-")
    .replace(/[-_.]{2,}/g, "-")
    .replace(/^[-_.]+|[-_.]+$/g, "")
    .slice(0, 120)
    .toLowerCase();
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1]
    || `${fallbackStem || `cadivor-${options.template}-report`}.${options.format}`;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function downloadReportExport(
  analysisId: string,
  token: string,
  format: ReportExportFormat,
): Promise<void> {
  assertApiBaseConfigured();
  const path = `/reports/${encodeURIComponent(analysisId)}/export/${format}`;
  const send = (accessToken: string) =>
    fetch(`${API_BASE}${path}`, {
      headers: { Authorization: `Bearer ${accessToken}` },
    });

  const activeToken = await currentSupabaseAccessToken(token);
  let response = await send(activeToken);
  if (response.status === 401) {
    const refreshedToken = await refreshSupabaseAccessToken();
    if (refreshedToken && refreshedToken !== activeToken) {
      response = await send(refreshedToken);
    }
    if (response.status === 401) redirectToLoginAfterAuthFailure();
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(userFacingError(detail.detail, `Report download failed (${response.status})`));
  }

  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") || "";
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `cadivor-report.${format}`;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function downloadAuthenticatedCsv(path: string, token: string, fallbackName: string): Promise<void> {
  assertApiBaseConfigured();
  const send = (accessToken: string) => fetch(`${API_BASE}${path}`, {
    headers: { Authorization: `Bearer ${accessToken}` },
  });
  const activeToken = await currentSupabaseAccessToken(token);
  let response = await send(activeToken);
  if (response.status === 401) {
    const refreshedToken = await refreshSupabaseAccessToken();
    if (refreshedToken && refreshedToken !== activeToken) response = await send(refreshedToken);
    if (response.status === 401) redirectToLoginAfterAuthFailure();
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(userFacingError(detail.detail, `CSV download failed (${response.status})`));
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") || "";
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || fallbackName;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export type DecisionRecordExportTemplate = "medical-device" | "aerospace";

export async function downloadDecisionRecordExport(
  token: string,
  template: DecisionRecordExportTemplate,
  analysisId?: string,
  bomId?: string,
): Promise<void> {
  const params = new URLSearchParams();
  if (analysisId) params.set("analysis_id", analysisId);
  else if (bomId) params.set("bom_id", bomId);
  const queryString = params.toString();
  const query = queryString ? `?${queryString}` : "";
  await downloadAuthenticatedCsv(
    `/decision-records/export/${template}${query}`,
    token,
    `cadivor-${template}-decision-draft.csv`,
  );
}

export async function downloadWorkspaceActivityExport(token: string): Promise<void> {
  await downloadAuthenticatedCsv(
    "/workspace/activity/export.csv",
    token,
    "cadivor-workspace-activity.csv",
  );
}

export async function listProcurementAnalyses(token: string) {
  return apiJson<{ ok: boolean; reports: Array<Record<string, unknown>> }>("/reports?view=selector", { token });
}

export async function fetchSupplierRuntime(token: string) {
  return apiJson<NonNullable<Report["supplier_runtime"]>>("/tools/supplier-runtime", { token });
}

export async function listReports(token: string) {
  return apiJson<{
    ok: boolean;
    gap?: string;
    persistence?: string;
    reports: Array<Record<string, unknown>>;
  }>("/reports", { token });
}

export type DecisionRecord = {
  id: string;
  decision_id: string;
  analysis_id?: string | null;
  project_name?: string | null;
  bom_name?: string | null;
  revision?: string | null;
  part_a: string;
  part_b: string;
  decision_candidate_scope?: "primary" | "all_selected";
  carried_avl_backup?: boolean;
  source_analysis_id?: string;
  source_decision_id?: string;
  decision_candidate_mpns?: string[];
  manufacturer_a?: string | null;
  manufacturer_b?: string | null;
  decision: string;
  decision_label: string;
  reviewer: string;
  rationale: string;
  validation_checks?: string[];
  verification_evidence?: string;
  engineering_verification?: { checks?: string[]; evidence?: string; recorded_at?: string };
  follow_up_action?: string;
  follow_up_owner?: string;
  follow_up_due_date?: string | null;
  residual_risk?: string;
  verified_primary_evidence?: boolean;
  qualification_status: string;
  qualification_note: string;
  created_at: string;
  comparison_snapshot: Record<string, unknown>;
};

export type DecisionCandidate = {
  mpn: string;
  manufacturer?: string;
};

export function getDecisionCandidates(
  record: Partial<DecisionRecord> | null | undefined,
): DecisionCandidate[] {
  if (
    record?.part_a
    && record?.part_b
    && record.part_a.trim().toLowerCase() === record.part_b.trim().toLowerCase()
  ) return [];
  const snapshot = record?.comparison_snapshot && typeof record.comparison_snapshot === "object"
    ? record.comparison_snapshot
    : {};
  const manufacturers = snapshot.multi_candidate_manufacturers
    && typeof snapshot.multi_candidate_manufacturers === "object"
    ? snapshot.multi_candidate_manufacturers as Record<string, unknown>
    : {};
  const explicitlySelected = Array.isArray(record?.decision_candidate_mpns)
    ? record.decision_candidate_mpns
    : [];
  const listed = record?.decision_candidate_scope === "all_selected"
    ? (explicitlySelected.length ? explicitlySelected : Array.isArray(snapshot.multi_candidate_mpns) ? snapshot.multi_candidate_mpns : [])
    : [];
  const seen = new Set<string>();
  const mpns = listed
    .map((value) => String(value || "").trim())
    .filter((mpn) => {
      const key = mpn.toLowerCase();
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  if (!mpns.length && String(record?.part_b || "").trim()) {
    mpns.push(String(record?.part_b || "").trim());
  }
  return mpns.map((mpn) => ({
    mpn,
    manufacturer: String(manufacturers[mpn] || (
      mpn.toLowerCase() === String(record?.part_b || "").trim().toLowerCase()
        ? record?.manufacturer_b
        : ""
    ) || "").trim() || undefined,
  }));
}

export async function listDecisionRecords(token: string, analysisId?: string, includeAvlBackups = false) {
  const params = new URLSearchParams();
  if (analysisId) params.set("analysis_id", analysisId);
  if (analysisId && includeAvlBackups) params.set("include_avl_backups", "true");
  const query = params.size ? `?${params.toString()}` : "";
  return apiJson<{ ok: boolean; records: DecisionRecord[] }>(
    `/decision-records${query}`,
    { token },
  );
}

export async function fetchApprovedBuyingEvidence(token: string, analysisId: string, decisionIds: string[], purpose?: "supply-risk") {
  return apiJson<{ ok: boolean; evidence: Record<string, Record<string, Record<string, unknown>>> }>(
    "/tools/procurement/approved-alternate-evidence",
    { token, method: "POST", body: JSON.stringify({ analysis_id: analysisId, decision_ids: decisionIds, purpose }) },
  );
}

export async function createDecisionRecordShare(token: string, decisionRecordId: string) {
  return apiJson<{ ok: boolean; token: string; expires_at: string }>(
    "/decision-records/share",
    {
      method: "POST",
      token,
      body: JSON.stringify({ decision_record_id: decisionRecordId }),
    },
  );
}

export async function inviteDecisionApprover(
  token: string,
  decisionRecordId: string,
  email: string,
) {
  return apiJson<{ ok: boolean; sent: boolean; expires_at: string }>(
    "/decision-records/approvers",
    {
      method: "POST",
      token,
      body: JSON.stringify({ decision_record_id: decisionRecordId, email }),
    },
  );
}

export async function fetchDecisionApproval(token: string) {
  return apiJson<{
    ok: boolean;
    record: Partial<DecisionRecord>;
    status: string;
    response_rationale?: string | null;
    expires_at: string;
  }>(`/decision-approvals/${encodeURIComponent(token)}`, { cache: "no-store" });
}

export async function respondToDecisionApproval(
  token: string,
  decision: "approved" | "rejected",
  rationale: string,
) {
  return apiJson<{ ok: boolean; status: string }>(
    `/decision-approvals/${encodeURIComponent(token)}/respond`,
    {
      method: "POST",
      body: JSON.stringify({ decision, rationale }),
    },
  );
}

export async function fetchSharedDecisionRecord(shareToken: string) {
  return apiJson<{
    ok: boolean;
    record: Partial<DecisionRecord>;
    expires_at: string;
  }>(`/decision-records/share/${encodeURIComponent(shareToken)}`, {
    cache: "no-store",
  });
}

export async function recordDecision(
  token: string,
  payload: {
    analysis_id?: string | null;
    part_a: string;
    part_b: string;
    manufacturer_a?: string | null;
    manufacturer_b?: string | null;
    decision: string;
    reviewer: string;
    rationale: string;
    validation_checks?: string[];
    follow_up_action?: string;
    follow_up_owner?: string;
    follow_up_due_date?: string | null;
    residual_risk?: string;
    verified_primary_evidence?: boolean;
    decision_candidate_scope?: "primary" | "all_selected";
    verification_evidence?: string;
    qualification_workflow?: "component-qualification-v1";
    comparison_snapshot?: Record<string, unknown> | null;
  },
  datasheets?: { a?: File | null; b?: File | null },
) {
  const body = datasheets?.a || datasheets?.b ? new FormData() : null;
  if (body) {
    for (const [key, value] of Object.entries(payload)) {
      if (value === undefined || value === null) continue;
      body.append(
        key,
        typeof value === "object" ? JSON.stringify(value) : Array.isArray(value) ? JSON.stringify(value) : String(value),
      );
    }
    if (datasheets?.a) body.append("datasheet_a", datasheets.a);
    if (datasheets?.b) body.append("datasheet_b", datasheets.b);
  }
  return apiJson<{ ok: boolean; record: DecisionRecord }>("/decision-records", {
    method: "POST",
    token,
    body: body || JSON.stringify(payload),
  });
}

export async function fetchMonitoring(token: string, analysisId?: string) {
  const q = analysisId ? `?analysis_id=${encodeURIComponent(analysisId)}` : "";
  return apiJson<Record<string, unknown>>(`/tools/monitoring${q}`, { token });
}

export async function updateMonitoringPreferences(
  token: string,
  preferences: Record<string, boolean>,
) {
  return apiJson<{ ok: boolean; preferences: Record<string, unknown> }>(
    "/tools/monitoring/preferences",
    { method: "PUT", token, body: JSON.stringify(preferences) },
  );
}

export async function fetchMonitoringSlack(token: string) {
  return apiJson<{
    ok: boolean;
    integration: { enabled: boolean; configured: boolean; encryption_ready: boolean; can_manage: boolean };
  }>("/tools/monitoring/slack", { token });
}

export async function updateMonitoringSlack(
  token: string,
  body: { enabled: boolean; webhook_url?: string; clear?: boolean },
) {
  return apiJson<{
    ok: boolean;
    integration: { enabled: boolean; configured: boolean; encryption_ready: boolean; can_manage: boolean };
  }>("/tools/monitoring/slack", {
    method: "PUT",
    token,
    body: JSON.stringify(body),
  });
}

export type MonitoringRefreshProgress = {
  status: "running" | "succeeded" | "failed";
  processed: number;
  total: number;
  percent: number;
  status_message: string;
  rows?: Record<string, { part_number: string; status: string; supplier?: string; stock?: number; lifecycle_status?: string }>;
  result?: Record<string, unknown>;
};

export async function refreshLiveMonitoring(
  token: string,
  payload: { analysis_id: string; part_number?: string },
  onProgress?: (progress: MonitoringRefreshProgress) => void,
): Promise<Record<string, unknown>> {
  const accepted = await apiJson<{ job_id: string }>("/tools/monitoring/live-refresh-jobs", {
    method: "POST", token, body: JSON.stringify(payload),
  });
  if (!accepted.job_id) throw new Error("Supplier refresh could not be started.");
  let failures = 0;
  while (true) {
    let progress: MonitoringRefreshProgress;
    try {
      progress = await apiJson<MonitoringRefreshProgress>(
        "/tools/monitoring/live-refresh-jobs/" + encodeURIComponent(accepted.job_id),
        { token, cache: "no-store" },
      );
      failures = 0;
    } catch (error) {
      failures++;
      if ((error instanceof ApiError && [401, 403, 404].includes(error.status)) || failures >= 20) {
        throw new Error("Could not retrieve supplier refresh progress. Check Monitoring before retrying.");
      }
      await new Promise(resolve => window.setTimeout(resolve, 1000));
      continue;
    }
    onProgress?.(progress);
    if (progress.status === "succeeded") {
      if (!progress.result) throw new Error("Supplier refresh finished without a result.");
      return progress.result;
    }
    if (progress.status === "failed") throw new Error(progress.status_message || "Supplier refresh did not complete.");
    await new Promise(resolve => window.setTimeout(resolve, 1000));
  }
}

/**
 * Explicit monitoring refresh — the only client path that persists alerts.
 * Scope is always explicit: a selected analysis (optionally one part) or
 * `portfolio` (workspace-wide). Does not call live suppliers.
 */
export async function refreshMonitoring(
  token: string,
  scope:
    | { analysisId: string; partNumber?: string }
    | { portfolio: true },
) {
  const params = new URLSearchParams();
  if ("portfolio" in scope) {
    params.set("scope", "portfolio");
  } else {
    params.set("analysis_id", scope.analysisId);
    if (scope.partNumber) params.set("part_number", scope.partNumber);
  }
  return apiJson<Record<string, unknown>>(
    `/tools/monitoring/refresh?${params.toString()}`,
    { token, method: "POST" },
  );
}

/** Default client bound for one pairwise compare (progress + fail-closed). */
export const COMPARE_PARTS_TIMEOUT_MS = 60_000;

export async function compareParts(
  token: string,
  partA: string,
  partB: string,
  analysisId?: string,
  datasheets?: { a?: File | null; b?: File | null },
  options?: {
    signal?: AbortSignal;
    timeoutMs?: number;
    manufacturerA?: string | null;
    manufacturerB?: string | null;
  },
) {
  const manufacturerA = String(options?.manufacturerA || "").trim();
  const manufacturerB = String(options?.manufacturerB || "").trim();
  const body = datasheets?.a || datasheets?.b ? new FormData() : null;
  if (body) {
    body.append("part_a", partA);
    body.append("part_b", partB);
    body.append("analysis_id", analysisId || "");
    if (manufacturerA) body.append("manufacturer_a", manufacturerA);
    if (manufacturerB) body.append("manufacturer_b", manufacturerB);
    if (datasheets?.a) body.append("datasheet_a", datasheets.a);
    if (datasheets?.b) body.append("datasheet_b", datasheets.b);
  }
  const timeoutMs = options?.timeoutMs ?? COMPARE_PARTS_TIMEOUT_MS;
  const controller = new AbortController();
  const onAbort = () => controller.abort();
  if (options?.signal) {
    if (options.signal.aborted) controller.abort();
    else options.signal.addEventListener("abort", onAbort, { once: true });
  }
  const timer =
    timeoutMs > 0
      ? setTimeout(() => controller.abort(), timeoutMs)
      : null;
  try {
    return await apiJson<Record<string, unknown>>("/tools/compare-parts", {
      method: "POST",
      token,
      signal: controller.signal,
      body: body || JSON.stringify({
        part_a: partA,
        part_b: partB,
        analysis_id: analysisId || null,
        manufacturer_a: manufacturerA || null,
        manufacturer_b: manufacturerB || null,
      }),
    });
  } catch (err) {
    if (controller.signal.aborted) {
      throw new Error(
        `Comparison timed out after ${Math.round(timeoutMs / 1000)}s for ${partA} vs ${partB}. This is not a fit verdict and does not mean there are no candidates.`,
      );
    }
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
    if (options?.signal) options.signal.removeEventListener("abort", onAbort);
  }
}

export async function compareBomParts(
  token: string,
  payload: {
    analysis_id: string;
    part_a: string;
    manufacturer_a?: string;
    candidates: Array<{ mpn: string; manufacturer?: string; description?: string; category?: string }>;
  },
) {
  return apiJson<Record<string, unknown>>("/bom/parts/compare", {
    method: "POST",
    token,
    body: JSON.stringify(payload),
  });
}

export async function askDatasheet(
  token: string,
  file: File,
  question: string,
  identity?: { mpn?: string | null; manufacturer?: string | null },
) {
  const body = new FormData();
  body.append("file", file);
  body.append("question", question);
  const mpn = String(identity?.mpn || "").trim();
  const manufacturer = String(identity?.manufacturer || "").trim();
  if (mpn) body.append("mpn", mpn);
  if (manufacturer) body.append("manufacturer", manufacturer);
  return apiJson<Record<string, unknown>>("/tools/datasheet-qa", {
    method: "POST",
    token,
    body,
  });
}

/** Explicit monitoring email action — never implied by refresh or page GET. */
export async function notifyMonitoringAlert(
  token: string,
  alertId: string,
) {
  return apiJson<Record<string, unknown>>("/tools/monitoring/notify", {
    token,
    method: "POST",
    body: JSON.stringify({ alert_id: alertId }),
  });
}

export async function fetchProcurement(token: string, analysisId?: string) {
  const q = analysisId ? `?analysis_id=${encodeURIComponent(analysisId)}` : "";
  return apiJson<Record<string, unknown>>(`/tools/procurement${q}`, { token });
}

export type ProcurementWorkspace = {
  ok: boolean;
  reports: Array<Record<string, unknown>>;
  analysis_id: string;
  requested_analysis_available: boolean;
  procurement: Record<string, unknown> | null;
  quotes: ProcurementQuote[];
  records: DecisionRecord[];
};

export function procurementWorkspacePath(analysisId?: string) {
  return "/tools/procurement/workspace" + (analysisId ? `?analysis_id=${encodeURIComponent(analysisId)}` : "");
}

export async function fetchProcurementWorkspace(token: string, analysisId?: string) {
  return apiJson<ProcurementWorkspace>(procurementWorkspacePath(analysisId), { token });
}

export type ProcurementSummary = {
  requires_full: boolean;
  analysis_id?: string;
  project_name?: string;
  bom_name?: string;
  filename?: string;
  revision?: string;
  gap?: string;
  plans?: Record<string, { ready: number; totals: Record<string, number>; suppliers: number }>;
  parts?: Array<Record<string, unknown>>;
};

export type ProcurementSummaryWorkspace = {
  ok: boolean;
  reports: Array<Record<string, unknown>>;
  analysis_id: string;
  requested_analysis_available: boolean;
  summary: ProcurementSummary | null;
};

export function procurementSummaryPath(analysisId?: string) {
  return procurementWorkspacePath(analysisId) + (analysisId ? "&" : "?") + "view=summary";
}

export async function fetchProcurementSummary(token: string, analysisId?: string) {
  return apiJson<ProcurementSummaryWorkspace>(procurementSummaryPath(analysisId), { token });
}

export type ProcurementQuote = {
  id: string;
  quote_id: string;
  analysis_id: string;
  project_name?: string | null;
  bom_name?: string | null;
  revision?: string | null;
  requested_mpn: string;
  requested_manufacturer?: string;
  supplier: string;
  quote_reference?: string;
  offered_mpn: string;
  offered_manufacturer?: string;
  identity_status: "exact_part" | "manufacturer_unconfirmed" | "alternate_candidate";
  requires_engineering_review: boolean;
  currency?: string;
  unit_price?: number | null;
  price_break_quantity?: number | null;
  price_breaks: Array<{ quantity: number; unit_price: number }>;
  minimum_order_quantity?: number | null;
  pack_quantity?: number | null;
  stock?: number | null;
  lead_time_weeks?: number | null;
  valid_until?: string;
  price_date?: string;
  source_url?: string;
  notes?: string;
  created_at: string;
  evidence_kind: string;
};

export async function listProcurementQuotes(
  token: string,
  analysisId: string,
) {
  const query = new URLSearchParams({ analysis_id: analysisId });
  return apiJson<{ ok: boolean; analysis_id: string; quotes: ProcurementQuote[] }>(
    `/tools/procurement/quotes?${query}`,
    { token },
  );
}

export type ProcurementQuoteInput = {
  analysis_id: string;
  requested_mpn: string;
  requested_manufacturer?: string;
  supplier: string;
  quote_reference?: string;
  offered_mpn: string;
  offered_manufacturer?: string;
  currency?: string;
  price_breaks?: Array<{ quantity: number; unit_price: number }>;
  minimum_order_quantity?: number | null;
  pack_quantity?: number | null;
  stock?: number | null;
  lead_time_weeks?: number | null;
  valid_until?: string;
  price_date?: string;
  source_url?: string;
  notes?: string;
  stock_override?: boolean;
};

export async function createProcurementQuote(token: string, payload: ProcurementQuoteInput) {
  return apiJson<{ ok: boolean; quote: ProcurementQuote }>(
    "/tools/procurement/quotes",
    { method: "POST", token, body: JSON.stringify(payload) },
  );
}

export async function createProcurementQuotesBulk(
  token: string,
  analysisId: string,
  importBatchId: string,
  quotes: Array<Omit<ProcurementQuoteInput, "analysis_id"> & { import_row_number: number }>,
) {
  return apiJson<{
    ok: boolean;
    analysis_id: string;
    saved_count: number;
    quotes: ProcurementQuote[];
  }>(
    "/tools/procurement/quotes/bulk",
    {
      method: "POST",
      token,
      body: JSON.stringify({ analysis_id: analysisId, import_batch_id: importBatchId, quotes }),
    },
  );
}

export async function fetchDesignImpact(
  token: string,
  opts?: { analysisId?: string; mpn?: string },
) {
  const params = new URLSearchParams();
  if (opts?.analysisId) params.set("analysis_id", opts.analysisId);
  if (opts?.mpn) params.set("mpn", opts.mpn);
  const q = params.toString() ? `?${params}` : "";
  return apiJson<Record<string, unknown>>(`/tools/design-impact${q}`, { token });
}

export async function fetchCostOptimization(
  token: string,
  opts?: { analysisId?: string; buildQuantity?: number; targetUnitCost?: number },
) {
  const params = new URLSearchParams();
  if (opts?.analysisId) params.set("analysis_id", opts.analysisId);
  if (opts?.buildQuantity) params.set("build_quantity", String(opts.buildQuantity));
  if (opts?.targetUnitCost) params.set("target_unit_cost", String(opts.targetUnitCost));
  const q = params.toString() ? `?${params}` : "";
  return apiJson<Record<string, unknown>>(`/tools/cost-optimization${q}`, { token });
}

export async function downloadCostOptimizationPlan(
  token: string,
  format: "xlsx" | "pdf",
  body: Record<string, unknown>,
): Promise<void> {
  assertApiBaseConfigured();
  const path = `/tools/cost-optimization/export/${format}`;
  const send = (accessToken: string) => fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  const activeToken = await currentSupabaseAccessToken(token);
  let response = await send(activeToken);
  if (response.status === 401) {
    const refreshedToken = await refreshSupabaseAccessToken();
    if (refreshedToken && refreshedToken !== activeToken) response = await send(refreshedToken);
    if (response.status === 401) redirectToLoginAfterAuthFailure();
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(userFacingError(detail.detail, `Cost plan export failed (${response.status})`));
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") || "";
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `cadivor-cost-plan.${format}`;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function downloadSupplyRiskPlan(
  token: string,
  format: "xlsx" | "pdf",
  body: Record<string, unknown>,
): Promise<void> {
  assertApiBaseConfigured();
  const path = `/tools/supply-risk/export/${format}`;
  const send = (accessToken: string) => fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  const activeToken = await currentSupabaseAccessToken(token);
  let response = await send(activeToken);
  if (response.status === 401) {
    const refreshedToken = await refreshSupabaseAccessToken();
    if (refreshedToken && refreshedToken !== activeToken) response = await send(refreshedToken);
    if (response.status === 401) redirectToLoginAfterAuthFailure();
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(userFacingError(detail.detail, `Build readiness export failed (${response.status})`));
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") || "";
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `cadivor-build-readiness.${format}`;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export type CostOptimizationDecision = {
  id: string;
  analysis_id: string;
  created_at: string;
  opportunity_id?: string;
  title?: string;
  reviewer?: string;
  rationale?: string;
  status?: string;
  part_number?: string;
  recommended_part_number?: string;
  category?: string;
  current_supplier?: string;
  recommended_supplier?: string;
  currency?: string;
  estimated_net_savings?: number;
  adjustment_costs?: number;
};

export async function listCostOptimizationDecisions(token: string, analysisId: string) {
  const q = new URLSearchParams({ analysis_id: analysisId });
  return apiJson<{ ok: boolean; decisions: CostOptimizationDecision[] }>(
    `/tools/cost-optimization/decisions?${q}`,
    { token },
  );
}

export async function createCostOptimizationDecision(
  token: string,
  body: Record<string, unknown>,
) {
  return apiJson<{ ok: boolean; decision: CostOptimizationDecision }>(
    "/tools/cost-optimization/decisions",
    { method: "POST", token, body: JSON.stringify(body) },
  );
}

export async function runSupplyRisk(
  token: string,
  body: Record<string, unknown>,
) {
  return apiJson<Record<string, unknown>>("/tools/supply-risk", {
    method: "POST",
    token,
    body: JSON.stringify(body),
  });
}

export async function refreshSupplyRiskEvidence(
  token: string,
  body: {
    analysis_id: string;
    stage?: "exact" | "mitigations" | "both";
    parts: Array<{
      mpn: string;
      manufacturer?: string;
      category?: string;
      description?: string;
      required_units?: number;
      lead_time_horizon_weeks?: number;
    }>;
  },
) {
  return apiJson<{
    ok: boolean;
    analysis_id: string;
    live_lookup_enabled: boolean;
    configured_supplier_count?: number;
    requested_count?: number;
    processed_count?: number;
    refreshed_count?: number;
    persisted_count?: number;
    timings?: { stage1_exact_ms: number; stage2_mitigation_ms: number };
    parts: Array<Record<string, unknown>>;
    gap?: string | null;
  }>("/tools/supply-risk/refresh", {
    method: "POST",
    token,
    body: JSON.stringify(body),
  });
}

export type SavedSupplyScenario = {
  id: string;
  analysis_id: string;
  created_at: string;
  title: string;
  mode?: string;
  parameters?: Record<string, unknown>;
  summary?: Record<string, unknown>;
  scenario?: Record<string, unknown>;
};

export async function listSupplyRiskScenarios(token: string, analysisId: string) {
  const q = new URLSearchParams({ analysis_id: analysisId });
  return apiJson<{ ok: boolean; scenarios: SavedSupplyScenario[] }>(
    `/tools/supply-risk/scenarios?${q}`,
    { token },
  );
}

export async function saveSupplyRiskScenario(
  token: string,
  body: Record<string, unknown>,
) {
  return apiJson<{ ok: boolean; scenario: SavedSupplyScenario }>(
    "/tools/supply-risk/scenarios",
    { method: "POST", token, body: JSON.stringify(body) },
  );
}

export async function fetchPortfolio(token: string) {
  return apiJson<Record<string, unknown>>("/tools/portfolio", { token });
}

export async function recalculatePortfolioHealth(token: string, analysisId: string) {
  return apiJson<Record<string, unknown>>("/tools/portfolio/recalculate-health", {
    method: "POST",
    token,
    body: JSON.stringify({ analysis_id: analysisId }),
  });
}

export async function fetchDetailedRisk(token: string, analysisId?: string) {
  const q = analysisId ? `?analysis_id=${encodeURIComponent(analysisId)}` : "";
  return apiJson<Record<string, unknown>>(`/tools/detailed-risk${q}`, { token });
}

export async function findReplacement(
  token: string,
  body: { mpn: string; manufacturer?: string; analysis_id?: string | null },
) {
  return apiJson<Record<string, unknown>>("/tools/find-replacement", {
    method: "POST",
    token,
    body: JSON.stringify(body),
  });
}

export async function askCadivor(
  token: string,
  body: {
    analysis_id?: string;
    question: string;
    mode?: "bom" | "auto" | "guide";
    history?: Array<{ role: string; content: string }>;
  },
) {
  return apiJson<Record<string, unknown>>("/tools/ask-cadivor", {
    method: "POST",
    token,
    body: JSON.stringify(body),
  });
}

export async function fetchPlanUsage(token: string) {
  return apiJson<Record<string, unknown>>("/plan/usage", { token });
}

export async function fetchBillingStatus(token: string) {
  return apiJson<Record<string, unknown>>("/billing/status", { token });
}

export async function beginSubscriptionCheckout(
  token: string,
  plan: string,
  billingInterval: "month" | "year" = "month",
) {
  return apiJson<{
    ok: boolean;
    checkout?: { state: string; url?: string };
    code?: string;
    detail?: string;
  }>("/billing/checkout", {
    method: "POST",
    token,
    body: JSON.stringify({ plan, billing_interval: billingInterval }),
  });
}

export async function beginProfessionalApiAddonCheckout(token: string) {
  return apiJson<{
    ok: boolean;
    checkout?: { state: string; url?: string };
    detail?: string;
    code?: string;
  }>("/billing/addons/professional-api/checkout", {
    method: "POST",
    token,
    body: JSON.stringify({}),
  });
}

export async function beginMonitoredPartsAddonCheckout(
  token: string,
  billingInterval: "month" | "year",
) {
  return apiJson<{
    ok: boolean;
    addon_added?: boolean;
    capacity?: number;
    billing_interval?: "month" | "year";
    detail?: string;
    code?: string;
  }>("/billing/addons/monitored-parts/checkout", {
    method: "POST",
    token,
    body: JSON.stringify({ billing_interval: billingInterval }),
  });
}

export async function removeMonitoredPartsAddon(token: string) {
  return apiJson<{ ok: boolean; addon_removed?: boolean; detail?: string }>(
    "/billing/addons/monitored-parts/remove",
    { method: "POST", token, body: JSON.stringify({}) },
  );
}

export async function beginUsageOverageCheckout(
  token: string,
  creditKind: "bom_analysis" | "ask_cadivor",
  packId?: "ask_100" | "ask_500" | "ask_1500",
) {
  return apiJson<{
    ok: boolean;
    checkout?: { state: string; url?: string };
    detail?: string;
  }>("/billing/addons/usage-overage/checkout", {
    method: "POST",
    token,
    body: JSON.stringify({
      credit_kind: creditKind,
      ...(packId ? { pack_id: packId } : {}),
    }),
  });
}

export type DeveloperApiKey = {
  id: string;
  name: string;
  key_prefix: string;
  created_at: string;
  last_used_at?: string | null;
};

export async function fetchDeveloperApiKeys(token: string) {
  return apiJson<{ ok: boolean; keys: DeveloperApiKey[] }>("/developer/api-keys", { token });
}

export async function createDeveloperApiKey(token: string, name: string) {
  return apiJson<{ ok: boolean; key: DeveloperApiKey & { secret: string } }>("/developer/api-keys", {
    method: "POST",
    token,
    body: JSON.stringify({ name }),
  });
}

export async function revokeDeveloperApiKey(token: string, keyId: string) {
  return apiJson<{ ok: boolean; revoked: boolean }>(
    `/developer/api-keys/${encodeURIComponent(keyId)}`,
    { method: "DELETE", token },
  );
}

export type DeveloperWebhook = {
  id: string;
  name: string;
  destination_host: string;
  event_types: string[];
  active: boolean;
  created_at?: string | null;
};

export type DeveloperWebhookDelivery = {
  id: string;
  webhook_id: string;
  event_id: string;
  event_type: string;
  status: string;
  attempt_count: number;
  response_status?: number | null;
  failure_code?: string | null;
  created_at?: string | null;
  delivered_at?: string | null;
};

export type DeveloperWebhookSettings = {
  ok: boolean;
  encryption_configured: boolean;
  allowed_event_types: string[];
  webhooks: DeveloperWebhook[];
  deliveries: DeveloperWebhookDelivery[];
};

export async function fetchDeveloperWebhooks(token: string) {
  return apiJson<DeveloperWebhookSettings>("/developer/webhooks", { token, cache: "no-store" });
}

export async function createDeveloperWebhook(
  token: string,
  payload: { name: string; url: string; event_types: string[] },
) {
  return apiJson<{ ok: boolean; webhook: DeveloperWebhook; signing_secret: string }>(
    "/developer/webhooks",
    { method: "POST", token, body: JSON.stringify(payload) },
  );
}

export async function deleteDeveloperWebhook(token: string, webhookId: string) {
  return apiJson<{ ok: boolean; removed: boolean }>(
    `/developer/webhooks/${encodeURIComponent(webhookId)}`,
    { method: "DELETE", token },
  );
}

export async function sendDeveloperWebhookTest(token: string, webhookId: string) {
  return apiJson<{
    ok: boolean;
    delivery: DeveloperWebhookDelivery;
    dispatch: { attempted: number; delivered: number; pending: number; failed: number };
  }>(`/developer/webhooks/${encodeURIComponent(webhookId)}/test`, {
    method: "POST", token, body: JSON.stringify({}),
  });
}

export async function beginBillingPortal(token: string) {
  return apiJson<{
    ok: boolean;
    checkout?: { state: string; url?: string };
    code?: string;
    detail?: string;
    support_reference?: string;
  }>("/billing/portal", {
    method: "POST",
    token,
    body: JSON.stringify({}),
  });
}

export async function fetchOneTimeReportStatus(token: string) {
  return apiJson<OneTimeReportStatus>("/billing/one-time-report", { token });
}

export async function beginOneTimeReportCheckout(token: string, tier: "standard" | "large" = "standard") {
  return apiJson<{
    ok: boolean;
    checkout?: { state: string; url?: string };
    detail?: string;
  }>(`/billing/one-time-report/checkout?tier=${tier}`, {
    method: "POST",
    token,
    body: JSON.stringify({}),
  });
}

export function refundFailedOneTimeReport(token: string, orderId: string) {
  return apiJson<{ ok: boolean }>(`/billing/one-time-report/${encodeURIComponent(orderId)}/refund`, {
    method: "POST", token, body: JSON.stringify({}),
  });
}

export function provisionReportPrices(token: string) {
  return apiJson<{ ok: boolean; provisioned: boolean }>("/admin/report-pricing/provision", {
    method: "POST", token, body: JSON.stringify({}),
  });
}

export async function fetchConnectors(token: string) {
  return apiJson<Record<string, unknown>>("/integrations/connectors", { token });
}

export type ServiceReadiness = {
  ok?: boolean;
  monitoring_email?: { status?: string; enabled?: boolean };
  scheduler?: {
    status?: string;
    enabled?: boolean;
    cron_token_configured?: boolean;
  };
  connectors?: {
    status?: string;
    ready_count?: number;
    live_ready_count?: number;
    file_workflow_count?: number;
    blocked_count?: number;
    configured_unverified_count?: number;
    connectors?: Array<Record<string, unknown>>;
    gap?: string | null;
  };
  billing_checkout?: { status?: string; enabled?: boolean };
  detail?: string;
};

export async function fetchServiceReadiness(token: string) {
  return apiJson<ServiceReadiness>("/integrations/service-readiness", { token });
}

export type CompliancePackType = "rohs" | "reach" | "pfas" | "conflict_minerals" | "pcn" | "audit";

export async function fetchCompliancePack(token: string, packType: CompliancePackType, analysisId?: string) {
  const analysisQuery = analysisId ? `?analysis_id=${encodeURIComponent(analysisId)}` : "";
  return apiJson<Record<string, unknown>>(
    `/compliance/${encodeURIComponent(packType)}${analysisQuery}`,
    { token },
  );
}

export async function downloadCompliancePack(
  token: string,
  analysisId: string,
  packType: CompliancePackType,
): Promise<void> {
  const result = await fetchCompliancePack(token, packType, analysisId);
  const blob = new Blob([JSON.stringify(result, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `cadivor-${packType}-${analysisId.slice(0, 12)}.json`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function fetchProfile(token: string) {
  return apiJson<Record<string, unknown>>("/settings/profile", { token });
}

export async function updateProfile(token: string, body: Record<string, unknown>) {
  return apiJson<Record<string, unknown>>("/settings/profile", {
    method: "PATCH",
    token,
    body: JSON.stringify(body),
  });
}

export async function fetchPreferences(token: string) {
  return apiJson<Record<string, unknown>>("/settings/preferences", { token });
}

export async function updatePreferences(token: string, body: Record<string, unknown>) {
  return apiJson<Record<string, unknown>>("/settings/preferences", {
    method: "PATCH",
    token,
    body: JSON.stringify(body),
  });
}

export async function fetchSecurityStatus(token: string) {
  return apiJson<Record<string, unknown>>("/settings/security", { token });
}

export async function requestPasswordReset(email: string) {
  return apiJson<{ ok?: boolean; accepted?: boolean; message?: string }>(
    "/auth/password-reset",
    { method: "POST", body: JSON.stringify({ email }) },
  );
}

export async function completePasswordReset(
  accessToken: string,
  password: string,
) {
  return apiJson<{ ok?: boolean; message?: string }>(
    "/auth/password-reset/complete",
    {
      method: "POST",
      body: JSON.stringify({ access_token: accessToken, password }),
    },
  );
}

export async function changePassword(
  token: string,
  body: { current_password: string; new_password: string },
) {
  return apiJson<{ ok?: boolean; detail?: string }>("/auth/password", {
    method: "POST",
    token,
    body: JSON.stringify(body),
  });
}

export async function revokeOtherSessions(token: string) {
  return apiJson<{ ok?: boolean }>("/auth/sessions/revoke-others", {
    method: "POST",
    token,
    body: JSON.stringify({}),
  });
}

export async function listWorkspaces(token: string) {
  return apiJson<Record<string, unknown>>("/workspaces", { token });
}

export async function createWorkspace(token: string, name: string) {
  return apiJson<Record<string, unknown>>("/workspaces", {
    method: "POST",
    token,
    body: JSON.stringify({ name }),
  });
}

export async function switchWorkspace(token: string, workspaceId: string) {
  return apiJson<Record<string, unknown>>("/workspaces/active", {
    method: "POST",
    token,
    body: JSON.stringify({ workspace_id: workspaceId }),
  });
}

export async function fetchWorkspaceSettings(token: string) {
  return apiJson<Record<string, unknown>>("/workspace/settings", { token });
}

export async function updateWorkspaceSettings(
  token: string,
  body: Record<string, unknown>,
) {
  return apiJson<Record<string, unknown>>("/workspace/settings", {
    method: "PATCH",
    token,
    body: JSON.stringify(body),
  });
}

export async function listWorkspaceMembers(token: string) {
  return apiJson<Record<string, unknown>>("/workspace/members", { token });
}

export async function listWorkspaceInvitations(token: string) {
  return apiJson<Record<string, unknown>>("/workspace/invitations", { token });
}

export async function createWorkspaceInvitation(
  token: string,
  body: { email: string; role: string; expires_in_days?: number },
) {
  return apiJson<Record<string, unknown>>("/workspace/invitations", {
    method: "POST",
    token,
    body: JSON.stringify(body),
  });
}

export async function resendWorkspaceInvitation(token: string, inviteId: string) {
  return apiJson<Record<string, unknown>>(
    `/workspace/invitations/${encodeURIComponent(inviteId)}/resend`,
    { method: "POST", token, body: JSON.stringify({}) },
  );
}

export async function cancelWorkspaceInvitation(token: string, inviteId: string) {
  return apiJson<Record<string, unknown>>(
    `/workspace/invitations/${encodeURIComponent(inviteId)}`,
    { method: "DELETE", token },
  );
}

export async function listWorkspaceActivity(token: string, limit = 40) {
  return apiJson<Record<string, unknown>>(
    `/workspace/activity?limit=${encodeURIComponent(String(limit))}`,
    { token },
  );
}

export type RuntimeMaintenanceStatus = {
  maintenance_mode: boolean;
  maintenance_message: string;
  is_admin: boolean;
  planned_maintenance_message?: string;
  planned_maintenance_starts_at?: string | null;
  planned_maintenance_ends_at?: string | null;
};

export type PublicServiceStatus = {
  maintenance_mode: boolean;
  maintenance_message: string;
  planned_maintenance_message: string;
  planned_maintenance_starts_at: string | null;
  planned_maintenance_ends_at: string | null;
};

export async function fetchPublicServiceStatus() {
  return apiJson<PublicServiceStatus>("/public/service-status", { cache: "no-store" });
}

export async function fetchRuntimeMaintenance(token: string) {
  return apiJson<RuntimeMaintenanceStatus>("/runtime/maintenance", { token, cache: "no-store" });
}

export type AdminPlatformOverview = {
  registered_users?: number;
  active_now?: number;
  active_last_30_days?: number;
  suspended_users?: number;
  maintenance_mode: boolean;
  maintenance_message: string;
  planned_maintenance_message: string;
  planned_maintenance_starts_at: string | null;
  planned_maintenance_ends_at: string | null;
};

export async function fetchAdminPlatformSettings(token: string) {
  return apiJson<{ ok: boolean; overview: AdminPlatformOverview }>("/admin/platform-settings", { token, cache: "no-store" });
}

export async function updateAdminMaintenanceMode(
  token: string,
  body: {
    maintenance_mode: boolean;
    maintenance_message: string;
    confirmation: string;
  },
) {
  return apiJson<{
    ok: boolean;
    maintenance_mode: boolean;
    maintenance_message: string;
  }>("/admin/platform-settings/maintenance", {
    method: "PUT",
    token,
    body: JSON.stringify(body),
  });
}

export async function updateAdminPlannedMaintenance(
  token: string,
  body: {
    message: string;
    starts_at: string | null;
    ends_at: string | null;
  },
) {
  return apiJson<{
    ok: boolean;
    planned_maintenance_message: string;
    planned_maintenance_starts_at: string | null;
    planned_maintenance_ends_at: string | null;
  }>("/admin/platform-settings/planned-maintenance", {
    method: "PUT",
    token,
    body: JSON.stringify(body),
  });
}

export async function fetchAdminAccountEntitlements(token: string, email: string) {
  return apiJson<{
    ok: boolean;
    account: { email: string; feature_overrides: Record<string, boolean> };
  }>(`/admin/account-entitlements?email=${encodeURIComponent(email)}`, { token });
}

export async function updateAdminAccountEntitlements(
  token: string,
  email: string,
  featureOverrides: Record<string, boolean>,
) {
  return apiJson<{
    ok: boolean;
    account: { email: string; feature_overrides: Record<string, boolean> };
  }>("/admin/account-entitlements", {
    method: "PUT",
    token,
    body: JSON.stringify({ email, feature_overrides: featureOverrides }),
  });
}

export type AdminAccount = {
  id: string;
  email: string;
  full_name?: string | null;
  role_title?: string | null;
  company_name?: string | null;
  profile_image_url?: string | null;
  role?: string | null;
  plan?: string | null;
  account_status: "active" | "suspended";
  suspended_reason?: string | null;
  trial_started_at?: string | null;
  trial_ends_at?: string | null;
  plan_changed_at?: string | null;
  signup_at?: string | null;
  last_sign_in_at?: string | null;
  last_active_at?: string | null;
  activity_status?: "active" | "idle" | "offline";
};

export async function validateWorkEmail(email: string): Promise<void> {
  await apiJson("/auth/work-email/validate", { method: "POST", body: JSON.stringify({ email }) });
}

export async function completeGoogleSignup(token: string, details: Record<string, unknown>): Promise<Session | PendingMfaSession> {
  return apiJson("/auth/google/complete", { token, method: "POST", body: JSON.stringify(details) });
}

export async function fetchAdminHistory(token: string, userId: string) {
  return apiJson<{ ok: boolean; history: AdminHistory }>(
    `/admin/users/${encodeURIComponent(userId)}/history`, { token },
  );
}

export async function fetchAdminReport(token: string, userId: string, bom: HistoryBom) {
  return apiJson<{ ok: boolean; report: Record<string, unknown> }>(
    `/admin/users/${encodeURIComponent(userId)}/reports/${encodeURIComponent(bom.id)}?kind=${bom.kind}`,
    { token },
  );
}

export async function exportAdminUsers(token: string, search: string, status: string) {
  const query = new URLSearchParams({ search, status });
  await downloadAuthenticatedCsv(`/admin/users/export.csv?${query}`, token, "cadivor-users.csv");
}

export function sendProductActivity(token: string, payload: Record<string, unknown>): void {
  if (!API_BASE) return;
  void fetch(`${API_BASE}/telemetry/events`, {
    method: "POST", keepalive: true,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).catch(() => undefined);
}

export async function fetchAdminAccounts(token: string) {
  return apiJson<{ ok: boolean; users: AdminAccount[] }>("/admin/users", { token });
}

export async function fetchAdminAccountProfile(token: string, userId: string) {
  return apiJson<{ ok: boolean; user: AdminAccount }>(
    `/admin/users/${encodeURIComponent(userId)}`,
    { token },
  );
}

export type AdminManualPlanInvoice = {
  id: string;
  plan: string;
  billing_interval: "month" | "year";
  amount_minor: number;
  currency: string;
  status: "creating" | "open" | "payment_recorded" | "paid" | "void";
  due_days?: number | null;
  hosted_invoice_url?: string | null;
  invoice_pdf?: string | null;
  invoice_sent_at?: string | null;
  due_at?: string | null;
  created_at?: string | null;
  paid_at?: string | null;
  payment_method?: "stripe" | "cash" | "check" | "offline_unclassified" | null;
  payment_reference?: string | null;
  payment_recorded_at?: string | null;
  grant_starts_at?: string | null;
  grant_ends_at?: string | null;
  stripe_invoice_id?: string | null;
};

export async function fetchAdminManualPlanBilling(token: string, userId: string) {
  return apiJson<{ ok: boolean; invoices: AdminManualPlanInvoice[] }>(
    `/admin/users/${encodeURIComponent(userId)}/billing`,
    { token },
  );
}

export async function adminManualPlanBillingAction(
  token: string,
  userId: string,
  body: Record<string, unknown>,
) {
  return apiJson<Record<string, unknown>>(
    `/admin/users/${encodeURIComponent(userId)}/billing`,
    { method: "POST", token, body: JSON.stringify(body) },
  );
}

export async function updateAdminAccountStatus(
  token: string,
  userId: string,
  status: "active" | "suspended",
  reason = "",
) {
  return apiJson<{ ok: boolean; account_status: "active" | "suspended" }>(
    `/admin/users/${encodeURIComponent(userId)}`,
    { method: "PATCH", token, body: JSON.stringify({ status, reason }) },
  );
}

export async function deleteAdminAccount(
  token: string,
  userId: string,
  confirmationEmail: string,
) {
  return apiJson<{
    ok: boolean;
    deleted: boolean;
    cleanup?: {
      private_workspaces_deleted: number;
      shared_workspaces_preserved: number;
      shared_workspaces_ownership_transferred: number;
    };
  }>(`/admin/users/${encodeURIComponent(userId)}`, {
    method: "DELETE",
    token,
    body: JSON.stringify({ confirmation_email: confirmationEmail }),
  });
}

export type SupplyRefreshJob = {
  job_id: string;
  analysis_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  stage: string;
  processed: number;
  total: number;
  parts: Array<Record<string, unknown>>;
  timings: { stage1_exact_ms?: number; stage2_mitigation_ms?: number; elapsed_ms?: number };
  message: string;
  error: string;
  deferred: number;
  retry_at?: string | null;
  provider_cooldowns?: Record<string, number>;
  request_parts: Array<{ mpn: string; manufacturer: string; required_units: number; lead_time_horizon_weeks: number }>;
};

export async function startSupplyRefreshJob(token: string, body: {
  analysis_id: string;
  parts: Array<{ mpn: string; manufacturer: string; required_units: number; lead_time_horizon_weeks: number }>;
}) {
  return apiJson<{ job: SupplyRefreshJob }>("/tools/supply-risk/refresh-jobs", {
    method: "POST", token, body: JSON.stringify(body),
  });
}

export async function latestSupplyRefreshJob(token: string, analysisId: string) {
  return apiJson<{ job: SupplyRefreshJob | null }>(
    `/tools/supply-risk/refresh-jobs?analysis_id=${encodeURIComponent(analysisId)}`, { token });
}

export async function getSupplyRefreshJob(token: string, jobId: string) {
  return apiJson<{ job: SupplyRefreshJob }>(
    `/tools/supply-risk/refresh-jobs/${encodeURIComponent(jobId)}`, { token });
}

export async function fetchPortfolioSummary(token: string) {
  return apiJson<import("@/lib/portfolioTypes").PortfolioSummary>("/api/portfolio/summary", { token });
}

export async function fetchPortfolioDetails(token: string, kind: string, offset = 0) {
  return apiJson<{ rows: Array<Record<string, unknown>>; has_more: boolean }>(
    `/api/portfolio/details?kind=${encodeURIComponent(kind)}&offset=${offset}`, { token });
}

export type PortfolioCandidate = {
  mpn: string; manufacturer: string; description?: string; stock: number; unit_price: number | null;
  currency: string; price_delta: number | null; lifecycle_status: string; rohs_status: string;
  fit: string; product_url?: string; datasheet_url?: string; retrieved_at?: string;
};
export async function fetchPortfolioCandidates(token: string, analysisId: string, mpn: string) {
  return apiJson<{ ok: boolean; candidates: PortfolioCandidate[] }>("/api/portfolio/candidates", {
    method: "POST", token, body: JSON.stringify({ analysis_id: analysisId, mpn }),
  });
}


export type MonitoringWatch = {
  analysis_id: string; bom_id: string; project_name: string; bom_name: string;
  revision?: string | null; total_parts: number; watched: boolean;
  is_current: boolean; last_checked_at: string | null;
};
export type MonitoringChange = {
  analysis_id: string; part_number: string; alert_type: string;
  message: string; supplier?: string; detected_at: string; alert_id?: string | null;
};
export type MonitoringCommandCenter = {
  watchlist: MonitoringWatch[]; changes: MonitoringChange[];
  preferences: { supplier_checks?: boolean; email_alerts?: boolean; weekly_digest?: boolean };
  scheduler: { status?: string; cadence_hours?: number };
  linked_alert?: { id?: string | null; analysis_id: string; part_number: string; alert_type: string; alert_message: string; supplier?: string; created_at: string } | null;
  slack: { enabled: boolean; configured: boolean };
  email_delivery: { status?: string };
};
export async function fetchMonitoringCommandCenter(token: string, context?: { analysisId: string; partNumber: string; alertId: string }) {
  const params = new URLSearchParams();
  if (context?.analysisId) params.set("analysis_id", context.analysisId);
  if (context?.partNumber) params.set("part_number", context.partNumber);
  if (context?.alertId) params.set("alert_id", context.alertId);
  const query = params.size ? `?${params.toString()}` : "";
  return apiJson<MonitoringCommandCenter>(`/tools/monitoring/command-center${query}`, { token });
}
export async function setMonitoringWatch(token: string, analysisId: string, watched: boolean) {
  return apiJson<{ ok: boolean; watched: boolean }>(`/tools/monitoring/watch/${encodeURIComponent(analysisId)}`,
    { token, method: "PUT", body: JSON.stringify({ watched }) });
}

export type SupplierHealthProvider = {
  provider: "digikey" | "mouser" | "newark";
  daily_cap: number | null;
  budget_daily?: number | null;
  budget_interactive?: number | null;
  budget_admitted?: number;
  requests_today: number;
  requests_24h: number;
  cache_hits: number;
  cache_misses: number;
  http_429s: number;
  deferred_calls: number;
  retry_at: string | null;
  protected_until: string | null;
  local_until: string | null;
  quota: {
    limit: number;
    remaining: number;
    reset_at: string | null;
    observed_at: string;
    stale: boolean;
  } | null;
};

export type SupplierHealth = {
  as_of: string;
  day_start_utc: string;
  providers: SupplierHealthProvider[];
};

export function fetchAdminSupplierHealth(token: string) {
  return apiJson<SupplierHealth>("/admin/supplier-health", { token, cache: "no-store" });
}

export function updateAdminSupplierCap(token: string, provider: string, cap: number | null) {
  return apiJson<{ ok: boolean }>(`/admin/supplier-health/${provider}/cap`, {
    token, method: "PUT", body: JSON.stringify({ daily_cap: cap }),
  });
}

export function clearAdminSupplierCooldown(token: string, provider: string) {
  return apiJson<{ ok: boolean; cleared: boolean }>(`/admin/supplier-health/${provider}/clear-local-cooldown`, {
    token, method: "POST", body: JSON.stringify({ confirmation: "CLEAR LOCAL COOLDOWN" }),
  });
}

export type MonitoringDailyPart = { part_number: string; label: string; daily: boolean };
export async function monitoringDailyParts(token: string, analysisId: string,
  update?: { part_number: string; enabled: boolean }) {
  return apiJson<{ parts: MonitoringDailyPart[] }>(
    `/tools/monitoring/daily-parts/${encodeURIComponent(analysisId)}`,
    { token, ...(update ? { method: "PUT", body: JSON.stringify(update) } : {}) },
  );
}

export type LiveSupplierPreview = {
  source: string; manufacturer: string; lifecycle_status: string; stock_total: number | null;
  unit_price: number | null; unit_price_currency: string; lead_time_weeks: number | null; retrieved_at: string;
};
export async function previewMonitoringSupplier(token: string, analysisId: string, partNumber: string) {
  return apiJson<{ part_number: string; offers: LiveSupplierPreview[] }>("/tools/monitoring/live-preview", {
    token, method: "POST", cache: "no-store", body: JSON.stringify({ analysis_id: analysisId, part_number: partNumber }),
  });
}
