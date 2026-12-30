"use client";

import { Suspense, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { createPortal } from "react-dom";
import { EmptyState } from "@/components/EmptyState";
import { Shell } from "@/components/Shell";
import { LoadingCard } from "@/components/GapBanner";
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
import { measureSimulationChange, useReleaseTiming } from "@/lib/releaseTiming";
import { projectSavedCost } from "@/lib/costSnapshotProjection";

type CostRow = Record<string, unknown>;
type OpportunityGroup = { key: string; primary: CostRow; options: CostRow[]; levers: string[] };
type CostTab = "all" | "price-breaks" | "alternates" | "drivers" | "unpriced";
type CostDrawerSelection = { kind: "opportunity" | "driver" | "unpriced"; row: CostRow };
type CostOptimizationViewCache = {
  data: CostRow;
  selectedOpportunityIds: string[];
  adjustmentByOpportunity: Record<string, string>;
  optimizeFor: string;
  activeTab: CostTab;
};

// The map survives soft navigation between the cost page, procurement and a saved report.
// Its key includes BOM, revision, analysis and the simulation dimensions that affect pricing.
const costOptimizationViewCache = new Map<string, CostOptimizationViewCache>();
const defaultCostAnalysisByOwner = new Map<string, string>();

function costOptimizationCacheKey(
  report: CostRow | undefined,
  analysisId: string,
  buildQuantity: number,
  targetUnitCost: number | null,
  owner = "",
) {
  const bomId = String(report?.bom_id || analysisId || "").trim();
  const revision = String(report?.revision || "unversioned").trim();
  return `${owner}|${bomId}|${revision}|${analysisId}|${buildQuantity}|${targetUnitCost ?? "no-target"}`;
}

function costOptimizationAnalysisCacheKey(analysisId: string, buildQuantity: number, targetUnitCost: number | null, owner = "") {
  return `${owner}|analysis:${analysisId}|${buildQuantity}|${targetUnitCost ?? "no-target"}`;
}

function readCostOptimizationViewCache(
  report: CostRow | undefined,
  analysisId: string,
  buildQuantity: number,
  targetUnitCost: number | null,
  owner = "",
) {
  return costOptimizationViewCache.get(costOptimizationCacheKey(report, analysisId, buildQuantity, targetUnitCost, owner))
    || costOptimizationViewCache.get(costOptimizationAnalysisCacheKey(analysisId, buildQuantity, targetUnitCost, owner));
}

function normalizedMpn(value: unknown) {
  return String(value || "").replace(/[^a-z0-9]/gi, "").toLowerCase();
}

function asNumber(value: unknown): number | null {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const parsed = Number(String(value).replace(/,/g, ""));
  return Number.isFinite(parsed) ? parsed : null;
}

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
  const [refreshing, setRefreshing] = useState(false);
  const [selectedAnalysisId, setSelectedAnalysisId] = useState("");
  const [decisions, setDecisions] = useState<CostOptimizationDecision[]>([]);
  const [decisionOpportunity, setDecisionOpportunity] = useState<CostRow | null>(null);
  const [decisionReviewer, setDecisionReviewer] = useState("");
  const [decisionRationale, setDecisionRationale] = useState("");
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [decisionError, setDecisionError] = useState("");
  const [decisionMessage, setDecisionMessage] = useState("");
  const [optimizeFor, setOptimizeFor] = useState("balanced");
  const [activeTab, setActiveTab] = useState<CostTab>("all");
  const [selectedOpportunityIds, setSelectedOpportunityIds] = useState<string[]>([]);
  const [adjustmentByOpportunity, setAdjustmentByOpportunity] = useState<Record<string, string>>({});
  const [drawerSelection, setDrawerSelection] = useState<CostDrawerSelection | null>(null);
  const [planModalOpen, setPlanModalOpen] = useState(false);
  const [planBusy, setPlanBusy] = useState(false);
  const [planError, setPlanError] = useState("");
  const [planMessage, setPlanMessage] = useState("");
  const [exportBusy, setExportBusy] = useState<"xlsx" | "pdf" | null>(null);
  const [exportError, setExportError] = useState("");
  const loadSequence = useRef(0);

  async function load(buildQuantity: number, analysisId: string, unitTarget = targetCost) {
    if (!session || !analysisId) {
      setData(null);
      setBusy(false);
      setRefreshing(false);
      return;
    }
    const parsedTarget = Number(unitTarget);
    const normalizedTarget = Number.isFinite(parsedTarget) && parsedTarget > 0 ? parsedTarget : null;
    const report = reports.find((row) => String(row.id || "") === analysisId);
    const cacheOwner = String(session.email || "").trim().toLowerCase();
    const cached = readCostOptimizationViewCache(report, analysisId, buildQuantity, normalizedTarget, cacheOwner);
    if (cached) {
      setData(cached.data);
      setSelectedOpportunityIds(cached.selectedOpportunityIds);
      setAdjustmentByOpportunity(cached.adjustmentByOpportunity);
      setOptimizeFor(cached.optimizeFor);
      setActiveTab(cached.activeTab);
    }
    const requestId = ++loadSequence.current;
    setBusy(!cached && !data);
    setRefreshing(true);
    setError("");
    setDrawerSelection(null);
    try {
      const result = await fetchCostOptimization(session.access_token, {
        analysisId,
        buildQuantity,
        targetUnitCost: normalizedTarget ?? undefined,
      });
      if (requestId === loadSequence.current) setData(result);
    } catch (err) {
      if (requestId === loadSequence.current) {
        setError(err instanceof Error ? err.message : "Cost analysis could not load.");
      }
    } finally {
      if (requestId === loadSequence.current) {
        setBusy(false);
        setRefreshing(false);
      }
    }
  }

  useEffect(() => {
    if (!session) return;
    const requestId = ++loadSequence.current;
    let active = true;
    setError("");
    const initialTarget = Number(targetCost);
    const initialNormalizedTarget = Number.isFinite(initialTarget) && initialTarget > 0 ? initialTarget : null;
    const owner = String(session.email || "").trim().toLowerCase();
    const initialAnalysisId = requestedAnalysisId || defaultCostAnalysisByOwner.get(owner) || "";
    const initialCached = initialAnalysisId
      ? readCostOptimizationViewCache(undefined, initialAnalysisId, qty, initialNormalizedTarget, owner)
      : null;
    if (initialCached) {
      setSelectedAnalysisId(initialAnalysisId);
      setData(initialCached.data);
      setSelectedOpportunityIds(initialCached.selectedOpportunityIds);
      setAdjustmentByOpportunity(initialCached.adjustmentByOpportunity);
      setOptimizeFor(initialCached.optimizeFor);
      setActiveTab(initialCached.activeTab);
      setBusy(false);
      setRefreshing(true);
    } else {
      setBusy(true);
      setRefreshing(false);
    }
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
      : null;
    listReports(session.access_token)
      .then(({ reports: reportRows }) => {
        if (!active || requestId !== loadSequence.current) return;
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
        if (chosen && !requestedAnalysisId) defaultCostAnalysisByOwner.set(owner, chosen);
        if (!chosen) {
          setData(null);
          setSelectedOpportunityIds([]);
          setAdjustmentByOpportunity({});
          setBusy(false);
          return;
        }
        const report = available.find((row) => String(row.id || "") === chosen);
        const parsedTarget = Number(targetCost);
        const normalizedTarget = Number.isFinite(parsedTarget) && parsedTarget > 0 ? parsedTarget : null;
        const cacheOwner = String(session.email || "").trim().toLowerCase();
        const cached = readCostOptimizationViewCache(report, chosen, qty, normalizedTarget, cacheOwner);
        if (cached) {
          setData(cached.data);
          setSelectedOpportunityIds(cached.selectedOpportunityIds);
          setAdjustmentByOpportunity(cached.adjustmentByOpportunity);
          setOptimizeFor(cached.optimizeFor);
          setActiveTab(cached.activeTab);
          setBusy(false);
          setRefreshing(true);
        } else {
          setData(null);
          setSelectedOpportunityIds([]);
          setAdjustmentByOpportunity({});
          setBusy(true);
          setRefreshing(false);
        }
        const pending = chosen === requestedAnalysisId && requestedOptimization
          ? requestedOptimization
          : fetchCostOptimization(session.access_token, {
            analysisId: chosen,
            buildQuantity: qty,
            targetUnitCost: normalizedTarget ?? undefined,
          }).then((result) => ({ ok: true as const, result }))
            .catch((error) => ({ ok: false as const, error }));
        void pending.then((result) => {
          if (!active || requestId !== loadSequence.current) return;
          if (result.ok) {
            setData(result.result);
            setError("");
          } else {
            setError(result.error instanceof Error ? result.error.message : "Cost analysis could not load.");
          }
          setBusy(false);
          setRefreshing(false);
        });
      })
      .catch((err) => {
        if (active && requestId === loadSequence.current) {
          setReports([]);
          setError(err instanceof Error ? err.message : "Saved analyses could not load.");
          setBusy(false);
          setRefreshing(false);
        }
      });
    return () => { active = false; };
    // Load the report directory when the selected BOM in the URL changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, requestedAnalysisId]);

  useEffect(() => {
    if (!drawerSelection) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDrawerSelection(null);
    };
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", closeOnEscape);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", closeOnEscape);
    };
  }, [drawerSelection]);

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

  useEffect(() => {
    if (!session || !data || !selectedAnalysisId) return;
    const cachedOptimization = (data.optimization || {}) as CostRow;
    const resultAnalysisId = String(data.analysis_id || selectedAnalysisId).trim();
    const resultBuildQuantity = Number(cachedOptimization.build_quantity || 0);
    const resultTarget = asNumber(cachedOptimization.target_unit_cost);
    const enteredTarget = Number(targetCost);
    const normalizedTarget = Number.isFinite(enteredTarget) && enteredTarget > 0 ? enteredTarget : null;
    if (
      resultAnalysisId !== selectedAnalysisId
      || resultBuildQuantity !== qty
      || resultTarget !== normalizedTarget
    ) return;
    const report = reports.find((row) => String(row.id || "") === selectedAnalysisId);
    const owner = String(session.email || "").trim().toLowerCase();
    const cachedView = {
        data,
        selectedOpportunityIds,
        adjustmentByOpportunity,
        optimizeFor,
        activeTab,
    };
    costOptimizationViewCache.set(costOptimizationCacheKey(report, selectedAnalysisId, qty, normalizedTarget, owner), cachedView);
    costOptimizationViewCache.set(costOptimizationAnalysisCacheKey(selectedAnalysisId, qty, normalizedTarget, owner), cachedView);
  }, [
    session,
    data,
    selectedAnalysisId,
    qty,
    targetCost,
    reports,
    selectedOpportunityIds,
    adjustmentByOpportunity,
    optimizeFor,
    activeTab,
  ]);

  useEffect(() => {
    if (!selectedAnalysisId || !reports.length) return;
    const enteredTarget = Number(targetCost);
    const normalizedTarget = Number.isFinite(enteredTarget) && enteredTarget > 0 ? enteredTarget : null;
    const report = reports.find((row) => String(row.id || "") === selectedAnalysisId);
    const cached = readCostOptimizationViewCache(
      report,
      selectedAnalysisId,
      qty,
      normalizedTarget,
      String(session?.email || "").trim().toLowerCase(),
    );
    if (!cached) return;
    setData(cached.data);
    setSelectedOpportunityIds(cached.selectedOpportunityIds);
    setAdjustmentByOpportunity(cached.adjustmentByOpportunity);
    setOptimizeFor(cached.optimizeFor);
    setActiveTab(cached.activeTab);
    setBusy(false);
    setRefreshing(false);
    setError("");
  }, [selectedAnalysisId, qty, targetCost, reports]);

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

  useReleaseTiming("/cost-optimization", Boolean(data) && !busy);

  const opt = (data?.optimization || {}) as CostRow;
  const opportunities = (opt.opportunities || []) as CostRow[];
  const drivers = (opt.top_cost_parts || []) as CostRow[];
  const missingRows = (opt.missing_price_rows || []) as CostRow[];
  const optimizationRows = (opt.rows || []) as CostRow[];
  const activeAnalysisId = String(data?.analysis_id || selectedAnalysisId || "").trim();
  const componentCount = Number(opt.component_count || 0);
  const pricedCount = Number(opt.priced_component_count || 0);
  const userEnteredPriceCount = Number(opt.user_entered_price_count || 0);
  const coverage = componentCount ? Math.round((pricedCount / componentCount) * 100) : 0;
  const currencies = (opt.currencies || []) as string[];
  const currency = String(opt.currency || (currencies.length === 1 ? currencies[0] : ""));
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
  useEffect(() => {
    if (!session || !data || !selectedAnalysisId || calculationMatchesInputs || busy) return;
    let active = true;
    const timer = window.setTimeout(() => {
      const target = Number(targetCost);
      void fetchCostOptimization(session.access_token, {
        analysisId: selectedAnalysisId, buildQuantity: qty,
        targetUnitCost: Number.isFinite(target) && target > 0 ? target : undefined,
      }).then(result => { if (active) { setData(result); setError(""); } })
        .catch(err => { if (active) setError(err instanceof Error ? err.message : "Cost analysis could not load."); });
    }, 400);
    return () => { active = false; window.clearTimeout(timer); };
  }, [session, selectedAnalysisId, qty, targetCost, data, calculationMatchesInputs, busy]);

  if (!session) return null;
  const procurementFor = (mpn: unknown) => {
    const query = new URLSearchParams();
    if (activeAnalysisId) query.set("analysis_id", activeAnalysisId);
    if (mpn) query.set("part_number", String(mpn));
    return `/procurement?${query.toString()}`;
  };
  const isPriceBreakOption = (row: CostRow) => /price.break/i.test(String(row.Lever || row.Category || ""));
  const isDropInOption = (row: CostRow) => {
    const original = normalizedMpn(row["Part Number"]);
    const recommended = normalizedMpn(row["Recommended Part Number"] || row["Part Number"]);
    const lever = String(row.Lever || "").toLowerCase();
    return original !== recommended && (
      lever.includes("approved edr alternate")
      || (lever.includes("verified drop-in alternate") && row["Drop-In Qualified"] === true)
      || (lever.includes("packaging variant") && row["Drop-In Qualified"] === true)
    );
  };
  const selectedRows: CostRow[] = [];
  const selectedPartKeys = new Set<string>();
  for (const selectedId of selectedOpportunityIds) {
    const row = opportunities.find((item) => String(item["Opportunity ID"] || "") === selectedId);
    if (!row) continue;
    const key = `${String(row["Analysis ID"] || activeAnalysisId || "")}::${normalizedMpn(row["Part Number"])}`;
    if (selectedPartKeys.has(key)) continue;
    selectedPartKeys.add(key);
    selectedRows.push(row);
  }
  const filteredOpportunityOptions = [...opportunities]
    .filter((row) => {
      if (optimizeFor !== "drop-in") return true;
      const original = normalizedMpn(row["Part Number"]);
      const recommended = normalizedMpn(row["Recommended Part Number"] || row["Part Number"]);
      const lever = String(row.Lever || "").toLowerCase();
      return original === recommended
        || lever.includes("approved edr alternate")
        || (lever.includes("verified drop-in alternate") && row["Drop-In Qualified"] === true
          && row["Lifecycle Guardrail"] === "Active"
          && row["Compliance Guardrail"] === "RoHS / REACH verified")
        || (lever.includes("packaging variant") && row["Drop-In Qualified"] === true);
    })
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
  const opportunityGroupMap = new Map<string, OpportunityGroup>();
  for (const row of filteredOpportunityOptions) {
    const key = `${String(row["Analysis ID"] || activeAnalysisId || "")}::${normalizedMpn(row["Part Number"])}`;
    const lever = String(row.Lever || row.Category || "Cost review");
    const existing = opportunityGroupMap.get(key);
    if (existing) {
      existing.options.push(row);
      if (!existing.levers.includes(lever)) existing.levers.push(lever);
    } else {
      opportunityGroupMap.set(key, { key, primary: row, options: [row], levers: [lever] });
    }
  }
  const filteredOpportunities = [...opportunityGroupMap.values()];
  const priceBreakRows = filteredOpportunities.filter((group) => group.options.some(isPriceBreakOption));
  const dropInRows = filteredOpportunities.filter((group) => group.options.some(isDropInOption));
  const visibleOpportunityGroups = activeTab === "price-breaks"
    ? priceBreakRows
    : activeTab === "alternates"
      ? dropInRows
      : filteredOpportunities;
  const selectedCurrencies = [...new Set(selectedRows.map((row) => String(row.Currency || "").toUpperCase()).filter(Boolean))];
  const selectedNetByCurrency = selectedRows.reduce<Record<string, number>>((totals, row) => {
    const code = String(row.Currency || "").toUpperCase();
    if (!code) return totals;
    const adjustment = adjustmentAmount(adjustmentByOpportunity[String(row["Opportunity ID"] || "")]);
    totals[code] = (totals[code] || 0) + Number(row["Estimated Run Savings"] || 0) - adjustment;
    return totals;
  }, {});
  const selectedNetSavings = selectedRows.length === 0
    ? 0
    : selectedCurrencies.length === 1 && (!currency || selectedCurrencies[0] === currency.toUpperCase())
      ? selectedNetByCurrency[selectedCurrencies[0]] || 0
      : null;
  const selectedLeadDeltas = selectedRows
    .map((row) => Number(row["Lead Time Delta Weeks"]))
    .filter(Number.isFinite);
  const averageLeadDelta = selectedLeadDeltas.length
    ? selectedLeadDeltas.reduce((sum, value) => sum + value, 0) / selectedLeadDeltas.length
    : null;
  const recordedBuildQuantity = Number(opt.build_quantity || qty);
  const pricedSubtotalsPerBuild = (opt.priced_subtotals_per_build || {}) as Record<string, unknown>;
  const pricedSubtotalCurrencies = Object.keys(pricedSubtotalsPerBuild);
  const recordedUnitCost = opt.current_cost_per_build === null || opt.current_cost_per_build === undefined
    ? pricedSubtotalCurrencies.length === 1 ? Number(pricedSubtotalsPerBuild[pricedSubtotalCurrencies[0]]) : null
    : Number(opt.current_cost_per_build);
  const localRunCost = qty !== recordedBuildQuantity && recordedUnitCost !== null
    ? projectSavedCost(optimizationRows, qty, recordedBuildQuantity, recordedUnitCost * recordedBuildQuantity, currency)
    : null;
  const buildQuantity = localRunCost !== null ? qty : recordedBuildQuantity;
  const baselineUnitCost = localRunCost !== null ? localRunCost / qty : recordedUnitCost;
  const baselineRunCost = baselineUnitCost === null
    ? null
    : baselineUnitCost * buildQuantity;
  const projectedRunCost = baselineRunCost !== null && selectedNetSavings !== null && (qty === recordedBuildQuantity || !selectedRows.length)
    ? baselineRunCost - selectedNetSavings
    : null;
  const projectedUnitCost = projectedRunCost !== null && buildQuantity > 0
    ? projectedRunCost / buildQuantity
    : null;
  const guardrailRows = selectedRows.length ? selectedRows : optimizationRows;
  const verifiedGuardrailCount = guardrailRows.filter((row) => {
    const lifecycle = String(row["Lifecycle Guardrail"] || row.Lifecycle || "").toLowerCase();
    const compliance = String(row["Compliance Guardrail"] || "").toLowerCase();
    return lifecycle.includes("active")
      && !lifecycle.includes("needs verification")
      && compliance.includes("verified")
      && !compliance.includes("needs verification");
  }).length;
  const guardrailPercent = guardrailRows.length
    ? Math.round((verifiedGuardrailCount / guardrailRows.length) * 100)
    : 0;
  const allVerifiedOffers = optimizationRows.flatMap((row) =>
    Array.isArray(row["All Verified Offers"]) ? row["All Verified Offers"] as CostRow[] : [],
  );
  const distributors = [...new Set(allVerifiedOffers.map((offer) => String(offer.distributor || "").trim()).filter(Boolean))];
  const approvedAlternateRows = selectedRows.filter((row) => String(row["EDR Decision ID"] || "").trim());
  const drawerOriginalMpn = drawerSelection
    ? String(drawerSelection.row["Part Number"] || "")
    : "";
  const drawerOriginalManufacturer = String(drawerSelection?.row.Manufacturer || "");
  const drawerSourceRow = optimizationRows.find((row) => (
    normalizedMpn(row["Part Number"]) === normalizedMpn(drawerOriginalMpn)
    && normalizedMpn(row.Manufacturer) === normalizedMpn(drawerOriginalManufacturer)
  )) || optimizationRows.find(
    (row) => normalizedMpn(row["Part Number"]) === normalizedMpn(drawerOriginalMpn),
  );
  const drawerOffers = Array.isArray(drawerSourceRow?.["All Verified Offers"])
    ? drawerSourceRow["All Verified Offers"] as CostRow[]
    : [];
  const drawerAlternateRows = drawerSelection
    ? opportunities.filter((row) => (
      normalizedMpn(row["Part Number"]) === normalizedMpn(drawerOriginalMpn)
      && normalizedMpn(row.Manufacturer) === normalizedMpn(drawerOriginalManufacturer)
      && normalizedMpn(row["Recommended Part Number"]) !== normalizedMpn(drawerOriginalMpn)
    ))
      .filter((row, index, rows) => rows.findIndex((candidate) => (
        normalizedMpn(candidate["Recommended Part Number"]) === normalizedMpn(row["Recommended Part Number"])
      )) === index)
    : [];
  const drawerSecondaryOpportunityRows = drawerSelection
    ? opportunities.filter((row) => (
      normalizedMpn(row["Part Number"]) === normalizedMpn(drawerOriginalMpn)
      && String(row["Analysis ID"] || activeAnalysisId || "") === String(drawerSelection.row["Analysis ID"] || activeAnalysisId || "")
      && String(row["Opportunity ID"] || "") !== String(drawerSelection.row["Opportunity ID"] || "")
      && !drawerAlternateRows.some((alternate) => String(alternate["Opportunity ID"] || "") === String(row["Opportunity ID"] || ""))
    ))
    : [];
  const drawerComparisonRows: CostRow[] = drawerAlternateRows.flatMap((row): CostRow[] => (
    Array.isArray(row["Candidate Comparison Evidence"])
      ? (row["Candidate Comparison Evidence"] as CostRow[]).map((spec): CostRow => ({
        ...(spec as CostRow),
        candidateMpn: String(row["Recommended Part Number"] || "Candidate"),
      }))
      : []
  ));
  const drawerRequiredQuantity = Math.max(0, Number(
    drawerSelection?.row["Required Order Quantity"]
      || Number(drawerSourceRow?.["Quantity per Build"] || 0) * Number(opt.build_quantity || qty),
  ));
  const priceCurveQuantities = [...new Set([1, 10, 25, 100, 250, 500, 1000, drawerRequiredQuantity].filter((value) => value > 0))].sort((a, b) => a - b);
  const drawerDistributors = ["DigiKey", "Mouser", "Newark"];

  function distributorKey(value: unknown) {
    const key = normalizedMpn(value);
    if (key.includes("digikey")) return "digikey";
    if (key.includes("mouser")) return "mouser";
    if (key.includes("newark") || key.includes("element14") || key.includes("farnell")) return "newark";
    return key;
  }

  function drawerOfferAtQuantity(distributor: string, quantity: number) {
    const key = distributorKey(distributor);
    const candidates: Array<{ offer: CostRow; purchaseQuantity: number }> = [];
    for (const offer of drawerOffers) {
      const source = distributorKey(offer.distributor);
      if (source !== key) continue;
      const minimum = Math.max(quantity, Number(offer.minimum_order_quantity || 0));
      const pack = Math.max(1, Number(offer.pack_quantity || 1));
      const purchaseQuantity = Math.ceil(minimum / pack) * pack;
      const priceBreakQuantity = asNumber(offer.price_break_quantity);
      const applicable = priceBreakQuantity === null
        ? quantity === drawerRequiredQuantity
        : priceBreakQuantity <= purchaseQuantity;
      if (applicable) candidates.push({ offer, purchaseQuantity });
    }
    if (!candidates.length) return null;
    const currenciesAtQuantity = new Set(candidates.map(({ offer }) => String(offer.currency || "").toUpperCase()).filter(Boolean));
    if (currenciesAtQuantity.size > 1) return { multiple_currencies: true } as CostRow;
    const selected = [...candidates].sort((a, b) => {
      const aBreak = asNumber(a.offer.price_break_quantity) || 0;
      const bBreak = asNumber(b.offer.price_break_quantity) || 0;
      return bBreak - aBreak || Number(a.offer.unit_price || 0) - Number(b.offer.unit_price || 0);
    })[0];
    return { ...selected.offer, curve_purchase_quantity: selected.purchaseQuantity };
  }

  function drawerOpportunityForOffer(distributor: string, quantity: number) {
    const offer = drawerOfferAtQuantity(distributor, quantity);
    if (!offer || offer.multiple_currencies || offer.unit_price === null || offer.unit_price === undefined) return null;
    const price = Number(offer.unit_price);
    const purchaseQuantity = Number(offer.curve_purchase_quantity || quantity);
    if (!Number.isFinite(price) || !Number.isFinite(purchaseQuantity)) return null;
    return opportunities.find((row) => {
      const lever = String(row.Lever || "").toLowerCase();
      return normalizedMpn(row["Part Number"]) === normalizedMpn(drawerOriginalMpn)
        && normalizedMpn(row.Manufacturer) === normalizedMpn(drawerOriginalManufacturer)
        && normalizedMpn(row["Recommended Part Number"] || row["Part Number"]) === normalizedMpn(drawerOriginalMpn)
        && distributorKey(row.Supplier) === distributorKey(distributor)
        && Math.abs(Number(row["Estimated Target Price"] || 0) - price) < 0.0000001
        && Number(row["Recommended Purchase Quantity"] || row["Required Order Quantity"] || 0) === purchaseQuantity
        && (lever.includes("price-break") || lever.includes("arbitrage"));
    }) || null;
  }

  function toggleOpportunity(row: CostRow, checked: boolean) {
    const id = String(row["Opportunity ID"] || "");
    const originalMpn = normalizedMpn(row["Part Number"]);
    const originalAnalysis = String(row["Analysis ID"] || activeAnalysisId || "");
    if (!id) return;
    setSelectedOpportunityIds((current) => {
      if (!checked) return current.filter((value) => value !== id);
      const withoutConflict = current.filter((value) => {
        const selected = opportunities.find((item) => String(item["Opportunity ID"] || "") === value);
        return !selected
          || String(selected["Analysis ID"] || activeAnalysisId || "") !== originalAnalysis
          || normalizedMpn(selected["Part Number"]) !== originalMpn;
      });
      return [...withoutConflict, id];
    });
  }

  function toggleOpportunityGroup(group: OpportunityGroup, checked: boolean, preferredRow = group.primary) {
    const primary = preferredRow;
    if (checked) {
      toggleOpportunity(primary, true);
      return;
    }
    const analysisId = String(primary["Analysis ID"] || activeAnalysisId || "");
    const mpn = normalizedMpn(primary["Part Number"]);
    setSelectedOpportunityIds((current) => current.filter((id) => {
      const selected = opportunities.find((row) => String(row["Opportunity ID"] || "") === id);
      return !selected
        || String(selected["Analysis ID"] || activeAnalysisId || "") !== analysisId
        || normalizedMpn(selected["Part Number"]) !== mpn;
    }));
  }

  function openCostDrawer(kind: CostDrawerSelection["kind"], row: CostRow) {
    setDrawerSelection({ kind, row });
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

  async function submitSelectedPlan(): Promise<string[] | null> {
    if (!session || !activeAnalysisId || !calculationMatchesInputs || !selectedRows.length || !decisionReviewer.trim()) return null;
    setPlanBusy(true);
    setPlanError("");
    setPlanMessage("");
    let savedCount = 0;
    let alreadySavedCount = 0;
    const savedDecisionIds: string[] = [];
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
          const existing = decisions.find((decision) => costDecisionKey(String(decision.opportunity_id || ""), decision.adjustment_costs) === key);
          if (existing?.id) savedDecisionIds.push(existing.id);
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
        if (result.decision.id) savedDecisionIds.push(result.decision.id);
        existingPlanKeys.add(key);
        savedCount += 1;
      }
      setPlanMessage(`${savedCount} selected cost decision${savedCount === 1 ? "" : "s"} recorded as pending review.${alreadySavedCount ? ` ${alreadySavedCount} already recorded option${alreadySavedCount === 1 ? "" : "s"} were skipped.` : ""}`);
      return savedDecisionIds;
    } catch (err) {
      setPlanError(`${savedCount} of ${selectedRows.length} decision${selectedRows.length === 1 ? "" : "s"} saved. ${err instanceof Error ? err.message : "The remaining decisions could not be saved."}`);
      return null;
    } finally {
      setPlanBusy(false);
    }
  }

  async function openRevisionWithSelectedPlan() {
    const ids = [...new Set(approvedAlternateRows.map((row) => String(row["EDR Decision ID"] || "").trim()).filter(Boolean))];
    if (!selectedRows.length || !activeAnalysisId) return;
    setPlanError("");
    setPlanMessage("");
    const savedDecisionIds = await submitSelectedPlan();
    if (!savedDecisionIds?.length) return;
    const query = new URLSearchParams({
      open_revision: "1",
      cost_decisions: [...new Set(savedDecisionIds)].join(","),
    });
    if (ids.length) query.set("apply_decisions", ids.join(","));
    router.push(`/reports/${encodeURIComponent(activeAnalysisId)}?${query.toString()}`);
  }

  return (
    <Shell session={session}>
      <div className="cv-cost-page">
        <PageHeader
          meta={PAGE_META.cost}
          actions={
            <PrimaryLink href={activeAnalysisId ? `/procurement?analysis_id=${encodeURIComponent(activeAnalysisId)}#compare-buying-plans` : "/procurement#compare-buying-plans"}>
              Compare buying plans
            </PrimaryLink>
          }
        />
        <div className="cv-cost-toolbar cv-card pad">
          <div className="cv-field">
            <label htmlFor="cost-analysis">BOM Analysis</label>
            <select
              id="cost-analysis"
              aria-label="Cost optimization BOM context"
              value={selectedAnalysisId}
              disabled={busy && reports.length === 0}
              onChange={(event) => {
                const nextId = event.target.value;
                const nextReport = reports.find((row) => String(row.id || "") === nextId);
                const enteredTarget = Number(targetCost);
                const normalizedTarget = Number.isFinite(enteredTarget) && enteredTarget > 0 ? enteredTarget : null;
                const cached = nextId ? readCostOptimizationViewCache(
                  nextReport,
                  nextId,
                  qty,
                  normalizedTarget,
                  String(session?.email || "").trim().toLowerCase(),
                ) : null;
                setSelectedOpportunityIds(cached?.selectedOpportunityIds || []);
                setAdjustmentByOpportunity(cached?.adjustmentByOpportunity || {});
                if (cached) {
                  setOptimizeFor(cached.optimizeFor);
                  setActiveTab(cached.activeTab);
                }
                setSelectedAnalysisId(nextId);
                setData(cached?.data || null);
                setBusy(!cached && Boolean(nextId));
                setRefreshing(Boolean(cached));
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
          <div className="cv-field">
            <label htmlFor="cost-build-quantity">Build Qty</label>
            <input id="cost-build-quantity" type="number" step={1} min={1} max={10000000} value={qty} onChangeCapture={() => measureSimulationChange("/cost-optimization", "build-quantity")} onChange={(event) => setQty(Math.max(1, Math.floor(Number(event.target.value) || 1)))} />
          </div>
          <div className="cv-field">
            <label htmlFor="cost-target">Target Unit Cost</label>
            <input id="cost-target" type="number" min="0.0001" step="0.0001" value={targetCost} onChange={(event) => setTargetCost(event.target.value)} placeholder="Optional" />
          </div>
          <div className="cv-field">
            <label htmlFor="cost-optimize-for">Optimization Mode</label>
            <select id="cost-optimize-for" value={optimizeFor} onChange={(event) => { setOptimizeFor(event.target.value); setSelectedOpportunityIds([]); }}>
              <option value="balanced">Balanced Savings &amp; Safety</option>
              <option value="max-savings">Max Cost Reduction</option>
              <option value="drop-in">Zero Redesign / Drop-In Only</option>
            </select>
          </div>
          <button type="button" className="cv-button primary" disabled={refreshing || !selectedAnalysisId} onClick={() => void load(qty, selectedAnalysisId)}>
            {refreshing ? "Recalculating…" : "Recalculate"}
          </button>
        </div>

        {data ? (
          <div className="cv-cost-context" role="status">
            <span className="cv-cost-context-label">Saved evidence snapshot</span>
            <span>{partial ? `Pricing covers ${pricedCount} of ${componentCount} BOM lines.` : `${pricedCount} of ${componentCount} BOM lines have saved prices.`}</span>
            {userEnteredPriceCount > 0 ? <span>{userEnteredPriceCount} user-entered price{userEnteredPriceCount === 1 ? "" : "s"} need source confirmation.</span> : null}
            <span className="cv-cost-context-distributors">{distributors.length ? `${distributors.join(" · ")} evidence` : "No distributor offers in this snapshot"}</span>
            <PrimaryLink href={procurementFor("")}>Add or refresh quotes</PrimaryLink>
          </div>
        ) : null}
        {data && !calculationMatchesInputs ? <div className="cv-cost-inline-note" role="status">{localRunCost !== null ? "Showing a saved-price projection while detailed opportunities update." : "Updating the saved-evidence simulation for these inputs."}</div> : null}
        {refreshing && data ? <span className="cv-cost-refresh-state" role="status">Refreshing saved supplier evidence…</span> : null}
        {exportError && !planModalOpen ? <div className="cv-error" role="alert">{exportError}</div> : null}
        {busy && !data ? <LoadingCard label="Calculating BOM cost and savings from saved price evidence…" /> : null}
        {error ? <div className="cv-error" role="alert">Cost Optimization could not load. {error}</div> : null}
        {planError && !planModalOpen ? <div className="cv-error" role="alert">Selected savings could not be prepared for the revision. {planError}</div> : null}
        {!busy && !reports.length ? (
          <EmptyState icon="cost" title="Analyze a BOM to start" body="Cost Optimization uses a saved analysis. Run a BOM analysis first, then return here to see its priced subtotal, coverage, and sourcing opportunities." action={<PrimaryLink href="/bom-analyzer">Start BOM analysis</PrimaryLink>} />
        ) : null}
        {!busy && reports.length > 0 && !data && !error ? (
          <EmptyState icon="cost" title="Select a saved analysis" body="Choose the BOM report to model. Cost results are scoped to that saved analysis." />
        ) : null}
      {!busy && data ? (
        <>
          <section className="cv-cost-kpis" aria-label="Live cost optimization impact">
            <article className="cv-cost-kpi">
              <span className="cv-cost-kpi-label">Net Build Savings</span>
              <strong className={`cv-cost-kpi-value${selectedNetSavings !== null && selectedNetSavings < 0 ? " is-amber" : " is-green"}`}>
                {qty !== recordedBuildQuantity && selectedRows.length ? "Updating selected savings" : selectedNetSavings === null ? "Mixed currencies" : selectedNetSavings > 0
                  ? `Save ${formatMoney(selectedNetSavings, selectedCurrencies[0])}`
                  : selectedNetSavings < 0
                    ? `${formatMoney(Math.abs(selectedNetSavings), selectedCurrencies[0])} added cost`
                    : selectedRows.length ? "Break-even" : "Select options"}
                {selectedNetSavings !== null && selectedNetSavings !== 0 && baselineRunCost ? (
                  <small>{Math.abs(selectedNetSavings / baselineRunCost * 100).toFixed(1)}% {selectedNetSavings > 0 ? "saved" : "added cost"}</small>
                ) : null}
              </strong>
              <div className="cv-cost-kpi-detail">
                {partial ? "Priced-line unit cost: " : "Unit Cost: "}{projectedUnitCost === null ? "—" : formatMoney(projectedUnitCost, currency)} vs. {baselineUnitCost === null ? "—" : formatMoney(baselineUnitCost, currency)} baseline
                {partial ? <span className="cv-cost-unit-coverage">{pricedCount}/{componentCount} BOM lines priced</span> : null}
                {normalizedEnteredTarget !== null && projectedUnitCost !== null ? (
                  <span className={`cv-cost-pill ${partial || projectedUnitCost > normalizedEnteredTarget ? "amber" : "green"}`}>
                    {partial
                      ? projectedUnitCost <= normalizedEnteredTarget
                        ? "Below target · partial"
                        : `${formatMoney(projectedUnitCost - normalizedEnteredTarget, currency)} over · partial`
                      : projectedUnitCost <= normalizedEnteredTarget
                        ? "On Target"
                        : `${formatMoney(projectedUnitCost - normalizedEnteredTarget, currency)} over target`}
                  </span>
                ) : null}
              </div>
            </article>
            <article className="cv-cost-kpi">
              <span className="cv-cost-kpi-label">Price &amp; Lead-Time Impact</span>
              <strong className="cv-cost-kpi-value">{pricedCount} / {componentCount} parts priced</strong>
              <div className="cv-cost-kpi-detail">
                <span>{selectedRows.length && averageLeadDelta !== null
                  ? `Avg Lead Time: ${averageLeadDelta > 0 ? "+" : ""}${averageLeadDelta.toFixed(1)} weeks`
                  : "Avg Lead Time: select an option to model"}</span>
                <span className="cv-cost-pill blue">{distributors.length ? `${coverage}% priced · ${distributors.length} distributor${distributors.length === 1 ? "" : "s"}` : "No distributor quotes"}</span>
              </div>
            </article>
            <article className="cv-cost-kpi">
              <span className="cv-cost-kpi-label">Guardrail Health</span>
              <strong className={`cv-cost-kpi-value${guardrailPercent === 100 && guardrailRows.length ? " is-green" : ""}`}>
                {guardrailRows.length ? `${guardrailPercent}% Verified` : "Not verified"}
              </strong>
              <div className="cv-cost-kpi-detail">
                <span>{guardrailPercent === 100 && guardrailRows.length ? "Active lifecycle · RoHS / REACH verified" : `${verifiedGuardrailCount} / ${guardrailRows.length} rows pass saved lifecycle and RoHS / REACH checks`}</span>
                {guardrailPercent === 100 && guardrailRows.length ? <span className="cv-cost-check" aria-label="All displayed rows pass saved guardrails">✓</span> : null}
              </div>
            </article>
          </section>

          {currencies.length > 1 ? <div className="cv-cost-inline-note" role="status">Currencies are not converted. Saved subtotals: {Object.entries((opt.priced_subtotals_at_build_quantity || {}) as Record<string, unknown>).map(([code, amount]) => `${code} ${formatNumber(amount)}`).join(" · ")}.</div> : null}

          <section className="cv-cost-workbench cv-card pad" aria-label="Interactive savings simulation">
            <div className="cv-cost-workbench-head">
              <div>
                <h2>What-if savings simulation</h2>
                <p>
                  Analyzes all {componentCount} components in this saved BOM. {pricedCount} have saved prices and {missingRows.length} need pricing; only evidence-backed options appear below.
                  Select options to model savings and lead time. Nothing is ordered or applied to the BOM until you continue.
                </p>
              </div>
              <div className="cv-cost-workbench-actions">
                <span className="cv-data-note">{selectedRows.length} selected</span>
                <button type="button" className="cv-button small secondary" disabled={!selectedRows.length || !calculationMatchesInputs} onClick={() => { setPlanError(""); setPlanMessage(""); setExportError(""); setPlanModalOpen(true); }}>Export Cost Reduction Plan</button>
                <button type="button" className="cv-button primary" disabled={!calculationMatchesInputs || !selectedRows.length || planBusy} onClick={() => {
                  setPlanError(""); setPlanMessage(""); setExportError("");
                  if (decisionReviewer.trim()) void openRevisionWithSelectedPlan();
                  else setPlanModalOpen(true);
                }}>
                  {planBusy ? "Saving selected savings…" : `Apply Selected Savings to New Revision (${selectedRows.length}) →`}
                </button>
              </div>
            </div>

            <div className="cv-cost-tabs" role="tablist" aria-label="Cost optimization views">
              {[
                ["all", `All Opportunities (${filteredOpportunities.length})`],
                ["price-breaks", `Price-Break Sweet Spots (${priceBreakRows.length})`],
                ["alternates", `Drop-In Alternates (${dropInRows.length})`],
                ["drivers", `Cost Drivers (${drivers.length})`],
                ["unpriced", `Unpriced (${missingRows.length})`],
              ].map(([tab, label]) => (
                <button key={tab} type="button" role="tab" aria-selected={activeTab === tab} className={activeTab === tab ? "active" : ""} onClick={() => setActiveTab(tab as CostTab)}>
                  {label}
                </button>
              ))}
            </div>

            {activeTab === "drivers" ? (
              drivers.length ? <div className="cv-cost-table-wrap"><table className="cv-cost-table">
                <thead><tr><th>Part</th><th>Manufacturer</th><th>Qty / build</th><th>Unit price</th><th>Source</th><th>Extended cost</th><th>Action</th></tr></thead>
                <tbody>{drivers.map((row, index) => {
                  const mpn = String(row["Part Number"] || "");
                  const userEntered = String(row["Price Evidence"] || "").startsWith("User-entered");
                  const sourceDate = userEntered
                    ? row["Price Date"] ? `Price date ${formatDate(row["Price Date"])}` : `Imported ${formatDate(row["Price Recorded At"])}`
                    : `Snapshot ${formatDate(row["Price Retrieved At"])}`;
                  return <tr key={`${mpn}-${String(row.Currency)}-${index}`} className="cv-cost-click-row" tabIndex={0} onClick={() => openCostDrawer("driver", row)} onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); openCostDrawer("driver", row); } }}>
                    <td><strong>{mpn}</strong></td><td>{cleanUserText(String(row.Manufacturer || "Not recorded"))}</td>
                    <td>{Number(row["Quantity per Build"] || 0).toLocaleString()}</td><td>{formatMoney(row["Unit Price"], row.Currency, 4)}</td>
                    <td>{cleanUserText(String(row["Price Source"] || "Not recorded"))} · {sourceDate}</td>
                    <td><strong>{formatMoney(row["Extended Cost at Build Quantity"], row.Currency)}</strong></td>
                    <td><button type="button" className="cv-button small secondary" aria-haspopup="dialog" aria-controls="cost-comparison-drawer" aria-expanded={drawerSelection?.kind === "driver" && normalizedMpn(drawerSelection.row["Part Number"]) === normalizedMpn(mpn)} onClick={(event) => { event.stopPropagation(); openCostDrawer("driver", row); }}>Inspect &amp; Compare</button></td>
                  </tr>;
                })}</tbody>
              </table></div> : <EmptyState icon="cost" title="No priced cost drivers" body="Saved price evidence is needed to rank cost drivers." />
            ) : activeTab === "unpriced" ? (
              missingRows.length ? <div className="cv-cost-table-wrap"><table className="cv-cost-table">
                <thead><tr><th>Part</th><th>Manufacturer</th><th>Qty / build</th><th>Saved state</th><th>Action</th></tr></thead>
                <tbody>{missingRows.map((row, index) => {
                  const mpn = String(row["Part Number"] || "");
                  return <tr key={`${mpn}-${index}`} className="cv-cost-click-row" tabIndex={0} onClick={() => openCostDrawer("unpriced", row)} onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); openCostDrawer("unpriced", row); } }}>
                    <td><strong>{mpn}</strong></td><td>{cleanUserText(String(row.Manufacturer || "Not recorded"))}</td>
                    <td>{Number(row["Quantity per Build"] || 0).toLocaleString()}</td><td>No saved price applies at this order quantity</td>
                    <td><button type="button" className="cv-button small secondary" onClick={(event) => { event.stopPropagation(); openCostDrawer("unpriced", row); }}>Inspect &amp; Compare</button> <Link className="cv-button primary" href={procurementFor(mpn)} onClick={(event) => event.stopPropagation()}>Add quote</Link></td>
                  </tr>;
                })}</tbody>
              </table></div> : <EmptyState icon="cost" title="No unpriced lines" body="Every BOM line has a saved price applicable at this build quantity." />
            ) : visibleOpportunityGroups.length ? (
              <div className="cv-cost-table-wrap"><table className="cv-cost-table">
                <thead><tr><th>Select</th><th>Original part</th><th>Lever</th><th>Recommended option</th><th>Current → optimized cost</th><th>Added cost</th><th>Net savings</th><th>Guardrails</th><th>Inspect</th></tr></thead>
                <tbody>{visibleOpportunityGroups.map((group, index) => {
                  const selectedForGroup = selectedRows.find((selected) => (
                    String(selected["Analysis ID"] || activeAnalysisId || "") === String(group.primary["Analysis ID"] || activeAnalysisId || "")
                    && normalizedMpn(selected["Part Number"]) === normalizedMpn(group.primary["Part Number"])
                  ));
                  const categoryOption = activeTab === "price-breaks"
                    ? group.options.find(isPriceBreakOption)
                    : activeTab === "alternates"
                      ? group.options.find(isDropInOption)
                      : null;
                  const selectedMatchesView = selectedForGroup && (
                    activeTab === "all"
                    || (activeTab === "price-breaks" && isPriceBreakOption(selectedForGroup))
                    || (activeTab === "alternates" && isDropInOption(selectedForGroup))
                  );
                  const row = (selectedMatchesView ? selectedForGroup : null) || categoryOption || group.primary;
                  const mpn = String(row["Part Number"] || "");
                  const recommendedMpn = String(row["Recommended Part Number"] || mpn);
                  const opportunityId = String(row["Opportunity ID"] || "");
                  const adjustment = adjustmentAmount(adjustmentByOpportunity[opportunityId]);
                  const alreadyRecorded = decisions.some((decision) => costDecisionKey(String(decision.opportunity_id || ""), decision.adjustment_costs) === costDecisionKey(opportunityId, adjustment));
                  const netAfterAdjustment = Number(row["Estimated Run Savings"] || 0) - adjustment;
                  const extraQty = Number(row["Extra Quantity"] || 0);
                  const groupSelected = selectedRows.some((selected) => (
                    String(selected["Analysis ID"] || activeAnalysisId || "") === String(row["Analysis ID"] || activeAnalysisId || "")
                    && normalizedMpn(selected["Part Number"]) === normalizedMpn(mpn)
                  ));
                  return <tr key={group.key || opportunityId || `${mpn}-${String(row.Category)}-${index}`} className="cv-cost-click-row" tabIndex={0} onClick={() => openCostDrawer("opportunity", row)} onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); openCostDrawer("opportunity", row); } }}>
                    <td><input type="checkbox" onChangeCapture={() => measureSimulationChange("/cost-optimization", "savings-checkbox")} aria-label={`Select savings option for ${mpn}`} checked={groupSelected} onClick={(event) => event.stopPropagation()} onChange={(event) => toggleOpportunityGroup(group, event.target.checked, row)} /></td>
                    <td><strong>{mpn}</strong><small>{cleanUserText(String(row.Manufacturer || "Manufacturer not recorded"))} · {Number(row["Required Order Quantity"] || 0).toLocaleString()} required</small></td>
                    <td><div className="cv-cost-lever-badges">{group.levers.map((lever) => <span key={lever} className="cv-cost-pill blue">{cleanUserText(lever)}</span>)}</div>{row["Portfolio BOM Count"] ? <small>{Number(row["Portfolio BOM Count"])} BOMs · {Number(row["Portfolio Pool Units"] || 0).toLocaleString()} pooled</small> : null}</td>
                    <td><strong>{recommendedMpn}</strong><small>{cleanUserText(String(row["Current Supplier"] || "Current supplier"))} → {cleanUserText(String(row.Supplier || "Supplier not recorded"))}</small><small>Buy {Number(row["Recommended Purchase Quantity"] || row["Required Order Quantity"] || 0).toLocaleString()}{extraQty ? ` · ${extraQty.toLocaleString()} spare` : ""}{row["Target Pack Quantity"] ? ` · pack ${Number(row["Target Pack Quantity"]).toLocaleString()}` : ""}</small>{selectedForGroup && String(selectedForGroup["Opportunity ID"] || "") !== String(row["Opportunity ID"] || "") ? <small>Selected in plan: {cleanUserText(String(selectedForGroup.Lever || "Cost option"))} · {cleanUserText(String(selectedForGroup["Recommended Part Number"] || selectedForGroup["Part Number"] || ""))}</small> : null}</td>
                    <td>{formatMoney(row["Current Build Cost"], row.Currency)} → {formatMoney(row["Optimized Build Cost"], row.Currency)}</td>
                    <td><input type="number" aria-label={`Add one-time costs for ${mpn}`} min="0" step="0.01" value={adjustmentByOpportunity[opportunityId] || ""} placeholder="$0.00" onClick={(event) => event.stopPropagation()} onChange={(event) => setAdjustmentByOpportunity((current) => ({ ...current, [opportunityId]: event.target.value }))} /></td>
                    <td><strong className={netAfterAdjustment > 0 ? "cv-cost-positive" : "cv-cost-caution"}>{netAfterAdjustment > 0 ? `Save ${formatMoney(netAfterAdjustment, row.Currency)}` : netAfterAdjustment < 0 ? `${formatMoney(Math.abs(netAfterAdjustment), row.Currency)} added cost` : "Break-even"}</strong><small>{(Number(row["Savings Rate"] || 0) * 100).toFixed(1)}% before fees</small></td>
                    <td><span className={`cv-cost-pill ${row["Guardrail Level"] === "Clear" ? "green" : "amber"}`}>{cleanUserText(String(row["Guardrail Level"] || "Needs verification"))}</span><small title={cleanUserText(String(row["Guardrail Summary"] || row["Risk Context"] || ""))}>{cleanUserText(String(row["Compliance Guardrail"] || "Compliance needs verification"))}</small></td>
                    <td className="cv-cost-row-actions"><div className="cv-cost-row-actions-inner"><button type="button" className="cv-button small secondary" onClick={(event) => { event.stopPropagation(); openCostDrawer("opportunity", row); }}>Inspect &amp; Compare</button><button type="button" className="cv-button small secondary" disabled={!calculationMatchesInputs || alreadyRecorded} onClick={(event) => { event.stopPropagation(); setDecisionOpportunity(row); setDecisionError(""); setDecisionMessage(""); }}>{alreadyRecorded ? "Recorded" : "Record"}</button></div></td>
                  </tr>;
                })}</tbody>
              </table></div>
            ) : (
              <EmptyState icon="cost" title={opportunities.length ? "No options in this view" : "No verified savings opportunity"} body={opportunities.length ? "Change Optimization Mode or choose another opportunity tab to inspect the saved scenarios." : pricedCount ? "This saved snapshot has no lower exact-MPN source, approved alternate, or qualifying price-break scenario at the selected build quantity. Cadivor does not infer a qualified substitute or price." : "Add supplier pricing to the saved BOM before estimating savings."} action={<PrimaryLink href={activeAnalysisId ? procurementFor("") : "/procurement"}>Add or refresh quotes</PrimaryLink>} />
            )}
            <div className="cv-cost-workbench-footnote">Saved supplier prices are point-in-time evidence, not live quotes. Confirm identity, availability, freight, tax, MOQ, and qualification costs before purchasing.</div>
          </section>

          {decisions.length ? <details className="cv-cost-saved-decisions">
            <summary>Saved sourcing decisions <span>{decisions.length}</span></summary>
            <div>{decisions.map((decision) => <article key={decision.id}>
              <strong>{cleanUserText(decision.part_number || "Part")}{decision.recommended_part_number && decision.recommended_part_number !== decision.part_number ? ` → ${cleanUserText(decision.recommended_part_number)}` : ""}</strong>
              <span>{cleanUserText(decision.current_supplier || "Current")} → {cleanUserText(decision.recommended_supplier || "Suggested")} · {formatMoney(decision.estimated_net_savings, decision.currency)} · {cleanUserText(decision.status || "Pending review")}</span>
              <small>{cleanUserText(decision.reviewer || "Reviewer")} · {cleanUserText(decision.rationale || "")}</small>
            </article>)}</div>
          </details> : null}

          {drawerSelection && typeof document !== "undefined" ? createPortal((
            <div
              className="cv-bento-overlay cv-cost-drawer-overlay"
              onMouseDown={(event) => {
                if (event.target === event.currentTarget) setDrawerSelection(null);
              }}
            >
              <aside id="cost-comparison-drawer" className="cv-bento-drawer cv-cost-drawer" role="dialog" aria-modal="true" aria-labelledby="cost-drawer-title" onMouseDown={(event) => event.stopPropagation()}>
                <header className="cv-bento-drawer-head">
                  <div>
                    <span className="cv-eyebrow">Cost &amp; sourcing evidence</span>
                    <h2 id="cost-drawer-title">{drawerOriginalMpn || "Part details"}</h2>
                    <p>{cleanUserText(String(drawerSelection.row.Manufacturer || "Manufacturer not recorded"))} · {Number(drawerSelection.row["Required Order Quantity"] || drawerSelection.row["Quantity per Build"] || 0).toLocaleString()} required at this build quantity</p>
                  </div>
                  <button type="button" className="cv-bento-close" onClick={() => setDrawerSelection(null)} aria-label="Close cost and specification drawer">×</button>
                </header>
                <div className="cv-bento-drawer-body cv-cost-drawer-body">
                  <section className="cv-cost-drawer-section">
                    <div className="cv-cost-drawer-section-heading">
                      <div><h3>Quantity-break price curve</h3><p>Saved distributor evidence at each order quantity. No live quote is implied.</p></div>
                      <span className="cv-cost-pill blue">{distributors.length} source{distributors.length === 1 ? "" : "s"} in snapshot</span>
                    </div>
                    <div className="cv-cost-table-wrap cv-cost-curve-wrap">
                      <table className="cv-cost-table cv-cost-curve-table">
                        <thead><tr><th>Order quantity</th>{drawerDistributors.map((name) => <th key={name}>{name}</th>)}</tr></thead>
                        <tbody>{priceCurveQuantities.map((quantity) => (
                          <tr key={quantity}>
                            <th scope="row">{quantity.toLocaleString()} pcs{quantity === drawerRequiredQuantity ? " · BOM order" : ""}</th>
                            {drawerDistributors.map((name) => {
                              const offer = drawerOfferAtQuantity(name, quantity);
                              const savingsOption = drawerOpportunityForOffer(name, quantity);
                              return <td key={name}>
                                {offer ? offer.multiple_currencies ? <span className="cv-cost-not-recorded">Multiple currencies</span> : <>
                                  <strong>{formatMoney(offer.unit_price, offer.currency, 4)}</strong>
                                  <small>{offer.price_break_quantity ? `Saved tier from ${Number(offer.price_break_quantity).toLocaleString()}` : "Saved price; tier not recorded"}{Number(offer.curve_purchase_quantity) > quantity ? ` · MOQ / pack orders ${Number(offer.curve_purchase_quantity).toLocaleString()}` : ""}</small>
                                  <small>Extended: {formatMoney(Number(offer.unit_price) * Number(offer.curve_purchase_quantity || quantity), offer.currency)}</small>
                                  {savingsOption ? <button type="button" className="cv-button small secondary" aria-label={`Select ${name} quote for ${drawerOriginalMpn} savings plan`} disabled={!calculationMatchesInputs} onClick={() => { toggleOpportunity(savingsOption, true); setActiveTab("all"); setDrawerSelection(null); }}>Select for Savings Plan</button> : null}
                                </> : <span className="cv-cost-not-recorded">Not recorded</span>}
                              </td>;
                            })}
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                    <p className="cv-cost-drawer-note">The saved BOM snapshot may not contain a price at every break. Ask the distributor for a current quote before ordering.</p>
                  </section>

                  {drawerSecondaryOpportunityRows.length ? (
                    <section className="cv-cost-drawer-section">
                      <div className="cv-cost-drawer-section-heading">
                        <div><h3>Other savings options for this part</h3><p>Choose one sourcing or quantity scenario. Selecting an option replaces any other selected scenario for this MPN.</p></div>
                      </div>
                      <div className="cv-cost-table-wrap">
                        <table className="cv-cost-table cv-cost-alternate-table">
                          <thead><tr><th>Lever</th><th>Recommended option / source</th><th>Current → optimized</th><th>Net impact</th><th></th></tr></thead>
                          <tbody>{drawerSecondaryOpportunityRows.map((row) => {
                            const opportunityId = String(row["Opportunity ID"] || "");
                            const isSelected = selectedOpportunityIds.includes(opportunityId);
                            const savings = Number(row["Estimated Run Savings"] || 0) - adjustmentAmount(adjustmentByOpportunity[opportunityId]);
                            return <tr key={opportunityId}>
                              <td><span className="cv-cost-pill blue">{cleanUserText(String(row.Lever || row.Category || "Cost review"))}</span></td>
                              <td><strong>{cleanUserText(String(row["Recommended Part Number"] || drawerOriginalMpn))}</strong><small>{cleanUserText(String(row.Supplier || "Supplier not recorded"))} · Buy {Number(row["Recommended Purchase Quantity"] || row["Required Order Quantity"] || 0).toLocaleString()}</small></td>
                              <td>{formatMoney(row["Current Build Cost"], row.Currency)} → {formatMoney(row["Optimized Build Cost"], row.Currency)}</td>
                              <td><strong className={savings > 0 ? "cv-cost-positive" : "cv-cost-caution"}>{savings > 0 ? `Save ${formatMoney(savings, row.Currency)}` : savings < 0 ? `${formatMoney(Math.abs(savings), row.Currency)} added cost` : "Break-even"}</strong></td>
                              <td><button type="button" className={`cv-button small ${isSelected ? "secondary" : "primary"}`} aria-pressed={isSelected} disabled={!calculationMatchesInputs} onClick={() => { toggleOpportunity(row, true); setActiveTab("all"); }}>{isSelected ? "Selected" : "Select for Savings Plan"}</button></td>
                            </tr>;
                          })}</tbody>
                        </table>
                      </div>
                    </section>
                  ) : null}

                  <section className="cv-cost-drawer-section">
                    <div className="cv-cost-drawer-section-heading">
                      <div><h3>Approved &amp; verified alternate comparison</h3><p>Shows approved EDR alternates and explicitly verified drop-ins with exact-MPN supplier pricing.</p></div>
                    </div>
                    {drawerAlternateRows.length ? (
                      <div className="cv-cost-table-wrap cv-cost-alternate-wrap">
                        <table className="cv-cost-table cv-cost-alternate-table">
                          <thead><tr><th>Alternate</th><th>Lifecycle / compliance</th><th>Stock</th><th>Lead time</th><th>Unit price delta</th><th></th></tr></thead>
                          <tbody>{drawerAlternateRows.map((row) => {
                            const opportunityId = String(row["Opportunity ID"] || "");
                            const isSelected = selectedOpportunityIds.includes(opportunityId);
                            const unitDelta = Number(row["Estimated Target Price"] || 0) - Number(row["Current Unit Price"] || 0);
                            return <tr key={opportunityId}>
                              <td><strong>{String(row["Recommended Part Number"] || "")}</strong><small>{cleanUserText(String(row["Recommended Manufacturer"] || "Manufacturer not recorded"))} · {cleanUserText(String(row.Supplier || "Supplier not recorded"))}</small></td>
                              <td><span className={`cv-cost-pill ${row["Guardrail Level"] === "Clear" ? "green" : "amber"}`}>{cleanUserText(String(row["Lifecycle Guardrail"] || "Needs verification"))}</span><small>{cleanUserText(String(row["Compliance Guardrail"] || "Compliance needs verification"))}</small></td>
                              <td>{row["Target Stock"] === null || row["Target Stock"] === undefined ? "Not recorded" : Number(row["Target Stock"]).toLocaleString()}</td>
                              <td>{row["Target Lead Time Weeks"] === null || row["Target Lead Time Weeks"] === undefined ? "Not recorded" : `${formatNumber(row["Target Lead Time Weeks"])} weeks`}</td>
                              <td><strong className={unitDelta <= 0 ? "cv-cost-positive" : "cv-cost-caution"}>{unitDelta <= 0 ? "−" : "+"}{formatMoney(Math.abs(unitDelta), row.Currency, 4)}</strong><small>{formatMoney(row["Estimated Run Savings"], row.Currency)} estimated per build</small></td>
                              <td><button type="button" className={`cv-button small ${isSelected ? "secondary" : "primary"}`} aria-pressed={isSelected} disabled={!calculationMatchesInputs} onClick={() => { toggleOpportunity(row, true); setActiveTab("all"); setDrawerSelection(null); }}>{isSelected ? "Selected" : "Select for Savings Plan"}</button></td>
                            </tr>;
                          })}</tbody>
                        </table>
                      </div>
                    ) : <div className="cv-cost-drawer-empty">No approved EDR alternate or explicitly verified drop-in with an applicable saved supplier price is available for this part. Unqualified search leads are not presented as drop-ins.</div>}
                    {drawerComparisonRows.length ? (
                      <div className="cv-cost-spec-comparison">
                        <h4>Saved engineering comparison evidence</h4>
                        <div className="cv-cost-table-wrap">
                          <table className="cv-cost-table cv-cost-spec-table">
                            <thead><tr><th>Attribute</th><th>Original</th><th>Candidate MPN</th><th>Candidate value</th><th>Evidence status</th></tr></thead>
                            <tbody>{drawerComparisonRows.map((spec, index) => (
                              <tr key={`${String(spec.candidateMpn)}-${String(spec.Attribute || spec.attribute)}-${index}`}>
                                <td><strong>{cleanUserText(String(spec.Attribute || spec.attribute || "Specification"))}</strong></td>
                                <td>{cleanUserText(String(spec.Original || spec.original || "Not recorded"))}</td>
                                <td>{cleanUserText(String(spec.candidateMpn || "Candidate"))}</td>
                                <td>{cleanUserText(String(spec["Selected Alternative"] || spec.selected_alternative || spec.Candidate || spec.candidate || "Not recorded"))}</td>
                                <td>{cleanUserText(String(spec.Status || spec.status || "Not recorded"))}</td>
                              </tr>
                            ))}</tbody>
                          </table>
                        </div>
                      </div>
                    ) : null}
                    <div className="cv-cost-specs-note">
                      {drawerComparisonRows.length
                        ? "Specifications above come from the saved EDR comparison snapshot. Confirm the current datasheet and board-level fit before release."
                        : "Electrical and package specifications are not stored in this cost snapshot, so this drawer does not infer a drop-in fit. Use Compare Parts to review parametric evidence."}
                      <PrimaryLink href={`/compare-parts?analysis_id=${encodeURIComponent(activeAnalysisId)}&part_number=${encodeURIComponent(drawerOriginalMpn)}`}>Compare part specifications</PrimaryLink>
                    </div>
                  </section>
                </div>
              </aside>
            </div>
          ), document.body) : null}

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
                    <p>Selected options and their cost rationale are saved as pending review before the revision editor opens. Approved EDR alternates update BOM rows; distributor, price-break, and portfolio choices appear as sourcing context in the revision popup without changing BOM identity.</p>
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
                  <button type="button" className="cv-button" onClick={() => void openRevisionWithSelectedPlan()} disabled={planBusy || exportBusy !== null || !calculationMatchesInputs || !decisionReviewer.trim() || !selectedRows.length}>{planBusy ? "Saving plan…" : "Save plan & open revision popup"}</button>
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
        </>
      ) : null}
      </div>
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
