"use client";

import { useEffect, useState } from "react";
import { useRequireSession } from "@/lib/session";
import { workspaceWaterfall } from "@/lib/workspaceWaterfall";

export function PreviewSetup({ message }: { message?: string }) {
  const session = useRequireSession();
  const [error, setError] = useState(message || "");
  const [busy, setBusy] = useState(false);
  async function enable() {
    if (!session || busy) return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/procurement-ssr-session", {
        method: "POST", credentials: "same-origin",
        headers: { Authorization: "Bearer " + session.access_token },
      });
      if (!response.ok) throw new Error("The preview session could not be verified. Sign in again or try the standard workspace.");
      window.location.replace(window.location.pathname + window.location.search);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The preview could not be opened.");
      setBusy(false);
    }
  }
  return <main className="cv-cost-page"><section className="cv-card pad">
    <h1>Procurement server-rendered preview</h1>
    <p>Enable a secure, temporary preview session on this browser.</p>
    {error && <p role="alert">{error}</p>}
    <button className="cv-button primary" disabled={!session || busy} onClick={() => void enable()}>
      {busy ? "Verifying session…" : "Open preview"}
    </button>{" "}<a className="cv-button secondary" href="/procurement">Standard workspace</a>
  </section></main>;
}

export function PreviewTiming({ server }: { server: Record<string, number | null> }) {
  const [trace, setTrace] = useState<unknown>(null);
  useEffect(() => {
    let second = 0;
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => {
        const data = { hydratedReadyMs: Math.round(performance.now()), server, ...workspaceWaterfall() };
        setTrace(data);
        console.info("[cadivor-ssr-waterfall]", JSON.stringify(data));
      });
    });
    return () => { cancelAnimationFrame(first); cancelAnimationFrame(second); };
  }, [server]);
  return <details className="cv-card pad"><summary>Preview timing details</summary>
    <pre style={{ overflowX: "auto", fontSize: 12 }}>{trace ? JSON.stringify(trace, null, 2) : "Collecting timings…"}</pre>
  </details>;
}
