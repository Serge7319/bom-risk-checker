"use client";

import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { EmptyState } from "@/components/EmptyState";
import { Shell } from "@/components/Shell";
import { EvidenceNotice, LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink } from "@/components/PageHeader";
import {
  createCostOptimizationDecision,
  downloadCostOptimizationPlan,
  fetchCostOptimization,
  listCostOptimizationDecisions,
  listReports,
  type CostOptimizationDecision,
} from "@/lib/api";
import { cleanUserText, userFacingLabel } from "@/lib/display";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";

type CostRow = Record<string, unknown>;

function analysisLabel(row: CostRow) {
  const project = userFacingLabel(row.project_name, "");
  const bom = userFacingLabel(row.bom_name || row.filename, "");
  const revision = userFacingLabel(row.revision, "");
  const title = [project, bom].filter(Boolean).join(" · ") || "Saved analysis";
  return revision ? `${title} (rev ${revision})` : title;
}

function formatNumber(value: unknown, digits = 2) {
  if (value === null || value === undefined || String(value).trim() === "") return "—";
  const amount = typeof value === "number" ? value : Number(String(value).replace(/,/g, ""));
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: digits }).format(amount);
}

function formatMoney(value: unknown, currency: unknown, digits = 2) {
  if (value === null || value === undefined || String(value).trim() === "") return "—";
  const code = String(currency || "").trim().toUpperCase();
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: /^[A-Z]{3}$/.test(code) ? code : "USD",
      minimumFractionDigits: 2,
      maximumFractionDigits: digits,
    }).format(amount);
  } catch {
    return `${code || "Currency"} ${formatNumber(amount, digits)}`;
  }
}

function formatDate(value: unknown) {
  const raw = String(value || "").trim();
  const dateOnly = raw.match(/^(\d{4}-\d{2}-\d{2})$/);
  if (dateOnly) {
    const date = new Date(`${dateOnly[1]}T00:00:00.000Z`);
    if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== dateOnly[1]) {
      return "Date unavailable";
    }
    return date.toLocaleDateString(undefined, { timeZone: "UTC" });
  }
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? "Date unavailable" : date.toLocaleDateString();
}

function costDecisionKey(opportunityId: string, adjustment: unknown) {
  const amount = Number(adjustment || 0);
  return `${opportunityId}:${Number.isFinite(amount) ? amount.toFixed(8) : "0"}`;
}

function adjustmentAmount(value: unknown) {
  const amount = Number(value || 0);
  return Number.isFinite(amount) ? Math.max(0, amount) : 0;
}

function CostOptimizationInner() {
  const session = useRequireSession();
  const router = useRouter();
  const searchParams = useSearchParams();
  const requestedAnalysisId = useMemo(
    () => (searchParams.get("analysis_id") || "").trim(),
    [searchParams],
  );
  const [qty, setQty] = useState(100);
  const [targetCost, setTargetCost] = useState("");
  const [data, setData] = useState<CostRow | null>(null);
  const [reports, setReports] = useState<CostRow[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [selectedAnalysisId, setSelectedAnalysisId] = useState("");
  const [decisions, setDecisions] = useState<CostOptimizationDecision[]>([]);
  const [decisionOpportunity, setDecisionOpportunity] = useState<CostRow | null>(null);
  const [decisionReviewer, setDecisionReviewer] = useState("");
  const [decisionRationale, setDecisionRationale] = useState("");
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [decisionError, setDecisionError] = useState("");
  const [decisionMessage, setDecisionMessage] = useState("");
  const [optimizeFor, setOptimizeFor] = useState("balanced");
  const [selectedOpportunityIds, setSelectedOpportunityIds] = useState<string[]>([]);
  const [adjustmentByOpportunity, setAdjustmentByOpportunity] = useState<Record<string, string>>({});
  const [planModalOpen, setPlanModalOpen] = useState(false);
  const [planBusy, setPlanBusy] = useState(false);
  const [planError, setPlanError] = useState("");
  const [planMessage, setPlanMessage] = useState("");
  const [exportBusy, setExportBusy] = useState<"xlsx" | "pdf" | null>(null);
  const [exportError, setExportError] = useState("");

  async function load(buildQuantity: number, analysisId: string, unitTarget = targetCost) {
    if (!session || !analysisId) {
      setData(null);
      setBusy(false);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const parsedTarget = Number(unitTarget);
      const result = await fetchCostOptimization(session.access_token, {
        analysisId,
        buildQuantity,
        targetUnitCost: Number.isFinite(parsedTarget) && parsedTarget > 0 ? parsedTarget : undefined,
      });
      setData(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cost analysis could not load.");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!session) return;
    let active = true;
    setBusy(true);
    setError("");
    const requestedOptimization = requestedAnalysisId
      ? fetchCostOptimization(session.access_token, {
          analysisId: requestedAnalysisId,
          buildQuantity: qty,
          targetUnitCost: Number.isFinite(Number(targetCost)) && Number(targetCost) > 0
            ? Number(targetCost)
            : undefined,
        })
          .then((result) => ({ ok: true as const, result }))
          .catch((error) => ({ ok: false as const, error }))
      : Promise.resolve(null);
    Promise.all([listReports(session.access_token), requestedOptimization])
      .then(async ([{ reports: reportRows }, prefetched]) => {
        if (!active) return;
        const available = ((reportRows || []) as CostRow[])
          .filter((row) => String(row.id || "").trim())
          .sort((a, b) => {
            const aTime = new Date(String(a.created_at || "")).getTime() || 0;
            const bTime = new Date(String(b.created_at || "")).getTime() || 0;
            return bTime - aTime;
          });
        setReports(available);
        const chosen = available.some((row) => String(row.id) === requestedAnalysisId)
          ? requestedAnalysisId
          : String(available[0]?.id || "");
        setSelectedAnalysisId(chosen);
        if (!chosen) {
          setData(null);
          setBusy(false);
          return;
        }
        if (chosen === requestedAnalysisId && prefetched) {
          if (prefetched.ok) {
            setData(prefetched.result);
          } else {
            setError(prefetched.error instanceof Error
              ? prefetched.error.message
              : "Cost analysis could not load.");
          }
          setBusy(false);
          return;
        }
        const parsedTarget = Number(targetCost);
        try {
          const result = await fetchCostOptimization(session.access_token, {
            analysisId: chosen,
            buildQuantity: qty,
            targetUnitCost: Number.isFinite(parsedTarget) && parsedTarget > 0 ? parsedTarget : undefined,
          });
          if (active) setData(result);
        } catch (err) {
          if (active) setError(err instanceof Error ? err.message : "Cost analysis could not load.");
        } finally {
          if (active) setBusy(false);
        }
      })
      .catch((err) => {
        if (active) {
          setReports([]);
          setError(err instanceof Error ? err.message : "Saved analyses could not load.");
          setBusy(false);
        }
      });
    return () => { active = false; };
    // Load the report directory when the selected BOM in the URL changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, requestedAnalysisId]);

  useEffect(() => {
    if (!session || !selectedAnalysisId) {
      setDecisions([]);
      return;
    }
    let active = true;
    listCostOptimizationDecisions(session.access_token, selectedAnalysisId)
      .then(({ decisions: rows }) => { if (active) setDecisions(rows || []); })
      .catch(() => { if (active) setDecisions([]); });
    return () => { active = false; };
  }, [session, selectedAnalysisId]);

  useEffect(() => {
    if (!decisionReviewer && session?.email) setDecisionReviewer(String(session.email));
  }, [session, decisionReviewer]);

  async function submitDecision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || !activeAnalysisId || !decisionOpportunity || !calculationMatchesInputs) return;
    setDecisionBusy(true);
    setDecisionError("");
    setDecisionMessage("");
    try {
      const parsedTarget = Number(targetCost);
      const result = await createCostOptimizationDecision(session.access_token, {
        analysis_id: activeAnalysisId,
        build_quantity: Number(opt.build_quantity || qty),
        ...(Number.isFinite(parsedTarget) && parsedTarget > 0 ? { target_unit_cost: parsedTarget } : {}),
        part_number: String(decisionOpportunity["Part Number"] || ""),
        recommended_part_number: String(decisionOpportunity["Recommended Part Number"] || decisionOpportunity["Part Number"] || ""),
        opportunity_id: String(decisionOpportunity["Opportunity ID"] || ""),
        manufacturer: String(decisionOpportunity.Manufacturer || ""),
        category: String(decisionOpportunity.Category || ""),
        supplier: String(decisionOpportunity.Supplier || ""),
        recommended_purchase_quantity: Number(decisionOpportunity["Recommended Purchase Quantity"] || decisionOpportunity["Required Order Quantity"] || 0),
        target_unit_price: Number(decisionOpportunity["Estimated Target Price"] || 0),
        adjustment_costs: adjustmentAmount(adjustmentByOpportunity[String(decisionOpportunity["Opportunity ID"] || "")]),
        reviewer: decisionReviewer.trim(),
        rationale: decisionRationale.trim(),
      });
      setDecisions((current) => [result.decision, ...current.filter((item) => item.id !== result.decision.id)]);
      setDecisionMessage("Decision saved to this BOM report as pending review.");
    } catch (err) {
      setDecisionError(err instanceof Error ? err.message : "Decision could not be saved.");
    } finally {
      setDecisionBusy(false);
    }
  }

  if (!session) return null;
  const opt = (data?.optimization || {}) as CostRow;
  const opportunities = (opt.opportunities || []) as CostRow[];
  const drivers = (opt.top_cost_parts || []) as CostRow[];
  const missingRows = (opt.missing_price_rows || []) as CostRow[];
  const activeAnalysisId = String(data?.analysis_id || selectedAnalysisId || "").trim();
  const componentCount = Number(opt.component_count || 0);
  const pricedCount = Number(opt.priced_component_count || 0);
  const userEnteredPriceCount = Number(opt.user_entered_price_count || 0);
  const coverage = componentCount ? Math.round((pricedCount / componentCount) * 100) : 0;
  const currencies = (opt.currencies || []) as string[];
  const currency = String(opt.currency || "");
  const partial = pricedCount < componentCount;
  const enteredTarget = Number(targetCost);
  const normalizedEnteredTarget =
    Number.isFinite(enteredTarget) && enteredTarget > 0 ? enteredTarget : null;
  const recordedTarget =
    opt.target_unit_cost === null || opt.target_unit_cost === undefined || opt.target_unit_cost === ""
      ? null
      : Number(opt.target_unit_cost);
  const calculationMatchesInputs =
    Number(opt.build_quantity || 0) === qty && normalizedEnteredTarget === recordedTarget;
  const procurementFor = (mpn: unknown) => {
    const query = new URLSearchParams();
    if (activeAnalysisId) query.set("analysis_id", activeAnalysisId);
    if (mpn) query.set("part_number", String(mpn));
    return `/procurement?${query.toString()}`;
  };
  const selectedRows = opportunities.filter((row) => selectedOpportunityIds.includes(String(row["Opportunity ID"] || "")));
  const filteredOpportunities = [...opportunities]
    .filter((row) => optimizeFor !== "drop-in" || (
      String(row["Recommended Part Number"] || row["Part Number"] || "").trim().toLowerCase()
        === String(row["Part Number"] || "").trim().toLowerCase()
      || (row["Lever"] === "Approved EDR alternate" && row["Guardrail Level"] === "Clear")
    ))
    .sort((a, b) => {
      const netSavings = (row: CostRow) => {
        const id = String(row["Opportunity ID"] || "");
        return Number(row["Estimated Run Savings"] || 0)
          - adjustmentAmount(adjustmentByOpportunity[id]);
      };
      const netDelta = netSavings(b) - netSavings(a);
      if (Math.abs(netDelta) > 0.000001) return netDelta;
      if (optimizeFor === "balanced") {
        const priority = (value: unknown) => value === "Clear" ? 0 : value === "Needs verification" ? 1 : 2;
        const riskDelta = priority(a["Guardrail Level"]) - priority(b["Guardrail Level"]);
        if (riskDelta) return riskDelta;
      }
      return String(a["Part Number"] || "").localeCompare(String(b["Part Number"] || ""));
    });
  const selectedCurrencies = [...new Set(selectedRows.map((row) => String(row.Currency || "").toUpperCase()).filter(Boolean))];
  const selectedNetByCurrency = selectedRows.reduce<Record<string, number>>((totals, row) => {
    const code = String(row.Currency || "").toUpperCase();
    if (!code) return totals;
    const adjustment = adjustmentAmount(adjustmentByOpportunity[String(row["Opportunity ID"] || "")]);
    totals[code] = (totals[code] || 0) + Number(row["Estimated Run Savings"] || 0) - adjustment;
    return totals;
  }, {});
  const selectedAdjustmentTotal = selectedRows.reduce((sum, row) => (
    sum + adjustmentAmount(adjustmentByOpportunity[String(row["Opportunity ID"] || "")])
  ), 0);
  const selectedNetSavings = selectedCurrencies.length === 1 ? selectedNetByCurrency[selectedCurrencies[0]] || 0 : null;
  const selectedLeadDeltas = selectedRows
    .map((row) => Number(row["Lead Time Delta Weeks"]))
    .filter(Number.isFinite);
  const averageLeadDelta = selectedLeadDeltas.length
    ? selectedLeadDeltas.reduce((sum, value) => sum + value, 0) / selectedLeadDeltas.length
    : null;
  const clearGuardrails = selectedRows.filter((row) => row["Guardrail Level"] === "Clear").length;
  const verifiedCompliance = selectedRows.filter((row) => row["Compliance Guardrail"] === "RoHS / REACH verified").length;
  const baselineRunCost = opt.production_run_cost === null || opt.production_run_cost === undefined
    ? null
    : Number(opt.production_run_cost);
  const projectedRunCost = baselineRunCost !== null && selectedNetSavings !== null
    ? baselineRunCost - selectedNetSavings
    : null;
  const projectedUnitCost = projectedRunCost !== null && Number(opt.build_quantity || qty) > 0
    ? projectedRunCost / Number(opt.build_quantity || qty)
    : null;
  const approvedAlternateRows = selectedRows.filter((row) => String(row["EDR Decision ID"] || "").trim());

  function toggleOpportunity(row: CostRow, checked: boolean) {
    const id = String(row["Opportunity ID"] || "");
    const originalMpn = String(row["Part Number"] || "").replace(/[^a-z0-9]/gi, "").toLowerCase();
    if (!id) return;
    setSelectedOpportunityIds((current) => {
      if (!checked) return current.filter((value) => value !== id);
      const withoutConflict = current.filter((value) => {
        const selected = opportunities.find((item) => String(item["Opportunity ID"] || "") === value);
        return !selected || String(selected["Part Number"] || "").replace(/[^a-z0-9]/gi, "").toLowerCase() !== originalMpn;
      });
      return [...withoutConflict, id];
    });
  }

  async function exportSelectedPlan(format: "xlsx" | "pdf") {
    if (!session || !activeAnalysisId || !calculationMatchesInputs || !selectedRows.length) return;
    setExportBusy(format);
    setExportError("");
    try {
      await downloadCostOptimizationPlan(session.access_token, format, {
        analysis_id: activeAnalysisId,
        build_quantity: qty,
        ...(normalizedEnteredTarget ? { target_unit_cost: normalizedEnteredTarget } : {}),
        selected_opportunities: selectedRows.map((row) => ({
          id: String(row["Opportunity ID"] || ""),
          adjustment: adjustmentAmount(adjustmentByOpportunity[String(row["Opportunity ID"] || "")]),
        })),
      });
    } catch (err) {
      setExportError(err instanceof Error ? err.message : "Cost plan export could not be generated.");
    } finally {
      setExportBusy(null);
    }
  }

  async function submitSelectedPlan(): Promise<boolean> {
    if (!session || !activeAnalysisId || !calculationMatchesInputs || !selectedRows.length || !decisionReviewer.trim()) return false;
    setPlanBusy(true);
    setPlanError("");
    setPlanMessage("");
    let savedCount = 0;
    let alreadySavedCount = 0;
    const existingPlanKeys = new Set(
      decisions
        .filter((decision) => String(decision.opportunity_id || ""))
        .map((decision) => costDecisionKey(String(decision.opportunity_id || ""), decision.adjustment_costs)),
    );
    try {
      for (const row of selectedRows) {
        const id = String(row["Opportunity ID"] || "");
        const fee = adjustmentAmount(adjustmentByOpportunity[id]);
        const key = costDecisionKey(id, fee);
        if (existingPlanKeys.has(key)) {
          alreadySavedCount += 1;
          continue;
        }
        const net = Number(row["Estimated Run Savings"] || 0) - fee;
        const result = await createCostOptimizationDecision(session.access_token, {
          analysis_id: activeAnalysisId,
          build_quantity: Number(opt.build_quantity || qty),
          ...(normalizedEnteredTarget ? { target_unit_cost: normalizedEnteredTarget } : {}),
          part_number: String(row["Part Number"] || ""),
          recommended_part_number: String(row["Recommended Part Number"] || row["Part Number"] || ""),
          opportunity_id: id,
          manufacturer: String(row.Manufacturer || ""),
          category: String(row.Category || ""),
          supplier: String(row.Supplier || ""),
          recommended_purchase_quantity: Number(row["Recommended Purchase Quantity"] || row["Required Order Quantity"] || 0),
          target_unit_price: Number(row["Estimated Target Price"] || 0),
          adjustment_costs: fee,
          reviewer: decisionReviewer.trim(),
          rationale: `${String(row.Reason || "Selected for sourcing review.")} Estimated adjustment costs: ${formatMoney(fee, row.Currency)}. Estimated net savings after adjustment: ${formatMoney(net, row.Currency)}. Confirm current quote, availability, freight, tax, MOQ, and qualification cost before release.`,
        });
        setDecisions((current) => [result.decision, ...current.filter((item) => item.id !== result.decision.id)]);
        existingPlanKeys.add(key);
        savedCount += 1;
      }
      setPlanMessage(`${savedCount} selected cost decision${savedCount === 1 ? "" : "s"} recorded as pending review.${alreadySavedCount ? ` ${alreadySavedCount} already recorded option${alreadySavedCount === 1 ? "" : "s"} were skipped.` : ""}`);
      return true;
    } catch (err) {
      setPlanError(`${savedCount} of ${selectedRows.length} decision${selectedRows.length === 1 ? "" : "s"} saved. ${err instanceof Error ? err.message : "The remaining decisions could not be saved."}`);
      return false;
    } finally {
      setPlanBusy(false);
    }
  }

  async function openRevisionWithApprovedAlternates() {
    const ids = [...new Set(approvedAlternateRows.map((row) => String(row["EDR Decision ID"] || "").trim()).filter(Boolean))];
    if (!ids.length || !activeAnalysisId) return;
    const saved = await submitSelectedPlan();
    if (!saved) return;
    router.push(`/reports/${encodeURIComponent(activeAnalysisId)}?apply_decisions=${encodeURIComponent(ids.join(","))}`);
  }

  return (
    <Shell session={session}>
      <PageHeader
        meta={PAGE_META.cost}
        actions={
          <PrimaryLink href={activeAnalysisId ? `/procurement?analysis_id=${encodeURIComponent(activeAnalysisId)}` : "/procurement"}>
            Review sourcing
          </PrimaryLink>
        }
      />
      {data ? <EvidenceNotice gap={data.gap} /> : null}
      {data && componentCount > 0 && pricedCount < componentCount ? (
        <div className="cv-notice" role="status" style={{ marginBottom: 12 }}>
          <strong>
            {pricedCount === 0
              ? "Next step: add supplier prices for this BOM."
              : `Price coverage is ${pricedCount} of ${componentCount} BOM lines.`}
          </strong>{" "}
          {pricedCount === 0
            ? "Changing build quantity alone will not produce a cost total. Add or refresh quotes in Procurement Advisor for this saved BOM, then return and select Recalculate."
            : "Totals and savings are partial until prices are saved for the remaining BOM lines."}{" "}
          <PrimaryLink href={procurementFor("")}>Add or refresh quotes</PrimaryLink>
        </div>
      ) : null}
      {data && userEnteredPriceCount > 0 ? (
        <div className="cv-notice" role="status" style={{ marginBottom: 12 }}>
          <strong>{userEnteredPriceCount} priced BOM line{userEnteredPriceCount === 1 ? " uses" : "s use"} a user-entered price.</strong>{" "}
          Cadivor has not independently verified those prices, supplier identity, availability, or order terms. Review the source sheet or quote before relying on the estimate.
        </div>
      ) : null}
      {data && componentCount > 0 ? (
        <details className="cv-card pad" style={{ marginBottom: 14 }}>
          <summary style={{ cursor: "pointer", fontWeight: 700 }}>How Cost Optimization works</summary>
          <div style={{ marginTop: 10 }}>
            <p className="cv-small-note">
              Cost Optimization uses prices saved for the selected BOM: supplier snapshots from an analysis or prices you record/import in Procurement Advisor. Changing build quantity does not fetch new prices; it changes required order quantities and applies any saved price tiers when you recalculate.
            </p>
            <ol style={{ margin: "8px 0 12px", paddingLeft: 22 }}>
              <li>Import a CSV or .xlsx price sheet for the BOM, or record a supplier quote in Procurement Advisor. You can also rerun analysis to check supplier sources when live integrations are available.</li>
              <li>Return here, enter your build quantity and optional target cost per unit, then select <strong>Recalculate</strong>.</li>
              <li>Review exact-MPN distributor options, invoice-aware price breaks, previously approved alternates with exact-MPN supplier evidence, and visible-BOM pooling scenarios. Partial pricing coverage produces a partial subtotal.</li>
            </ol>
            <p className="cv-small-note" style={{ margin: "0 0 10px" }}>
              Supplier snapshots and user-entered prices are point-in-time records, not live quotes or guarantees. Recorded MOQ and pack quantities, plus saved price breaks, are included in the invoice estimate. Row adjustments let you account for additional freight, tax, reel-break, or qualification costs. Portfolio pooling uses the entered build quantity as an assumption for each visible BOM; it does not create a combined purchase order.
            </p>
            <PrimaryLink href={procurementFor("")}>Open Procurement Advisor for this BOM</PrimaryLink>
          </div>
        </details>
      ) : null}
      <div className="cv-card pad" style={{ marginBottom: 14, display: "flex", gap: 10, alignItems: "end", flexWrap: "wrap" }}>
        <div className="cv-field" style={{ flex: "1 1 250px", minWidth: 210 }}>
          <label htmlFor="cost-analysis">Saved BOM analysis</label>
          <select
            id="cost-analysis"
            aria-label="Cost optimization BOM context"
            value={selectedAnalysisId}
            disabled={busy && reports.length === 0}
            onChange={(event) => {
              const nextId = event.target.value;
                setSelectedOpportunityIds([]);
                setAdjustmentByOpportunity({});
              setSelectedAnalysisId(nextId);
              setData(null);
              setBusy(true);
              setError("");
              router.replace(
                nextId ? `/cost-optimization?analysis_id=${encodeURIComponent(nextId)}` : "/cost-optimization",
                { scroll: false },
              );
            }}
          >
            <option value="">Select a saved analysis</option>
            {reports.map((row) => {
              const id = String(row.id || "").trim();
              return id ? <option key={id} value={id}>{analysisLabel(row)}</option> : null;
            })}
          </select>
        </div>
        <div className="cv-field" style={{ flex: "0 1 130px", minWidth: 110 }}>
          <label htmlFor="cost-build-quantity">Build quantity</label>
          <input id="cost-build-quantity" type="number" min={1} max={10000000} value={qty} onChange={(event) => setQty(Math.max(1, Number(event.target.value) || 1))} />
        </div>
        <div className="cv-field" style={{ flex: "0 1 150px", minWidth: 130 }}>
          <label htmlFor="cost-target">Target cost per unit (optional)</label>
          <input id="cost-target" type="number" min="0.0001" step="0.0001" value={targetCost} onChange={(event) => setTargetCost(event.target.value)} placeholder="e.g. 42.00" />
        </div>
        <div className="cv-field" style={{ flex: "0 1 210px", minWidth: 190 }}>
          <label htmlFor="cost-optimize-for">Optimize for</label>
          <select id="cost-optimize-for" value={optimizeFor} onChange={(event) => setOptimizeFor(event.target.value)}>
            <option value="balanced">Balanced savings &amp; safety</option>
            <option value="max-savings">Max cost reduction</option>
            <option value="drop-in">Zero redesign / drop-in only</option>
          </select>
        </div>
        <button type="button" className="cv-button small primary" disabled={busy || !selectedAnalysisId} onClick={() => { setSelectedOpportunityIds([]); setAdjustmentByOpportunity({}); void load(qty, selectedAnalysisId); }}>
          {busy ? "Calculating…" : "Recalculate"}
        </button>
      </div>
      {exportError && !planModalOpen ? <div className="cv-error" role="alert" style={{ marginBottom: 12 }}>{exportError}</div> : null}

      {busy ? <LoadingCard label="Calculating BOM cost and savings from saved price evidence…" /> : null}
      {data && !calculationMatchesInputs ? (
        <div className="cv-notice" role="status" style={{ marginBottom: 14 }}>
          Inputs changed. The displayed totals still reflect the last calculation. Recalculate before exporting or creating a sourcing decision.
        </div>
      ) : null}
      {error ? <div className="cv-error" role="alert">Cost Optimization could not load. {error}</div> : null}
      {!busy && !reports.length ? (
        <EmptyState icon="cost" title="Analyze a BOM to start" body="Cost Optimization uses a saved analysis. Run a BOM analysis first, then return here to see its priced subtotal, coverage, and sourcing opportunities." action={<PrimaryLink href="/bom-analyzer">Start BOM analysis</PrimaryLink>} />
      ) : null}
      {!busy && reports.length > 0 && !data && !error ? (
        <EmptyState icon="cost" title="Select a saved analysis" body="Choose the BOM report to model. Cost results are scoped to that saved analysis." />
      ) : null}
      {!busy && data ? (
        <>
          <section className="cv-grid cv-grid--3" style={{ marginBottom: 14 }} aria-label="Live cost optimization impact">
            <article className="cv-card pad">
              <div className="cv-small-note">Net build savings · total landed cost estimate</div>
              <h2 style={{ margin: "8px 0" }}>{!selectedRows.length ? "Select opportunities" : selectedNetSavings === null ? "Multiple currencies" : formatMoney(selectedNetSavings, selectedCurrencies[0])}</h2>
              <div className="cv-small-note">
                {selectedRows.length
                  ? `${baselineRunCost && selectedNetSavings !== null ? `${(selectedNetSavings / baselineRunCost * 100).toFixed(1)}% vs. baseline` : "Percent change needs complete single-currency coverage"} · adjustment costs ${selectedCurrencies.length > 1 ? "mixed currencies" : formatMoney(selectedAdjustmentTotal, selectedCurrencies[0] || currency)}`
                  : "Savings update as you select or deselect opportunities."}
                {projectedUnitCost !== null && normalizedEnteredTarget !== null ? projectedUnitCost <= normalizedEnteredTarget
                  ? ` · ${formatMoney(projectedUnitCost, currency)} per build unit · On target`
                  : ` · ${formatMoney(projectedUnitCost, currency)} per build unit · ${formatMoney(projectedUnitCost - normalizedEnteredTarget, currency)} over target`
                  : projectedUnitCost !== null ? ` · ${formatMoney(projectedUnitCost, currency)} per build unit after selections` : ""}
              </div>
            </article>
            <article className="cv-card pad">
              <div className="cv-small-note">Price coverage &amp; lead-time impact</div>
              <h2 style={{ margin: "8px 0" }}>{pricedCount} of {componentCount} parts priced</h2>
              <div className="cv-small-note">
                {!selectedRows.length
                  ? `Coverage ${coverage}% · select options to compare lead time`
                  : averageLeadDelta === null
                    ? `Coverage ${coverage}% · lead-time evidence is missing for these options`
                  : averageLeadDelta < 0
                    ? `${Math.abs(averageLeadDelta).toFixed(1)} weeks faster average · ${selectedLeadDeltas.length} option${selectedLeadDeltas.length === 1 ? "" : "s"} with lead evidence`
                    : averageLeadDelta > 0
                      ? `${averageLeadDelta.toFixed(1)} weeks slower average · ${selectedLeadDeltas.length} option${selectedLeadDeltas.length === 1 ? "" : "s"} with lead evidence`
                      : `No lead-time penalty · ${selectedLeadDeltas.length} option${selectedLeadDeltas.length === 1 ? "" : "s"} with lead evidence`}
                {partial ? " · savings coverage is partial" : " · full BOM pricing coverage"}
              </div>
            </article>
            <article className="cv-card pad">
              <div className="cv-small-note">Risk &amp; compliance guardrail</div>
              <h2 style={{ margin: "8px 0" }}>{selectedRows.length ? `${clearGuardrails} of ${selectedRows.length} clear` : "No options selected"}</h2>
              <div className="cv-small-note">
                {selectedRows.length
                  ? `${verifiedCompliance} with current RoHS / REACH evidence · ${selectedRows.length - clearGuardrails} need review or verification`
                  : "Lifecycle, stock, lead time, and compliance are shown per opportunity."}
              </div>
            </article>
          </section>

          {currencies.length > 1 ? (
            <p className="cv-small-note" role="status">
              Prices use different currencies and are not converted. Priced subtotals: {Object.entries((opt.priced_subtotals_at_build_quantity || {}) as Record<string, unknown>).map(([code, amount]) => `${code} ${formatNumber(amount)}`).join(" · ")}.
            </p>
          ) : null}
          <p className="cv-small-note" style={{ margin: "10px 0 18px" }}>
              Prices are point-in-time records, not live quotes or guarantees. User-entered prices have not been independently verified; supplier-sourced opportunities show their source. Confirm identity, price, availability, freight, tax, and minimum order quantity before acting.
          </p>

          <section className="cv-card pad" style={{ marginBottom: 14 }}>
            <div className="cv-section-heading cv-section-heading--card">
              <div>
                <h2>Ranked savings opportunities</h2>
                <p>Compare authorized-source pricing, net price breaks, approved EDR alternates, and portfolio-volume scenarios. Enter expected one-time fees to reduce the modeled savings.</p>
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", justifyContent: "flex-end" }}>
                <span className="cv-data-note">{filteredOpportunities.length} shown · {selectedRows.length} selected</span>
                <button type="button" className="cv-button primary" disabled={!calculationMatchesInputs || !selectedRows.length} onClick={() => { setPlanError(""); setPlanMessage(""); setExportError(""); setPlanModalOpen(true); }}>
                  {approvedAlternateRows.length ? "Apply Selected Savings to New Revision →" : "Review & Record Selected Savings →"}
                </button>
              </div>
            </div>
            {filteredOpportunities.length ? (
              <div className="cv-table-wrap" style={{ marginTop: 12 }}>
                <table className="cv-table">
                  <thead>
                    <tr>
                      <th>Select</th>
                      <th>Original part</th>
                      <th>Optimization lever</th>
                      <th>Recommended action</th>
                      <th className="cv-num">Current / optimized build cost</th>
                      <th className="cv-num">Added cost estimate</th>
                      <th className="cv-num">Net savings</th>
                      <th>Guardrails</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredOpportunities.map((row, index) => {
                      const mpn = String(row["Part Number"] || "");
                      const nextSource = String(row.Supplier || "");
                      const recommendedMpn = String(row["Recommended Part Number"] || mpn);
                      const opportunityId = String(row["Opportunity ID"] || "");
                      const extraQty = Number(row["Extra Quantity"] || 0);
                      const adjustment = adjustmentAmount(adjustmentByOpportunity[opportunityId]);
                      const alreadyRecorded = decisions.some((decision) => costDecisionKey(
                        String(decision.opportunity_id || ""),
                        decision.adjustment_costs,
                      ) === costDecisionKey(opportunityId, adjustment));
                      const netAfterAdjustment = Number(row["Estimated Run Savings"] || 0) - adjustment;
                      const partCompare = `/compare-parts?analysis_id=${encodeURIComponent(activeAnalysisId)}&part_a=${encodeURIComponent(mpn)}&part_b=${encodeURIComponent(recommendedMpn)}`;
                      return (
                        <tr key={opportunityId || `${mpn}-${String(row.Category)}-${index}`}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`Select savings opportunity for ${mpn}`}
                              checked={selectedOpportunityIds.includes(opportunityId)}
                              onChange={(event) => toggleOpportunity(row, event.target.checked)}
                            />
                          </td>
                          <td>
                            <strong>{mpn}</strong>
                            <div className="cv-small-note">{cleanUserText(String(row.Manufacturer || "Manufacturer not recorded"))} · {Number(row["Required Order Quantity"] || 0).toLocaleString()} required</div>
                          </td>
                          <td>
                            <span className="cv-badge blue">{cleanUserText(String(row.Lever || row.Category || "Cost review"))}</span>
                            {row["Portfolio BOM Count"] ? <div className="cv-small-note">{Number(row["Portfolio BOM Count"])} BOMs · {Number(row["Portfolio Pool Units"] || 0).toLocaleString()} pooled units · {formatMoney(row["Portfolio Total Savings"], row.Currency)} portfolio scenario</div> : null}
                          </td>
                          <td>
                            <strong>{recommendedMpn === mpn ? mpn : recommendedMpn}</strong>
                            <div className="cv-small-note">{cleanUserText(String(row["Current Supplier"] || "Current supplier"))} → {cleanUserText(nextSource)}</div>
                            {row["Current Packaging"] && row["Target Packaging"] && String(row["Current Packaging"]).toLowerCase() !== String(row["Target Packaging"]).toLowerCase()
                              ? <div className="cv-small-note">{cleanUserText(String(row["Current Packaging"]))} → {cleanUserText(String(row["Target Packaging"]))} packaging</div>
                              : null}
                            <div className="cv-small-note">
                              Buy {Number(row["Recommended Purchase Quantity"] || row["Required Order Quantity"] || 0).toLocaleString()}{extraQty ? ` · ${extraQty.toLocaleString()} spare` : ""}
                              {row["Target Minimum Order Quantity"] ? ` · MOQ ${Number(row["Target Minimum Order Quantity"]).toLocaleString()}` : ""}
                              {row["Target Pack Quantity"] ? ` · pack ${Number(row["Target Pack Quantity"]).toLocaleString()}` : ""}
                              {" · "}{formatMoney(row["Current Unit Price"], row.Currency, 4)} → {formatMoney(row["Estimated Target Price"], row.Currency, 4)} / ea
                            </div>
                            {recommendedMpn.toLowerCase() !== mpn.toLowerCase()
                              ? <PrimaryLink href={partCompare}>Compare specs</PrimaryLink>
                              : <PrimaryLink href={procurementFor(mpn)}>Review quote</PrimaryLink>}
                            <button type="button" className="cv-button small secondary" style={{ marginTop: 5 }} disabled={!calculationMatchesInputs || alreadyRecorded} onClick={() => { setDecisionOpportunity(row); setDecisionError(""); setDecisionMessage(""); }}>{alreadyRecorded ? "Decision recorded" : "Record individual decision"}</button>
                          </td>
                          <td className="cv-num">
                            <div>{formatMoney(row["Current Build Cost"], row.Currency)}</div>
                            <div className="cv-small-note">{formatMoney(row["Optimized Build Cost"], row.Currency)} estimated</div>
                          </td>
                          <td className="cv-num">
                            <input
                              type="number"
                              aria-label={`Add one-time freight, tax, reel-break, or requalification costs for this build of ${mpn}`}
                              min="0"
                              step="0.01"
                              value={adjustmentByOpportunity[opportunityId] || ""}
                              placeholder="0.00"
                              onChange={(event) => setAdjustmentByOpportunity((current) => ({ ...current, [opportunityId]: event.target.value }))}
                              style={{ maxWidth: 112, textAlign: "right" }}
                            />
                            <div className="cv-small-note">Added costs for this build</div>
                          </td>
                          <td className="cv-num">
                            <strong style={{ color: netAfterAdjustment > 0 ? "#15803d" : "#b45309" }}>{formatMoney(netAfterAdjustment, row.Currency)}</strong>
                            <div className="cv-small-note">{(Number(row["Savings Rate"] || 0) * 100).toFixed(1)}% before adjustment</div>
                          </td>
                          <td className="cv-cell-wrap">
                            <strong>{cleanUserText(String(row["Guardrail Level"] || "Needs verification"))}</strong>
                            <div className="cv-small-note">{cleanUserText(String(row["Guardrail Summary"] || row["Risk Context"] || "Check lifecycle, stock, and supplier coverage."))}</div>
                            <div className="cv-small-note">{cleanUserText(String(row["Current Price Evidence"] || "Saved price"))} → {cleanUserText(String(row["Target Price Evidence"] || "Saved price"))}</div>
                            <div className="cv-small-note">{formatDate(row["Target Price Retrieved At"])} · {cleanUserText(String(row["Reason"] || ""))}</div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                icon="cost"
                title={opportunities.length ? "No opportunity matches this optimization mode" : "No verified savings opportunity"}
                body={opportunities.length ? "Change Optimize For to Balanced Savings & Safety or Max Cost Reduction to review the other saved scenarios." : pricedCount ? "No lower current authorized supplier price or net-positive saved price break was verified for this BOM at the entered volume. We do not infer savings from an unverified alternate." : "Add supplier pricing to the saved BOM before estimating savings."}
                action={<PrimaryLink href={activeAnalysisId ? procurementFor("") : "/procurement"}>Add or refresh quotes</PrimaryLink>}
              />
            )}
          </section>

          {planModalOpen ? (
            <div
              className="cv-modal-backdrop"
              onMouseDown={(event) => {
                if (event.target === event.currentTarget && !planBusy && exportBusy === null) setPlanModalOpen(false);
              }}
            >
              <section className="cv-modal-card" role="dialog" aria-modal="true" aria-labelledby="cost-plan-modal-title" style={{ width: "min(900px, 94vw)", maxWidth: 900, maxHeight: "90vh", display: "flex", flexDirection: "column" }}>
                <div className="cv-modal-heading" style={{ flex: "0 0 auto" }}>
                  <div>
                    <div className="cv-eyebrow">Cost reduction plan</div>
                    <h2 id="cost-plan-modal-title">Review selected savings</h2>
                    <p>Selected sourcing and price-break options are saved as pending review before the revision editor opens. Approved EDR alternates are preloaded into the new-revision popup; supplier and volume choices remain sourcing decisions for buyer review.</p>
                  </div>
                  <button type="button" className="cv-button" disabled={planBusy || exportBusy !== null} onClick={() => setPlanModalOpen(false)} aria-label="Close selected cost plan">×</button>
                </div>
                <div style={{ overflowY: "auto", padding: "0 22px 18px" }}>
                  <div className="cv-grid cv-grid--3" style={{ margin: "0 0 14px" }}>
                    <div className="cv-card pad"><div className="cv-small-note">Selected options</div><strong>{selectedRows.length}</strong></div>
                    <div className="cv-card pad"><div className="cv-small-note">Net modeled savings</div><strong>{selectedNetSavings === null ? "Mixed currencies" : formatMoney(selectedNetSavings, selectedCurrencies[0])}</strong></div>
                    <div className="cv-card pad"><div className="cv-small-note">Approved alternate EDRs</div><strong>{approvedAlternateRows.length}</strong></div>
                  </div>
                  <div className="cv-table-wrap" style={{ marginBottom: 14 }}>
                    <table className="cv-table">
                      <thead><tr><th>Part</th><th>Plan</th><th>Supplier</th><th className="cv-num">Net savings</th></tr></thead>
                      <tbody>
                        {selectedRows.map((row) => {
                          const id = String(row["Opportunity ID"] || "");
                          const fee = adjustmentAmount(adjustmentByOpportunity[id]);
                          return <tr key={id}>
                            <td>
                              <strong>{String(row["Part Number"] || "")}</strong>
                              <div className="cv-small-note">{String(row["Recommended Part Number"] || "")}</div>
                              {row["Current Packaging"] && row["Target Packaging"] && String(row["Current Packaging"]).toLowerCase() !== String(row["Target Packaging"]).toLowerCase()
                                ? <div className="cv-small-note">{cleanUserText(String(row["Current Packaging"]))} → {cleanUserText(String(row["Target Packaging"]))}</div>
                                : null}
                            </td>
                            <td>{cleanUserText(String(row.Lever || row.Category || "Cost review"))}<div className="cv-small-note">Buy {Number(row["Recommended Purchase Quantity"] || row["Required Order Quantity"] || 0).toLocaleString()}</div></td>
                            <td>{cleanUserText(String(row.Supplier || "Supplier not recorded"))}</td>
                            <td className="cv-num">{formatMoney(Number(row["Estimated Run Savings"] || 0) - fee, row.Currency)}</td>
                          </tr>;
                        })}
                      </tbody>
                    </table>
                  </div>
                  <div className="cv-field" style={{ maxWidth: 440 }}>
                    <label htmlFor="cost-plan-reviewer">Reviewer</label>
                    <input id="cost-plan-reviewer" maxLength={120} required value={decisionReviewer} onChange={(event) => setDecisionReviewer(event.target.value)} placeholder="Name or email" />
                  </div>
                  <p className="cv-small-note" style={{ marginTop: 10 }}>
                    Enter estimated one-time freight, tax, reel-break, or requalification costs for this build in the row adjustments. Cadivor deducts them from modeled savings. This plan does not place orders or silently change the source BOM.
                  </p>
                  {planError ? <div className="cv-error" role="alert" style={{ marginTop: 10 }}>{planError}</div> : null}
                  {exportError ? <div className="cv-error" role="alert" style={{ marginTop: 10 }}>{exportError}</div> : null}
                  {planMessage ? <div className="cv-success-note" role="status" style={{ marginTop: 10 }}>{planMessage}</div> : null}
                </div>
                <div style={{ position: "sticky", bottom: 0, display: "flex", flexWrap: "wrap", justifyContent: "flex-end", gap: 8, padding: "12px 22px", borderTop: "1px solid #e2e8f0", background: "#fff" }}>
                  <button type="button" className="cv-button small" onClick={() => void exportSelectedPlan("xlsx")} disabled={planBusy || exportBusy !== null || !calculationMatchesInputs || !selectedRows.length}>{exportBusy === "xlsx" ? "Preparing Excel…" : "Export Excel"}</button>
                  <button type="button" className="cv-button small" onClick={() => void exportSelectedPlan("pdf")} disabled={planBusy || exportBusy !== null || !calculationMatchesInputs || !selectedRows.length}>{exportBusy === "pdf" ? "Preparing PDF…" : "Export PDF"}</button>
                  <button type="button" className="cv-button" onClick={() => setPlanModalOpen(false)} disabled={planBusy || exportBusy !== null}>Close</button>
                  <button type="button" className="cv-button" onClick={() => void openRevisionWithApprovedAlternates()} disabled={planBusy || exportBusy !== null || !calculationMatchesInputs || !decisionReviewer.trim() || approvedAlternateRows.length === 0}>{planBusy ? "Saving plan…" : "Save plan & open revision popup"}</button>
                  <button type="button" className="cv-button primary" onClick={() => void submitSelectedPlan()} disabled={planBusy || exportBusy !== null || !calculationMatchesInputs || !decisionReviewer.trim() || !selectedRows.length}>
                    {planBusy ? "Recording…" : "Record selected plan"}
                  </button>
                </div>
              </section>
            </div>
          ) : null}

          {decisionOpportunity ? (
            <div
              className="cv-modal-backdrop"
              onMouseDown={(event) => {
                if (event.target === event.currentTarget && !decisionBusy) setDecisionOpportunity(null);
              }}
            >
              <section
                className="cv-modal-card"
                role="dialog"
                aria-modal="true"
                aria-labelledby="cost-decision-title"
                style={{ width: "min(760px, 94vw)", maxWidth: 760, maxHeight: "90vh", display: "flex", flexDirection: "column" }}
              >
                <div className="cv-modal-heading" style={{ flex: "0 0 auto" }}>
                  <div>
                    <div className="cv-eyebrow">Cost reduction plan</div>
                    <h2 id="cost-decision-title">Record a sourcing decision</h2>
                    <p>
                      {String(decisionOpportunity["Part Number"] || "")}: {String(decisionOpportunity["Current Supplier"] || "")} → {String(decisionOpportunity.Supplier || "")}.
                      The quote is saved as pending review; this does not approve a purchase.
                    </p>
                  </div>
                  <button type="button" className="cv-button" disabled={decisionBusy} onClick={() => setDecisionOpportunity(null)} aria-label="Close sourcing decision">×</button>
                </div>
                <div style={{ overflowY: "auto", padding: "0 22px 20px" }}>
                  {decisionMessage ? <div className="cv-success-note" role="status" style={{ marginBottom: 12 }}>{decisionMessage}</div> : null}
                  <form onSubmit={submitDecision} style={{ display: "grid", gap: 12, maxWidth: 760 }}>
                    <div className="cv-field">
                      <label htmlFor="cost-decision-reviewer">Reviewer</label>
                      <input id="cost-decision-reviewer" maxLength={120} required value={decisionReviewer} onChange={(event) => setDecisionReviewer(event.target.value)} />
                    </div>
                    <div className="cv-field">
                      <label htmlFor="cost-decision-rationale">Rationale</label>
                      <textarea id="cost-decision-rationale" maxLength={3000} rows={4} required value={decisionRationale} onChange={(event) => setDecisionRationale(event.target.value)} placeholder="Explain why this price break or sourcing option should be considered." />
                    </div>
                    {decisionError ? <div className="cv-error" role="alert">{decisionError}</div> : null}
                    <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, paddingTop: 4 }}>
                      <button type="button" className="cv-button" onClick={() => setDecisionOpportunity(null)} disabled={decisionBusy}>Cancel</button>
                      <button className="cv-button primary" type="submit" disabled={decisionBusy || Boolean(decisionMessage) || !calculationMatchesInputs || !decisionReviewer.trim() || !decisionRationale.trim()}>
                        {decisionBusy ? "Saving…" : decisionMessage ? "Decision recorded" : "Save pending decision"}
                      </button>
                    </div>
                  </form>
                </div>
              </section>
            </div>
          ) : null}
          {decisionMessage && !decisionOpportunity ? <p className="cv-success" role="status">{decisionMessage}</p> : null}

          <section className="cv-card pad" style={{ marginBottom: 14 }}>
            <div className="cv-section-heading cv-section-heading--card">
              <div><h2>Largest cost drivers</h2><p>Top five parts by extended spend at the selected build quantity.</p></div>
              <span className="cv-data-note">{currencies.length > 1 ? "Top five per currency; no conversion" : "Top five"}</span>
            </div>
            {drivers.length ? (
              <div className="cv-table-wrap" style={{ marginTop: 12 }}>
                <table className="cv-table">
                  <thead><tr><th>Part</th><th>Manufacturer</th><th className="cv-num">Qty per build unit</th><th className="cv-num">Unit price</th><th>Source / date</th><th className="cv-num">Extended cost</th></tr></thead>
                  <tbody>
                    {drivers.map((row, index) => {
                      const userEntered = String(row["Price Evidence"] || "").startsWith("User-entered");
                      const sourceDate = userEntered
                        ? row["Price Date"]
                          ? `Source price date ${formatDate(row["Price Date"])}`
                          : `Imported ${formatDate(row["Price Recorded At"])}`
                        : `Supplier snapshot ${formatDate(row["Price Retrieved At"])}`;
                      return (
                        <tr key={`${String(row["Part Number"])}-${String(row.Currency)}-${index}`}>
                          <td><strong>{String(row["Part Number"] || "")}</strong></td>
                          <td>{cleanUserText(String(row.Manufacturer || "Not recorded"))}</td>
                          <td className="cv-num">{Number(row["Quantity per Build"] || 0).toLocaleString()}</td>
                          <td className="cv-num">{formatMoney(row["Unit Price"], row.Currency, 4)}</td>
                          <td>{cleanUserText(String(row["Price Source"] || "Not recorded"))}<div className="cv-small-note">{cleanUserText(String(row["Price Evidence"] || "Not recorded"))}</div><div className="cv-small-note">{sourceDate}</div></td>
                          <td className="cv-num"><strong>{formatMoney(row["Extended Cost at Build Quantity"], row.Currency)}</strong></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : <p className="cv-small-note">No saved prices applicable at this build quantity are available to rank cost drivers.</p>}
          </section>

          <section className="cv-card pad">
            <div className="cv-section-heading cv-section-heading--card">
              <div><h2>Parts missing an applicable price</h2><p>Each link opens Procurement Advisor with the BOM and part preselected.</p></div>
              <span className="cv-data-note">{missingRows.length} missing</span>
            </div>
            {missingRows.length ? (
              <div className="cv-table-wrap" style={{ marginTop: 12 }}>
                <table className="cv-table">
                  <thead><tr><th>Part</th><th>Manufacturer</th><th className="cv-num">Qty per build unit</th><th>Recorded state</th><th>Action</th></tr></thead>
                  <tbody>
                    {missingRows.map((row, index) => (
                      <tr key={`${String(row["Part Number"])}-${index}`}>
                        <td><strong>{String(row["Part Number"] || "")}</strong></td>
                        <td>{cleanUserText(String(row.Manufacturer || "Not recorded"))}</td>
                        <td className="cv-num">{Number(row["Quantity per Build"] || 0).toLocaleString()}</td>
                        <td>No saved price applies at this order quantity</td>
                        <td><PrimaryLink href={procurementFor(row["Part Number"])}>Add quote</PrimaryLink></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="cv-small-note">Every BOM component line has a saved price that applies at this build quantity. Check the price-evidence label to see whether it is supplier-sourced or user-entered.</p>}
          </section>
          <section className="cv-card pad" style={{ marginTop: 14 }} data-testid="cost-decisions">
            <div className="cv-section-heading cv-section-heading--card">
              <div><h2>Saved sourcing decisions</h2><p>Decisions preserve the reviewer and price evidence snapshot used when the option was recorded.</p></div>
              <span className="cv-data-note">{decisions.length} saved</span>
            </div>
            {decisions.length ? (
              <div className="cv-table-wrap" style={{ marginTop: 12 }}>
                <table className="cv-table">
                  <thead><tr><th>Saved</th><th>Part / option</th><th>Supplier choice</th><th>Estimated savings</th><th>Status</th><th>Reviewer / rationale</th></tr></thead>
                  <tbody>
                    {decisions.map((decision) => (
                      <tr key={decision.id}>
                        <td>{formatDate(decision.created_at)}</td>
                        <td><strong>{cleanUserText(decision.part_number || "Part")}</strong>{decision.recommended_part_number && decision.recommended_part_number !== decision.part_number ? <div className="cv-small-note">→ {cleanUserText(decision.recommended_part_number)}</div> : null}<div className="cv-small-note">{cleanUserText(decision.title || "")}</div></td>
                        <td>{cleanUserText(decision.current_supplier || "Current")} → {cleanUserText(decision.recommended_supplier || "Suggested")}</td>
                        <td>{formatMoney(decision.estimated_net_savings, decision.currency)}</td>
                        <td>{cleanUserText(decision.status || "Pending review")}</td>
                        <td>{cleanUserText(decision.reviewer || "Reviewer")}<div className="cv-small-note">{cleanUserText(decision.rationale || "")}</div></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="cv-small-note">No sourcing decisions have been recorded for this BOM.</p>}
          </section>
        </>
      ) : null}
    </Shell>
  );
}

export default function CostOptimizationPage() {
  return (
    <Suspense fallback={<div className="cv-page-loading">Loading Cost Optimization…</div>}>
      <CostOptimizationInner />
    </Suspense>
  );
}
