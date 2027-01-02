"use client";

import Link from "next/link";
import { FormEvent, useEffect, useLayoutEffect, useMemo, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Icon, NAV_ICONS } from "@/components/Icons";
import { BrandLink } from "@/components/BrandLink";
import { ServiceNotices } from "@/components/ServiceNotices";
import {
  clearSession,
  fetchPlanUsage,
  fetchWorkspaceHome,
  fetchPortfolioSummary,
  listReports,
  listProjects,
  fetchMonitoring,
  fetchPublicServiceStatus,
  logout,
  type RuntimeMaintenanceStatus,
  type Session,
} from "@/lib/api";
import { workspaceDisplayName } from "@/lib/display";
import { NAV_GROUPS, SIDEBAR_GROUPS } from "@/lib/routes";
import styles from "./ShellSidebar.module.css";
import { markSidebarNavigation } from "@/lib/releaseTiming";
import { afterWorkspaceReady, isPriorityWorkspace, resetWorkspaceReady } from "@/lib/workspaceReady";
import { afterHomeReady } from "@/lib/supabaseLoader";
import { useQueryClient } from "@tanstack/react-query";
import { workspaceQueryKey } from "@/components/WorkspaceQueryProvider";
import { clearFinishedAnalyzeJob, markAnalyzeJobNotificationShown, subscribeAnalyzeJob, type AnalyzeJob } from "@/lib/bomDraft";

// Each page mounts its own Shell. Keep short-lived account-scoped snapshots so
// soft navigation does not repeat the same status requests on every route.
const MAINTENANCE_CACHE_MS = 30_000;
const PLAN_CACHE_MS = 60_000;
const runtimeMaintenanceByUser = new Map<
  string,
  { status: RuntimeMaintenanceStatus; fetchedAt: number }
>();
const maintenanceInFlight = new Map<string, Promise<RuntimeMaintenanceStatus>>();
function loadMaintenance(key: string, isAdmin: boolean): Promise<RuntimeMaintenanceStatus> {
  const existing = maintenanceInFlight.get(key);
  if (existing) return existing;
  const request = fetchPublicServiceStatus().then(status => ({ ...status, is_admin: isAdmin })).finally(() => {
    if (maintenanceInFlight.get(key) === request) maintenanceInFlight.delete(key);
  });
  maintenanceInFlight.set(key, request);
  return request;
}
const planByWorkspace = new Map<string, { plan: string; fetchedAt: number }>();

function crumbTitle(pathname: string): string {
  if (pathname === "/") return "Home";
  if (pathname.startsWith("/reports/")) return "Saved report";
  if (pathname === "/detailed-risk-report") return "Risk evidence detail";
  if (pathname === "/engineering-intelligence") return "Latest report";
  if (pathname === "/admin") return "Super-Admin Console";
  if (pathname.startsWith("/admin/users")) return "User accounts";
  if (pathname.startsWith("/admin/entitlements")) return "Account entitlements";
  if (pathname.startsWith("/admin/marketing-analytics")) return "Growth analytics";
  if (pathname.startsWith("/admin/platform")) return "Maintenance mode";
  for (const group of NAV_GROUPS) {
    for (const item of group.items) {
      if (item.href === "/") continue;
      if (pathname === item.href || pathname.startsWith(`${item.href}/`)) {
        return item.label;
      }
    }
  }
  return "Workspace";
}

export function Shell({
  session,
  children,
}: {
  session: Session;
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const router = useRouter();
  const maintenanceCacheKey = session.user_id || session.email.trim().toLowerCase();
  const planCacheKey = `${maintenanceCacheKey}:${session.workspace_id || session.workspace}`;
  const [navOpen, setNavOpen] = useState(false);
  useLayoutEffect(() => { resetWorkspaceReady(); }, [pathname]);
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>(() => ({
    Workspace: true,
    "Decision tools": true,
    "Portfolio & Admin": pathname.startsWith("/portfolio-intelligence") || pathname.startsWith("/admin"),
  }));
  useEffect(() => {
    // Prepare Home while the user is working elsewhere. The shared query
    // cache also deduplicates requests if Home is opened during the fetch.
    if (!session.access_token || pathname === "/") return;
    let timer = 0;
    const warmHome = () => {
      timer = window.setTimeout(() => {
        router.prefetch("/");
        void queryClient.prefetchQuery({
          queryKey: workspaceQueryKey(session, "/workspace/home?view=dashboard"),
          queryFn: () => fetchWorkspaceHome(session.access_token),
        });
      }, 2000);
    };
    const critical = isPriorityWorkspace(pathname);
    const cancel = critical ? afterWorkspaceReady(pathname, warmHome) : (warmHome(), () => {});
    return () => { cancel(); window.clearTimeout(timer); };
  }, [pathname, queryClient, router, session]);

  useEffect(() => {
    try {
      const saved = sessionStorage.getItem("cadivor-sidebar-groups");
      if (saved) {
        const preferences = JSON.parse(saved) as Record<string, unknown>;
        setExpandedGroups((current) => {
          const next = { ...current };
          for (const group of SIDEBAR_GROUPS) {
            if (typeof preferences[group.label] === "boolean") next[group.label] = preferences[group.label] as boolean;
          }
          if (pathname.startsWith("/portfolio-intelligence") || pathname.startsWith("/admin")) next["Portfolio & Admin"] = true;
          return next;
        });
      }
    } catch {
      // Sidebar navigation remains usable when storage is unavailable.
    }
    // Restore the preference once when this shell mounts.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (pathname.startsWith("/portfolio-intelligence") || pathname.startsWith("/admin")) {
      setExpandedGroups((current) => ({ ...current, "Portfolio & Admin": true }));
    }
  }, [pathname]);
  function toggleGroup(label: string) {
    setExpandedGroups((current) => {
      const next = { ...current, [label]: !current[label] };
      try { sessionStorage.setItem("cadivor-sidebar-groups", JSON.stringify(next)); } catch {}
      return next;
    });
  }
  const [search, setSearch] = useState("");
  const [backgroundReady, setBackgroundReady] = useState<AnalyzeJob | null>(null);
  const [backgroundRunning, setBackgroundRunning] = useState<AnalyzeJob | null>(null);
  const [backgroundFailed, setBackgroundFailed] = useState<AnalyzeJob | null>(null);
  const [verifiedPlan, setVerifiedPlan] = useState<string | null>(() =>
    planByWorkspace.get(planCacheKey)?.plan || null,
  );
  const cachedMaintenance = runtimeMaintenanceByUser.get(maintenanceCacheKey);
  const [maintenanceSnapshot, setMaintenanceSnapshot] = useState(() => ({
    userKey: maintenanceCacheKey,
    status: cachedMaintenance?.status ?? null,
  }));
  const maintenanceStatus = maintenanceSnapshot.userKey === maintenanceCacheKey
    ? maintenanceSnapshot.status
    : null;
  const title = crumbTitle(pathname);
  const remainingDays = session.trial_ends_at
    ? Math.max(0, Math.ceil((Date.parse(session.trial_ends_at) - Date.now()) / 86400000))
    : session.trial_days_remaining;
  const planLabel = verifiedPlan || session.plan;
  const trialExpired = verifiedPlan
    ? verifiedPlan === "Trial expired" || verifiedPlan === "Subscription inactive"
    : session.trial_status === "trial_expired" ||
      (session.trial_status === "trialing" && remainingDays === 0);
  const subscriptionLabel = verifiedPlan === "Subscription inactive"
    ? "Subscription inactive · read only"
    : verifiedPlan === "Trial expired" || (!verifiedPlan && trialExpired)
      ? "Trial expired · read only"
      : (verifiedPlan === "Trial" || (!verifiedPlan && session.trial_status === "trialing")) && remainingDays != null
        ? `Trial · ${remainingDays} days remaining`
        : `Subscription · ${planLabel}`;

  const initials = useMemo(() => {
    const source = (session.email || "C").trim();
    const parts = source.split(/[\s@._-]+/).filter(Boolean);
    return ((parts[0]?.[0] || "C") + (parts[1]?.[0] || "")).toUpperCase();
  }, [session.email]);

  useEffect(() => {
    setNavOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (pathname !== "/") return;
    return afterHomeReady(() => {
      // Route prefetching competes with the first Home render. Warm the
      // primary sidebar destinations after the dashboard is usable.
      // Procurement now performs an authorized server read. Avoid an idle
      // prefetch of private workspace data from Home.
      for (const path of ["/reports", "/portfolio-intelligence", "/cost-optimization"]) {
        router.prefetch(path);
      }
    });
  }, [pathname, router]);

  useEffect(() => {
    // Home owns the initial critical request. Warm other views after leaving it.
    // These pages already load their own data. Background workspace reads
    // compete with the report and procurement critical requests.
    if (!session.access_token || pathname === "/" || pathname.startsWith("/reports") || pathname.startsWith("/procurement")) return;
    let cancelled = false;
    const warm = async () => {
      const requests = [
        () => listReports(session.access_token),
        () => listProjects(session.access_token),
        () => fetchPortfolioSummary(session.access_token),
        () => fetchMonitoring(session.access_token),
      ];
      for (const request of requests) {
        if (cancelled) break;
        await request().catch(() => undefined);
      }
    };
    const timer = window.setTimeout(() => void warm(), 1200);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [session.access_token, pathname]);

  useEffect(() => {
    if (!session.access_token) return;
    return subscribeAnalyzeJob((job) => {
      if (!job || !job.background) {
        setBackgroundRunning(null);
        if (!job) setBackgroundFailed(null);
        return;
      }
      if (job.status === "running") {
        setBackgroundRunning(job);
        setBackgroundReady(null);
        setBackgroundFailed(null);
        return;
      }
      setBackgroundRunning(null);
      if (
        job.status === "succeeded" &&
        !job.notificationShown &&
        job.result?.analysis_id
      ) {
        setBackgroundReady(job);
        setBackgroundFailed(null);
        markAnalyzeJobNotificationShown(session);
        return;
      }
      if (job.status === "failed") {
        setBackgroundReady(null);
        setBackgroundFailed(job);
      }
    }, session);
  }, [session]);

  const isHomePath = pathname === "/";
  useEffect(() => {
    if (!session.access_token) return;
    let current = true;
    const refreshAvailability = () => {
      const cached = runtimeMaintenanceByUser.get(maintenanceCacheKey);
      if (cached && Date.now() - cached.fetchedAt < MAINTENANCE_CACHE_MS) {
        setMaintenanceSnapshot({ userKey: maintenanceCacheKey, status: cached.status });
        return;
      }
      const loadStatus = async () => {
        if (isHomePath) {
          await queryClient.fetchQuery({
            queryKey: workspaceQueryKey(session, "/workspace/home?view=dashboard"),
            queryFn: () => fetchWorkspaceHome(session.access_token),
          }).catch(() => undefined);
          if (!current) return null;
        }
        return loadMaintenance(maintenanceCacheKey, session.platform_role === "admin");
      };
      void loadStatus()
        .then((status) => {
          if (!status) return;
          if (current) {
            runtimeMaintenanceByUser.set(maintenanceCacheKey, {
              status,
              fetchedAt: Date.now(),
            });
            setMaintenanceSnapshot({ userKey: maintenanceCacheKey, status });
          }
        })
        .catch(() => {
          // Keep the app usable if the status check itself has a transient error;
          // authenticated API routes still enforce maintenance server-side.
          if (current) {
            const fallbackStatus: RuntimeMaintenanceStatus = {
              maintenance_mode: false,
              maintenance_message: "",
              is_admin: session.platform_role === "admin",
              planned_maintenance_message: "",
              planned_maintenance_starts_at: null,
              planned_maintenance_ends_at: null,
            };
            runtimeMaintenanceByUser.set(maintenanceCacheKey, {
              status: fallbackStatus,
              fetchedAt: Date.now(),
            });
            setMaintenanceSnapshot({ userKey: maintenanceCacheKey, status: fallbackStatus });
          }
        });
    };
    refreshAvailability();
    const timer = window.setInterval(refreshAvailability, 30_000);
    return () => {
      current = false;
      window.clearInterval(timer);
    };
  }, [session, maintenanceCacheKey, isHomePath, queryClient]);

  useEffect(() => {
    if (!session.access_token) return;
    let current = true;
    const cached = planByWorkspace.get(planCacheKey);
    if (!cached) setVerifiedPlan(null);
    else setVerifiedPlan(cached.plan);
    if (cached && Date.now() - cached.fetchedAt < PLAN_CACHE_MS) {
      return () => {
        current = false;
      };
    }
    const loadPlan = async () => {
      return queryClient.fetchQuery({
        queryKey: workspaceQueryKey(session, "/plan-usage"),
        queryFn: () => fetchPlanUsage(session.access_token),
      });
    };
    const critical = isPriorityWorkspace(pathname);
    const start = () => {
      void loadPlan().then((usage) => {
        if (!usage) return;
        const plan = String(usage.plan || "").trim();
        if (current && plan) {
          planByWorkspace.set(planCacheKey, { plan, fetchedAt: Date.now() });
          setVerifiedPlan(plan);
        }
      })
      .catch(() => {
        // Keep the sign-in snapshot if the usage endpoint is temporarily unavailable.
      });
    };
    const cancel = critical ? afterWorkspaceReady(pathname, start) : (start(), () => {});
    return () => {
      current = false;
      cancel();
    };
  }, [session, planCacheKey, queryClient, pathname]);

  if (session.platform_role !== "admin" && maintenanceStatus?.maintenance_mode) {
    return (
      <main className="cv-maintenance-checking" role="main">
        <section className="cv-maintenance-card" aria-labelledby="cv-maintenance-heading">
          <span className="cv-maintenance-mark" aria-hidden="true">C</span>
          <p className="cv-eyebrow">Scheduled maintenance</p>
          <h1 id="cv-maintenance-heading">We’re improving Cadivor.</h1>
          <p className="cv-maintenance-message">
            {maintenanceStatus.maintenance_message || "Cadivor is undergoing scheduled maintenance. Please try again shortly."}
          </p>
          <div className="cv-maintenance-assurance">
            <strong>Your engineering data is safe.</strong>
            <span>Your workspace and saved analyses will be available again when service is restored.</span>
          </div>
          <p className="cv-maintenance-contact">
            Please check back shortly. For a launch blocker, contact{" "}
            <a href="mailto:beta@cadivor.com?subject=Cadivor%20Beta%20Blocker">beta@cadivor.com</a>.
          </p>
          <button
            type="button"
            className="cv-button"
            onClick={async () => {
              try {
                if (!session.access_token) return;
                await logout(session.access_token);
              } catch {
                // Always clear local session even if revoke fails.
              }
              clearSession();
              router.replace("/login");
            }}
          >
            Sign out
          </button>
        </section>
      </main>
    );
  }

  function onSearch(event: FormEvent) {
    event.preventDefault();
    const q = search.trim();
    if (!q) return;
    router.push(`/find-replacement?q=${encodeURIComponent(q)}`);
  }

  return (
    <div className="cv-shell">
      <aside className={`cv-rail ${styles.rail}${navOpen ? " is-open" : ""}`} aria-label="Workspace navigation">
        <div className={styles.pinnedTop}>
          <BrandLink href="/" ariaLabel="Cadivor workspace home" />
          <div className="cv-nav-create">
            <Link href="/bom-analyzer" prefetch={false} className="cv-button primary cv-btn-block" onClick={() => setNavOpen(false)}>
              <Icon name="plus" />
              New BOM analysis
            </Link>
          </div>
        </div>

        <nav className={`cv-nav cv-nav-scroll ${styles.navigation}`} aria-label="Primary">
          {SIDEBAR_GROUPS.map((group, index) => {
            const expanded = !!expandedGroups[group.label];
            const groupId = `sidebar-group-${index}`;
            const items = group.items;
            return (
              <div className={styles.group} key={group.label}>
                <button
                  type="button"
                  className={styles.groupToggle}
                  aria-expanded={expanded}
                  aria-controls={groupId}
                  onClick={() => toggleGroup(group.label)}
                >
                  <span>{group.label}</span>
                  <span className={styles.chevron} aria-hidden="true">▾</span>
                </button>
                <div id={groupId} hidden={!expanded}>
                  {items.map((item) => {
                    const active = item.id === "decisions" && pathname === "/engineering-decisions"
                      ? true : item.href === "/"
                      ? pathname === "/"
                      : pathname === item.href || pathname.startsWith(`${item.href}/`);
                    return (
                      <Link
                        key={item.href}
                        href={item.href}
                        prefetch={false}
                        onMouseEnter={() => { if (!active && item.href !== "/procurement") router.prefetch(item.href); }}
                        onFocus={() => { if (!active && item.href !== "/procurement") router.prefetch(item.href); }}
                        className={active ? "active" : undefined}
                        aria-current={active ? "page" : undefined}
                        onClick={() => { markSidebarNavigation(item.href); setNavOpen(false); }}
                      >
                        <Icon name={NAV_ICONS[item.id] || "spark"} />
                        <span>{item.label}</span>
                      </Link>
                    );
                  })}
                  {group.label === "Portfolio & Admin" && session.platform_role === "admin" ? (
                    <Link
                      href="/admin"
                      prefetch={false}
                      className={pathname.startsWith("/admin") ? "active" : undefined}
                      aria-current={pathname.startsWith("/admin") ? "page" : undefined}
                      onClick={() => setNavOpen(false)}
                    >
                      <Icon name="shield" />
                      <span>Admin</span>
                    </Link>
                  ) : null}
                </div>
              </div>
            );
          })}
        </nav>

        <div className={`cv-rail-bottom ${styles.accountFooter}`}>
          <Link href="/settings" prefetch={false} className={styles.workspaceLink} onClick={() => setNavOpen(false)}>
            <span>Workspace</span>
            <strong>{workspaceDisplayName(session.workspace)}</strong>
            <small>{subscriptionLabel}</small>
          </Link>
          <button
            type="button"
            className="cv-signout"
            disabled={!session.access_token}
            onClick={async () => {
              try {
                if (session.access_token) {
                  await logout(session.access_token);
                }
              } catch {
                // Always clear local session even if revoke fails.
              }
              clearSession();
              router.replace("/login");
            }}
          >
            Sign out
          </button>
        </div>
      </aside>

      {navOpen ? (
        <button
          type="button"
          className="cv-nav-scrim"
          aria-label="Close navigation"
          onClick={() => setNavOpen(false)}
        />
      ) : null}

      <div className="cv-column">
        <header className="cv-topbar">
          <button
            type="button"
            className="cv-button cv-nav-toggle"
            onClick={() => setNavOpen((v) => !v)}
            aria-label="Open navigation"
          >
            <Icon name="menu" />
          </button>
          <div className="cv-crumb">
            <span>Workspace</span>
            <span aria-hidden>·</span>
            <strong>{title}</strong>
          </div>
          <form className="cv-top-search" onSubmit={onSearch} role="search">
            <Icon name="search" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search parts, decisions, reports"
              aria-label="Search workspace"
            />
          </form>
          <div className="cv-topbar-actions">
            <Link href="/monitoring" prefetch={false} className="cv-icon-btn" aria-label="Open monitoring" title="Open monitoring">
              <Icon name="bell" />
            </Link>
            <div className="cv-user-chip" title={session.email}>
              <span className="cv-avatar" aria-hidden="true">
                {initials}
              </span>
              <span className="cv-user-copy">
                <strong>{session.email}</strong>
                <span>{planLabel === "Subscription inactive" ? planLabel : `${planLabel} plan`}</span>
              </span>
            </div>
          </div>
        </header>
        <main className="cv-main">
          <ServiceNotices
            status={maintenanceStatus ? {
              maintenance_mode: maintenanceStatus.maintenance_mode,
              maintenance_message: maintenanceStatus.maintenance_message,
              planned_maintenance_message: maintenanceStatus.planned_maintenance_message || "",
              planned_maintenance_starts_at: maintenanceStatus.planned_maintenance_starts_at || null,
              planned_maintenance_ends_at: maintenanceStatus.planned_maintenance_ends_at || null,
            } : null}
          />
          {children}
        </main>
        {backgroundReady?.result?.analysis_id ? (
          <aside className="cv-bom-complete-toast" role="status" aria-live="polite">
            <div className="cv-bom-complete-toast-mark" aria-hidden="true">✓</div>
            <div className="cv-bom-complete-toast-copy">
              <strong>BOM Analysis Ready</strong>
              <span>{backgroundReady.bomName || backgroundReady.fileName} is ready to review.</span>
              <Link
                href={`/reports/${encodeURIComponent(backgroundReady.result.analysis_id)}`}
                onClick={() => {
                  clearFinishedAnalyzeJob(session);
                  setBackgroundReady(null);
                }}
              >
                View Report <span aria-hidden="true">→</span>
              </Link>
            </div>
            <button
              className="cv-bom-complete-toast-close"
              type="button"
              aria-label="Dismiss analysis notification"
              onClick={() => setBackgroundReady(null)}
            >
              ×
            </button>
          </aside>
        ) : backgroundRunning ? (
          <aside className="cv-bom-complete-toast cv-bom-running-toast" role="status" aria-live="polite">
            <div className="cv-bom-complete-toast-mark cv-bom-running-toast-mark" aria-hidden="true">↻</div>
            <div className="cv-bom-complete-toast-copy">
              <strong>Analysis running in background</strong>
              <span>
                {backgroundRunning.bomName || backgroundRunning.fileName} ·{" "}
                {backgroundRunning.progress?.percent ?? 0}% ·{" "}
                {backgroundRunning.progress?.processed ?? 0} of{" "}
                {backgroundRunning.progress?.total ?? 0} components checked ·{" "}
                {backgroundRunning.progress?.active_count ?? 0} checks active.
              </span>
              <span>
                {backgroundRunning.progress?.status_message || "Supplier checks are running."}
              </span>
              <Link href="/bom-analyzer">
                View live progress <span aria-hidden="true">→</span>
              </Link>
            </div>
          </aside>
        ) : backgroundFailed ? (
          <aside className="cv-bom-complete-toast cv-bom-failed-toast" role="status" aria-live="polite">
            <div className="cv-bom-complete-toast-mark cv-bom-failed-toast-mark" aria-hidden="true">!</div>
            <div className="cv-bom-complete-toast-copy">
              <strong>BOM analysis needs attention</strong>
              <span>{backgroundFailed.error || backgroundFailed.progress?.status_message || "The analysis could not be completed."}</span>
              <Link href="/bom-analyzer">
                Review analysis <span aria-hidden="true">→</span>
              </Link>
            </div>
            <button
              className="cv-bom-complete-toast-close"
              type="button"
              aria-label="Dismiss analysis notification"
              onClick={() => setBackgroundFailed(null)}
            >
              ×
            </button>
          </aside>
        ) : null}
      </div>
    </div>
  );
}

