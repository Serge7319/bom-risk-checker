"use client";

import { useLayoutEffect } from "react";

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
          }));
          performance.clearMarks(markName);
        } else if (navigation && new URL(navigation.name).pathname === path) {
          console.info("[cadivor-release-timing]", JSON.stringify({
            kind: "document", path, readyMs: Math.round(performance.now()),
            navigationType: navigation.type, documentTransferBytes: navigation.transferSize,
            documentResponseMs: Math.round(navigation.responseEnd),
            ttfbMs: Math.round(navigation.responseStart),
            domContentLoadedMs: Math.round(navigation.domContentLoadedEventEnd),
          }));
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
