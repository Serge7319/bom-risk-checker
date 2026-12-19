"use client";

import Link from "next/link";
import { Suspense, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";

function EngineeringDecisionsRedirect() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const analysisId = (searchParams.get("analysis_id") || "").trim();

  useEffect(() => {
    router.replace(analysisId
      ? `/reports/${encodeURIComponent(analysisId)}?panel=decisions`
      : "/decisions");
  }, [analysisId, router]);

  return <main className="cv-page"><section className="cv-card pad" role="status">
    <h1 className="cv-card-title">Engineering decisions now live with each BOM</h1>
    <p className="cv-card-subtitle">Opening this BOM’s governance panel. Choose a saved report to review its decision history, share records, and invite approvers.</p>
    <Link className="cv-button primary" href={analysisId ? `/reports/${encodeURIComponent(analysisId)}?panel=decisions` : "/decisions"}>Open saved BOMs</Link>
  </section></main>;
}

export default function EngineeringDecisionsPage() {
  return <Suspense fallback={<main className="cv-page"><p role="status">Opening BOM decisions…</p></main>}><EngineeringDecisionsRedirect /></Suspense>;
}
