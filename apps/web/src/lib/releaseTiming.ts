"use client";

import { useLayoutEffect } from "react";
import { isPriorityWorkspace, markWorkspaceReady } from "@/lib/workspaceReady";
import { workspaceWaterfall } from "@/lib/workspaceWaterfall";

// Opt in with ?releaseTiming=1. Measurements stay in this browser's console.
function enabled(): boolean {
  if (typeof window === "undefined") return false;
  try {
    const choice = new URLSearchParams(window.location.search).get("releaseTiming");
    if (choice === "1") window.sessionStorage.setItem("cadivor-release-timing", "1");
    if (choice === "0") window.sessionStorage.removeItem("cadivor-release-timing");
    return window.sessionStorage.getItem("cadivor-release-timing") === "1";
  } catch {
    return false;
  }
}

// Record only timing values and route categories, never report IDs or tokens.
function workspaceReadTimings(since = 0) {
  const metrics = new Set(["auth_ms", "auth_supabase_user", "auth_runtime_check", "auth_identity",
    "auth_account_wait", "auth_membership", "auth_total", "db_query_ms", "db_checkout",
    "compute_ms", "app", "proxy_upstream"]);
  return (performance.getEntriesByType("resource") as PerformanceResourceTiming[])
    .filter(entry => {
      if (entry.startTime < since) return false;
      const pathname = new URL(entry.name).pathname;
      return ["/api/procurement-summary", "/api/report-directory", "/api/report-summary"].includes(pathname);
    })
    .map(entry => {
      const pathname = new URL(entry.name).pathname;
      const route = pathname === "/api/procurement-summary" ? "procurement" :
        pathname === "/api/report-directory" ? "directory" : "report";
      return {
        route, startMs: Math.round(entry.startTime), endMs: Math.round(entry.responseEnd),
        durationMs: Math.round(entry.duration),
        proxyRoute: (entry.serverTiming || []).find(item => item.name === "proxy_route")?.description || null,
        serverTiming: Object.fromEntries((entry.serverTiming || []).filter(item => metrics.has(item.name))
          .map(item => [item.name, Math.round(item.duration)])),
      };
    });
}

export function markSidebarNavigation(path: string): void {
  if (!enabled() || window.location.pathname === path) return;
  for (const entry of performance.getEntriesByType("mark")) {
    if (entry.name.startsWith("cadivor:sidebar:")) performance.clearMarks(entry.name);
  }
  const name = "cadivor:sidebar:" + path;
  performance.clearMarks(name);
  performance.mark(name);
}

export function useReleaseTiming(path: string, ready: boolean): void {
  useLayoutEffect(() => {
    if (!ready || !isPriorityWorkspace(path)) return;
    let second = 0;
    const first = window.requestAnimationFrame(() => {
      second = window.requestAnimationFrame(() => markWorkspaceReady(path));
    });
    return () => { window.cancelAnimationFrame(first); window.cancelAnimationFrame(second); };
  }, [path, ready]);
  useLayoutEffect(() => {
    if (!ready || !enabled()) return;
    let frame = 0;
    let secondFrame = 0;
    frame = window.requestAnimationFrame(() => {
      secondFrame = window.requestAnimationFrame(() => {
        const markName = "cadivor:sidebar:" + path;
        const mark = performance.getEntriesByName(markName, "mark").at(-1);
        const navigation = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
        if (mark) {
          console.info("[cadivor-release-timing]", JSON.stringify({
            kind: "sidebar", path, readyMs: Math.round(performance.now() - mark.startTime),
            workspaceReads: workspaceReadTimings(mark.startTime),
          }));
          performance.clearMarks(markName);
        } else if (navigation && new URL(navigation.name).pathname === path) {
          const readyMs = Math.round(performance.now());
          const assets = (performance.getEntriesByType("resource") as PerformanceResourceTiming[])
            .filter(entry => new URL(entry.name).origin === window.location.origin &&
              /\.(js|css)(?:\?|$)/.test(entry.name));
          const mark = (name: string) => performance.getEntriesByName("cadivor:" + name, "mark").at(-1)?.startTime;
          const fetchStart = mark("home-fetch-start");
          const fetchHeaders = mark("home-fetch-headers");
          const parsed = mark("home-data-parsed");
          const hydrated = mark("home-hydrated");
          const homeResource = (performance.getEntriesByType("resource") as PerformanceResourceTiming[])
            .filter(entry => {
              const url = new URL(entry.name);
              return url.pathname === "/api/home-dashboard" && url.searchParams.get("view") !== "summary";
            }).at(-1);
          const serverTiming = Object.fromEntries((homeResource?.serverTiming || [])
            .filter(entry => ["supabase_user", "identity", "account_wait", "membership", "billing_wait", "auth_total", "dashboard_db", "dashboard_data"].includes(entry.name))
            .map(entry => [entry.name, Math.round(entry.duration)]));
          const workspaceReads = workspaceReadTimings();
          const measurement = {
            kind: "document", path, readyMs, workspaceReads,
            homeFetchMs: fetchStart != null && fetchHeaders != null ? Math.round(fetchHeaders - fetchStart) : null,
            homeParsedMs: parsed == null ? null : Math.round(parsed),
            homeHydratedMs: hydrated == null ? null : Math.round(hydrated),
            navigationType: navigation.type, documentTransferBytes: navigation.transferSize,
            documentResponseMs: Math.round(navigation.responseEnd),
            ttfbMs: Math.round(navigation.responseStart),
            domContentLoadedMs: Math.round(navigation.domContentLoadedEventEnd),
            assetsTransferred: assets.filter(entry => entry.transferSize > 0).length,
            assetsCached: assets.filter(entry => entry.transferSize === 0).length,
            serverTiming,
          };
          console.info("[cadivor-release-timing]", JSON.stringify(measurement));
          if (path === "/procurement") {
            console.info("[cadivor-workspace-waterfall]", JSON.stringify(workspaceWaterfall()));
          }
          // Opt-in diagnostics make the exact readiness measurement visible
          // during a manual release check. No account data is included.
          if (path !== "/") return;
          const panel = document.getElementById("cadivor-release-timing") || document.createElement("output");
          panel.id = "cadivor-release-timing";
          panel.setAttribute("aria-label", "Release timing");
          panel.style.cssText = "position:fixed;bottom:12px;right:12px;z-index:9999;background:#0f172a;color:white;padding:8px 12px;border-radius:8px;font:12px monospace";
          panel.textContent = `Home ready: ${readyMs}ms · fetch: ${measurement.homeFetchMs ?? "?"}ms · hydrated: ${measurement.homeHydratedMs ?? "?"}ms · data: ${measurement.homeParsedMs ?? "?"}ms · assets: ${measurement.assetsTransferred} new / ${measurement.assetsCached} cached · server: ${JSON.stringify(serverTiming)}`;
          if (!panel.isConnected) document.body.appendChild(panel);
        }
      });
    });
    return () => {
      window.cancelAnimationFrame(frame);
      window.cancelAnimationFrame(secondFrame);
    };
  }, [path, ready]);
}

/** Measure a local simulation control through the next paint without recording its value. */
export function measureSimulationChange(path: string, control: string): void {
  if (!enabled()) return;
  const start = performance.now();
  window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
    console.info("[cadivor-release-timing]", JSON.stringify({
      kind: "simulation-paint", path, control, paintMs: Math.round(performance.now() - start),
    }));
  }));
}

/** Measure the first usable workspace summary separately from the full evidence view. */
export function useHomeSummaryTiming(ready: boolean): void {
  useLayoutEffect(() => {
    if (!ready || !enabled()) return;
    let second = 0;
    const first = window.requestAnimationFrame(() => {
      second = window.requestAnimationFrame(() => {
        const mark = performance.getEntriesByName("cadivor:sidebar:/", "mark").at(-1);
        const readyMs = Math.round(performance.now() - (mark?.startTime || 0));
        performance.mark("cadivor:home-summary-ready");
        console.info("[cadivor-release-timing]", JSON.stringify({ kind: "home-summary", readyMs }));
        if (!mark) {
          const panel = document.getElementById("cadivor-home-summary-timing") || document.createElement("output");
          panel.id = "cadivor-home-summary-timing";
          panel.style.cssText = "position:fixed;bottom:48px;right:12px;z-index:9999;background:#0f172a;color:white;padding:8px 12px;border-radius:8px;font:12px monospace";
          panel.textContent = `Home summary: ${readyMs}ms`;
          if (!panel.isConnected) document.body.appendChild(panel);
        }
      });
    });
    return () => { window.cancelAnimationFrame(first); window.cancelAnimationFrame(second); };
  }, [ready]);
}

/** Track an on-demand detail view separately from the initial page render. */
export function markWorkspaceDetailOpen(view: string): void {
  if (!enabled()) return;
  const name = "cadivor:detail:" + view;
  performance.clearMarks(name);
  performance.mark(name);
}

export function useWorkspaceDetailTiming(view: string, ready: boolean): void {
  useLayoutEffect(() => {
    if (!ready || !enabled()) return;
    const name = "cadivor:detail:" + view;
    const mark = performance.getEntriesByName(name, "mark").at(-1);
    if (!mark) return;
    let second = 0;
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => {
        console.info("[cadivor-release-timing]", JSON.stringify({
          kind: "detail", view, readyMs: Math.round(performance.now() - mark.startTime),
        }));
        performance.clearMarks(name);
      });
    });
    return () => { cancelAnimationFrame(first); cancelAnimationFrame(second); };
  }, [view, ready]);
}
