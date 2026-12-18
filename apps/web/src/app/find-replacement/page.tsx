"use client";

import styles from "./find-replacement.module.css";

import Link from "next/link";
import { FormEvent, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import { cleanUserText } from "@/lib/display";
import { findReplacement } from "@/lib/api";
import {
  shouldShowIdentityDisambiguation,
  shouldShowIdentityRetryButton,
} from "@/lib/findReplacementIdentity";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";

function providerRawCatalogCount(state: Record<string, unknown>): number | null {
  // Catalog-only: never infer from explicit_count / lead_count / generic totals.
  if (state.catalog_raw_count !== undefined && state.catalog_raw_count !== null) {
    const raw = Number(state.catalog_raw_count);
    return Number.isFinite(raw) && raw >= 0 ? raw : null;
  }
  if (state.catalog_count !== undefined && state.catalog_count !== null) {
    const raw = Number(state.catalog_count);
    return Number.isFinite(raw) && raw >= 0 ? raw : null;
  }
  return null;
}

function providerRetainedCatalogCount(state: Record<string, unknown>): number | null {
  if (state.catalog_retained_count === undefined || state.catalog_retained_count === null) {
    return null;
  }
  const retained = Number(state.catalog_retained_count);
  return Number.isFinite(retained) && retained >= 0 ? retained : null;
}

function providerExplicitSubstitutionCount(state: Record<string, unknown>): number | null {
  // Honor explicit_retained_count when present — including zero. Never fall back
  // to raw explicit_count once retained has been computed.
  if (state.explicit_retained_count !== undefined && state.explicit_retained_count !== null) {
    const retained = Number(state.explicit_retained_count);
    return Number.isFinite(retained) && retained >= 0 ? retained : null;
  }
  const explicit = Number(state.explicit_count);
  return Number.isFinite(explicit) && explicit >= 0 ? explicit : null;
}

function lifecycleBadgeTone(value: unknown, conflict = false): string {
  if (conflict) return "amber";
  const normalized = String(value || "").trim().toLowerCase();
  if (normalized.includes("replacement suggested")) return "green";
  if (/(obsolete|discontinued|end of life|\beol\b)/.test(normalized)) return "red";
  if (/(nrnd|not recommended)/.test(normalized)) return "amber";
  if (normalized === "active") return "blue";
  return "gray";
}

function fitBadgeTone(value: unknown): string {
  const normalized = String(value || "").trim().toLowerCase();
  if (/(different component family|incompatible|known mismatch)/.test(normalized)) return "red";
  if (/\bqualified\b/.test(normalized) && !/not qualified|qualification required/.test(normalized)) return "green";
  if (/not qualified|qualification required|supplier-listed candidate/.test(normalized)) return "amber";
  return "gray";
}

function isReportedConflict(value: unknown): boolean {
  return value === true || ["1", "true", "yes"].includes(String(value || "").trim().toLowerCase());
}

function supplierLifecycleConflict(
  row: Record<string, unknown>,
  supplierOffers: Array<Record<string, unknown>>,
): boolean {
  if (isReportedConflict(row.lifecycle_conflict)) return true;
  if (String(row.lifecycle_status || "").toLowerCase().includes("conflict")) return true;
  const knownStatuses = new Set(
    supplierOffers
      .map((offer) => String(offer.lifecycle_status || "").trim().toLowerCase())
      .filter((status) => status && !["unknown", "not stated", "not reported"].includes(status)),
  );
  return knownStatuses.size > 1;
}

const AUTHORITATIVE_FIT_MARKERS = [
  "manufacturer-datasheet",
  "uploaded-manufacturer-datasheet",
  "datasheet-backed",
  "engineering-verified",
  "authoritative fit",
  "authoritative-fit",
];

function candidateHasAuthoritativeFitEvidence(row: Record<string, unknown>): boolean {
  if (
    row.authoritative_fit_evidence === true
    || row.engineering_fit_verified === true
    || row.datasheet_fit_verified === true
  ) {
    return true;
  }
  const evidenceText = [
    "evidence_class",
    "Evidence Class",
    "fit_evidence",
    "Fit Evidence",
    "fit",
    "Fit",
    "Evidence Source",
    "evidence_source",
    "Recommendation",
    "rationale",
  ]
    .map((key) => String(row[key] || ""))
    .join(" ")
    .toLowerCase();
  return AUTHORITATIVE_FIT_MARKERS.some((marker) => evidenceText.includes(marker));
}

function candidateHasVerifiedFit(row: Record<string, unknown>): boolean {
  const fitText = ["fit", "Fit", "disposition", "Candidate Disposition"]
    .map((key) => String(row[key] || ""))
    .join(" ")
    .toLowerCase();
  // Fit status wins: never treat "not qualified" / "qualification required" as verified.
  if (fitText.includes("not qualified") || fitText.includes("qualification required")) {
    return false;
  }
  let claimsCompatible = false;
  for (const key of ["classification", "Classification", "category", "Category", "fit", "Fit"]) {
    const value = String(row[key] || "").trim().toLowerCase();
    if (!value) continue;
    if (value === "compatible" || value === "verified direct substitute") {
      claimsCompatible = true;
      break;
    }
    if (value.startsWith("compatible ")) {
      claimsCompatible = true;
      break;
    }
  }
  // Compatible / verified-direct classification alone is not enough.
  return claimsCompatible && candidateHasAuthoritativeFitEvidence(row);
}

function candidateListHeading(candidates: Array<Record<string, unknown>>): string {
  if (!candidates.length) return "Replacement candidates";
  if (candidates.some((row) => candidateHasVerifiedFit(row))) {
    return "Verified replacements";
  }
  return "Supplier-listed candidates";
}

function searchOutcomeLabel(
  outcome: unknown,
  explicitLabel?: unknown,
  candidates?: Array<Record<string, unknown>>,
): string {
  const provided = String(explicitLabel || "").trim();
  const verified = Array.isArray(candidates)
    ? candidates.some((row) => candidateHasVerifiedFit(row))
    : false;
  // Never keep a "Verified…" banner when no candidate carries Compatible fit evidence.
  if (
    provided
    && /verified replacements found/i.test(provided)
    && Array.isArray(candidates)
    && !verified
  ) {
    return "Supplier-listed candidates found — fit unverified";
  }
  if (provided) return provided;
  const key = String(outcome || "").trim();
  if (key === "success" || key === "candidates_found") {
    return verified
      ? "Verified replacements found"
      : "Supplier-listed candidates found — fit unverified";
  }
  if (key === "partial_success") {
    return verified
      ? "Partial success — verified replacements found"
      : "Partial success — fit unverified";
  }
  const labels: Record<string, string> = {
    catalog_leads_only: "No verified replacement; catalog leads available",
    partial_supplier_results: "Partial supplier results",
    no_results: "No results",
    failure: "Search failed",
    identity_ambiguous: "Could not verify manufacturer identity",
    unable_to_confirm: "Unable to confirm a replacement",
  };
  return labels[key] || key;
}

function providerOutcomeLabel(state: Record<string, unknown>): string {
  const values = ["lookup", "catalog", "substitutions", "family_search", "parametric_search"].map(
    (key) => String(state[key] || "").toLowerCase(),
  );
  const rawCount = providerRawCatalogCount(state);
  const retainedCount = providerRetainedCatalogCount(state);
  const explicitCount = providerExplicitSubstitutionCount(state);
  if (values.some((value) => value === "not_configured")) return "Not configured";
  if (values.some((value) => value === "timeout")) return "Timed out";
  if (values.some((value) => value === "error" || value === "rate_limited")) return "Failed";
  if (values.some((value) => value === "part_not_found" || value === "no_results")) {
    return "No results";
  }
  const parts: string[] = [];
  if (rawCount !== null && rawCount > 0) {
    if (retainedCount !== null && retainedCount !== rawCount) {
      parts.push(`${rawCount} raw catalog matches · ${retainedCount} retained`);
    } else {
      parts.push(`${rawCount} raw catalog matches`);
    }
  }
  if (explicitCount !== null && explicitCount > 0) {
    parts.push(
      `${explicitCount} supplier substitution${explicitCount === 1 ? "" : "s"}`,
    );
  } else if (
    explicitCount === 0
    && Number(state.explicit_count) > 0
  ) {
    // Zero retained must stay visible when raw substitutions were filtered out.
    parts.push("0 retained supplier substitutions");
  }
  if (parts.length) return parts.join("; ");
  if (
    values.some(
      (value) =>
        value === "ok" || value === "available" || value === "searched" || value === "partial",
    )
  ) {
    // Catalog fields present and zero → honest empty catalog; do not invent matches.
    if (rawCount === 0) return "Searched — no results";
    return "Searched — no results";
  }
  return "Searched";
}

function providerHasRawCatalogMatches(outcome: string): boolean {
  return /\d+\s+raw catalog matches/i.test(outcome) || /returned \d+ leads/i.test(outcome);
}

function compareHref(
  partA: string,
  partB?: string | string[],
  analysisId?: string,
  opts?: {
    manufacturerA?: string;
    manufacturerB?: string | string[];
  },
) {
  const query = new URLSearchParams({ part_a: partA });
  const manufacturerA = String(opts?.manufacturerA || "").trim();
  if (manufacturerA) query.set("manufacturer_a", manufacturerA);
  const candidates = Array.isArray(partB)
    ? partB
    : partB
      ? [partB]
      : [];
  const manufacturersB = Array.isArray(opts?.manufacturerB)
    ? opts?.manufacturerB || []
    : opts?.manufacturerB
      ? [opts.manufacturerB]
      : [];
  candidates.slice(0, 4).forEach((candidate, index) => {
    const mpn = candidate.trim();
    if (!mpn) return;
    query.append("part_b", mpn);
    const brand = String(manufacturersB[index] || "").trim();
    // Keep manufacturer_b aligned with each part_b (including empty slots) so
    // multi-candidate handoffs preserve per-side identity independently.
    query.append("manufacturer_b", brand);
  });
  // Only attach BOM context when this search was opened from a valid BOM row.
  if (analysisId) query.set("analysis_id", analysisId);
  return `/compare-parts?${query.toString()}`;
}

function FindReplacementInner() {
  const session = useRequireSession();
  const search = useSearchParams();
  const [mpn, setMpn] = useState("");
  const [manufacturer, setManufacturer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const [selectedCandidates, setSelectedCandidates] = useState<string[]>([]);
  const autoSearchedQuery = useRef("");

  // Explicit BOM-row link only — never reuse last-analysis localStorage for this tool.
  const bomId = (search.get("bomId") || "").trim();
  const bomAnalysisId = (search.get("analysis_id") || bomId).trim();
  const accessToken = session?.access_token || "";
  const workspaceQuery = (search.get("q") || "").trim();
  const queryMpn = (search.get("mpn") || search.get("part") || workspaceQuery).trim();
  const queryManufacturer = (search.get("manufacturer") || "").trim();
  const autoSearch = search.get("autoSearch") === "true";

  const runSearch = useCallback(async (requestedMpn: string, requestedManufacturer: string) => {
    const cleanMpn = requestedMpn.trim();
    const cleanManufacturer = requestedManufacturer.trim();
    if (!accessToken || !cleanMpn) return;
    setMpn(cleanMpn);
    setManufacturer(cleanManufacturer);
    setBusy(true);
    setError("");
    setResult(null);
    setSelectedCandidates([]);
    try {
      const data = await findReplacement(accessToken, {
        mpn: cleanMpn,
        manufacturer: cleanManufacturer || undefined,
        // Standalone: MPN (+ optional manufacturer) only.
        // analysis_id only when the page was opened from a BOM-row link.
        analysis_id: bomAnalysisId || null,
      });
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search failed");
    } finally {
      setBusy(false);
    }
  }, [accessToken, bomAnalysisId]);

  useEffect(() => {
    if (queryMpn || queryManufacturer) {
      setMpn(queryMpn);
      setManufacturer(queryManufacturer);
    }
  }, [queryMpn, queryManufacturer]);

  useEffect(() => {
    const requested = workspaceQuery || (autoSearch ? queryMpn : "");
    if (!requested || !accessToken) return;
    const requestKey = `${requested.toLocaleLowerCase()}\n${queryManufacturer.toLocaleLowerCase()}\n${bomAnalysisId}`;
    if (autoSearchedQuery.current === requestKey) return;
    autoSearchedQuery.current = requestKey;
    void runSearch(requested, queryManufacturer);
  }, [workspaceQuery, queryMpn, autoSearch, queryManufacturer, bomAnalysisId, accessToken, runSearch]);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    await runSearch(mpn, manufacturer);
  }

  if (!session) return null;
  const candidates = (result?.candidates || []) as Array<Record<string, unknown>>;
  const unclassifiedLeads = (result?.unclassified_leads || []) as Array<Record<string, unknown>>;
  const unfilteredLeads = (result?.unfiltered_leads || []) as Array<Record<string, unknown>>;
  const original = (result?.original || {}) as Record<string, unknown>;
  const identityReviewOnly = Boolean(result?.identity_review_only);
  const hasSeparatedLeads = unclassifiedLeads.length > 0 || unfilteredLeads.length > 0;
  // Compare Parts inherits BOM context only when the API confirmed bom_context.
  const compareAnalysisId = result?.bom_context
    ? String(
        (result.bom_context as Record<string, unknown>).analysis_id ||
          result.analysis_id ||
          bomAnalysisId ||
          "",
      )
    : "";
  // Part A identity for Compare handoff: resolved original, else requested brand.
  const compareManufacturerA = String(
    original.manufacturer
      || result?.requested_manufacturer
      || manufacturer
      || "",
  ).trim();
  const manufacturerForCandidate = (candMpn: string) => {
    const row = [...candidates, ...unclassifiedLeads, ...unfilteredLeads].find(
      (item) => String(item.mpn || "").trim() === candMpn.trim(),
    );
    return String(row?.manufacturer || "").trim();
  };
  function bomReturnHref(candidate?: string, maker = "") {
    if (!bomAnalysisId) return "";
    const query = new URLSearchParams();
    if (candidate) {
      query.set("resolve_mpn", queryMpn || mpn);
      query.set("candidate_mpn", candidate);
      if (maker) query.set("candidate_manufacturer", maker);
    } else if (queryMpn) {
      query.set("resolve_mpn", queryMpn);
    }
    return `/reports/${encodeURIComponent(bomAnalysisId)}?${query.toString()}`;
  }
  function returnAction(candidate: string, row: Record<string, unknown>) {
    if (!bomId || !candidate) return null;
    return <Link className="cv-link-button" href={bomReturnHref(candidate, String(row.manufacturer || "").trim())}>
      Use in BOM Comparison →
    </Link>;
  }
  const contextNotice = String(result?.context_unavailable || "").trim();
  const discovery = (result?.discovery || {}) as Record<string, unknown>;
  const providerStatus = (discovery.providers || {}) as Record<string, Record<string, unknown>>;
  const providerFailures = Array.isArray(discovery.provider_failures)
    ? (discovery.provider_failures as Array<Record<string, unknown>>)
    : Array.isArray(result?.provider_failures)
      ? (result?.provider_failures as Array<Record<string, unknown>>)
      : [];
  const providerRows = Object.entries(providerStatus).map(([name, state]) => ({
    name,
    outcome: providerOutcomeLabel(state || {}),
    message: String((state || {}).message || "").trim(),
  }));

  return (
    <Shell session={session}>
      <PageHeader
        meta={PAGE_META.replacement}
        actions={
          <>
            <PrimaryLink href="/compare-parts">Compare Parts</PrimaryLink>
            <SecondaryLink href="/bom-analyzer">BOM Analyzer</SecondaryLink>
          </>
        }
      />

      {bomId && bomAnalysisId ? <div className="cv-evidence-context" style={{ marginBottom: 12 }}>
        <Link href={bomReturnHref()}>← Back to BOM Resolution</Link>
        {queryMpn ? ` · ${queryMpn}` : ""}
      </div> : null}
      <form className="cv-card pad" onSubmit={onSubmit}>
        <p className="cv-card-subtitle" style={{ marginBottom: 14 }}>
          Search by manufacturer part number without a prior BOM analysis. When
          you open this page from a BOM row, the part is prefilled. BOM context
          is optional.
        </p>
        <div className="cv-form-grid">
          <div className="cv-field">
            <label htmlFor="replacement-mpn">Manufacturer part number</label>
            <input
              id="replacement-mpn"
              value={mpn}
              onChange={(e) => setMpn(e.target.value)}
              placeholder="e.g. LM358DR"
              required
            />
          </div>
          <div className="cv-field">
            <label htmlFor="replacement-mfr">Manufacturer (required for dual-source MPNs)</label>
            <input
              id="replacement-mfr"
              value={manufacturer}
              onChange={(e) => setManufacturer(e.target.value)}
              placeholder="e.g. Texas Instruments"
            />
          </div>
        </div>
        <div style={{ marginTop: 14 }}>
          <button className="cv-button primary" type="submit" disabled={busy}>
            {busy ? "Searching…" : "Find candidates"}
          </button>
        </div>
      </form>

      {busy ? <LoadingCard label="Searching the part catalog…" /> : null}
      {error ? <div className="cv-error">{error}</div> : null}

      {result ? (
        <>
          {shouldShowIdentityDisambiguation(result) ? (
            <section className="cv-card pad" style={{ marginBottom: 14 }} role="status" data-testid="identity-disambiguation">
              <h3 className="cv-card-title">
                {identityReviewOnly
                  ? "Manufacturer identity unverified"
                  : String(result.identity_status || "").toLowerCase() === "ambiguous"
                    ? "Manufacturer identity required"
                    : "Manufacturer lineage context"}
              </h3>
              <p className="cv-card-subtitle">
                {cleanUserText(result.detail || result.gap) ||
                  (identityReviewOnly
                    ? "Catalog leads below are review-only. Typed manufacturer text is not identity proof — retry with a supplier-confirmed brand when available."
                    : `${mpn} is offered by more than one manufacturer with official product evidence. Choose the intended brand before reviewing replacements.`)}
              </p>
              <div style={{ display: "grid", gap: 10, marginTop: 12 }}>
                {((result.identity_choices || []) as Array<Record<string, unknown>>).map((choice) => {
                  const choiceMfr = String(choice.manufacturer || "");
                  const typedMfr = String(manufacturer || result.requested_manufacturer || "").trim();
                  // Review-only: allow escalating to a different lineage/supplier brand;
                  // repeating the same unverified typed brand would re-trap the user.
                  const showRetry = shouldShowIdentityRetryButton({
                    identityReviewOnly,
                    typedManufacturer: typedMfr,
                    choiceManufacturer: choiceMfr,
                  });
                  return (
                    <div
                      key={choiceMfr || String(choice.canonical || "")}
                      className="cv-card pad"
                      style={{ boxShadow: "none" }}
                    >
                      <strong>{choiceMfr || "Manufacturer"}</strong>
                      <p className="cv-small-note" style={{ marginTop: 4 }}>
                        {cleanUserText(choice.note) || "Official product evidence available."}
                      </p>
                      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
                        {showRetry ? (
                        <button
                          type="button"
                          className="cv-button primary"
                          data-testid={`identity-retry-${choiceMfr || "brand"}`}
                          onClick={() => {
                            setManufacturer(choiceMfr);
                            void (async () => {
                              if (!session) return;
                              setBusy(true);
                              setError("");
                              try {
                                const data = await findReplacement(session.access_token, {
                                  mpn,
                                  manufacturer: choiceMfr,
                                  analysis_id: bomAnalysisId || null,
                                });
                                setResult(data);
                              } catch (err) {
                                setError(err instanceof Error ? err.message : "Search failed");
                              } finally {
                                setBusy(false);
                              }
                            })();
                          }}
                        >
                          {identityReviewOnly
                            ? `Retry search as ${choiceMfr || "this manufacturer"}`
                            : String(choice.note_source || "") === "lineage"
                              ? `Search catalog leads for ${choiceMfr || "this manufacturer"}`
                              : `Use ${choiceMfr || "this manufacturer"}`}
                        </button>
                        ) : null}
                        {choice.product_url ? (
                          <a
                            className="cv-button"
                            href={String(choice.product_url)}
                            target="_blank"
                            rel="noreferrer"
                          >
                            Open product page
                          </a>
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          ) : null}
          <section className={`cv-card pad ${styles.original}`}>
            <h3 className="cv-card-title">Original part</h3>
            <p className="cv-card-subtitle">
              {String(original.mpn || result.requested_mpn || mpn)}
              {original.manufacturer ? ` · ${String(original.manufacturer)}` : ""}
              {original.description ? ` · ${cleanUserText(original.description)}` : ""}
            </p>
            <p className="cv-small-note" style={{ marginTop: 8 }}>
              Lifecycle: {String(original.lifecycle_status || "Unknown")}
              {original.lifecycle_conflict ? " · conflicting supplier records" : ""}
            </p>
            {Array.isArray(original.lifecycle_evidence) && original.lifecycle_evidence.length ? (
              <ul className="cv-small-note" style={{ marginTop: 6, paddingLeft: 18 }}>
                {(original.lifecycle_evidence as Array<Record<string, unknown>>).slice(0, 4).map((row, index) => (
                  <li key={index}>
                    {cleanUserText(row.source) || "Supplier"}: {cleanUserText(row.status || row.normalized_status) || "status not recorded"}
                    {row.retrieved_at ? ` (${String(row.retrieved_at)})` : ""}
                  </li>
                ))}
              </ul>
            ) : null}
            {result.bom_context ? (
              <p className="cv-small-note" style={{ marginTop: 8 }}>
                Prefill linked to a saved BOM analysis in this workspace.
              </p>
            ) : (
              <p className="cv-small-note" style={{ marginTop: 8 }}>
                Standalone search — no BOM required.
              </p>
            )}
            {contextNotice ? (
              <p className="cv-small-note" role="status" style={{ marginTop: 8 }}>
                {contextNotice}
              </p>
            ) : null}
          </section>

          {(providerRows.length || providerFailures.length) ? (
            <section className="cv-card pad" style={{ marginBottom: 14 }} data-testid="replacement-provider-status">
              <h3 className="cv-card-title">Provider search outcomes</h3>
              <p className="cv-card-subtitle">
                Leads stay unverified until datasheet evidence supports qualification. Provider coverage does not imply Compatible fit.
              </p>
              <div className="cv-table-wrap" style={{ marginTop: 12 }}>
                <table className="cv-table">
                  <thead>
                    <tr>
                      <th>Provider</th>
                      <th>Outcome</th>
                      <th>Detail</th>
                    </tr>
                  </thead>
                  <tbody>
                    {providerRows.map((row) => (
                      <tr key={row.name}>
                        <td><strong>{row.name}</strong></td>
                        <td>{row.outcome}</td>
                        <td>{cleanUserText(row.message) || "—"}</td>
                      </tr>
                    ))}
                    {providerFailures.map((row, index) => (
                      <tr key={`failure-${index}`}>
                        <td><strong>{cleanUserText(row.provider || row.source) || "Provider"}</strong></td>
                        <td>{cleanUserText(row.status || row.outcome) || "Failed"}</td>
                        <td>{cleanUserText(row.message || row.detail) || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {result.search_outcome || result.search_outcome_label ? (
                <p className="cv-small-note" style={{ marginTop: 10 }} data-testid="search-outcome-label">
                  Search outcome:{" "}
                  {searchOutcomeLabel(
                    result.search_outcome,
                    result.search_outcome_label,
                    candidates as Array<Record<string, unknown>>,
                  )}
                </p>
              ) : null}
              {String(discovery.catalog_filter_summary || "").trim() ? (
                <p className="cv-small-note" style={{ marginTop: 6 }} data-testid="catalog-filter-summary">
                  {String(discovery.catalog_filter_summary)}
                </p>
              ) : null}
            </section>
          ) : null}

          {candidates.length || hasSeparatedLeads ? (
            <>
              <section className="cv-card pad">
                <h3 className="cv-card-title">{candidateListHeading(candidates)}</h3>
                <p className="cv-card-subtitle">
                  Same-family candidates returned by search. These are not drop-in approvals — fit stays unconfirmed until datasheet evidence is reviewed.
                </p>
                {candidates.length ? (
                  <div style={{ marginTop: 12 }}>
                    <div className="cv-small-note" role="note" style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6, marginBottom: 10 }}>
                      <span>Lifecycle colors (supplier status only):</span>
                      <span className="cv-badge green">Replacement suggested</span>
                      <span className="cv-badge blue">Active</span>
                      <span className="cv-badge amber">NRND / conflicting</span>
                      <span className="cv-badge red">Discontinued / obsolete</span>
                      <span className="cv-badge gray">Unknown</span>
                      <span style={{ marginLeft: 6 }}>Fit:</span>
                      <span className="cv-badge green">Qualified on reviewed evidence</span>
                      <span className="cv-badge amber">Qualification required</span>
                      <span className="cv-badge red">Known family mismatch</span>
                      <span className="cv-badge gray">Not established</span>
                    </div>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        gap: 12,
                        alignItems: "center",
                        marginBottom: 10,
                        flexWrap: "wrap",
                      }}
                    >
                      <p className="cv-small-note" style={{ margin: 0 }}>
                        Select 3–4 candidates for one multi-alternate matrix, or compare one at a time.
                        Selection never implies drop-in compatibility.
                      </p>
                      <Link
                        className={`cv-button secondary${selectedCandidates.length < 2 ? " disabled" : ""}`}
                        href={
                          selectedCandidates.length
                            ? compareHref(
                                String(result.requested_mpn || mpn),
                                selectedCandidates.slice(0, 4),
                                compareAnalysisId || undefined,
                                {
                                  manufacturerA: compareManufacturerA,
                                  manufacturerB: selectedCandidates
                                    .slice(0, 4)
                                    .map((cand) => manufacturerForCandidate(cand)),
                                },
                              )
                            : "#"
                        }
                        aria-disabled={selectedCandidates.length < 2}
                        onClick={(event) => {
                          if (selectedCandidates.length < 2) event.preventDefault();
                        }}
                      >
                        Compare selected ({Math.min(4, selectedCandidates.length)})
                      </Link>
                    </div>
                    <div className={`cv-table-wrap cv-table-wrap--replacement ${styles.candidateWrap}`}>
                    <table className={`cv-table cv-table-replacement cv-table-replacement--candidates ${styles.candidateTable}`}>
                      <thead>
                        <tr>
                          <th>Candidate</th>
                          <th>Manufacturer</th>
                          <th>Lifecycle</th>
                          <th>Supplier listing data</th>
                          <th>Fit status</th>
                          <th>Evidence to verify</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {candidates.map((row) => {
                          const cand = String(row.mpn || "");
                          const missingBits = ((row.missing_evidence || []) as string[]).filter(Boolean);
                          const supplierOffers = Array.isArray(row.supplier_offers)
                            ? row.supplier_offers as Array<Record<string, unknown>>
                            : [];
                          const lifecycleConflict = supplierLifecycleConflict(row, supplierOffers);
                          const lifecycleLabel = lifecycleConflict
                            ? "Conflicting supplier data"
                            : String(row.lifecycle_status || "Unknown");
                          const lifecycleTone = lifecycleBadgeTone(lifecycleLabel, lifecycleConflict);
                          const fitValue = String(row.fit || "not qualified");
                          const fitLabel = fitValue.replace(/_/g, " ");
                          const fitTone = fitBadgeTone(fitValue);
                          const checked = selectedCandidates.includes(cand);
                          return (
                            <tr key={cand}>
                              <td className="cv-mpn-cell" data-label="Candidate">
                                <label style={{ display: "flex", gap: 8, alignItems: "flex-start" }}>
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() => {
                                      setSelectedCandidates((current) => {
                                        if (current.includes(cand)) {
                                          return current.filter((item) => item !== cand);
                                        }
                                        if (current.length >= 4) return current;
                                        return [...current, cand];
                                      });
                                    }}
                                    aria-label={`Select ${cand} for multi-alternate compare`}
                                  />
                                  <span>
                                    <strong>{cand}</strong>
                                  </span>
                                </label>
                                {cleanUserText(row.rationale) ? (
                                  <details className={styles.detail}>
                                    <summary>Rationale</summary>
                                    <div className={styles.detailBody}>{cleanUserText(row.rationale)}</div>
                                  </details>
                                ) : null}
                              </td>
                              <td data-label="Manufacturer">
                                <span className="cv-table-value">{String(row.manufacturer || "—")}</span>
                              </td>
                              <td data-label="Lifecycle">
                                <span
                                  className={`cv-table-value cv-badge ${lifecycleTone}`}
                                  title="Supplier lifecycle status is separate from electrical, package, and qualification fit."
                                >
                                  {lifecycleLabel}
                                </span>
                              </td>
                              <td data-label="Supplier listing data">
                                {supplierOffers.length ? (
                                  <details className={styles.detail}>
                                    <summary>{supplierOffers.length} supplier listing{supplierOffers.length === 1 ? "" : "s"}</summary>
                                    <div className={styles.detailBody}>
                                      {supplierOffers.map((offer, offerIndex) => {
                                        const stock = offer.stock == null ? "Stock not returned" : `${String(offer.stock)} in stock`;
                                        const price = offer.unit_price == null
                                          ? "Price not returned"
                                          : `${offer.currency ? `${String(offer.currency)} ` : ""}${Number(offer.unit_price).toFixed(4)} / unit`;
                                        const leadTimeStatus = String(offer.lead_time_status || "").trim();
                                        const leadTime = leadTimeStatus === "withheld-obsolete"
                                          ? "Lead time withheld — obsolete listing"
                                          : leadTimeStatus === "withheld-lifecycle-conflict"
                                            ? "Lead time withheld — lifecycle conflict"
                                            : offer.lead_time_weeks == null
                                              ? "Lead time not returned"
                                              : `${String(offer.lead_time_weeks)} weeks`;
                                        const offerLifecycle = String(offer.lifecycle_status || "Unknown");
                                        const offerLifecycleConflict = isReportedConflict(offer.lifecycle_conflict);
                                        return (
                                          <div key={`${String(offer.source || "supplier")}-${offerIndex}`}>
                                            <strong>{String(offer.source || "Supplier")}</strong>
                                            <div>{stock} · {price} · {leadTime}</div>
                                            <div>
                                              Lifecycle: <span className={`cv-badge ${lifecycleBadgeTone(offerLifecycle, offerLifecycleConflict)}`}>
                                                {offerLifecycleConflict ? "Conflicting supplier data" : offerLifecycle}
                                              </span>
                                            </div>
                                            <div>
                                              {offer.retrieved_at ? `Checked ${String(offer.retrieved_at)}` : "Check time not recorded"}
                                              {offer.product_url ? <> · <a href={String(offer.product_url)} target="_blank" rel="noreferrer">Open listing</a></> : " · Listing link unavailable"}
                                            </div>
                                          </div>
                                        );
                                      })}
                                    </div>
                                  </details>
                                ) : <span className="cv-small-note">No listings saved</span>}
                              </td>
                              <td className="cv-fit-cell" data-label="Fit status">
                                <span className={`cv-table-value cv-badge ${fitTone}`}>
                                  {fitLabel}
                                </span>
                              </td>
                              <td className="cv-evidence-cell" data-label="Evidence to verify">
                                {missingBits.length ? (
                                  <details className={styles.detail}>
                                    <summary>{missingBits.length} item{missingBits.length === 1 ? "" : "s"} to verify</summary>
                                    <div className={styles.detailBody}>{missingBits.join("; ")}</div>
                                  </details>
                                ) : <span className="cv-table-value">—</span>}
                              </td>
                              <td className="cv-table-action" data-label="Action">
                                <span className={`cv-table-value ${styles.actions}`}>
                                  <Link
                                    href={compareHref(
                                      String(result.requested_mpn || mpn),
                                      cand,
                                      compareAnalysisId || undefined,
                                      {
                                        manufacturerA: compareManufacturerA,
                                        manufacturerB: String(row.manufacturer || "").trim(),
                                      },
                                    )}
                                  >
                                    Compare →
                                  </Link>
                                  {returnAction(cand, row)}
                                </span>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                    </div>
                  </div>
                ) : (
                  <p className="cv-small-note" style={{ marginTop: 12 }}>
                    No same-family alternatives were returned. Catalog leads are listed separately below when present — that is not the same as having no search results.
                  </p>
                )}
              </section>
              {unclassifiedLeads.length ? (
                <section className="cv-card pad">
                  <h3 className="cv-card-title">Catalog leads · unclassified</h3>
                  <p className="cv-card-subtitle">
                    Catalog hits without confirmed component-family evidence. Shown separately from qualified alternatives — not substitutes until family is classified.
                  </p>
                  <div className="cv-table-wrap cv-table-wrap--replacement" style={{ marginTop: 12 }}>
                    <table className="cv-table cv-table-replacement cv-table-replacement--leads">
                      <thead>
                        <tr>
                          <th>Lead</th>
                          <th>Manufacturer</th>
                          <th>Fit status</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {unclassifiedLeads.map((row) => {
                          const cand = String(row.mpn || "");
                          const fitLabel = String(
                            row.fit ||
                              "not qualified — component family not classified from available evidence",
                          ).replace(/_/g, " ");
                          return (
                            <tr key={`unclassified-${cand}`}>
                              <td className="cv-mpn-cell" data-label="Lead">
                                <strong>{cand}</strong>
                                <div className="cv-small-note">{cleanUserText(row.rationale)}</div>
                              </td>
                              <td data-label="Manufacturer">
                                <span className="cv-table-value">{String(row.manufacturer || "—")}</span>
                              </td>
                              <td className="cv-fit-cell" data-label="Fit status">
                                <span className="cv-table-value cv-badge amber">{fitLabel}</span>
                              </td>
                              <td className="cv-table-action" data-label="Action">
                                <span className="cv-table-value">
                                  <Link
                                    href={compareHref(
                                      String(result.requested_mpn || mpn),
                                      cand,
                                      compareAnalysisId || undefined,
                                      {
                                        manufacturerA: compareManufacturerA,
                                        manufacturerB: String(row.manufacturer || "").trim(),
                                      },
                                    )}
                                  >
                                    Compare →
                                  </Link>
                                  {returnAction(cand, row)}
                                </span>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </section>
              ) : null}
              {unfilteredLeads.length ? (
                <section className="cv-card pad">
                  <h3 className="cv-card-title">Catalog leads · cross-family</h3>
                  <p className="cv-card-subtitle">
                    Distributor keyword hits from a different component family. Catalog leads only — not qualified alternatives and not compatible by default.
                  </p>
                  <div className="cv-table-wrap cv-table-wrap--replacement" style={{ marginTop: 12 }}>
                    <table className="cv-table cv-table-replacement cv-table-replacement--leads">
                      <thead>
                        <tr>
                          <th>Lead</th>
                          <th>Manufacturer</th>
                          <th>Fit status</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {unfilteredLeads.map((row) => {
                          const cand = String(row.mpn || "");
                          const fitLabel = String(
                            row.fit || "not qualified — different component family",
                          ).replace(/_/g, " ");
                          return (
                            <tr key={`lead-${cand}`}>
                              <td className="cv-mpn-cell" data-label="Lead">
                                <strong>{cand}</strong>
                                <div className="cv-small-note">{cleanUserText(row.rationale)}</div>
                              </td>
                              <td data-label="Manufacturer">
                                <span className="cv-table-value">{String(row.manufacturer || "—")}</span>
                              </td>
                              <td className="cv-fit-cell" data-label="Fit status">
                                <span className="cv-table-value cv-badge amber">{fitLabel}</span>
                              </td>
                              <td className="cv-table-action" data-label="Action">
                                <span className="cv-table-value">
                                  <Link
                                    href={compareHref(
                                      String(result.requested_mpn || mpn),
                                      cand,
                                      compareAnalysisId || undefined,
                                      {
                                        manufacturerA: compareManufacturerA,
                                        manufacturerB: String(row.manufacturer || "").trim(),
                                      },
                                    )}
                                  >
                                    Compare →
                                  </Link>
                                  {returnAction(cand, row)}
                                </span>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </section>
              ) : null}
            </>
          ) : (
            <section className="cv-card pad">
              <h3 className="cv-card-title">
                {providerRows.some((row) => providerHasRawCatalogMatches(row.outcome))
                  ? "Catalog leads returned — none qualified"
                  : "Unable to confirm a replacement"}
              </h3>
              <p className="cv-card-subtitle">
                {providerRows.some((row) => providerHasRawCatalogMatches(row.outcome))
                  ? "Providers returned raw catalog matches, but fewer (or none) were retained after manufacturer, lineage, product type, family, and duplicate filters. Provider coverage does not imply compatibility. Review provider outcomes above and manufacturer documentation before changing the design."
                  : "No qualified alternatives or catalog leads were returned in this search. That is not proof that no substitute exists — check manufacturer documentation and authorized distributors before changing the design."}
              </p>
              <div style={{ marginTop: 12 }}>
                <SecondaryLink
                  href={compareHref(mpn, undefined, compareAnalysisId || undefined, {
                    manufacturerA: compareManufacturerA || manufacturer || undefined,
                  })}
                >
                  Open Compare Parts
                </SecondaryLink>
              </div>
            </section>
          )}
        </>
      ) : null}
    </Shell>
  );
}

export default function FindReplacementPage() {
  return (
    <Suspense fallback={null}>
      <FindReplacementInner />
    </Suspense>
  );
}

