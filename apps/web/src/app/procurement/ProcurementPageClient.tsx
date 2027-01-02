"use client";

import { lazy, Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { ProcurementSummary } from "@/components/ProcurementSummary";
import { EvidenceNotice, LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import { fetchProcurementSummary, type ProcurementSummaryWorkspace } from "@/lib/api";
import { cachedProcurementSummary, defaultProcurementAnalysis, rememberProcurementAnalysis } from "@/lib/procurementNavigation";
import { useRequireSession } from "@/lib/session";
import { useWorkspaceSession } from "@/components/WorkspaceSessionProvider";
import { markProcurementSsrAvailable, procurementBrowserFingerprint, syncProcurementSsrSession } from "@/lib/procurementSsrClient";
import { afterWorkspaceReady } from "@/lib/workspaceReady";
import type { ProcurementSsrInitial } from "@/lib/procurementSsrTypes";
import { markWorkspaceDetailOpen, useReleaseTiming } from "@/lib/releaseTiming";
import { PAGE_META } from "@/lib/routes";
import type { ProcurementOpenAction } from "@/components/ProcurementWorkspace";

// The full quote editor and buying tools are loaded when the user opens them.
const FullWorkspace = lazy(() => import("@/components/ProcurementWorkspace").then(module => ({ default: module.ProcurementWorkspace })));

function ProcurementPageInner({ initial }: { initial: ProcurementSsrInitial | null }) {
  const session = useRequireSession();
  const { initialized } = useWorkspaceSession();
  const router = useRouter();
  const search = useSearchParams();
  const requestedId = (search.get("analysis_id") || "").trim();
  const [result, setResult] = useState<ProcurementSummaryWorkspace | null>(initial?.data || null);
  const [boundToken, setBoundToken] = useState<string | null>(null);
  const [ssrMatched, setSsrMatched] = useState(false);
  const [error, setError] = useState("");
  const [action, setAction] = useState<ProcurementOpenAction | null>(null);
  const [loading, setLoading] = useState(!initial);
  useEffect(() => {
    if (!session) return;
    let active = true;
    const id = defaultProcurementAnalysis(session, undefined, requestedId);
    const load = async () => {
      const fingerprint = initial ? await procurementBrowserFingerprint(session.access_token) : null;
      if (!active) return;
      const matches = Boolean(initial && fingerprint === initial.fingerprint &&
        (!id || id === initial.data.analysis_id || (requestedId && !initial.data.requested_analysis_available)));
      if (matches && initial) {
        setResult(initial.data);
        setBoundToken(session.access_token);
        setSsrMatched(!initial.needsCookie);
        if (!initial.needsCookie) markProcurementSsrAvailable();
        setLoading(false);
        setError("");
        setAction(null);
        if (initial.data.analysis_id) rememberProcurementAnalysis(session, initial.data.analysis_id);
        if (requestedId && !initial.data.requested_analysis_available) {
          router.replace(initial.data.analysis_id ? "/procurement?analysis_id=" + encodeURIComponent(initial.data.analysis_id) : "/procurement");
        }
        return;
      }
      const cached = cachedProcurementSummary(session.access_token, id || undefined);
      setResult(cached || null);
      setBoundToken(cached ? session.access_token : null);
      setSsrMatched(false);
      setLoading(!cached);
      setError("");
      setAction(null);
      try {
        const first = await fetchProcurementSummary(session.access_token, id || undefined);
        if (!active) return;
        if (!first.summary || first.summary.requires_full) {
          setAction({});
          return;
        }
        setResult(first);
        setBoundToken(session.access_token);
        if (first.analysis_id) rememberProcurementAnalysis(session, first.analysis_id);
        if (requestedId && !first.requested_analysis_available) {
          router.replace(first.analysis_id ? "/procurement?analysis_id=" + encodeURIComponent(first.analysis_id) : "/procurement");
        }
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Procurement data could not be loaded.");
      } finally {
        if (active) setLoading(false);
      }
    };
    void load();
    return () => { active = false; };
  }, [session, requestedId, router, initial]);
  useEffect(() => {
    if (!session || boundToken !== session.access_token || !result?.summary || loading || action || ssrMatched) return;
    return afterWorkspaceReady("/procurement", () => { void syncProcurementSsrSession(session.access_token); });
  }, [session, boundToken, result, loading, action, ssrMatched]);
  const visibleResult = !initialized && initial ? initial.data :
    session && boundToken === session.access_token ? result : null;
  useReleaseTiming("/procurement", Boolean(visibleResult?.summary) && !loading && !action);
  // The server renders with a token-free display session. No Shell network
  // effects run until the browser's real session has been restored.
  const shellSession = session || (!initialized ? initial?.displaySession : null);
  if (!shellSession) return null;
  if (action && session) return <Suspense fallback={<Shell session={session}><LoadingCard label="Loading buying workspace…" /></Shell>}>
    <FullWorkspace initialAction={action} />
  </Suspense>;
  const id = visibleResult?.analysis_id || requestedId;
  const withId = (path: string) => id ? path + "?analysis_id=" + encodeURIComponent(id) : path;
  return <Shell session={shellSession}>
    <div className="cv-cost-page cv-procurement-page">
      <PageHeader meta={PAGE_META.procurement} actions={<div className="cv-page-head-actions">
        <PrimaryLink href={id ? "/bom-analyzer?source_analysis_id=" + encodeURIComponent(id) : "/bom-analyzer"}>
          {id ? "Analyze this BOM again" : "Run new BOM analysis"}
        </PrimaryLink>
        <SecondaryLink href={withId("/cost-optimization")}>Cost optimization</SecondaryLink>
        <SecondaryLink href={withId("/compare-parts")}>Compare alternatives</SecondaryLink>
      </div>} />
      <EvidenceNotice gap={visibleResult?.summary?.gap} />
      {(loading || !visibleResult && !error) && <LoadingCard label="Loading procurement coverage…" />}
      {error && <div className="cv-error">{error}</div>}
      {!loading && visibleResult?.summary && <ProcurementSummary summary={visibleResult.summary} reports={visibleResult.reports || []}
        analysisId={visibleResult.analysis_id || ""} loading={false} onOpen={value => { markWorkspaceDetailOpen("procurement"); setAction(value || {}); }}
        onAnalysis={next => {
          if (next === id) return;
          setResult(null);
          setLoading(true);
          router.replace(next ? "/procurement?analysis_id=" + encodeURIComponent(next) : "/procurement");
        }} />}
      {!loading && visibleResult && !visibleResult.summary && <button className="cv-button secondary" onClick={() => setAction({})}>Open full buying workspace</button>}
    </div>
  </Shell>;
}

export default function ProcurementPageClient({ initial }: { initial: ProcurementSsrInitial | null }) {
  return <Suspense fallback={<LoadingCard label="Loading procurement…" />}><ProcurementPageInner initial={initial} /></Suspense>;
}
