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
import { markWorkspaceDetailOpen, useReleaseTiming } from "@/lib/releaseTiming";
import { PAGE_META } from "@/lib/routes";
import type { ProcurementOpenAction } from "@/components/ProcurementWorkspace";

// The full quote editor and buying tools are loaded when the user opens them.
const FullWorkspace = lazy(() => import("@/components/ProcurementWorkspace").then(module => ({ default: module.ProcurementWorkspace })));

function ProcurementPageInner() {
  const session = useRequireSession();
  const router = useRouter();
  const search = useSearchParams();
  const requestedId = (search.get("analysis_id") || "").trim();
  const [result, setResult] = useState<ProcurementSummaryWorkspace | null>(null);
  const [error, setError] = useState("");
  const [action, setAction] = useState<ProcurementOpenAction | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    if (!session) return;
    let active = true;
    const id = defaultProcurementAnalysis(session, undefined, requestedId);
    const cached = cachedProcurementSummary(session.access_token, id || undefined);
    setResult(cached || null);
    setLoading(!cached);
    setError("");
    setAction(null);
    void fetchProcurementSummary(session.access_token, id || undefined).then(first => {
      if (!active) return;
      if (!first.summary || first.summary.requires_full) {
        setAction({});
        return;
      }
      setResult(first);
      if (first.analysis_id) rememberProcurementAnalysis(session, first.analysis_id);
      if (requestedId && !first.requested_analysis_available) {
        router.replace(first.analysis_id ? "/procurement?analysis_id=" + encodeURIComponent(first.analysis_id) : "/procurement");
      }
    }).catch(err => {
      if (active) setError(err instanceof Error ? err.message : "Procurement data could not be loaded.");
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [session, requestedId, router]);
  useReleaseTiming("/procurement", Boolean(result?.summary) && !loading && !action);
  if (!session) return null;
  if (action) return <Suspense fallback={<Shell session={session}><LoadingCard label="Loading buying workspace…" /></Shell>}>
    <FullWorkspace initialAction={action} />
  </Suspense>;
  const id = result?.analysis_id || requestedId;
  const withId = (path: string) => id ? path + "?analysis_id=" + encodeURIComponent(id) : path;
  return <Shell session={session}>
    <div className="cv-cost-page cv-procurement-page">
      <PageHeader meta={PAGE_META.procurement} actions={<div className="cv-page-head-actions">
        <PrimaryLink href={id ? "/bom-analyzer?source_analysis_id=" + encodeURIComponent(id) : "/bom-analyzer"}>
          {id ? "Analyze this BOM again" : "Run new BOM analysis"}
        </PrimaryLink>
        <SecondaryLink href={withId("/cost-optimization")}>Cost optimization</SecondaryLink>
        <SecondaryLink href={withId("/compare-parts")}>Compare alternatives</SecondaryLink>
      </div>} />
      <EvidenceNotice gap={result?.summary?.gap} />
      {loading && <LoadingCard label="Loading procurement coverage…" />}
      {error && <div className="cv-error">{error}</div>}
      {!loading && result?.summary && <ProcurementSummary summary={result.summary} reports={result.reports || []}
        analysisId={result.analysis_id || ""} loading={false} onOpen={value => { markWorkspaceDetailOpen("procurement"); setAction(value || {}); }}
        onAnalysis={next => {
          if (next === id) return;
          setResult(null);
          setLoading(true);
          router.replace(next ? "/procurement?analysis_id=" + encodeURIComponent(next) : "/procurement");
        }} />}
      {!loading && result && !result.summary && <button className="cv-button secondary" onClick={() => setAction({})}>Open full buying workspace</button>}
    </div>
  </Shell>;
}

export default function ProcurementPage() {
  return <Suspense fallback={<LoadingCard label="Loading procurement…" />}><ProcurementPageInner /></Suspense>;
}
