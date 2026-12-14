"use client";

import { FormEvent, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter, useSearchParams } from "next/navigation";
import { EmptyState } from "@/components/EmptyState";
import { Shell } from "@/components/Shell";
import { LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink } from "@/components/PageHeader";
import {
  downloadSupplyRiskPlan,
  fetchProcurement,
  getDecisionCandidates,
  listDecisionRecords,
  listReports,
  listSupplyRiskScenarios,
  recordDecision,
  runSupplyRisk,
  saveSupplyRiskScenario,
  type DecisionRecord,
  type SavedSupplyScenario,
} from "@/lib/api";
import { cleanUserText, userFacingLabel } from "@/lib/display";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";

type Row = Record<string, unknown>;
type StressTest = "baseline" | "primary-outage" | "single-source-failure";
type LeadHorizon = "immediate" | "8-weeks" | "16-weeks";
type SupplyTab = "shortfall" | "single-source" | "long-lead" | "covered" | "unverified";
type Mitigation = {
  id: string;
  kind: "distributor" | "approved-alternate";
  label: string;
  mpn: string;
  manufacturer: string;
  supplier: string;
  stock: number;
  leadWeeks: number | null;
  unitPrice: number | null;
  currency: string;
  retrievedAt: string;
  decisionId?: string;
  sourceRow?: Row;
};
type SupplyPart = {
  key: string;
  row: Row;
  procurement: Row | null;
  offers: Row[];
  mitigations: Mitigation[];
  baseStock: number | null;
  quantityPerBuild: number;
  mpn: string;
  manufacturer: string;
  leadWeeks: number | null;
  sourceCount: number | null;
  lifecycle: string;
  currency: string;
  unitPrice: number | null;
  unverified: boolean;
};

function mpnKey(value: unknown) {
  return String(value || "").replace(/[^a-z0-9]/gi, "").toLowerCase();
}

function sourceKey(value: unknown) {
  const normalized = String(value || "").replace(/[^a-z0-9]/gi, "").toLowerCase();
  if (normalized.includes("digikey")) return "digikey";
  if (normalized.includes("mouser")) return "mouser";
  if (normalized.includes("newark") || normalized.includes("farnell")) return "newark";
  return normalized;
}

function numeric(value: unknown): number | null {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const parsed = Number(String(value).replace(/,/g, ""));
  return Number.isFinite(parsed) ? parsed : null;
}

function formatCount(value: unknown) {
  const amount = numeric(value);
  return amount === null ? "—" : Math.floor(amount).toLocaleString();
}

function formatMoney(value: number | null, currency = "USD") {
  if (value === null || !Number.isFinite(value)) return "Not recorded";
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: /^[A-Z]{3}$/.test(currency) ? currency : "USD",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(value);
  } catch {
    return `${currency || "USD"} ${value.toFixed(2)}`;
  }
}

function dateLabel(value: unknown) {
  const date = new Date(String(value || ""));
  return Number.isNaN(date.getTime())
    ? "Observation date not recorded"
    : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function analysisLabel(row: Row) {
  const project = userFacingLabel(row.project_name, "");
  const bom = userFacingLabel(row.bom_name || row.filename, "");
  const revision = userFacingLabel(row.revision, "");
  const name = [project, bom].filter(Boolean).join(" · ") || "Saved analysis";
  return revision ? `${name} (rev ${revision})` : name;
}

function partKey(mpn: unknown, manufacturer: unknown) {
  return `${mpnKey(mpn)}::${String(manufacturer || "").trim().toLowerCase()}`;
}

function supplierOffers(part: Row | null): Row[] {
  const raw = part?.supplier_offers ?? part?.["Supplier Offers"];
  if (Array.isArray(raw)) return raw.filter((item): item is Row => Boolean(item && typeof item === "object"));
  if (raw && typeof raw === "object") return [raw as Row];
  return [];
}

function candidateStock(record: DecisionRecord, candidateMpn: string): Mitigation | null {
  const snapshot = (record.comparison_snapshot || {}) as Row;
  const cards = (snapshot.part_cards || {}) as Row;
  const cardB = (cards.b || {}) as Row;
  const supplierEvidence = (snapshot.supplier_evidence || {}) as Row;
  const evidenceB = (supplierEvidence.part_b || {}) as Row;
  const evidenceMpn = String(evidenceB.mpn || evidenceB.manufacturer_part_number || cardB.mpn || "");
  if (mpnKey(evidenceMpn) !== mpnKey(candidateMpn) || evidenceB.supplier_data_verified !== true) return null;

  const offersRaw = evidenceB.supplier_offers;
  const offers = Array.isArray(offersRaw) ? offersRaw.filter((item): item is Row => Boolean(item && typeof item === "object")) : [];
  const exactOffers = offers.filter((offer) => {
    const listedMpn = String(offer.mpn || offer.offered_mpn || candidateMpn);
    return mpnKey(listedMpn) === mpnKey(candidateMpn) && numeric(offer.stock) !== null && Number(offer.stock) > 0;
  });
  const bestOffer = exactOffers.sort((a, b) => Number(b.stock || 0) - Number(a.stock || 0))[0];
  const stock = bestOffer ? numeric(bestOffer.stock) : numeric(evidenceB.stock_total ?? evidenceB.total_market_stock ?? cardB.stock_total ?? cardB.available_stock);
  if (stock === null || stock <= 0) return null;
  const price = numeric(bestOffer?.unit_price ?? evidenceB.unit_price ?? cardB.unit_price);
  const lead = numeric(bestOffer?.lead_time_weeks ?? evidenceB.lead_time_weeks ?? cardB.lead_time_weeks);
  return {
    id: `edr:${String(record.id || record.decision_id || "")}:${candidateMpn}`,
    kind: "approved-alternate",
    label: `${candidateMpn}${bestOffer?.supplier || bestOffer?.distributor ? ` · ${String(bestOffer.supplier || bestOffer.distributor)}` : ""}`,
    mpn: candidateMpn,
    manufacturer: String(bestOffer?.offered_manufacturer || evidenceB.manufacturer || cardB.manufacturer || record.manufacturer_b || ""),
    supplier: String(bestOffer?.supplier || bestOffer?.distributor || "Approved alternate evidence"),
    stock: Math.floor(stock),
    leadWeeks: lead,
    unitPrice: price,
    currency: String(bestOffer?.currency || evidenceB.unit_price_currency || evidenceB.currency || "USD"),
    retrievedAt: String(bestOffer?.retrieved_at || evidenceB.retrieved_at || ""),
    decisionId: String(record.id || record.decision_id || ""),
    sourceRow: bestOffer || evidenceB,
  };
}

function SupplyRiskInner() {
  const session = useRequireSession();
  const router = useRouter();
  const searchParams = useSearchParams();
  const requestedAnalysisId = (searchParams.get("analysis_id") || "").trim();
  const [buildQty, setBuildQty] = useState(100);
  const [leadHorizon, setLeadHorizon] = useState<LeadHorizon>("16-weeks");
  const [stressTest, setStressTest] = useState<StressTest>("baseline");
  const [data, setData] = useState<Row | null>(null);
  const [procurementData, setProcurementData] = useState<Row | null>(null);
  const [reports, setReports] = useState<Row[]>([]);
  const [decisionRecords, setDecisionRecords] = useState<DecisionRecord[]>([]);
  const [savedScenarios, setSavedScenarios] = useState<SavedSupplyScenario[]>([]);
  const [selectedMitigations, setSelectedMitigations] = useState<Record<string, string>>({});
  const [activeTab, setActiveTab] = useState<SupplyTab>("shortfall");
  const [drawerPartKey, setDrawerPartKey] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(true);
  const [applying, setApplying] = useState(false);
  const [exporting, setExporting] = useState<"xlsx" | "pdf" | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedMessage, setSavedMessage] = useState("");
  const [selectedAnalysisId, setSelectedAnalysisId] = useState("");

  const loadScenario = useCallback(async (analysisId: string, quantity: number, stress: StressTest) => {
    if (!session || !analysisId) {
      setData(null);
      setProcurementData(null);
      setBusy(false);
      return;
    }
    setBusy(true);
    setError("");
    setActionError("");
    setSelectedMitigations({});
    setDrawerPartKey(null);
    const supplierLoss = stress === "baseline" ? 0 : 1;
    const [scenarioResult, procurementResult, decisionsResult, savedResult] = await Promise.allSettled([
      runSupplyRisk(session.access_token, {
        analysis_id: analysisId,
        build_quantity: quantity,
        stock_reduction_percent: 0,
        supplier_loss: supplierLoss,
        demand_growth_percent: 0,
        include_lifecycle_event: false,
      }),
      fetchProcurement(session.access_token, analysisId),
      listDecisionRecords(session.access_token, analysisId),
      listSupplyRiskScenarios(session.access_token, analysisId),
    ]);
    if (scenarioResult.status === "fulfilled") setData(scenarioResult.value);
    else {
      setData(null);
      setError(scenarioResult.reason instanceof Error ? scenarioResult.reason.message : "Supply scenario could not load.");
    }
    if (procurementResult.status === "fulfilled") setProcurementData(procurementResult.value);
    else setProcurementData(null);
    if (decisionsResult.status === "fulfilled") setDecisionRecords(decisionsResult.value.records || []);
    else setDecisionRecords([]);
    if (savedResult.status === "fulfilled") setSavedScenarios(savedResult.value.scenarios || []);
    else setSavedScenarios([]);
    setBusy(false);
  }, [session]);

  useEffect(() => {
    if (!session) return;
    let active = true;
    setBusy(true);
    listReports(session.access_token)
      .then(({ reports: reportRows }) => {
        if (!active) return;
        const available = ((reportRows || []) as Row[])
          .filter((row) => String(row.id || "").trim())
          .sort((a, b) => (new Date(String(b.created_at || "")).getTime() || 0) - (new Date(String(a.created_at || "")).getTime() || 0));
        setReports(available);
        const chosen = available.some((row) => String(row.id) === requestedAnalysisId)
          ? requestedAnalysisId
          : String(available[0]?.id || "");
        setSelectedAnalysisId(chosen);
        if (!chosen) {
          setData(null);
          setProcurementData(null);
          setBusy(false);
          return;
        }
        void loadScenario(chosen, buildQty, stressTest);
      })
      .catch((err) => {
        if (active) {
          setReports([]);
          setError(err instanceof Error ? err.message : "Saved analyses could not load.");
          setBusy(false);
        }
      });
    return () => { active = false; };
    // Initial data is loaded once per requested saved analysis.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, requestedAnalysisId]);

  const scenario = (data?.scenario || {}) as Row;
  const scenarioRows = (scenario.rows || []) as Row[];
  const procurementRows = (procurementData?.parts || []) as Row[];
  const procurementByKey = useMemo(() => {
    const map = new Map<string, Row>();
    for (const item of procurementRows) map.set(partKey(item.mpn || item.MPN, item.manufacturer || item.Manufacturer), item);
    return map;
  }, [procurementRows]);

  const parts = useMemo<SupplyPart[]>(() => scenarioRows.map((row) => {
    const mpn = String(row["Part Number"] || "");
    const manufacturer = String(row.Manufacturer || "");
    const key = partKey(mpn, manufacturer);
    const procurement = procurementByKey.get(key) || procurementByKey.get(partKey(mpn, "")) || null;
    const offers = supplierOffers(procurement);
    const originalSourceCount = numeric(row["Original Sources"]);
    const sourceCount = numeric(row["Scenario Sources"] ?? row["Original Sources"]);
    const primarySupplier = sourceKey(procurement?.supplier);
    const lostSupplier = stressTest === "primary-outage"
      ? primarySupplier
      : stressTest === "single-source-failure" && originalSourceCount === 1
        ? primarySupplier
        : "";
    const mitigations: Mitigation[] = [];
    const eligibleSourceOffers = offers
      .filter((offer) => {
        const offeredMpn = String(offer.offered_mpn || offer.mpn || mpn);
        const supplier = sourceKey(offer.supplier || offer.distributor);
        return mpnKey(offeredMpn) === mpnKey(mpn)
          && (!lostSupplier || supplier !== lostSupplier)
          && offer.is_current === true
          && offer.stock_verified === true
          && numeric(offer.stock) !== null
          && Number(offer.stock) > 0;
      })
      .sort((a, b) => Number(b.stock || 0) - Number(a.stock || 0));
    const uniqueSourceOffers = new Map<string, Row>();
    for (const offer of eligibleSourceOffers) {
      const supplierKey = sourceKey(offer.supplier || offer.distributor);
      if (supplierKey && !uniqueSourceOffers.has(supplierKey)) uniqueSourceOffers.set(supplierKey, offer);
    }
    const sourceOffers = [...uniqueSourceOffers.values()];
    const seenSuppliers = new Set<string>();
    for (const offer of sourceOffers) {
      const supplier = String(offer.supplier || offer.distributor || "").trim();
      const supplierKey = sourceKey(supplier);
      if (!supplier || seenSuppliers.has(supplierKey)) continue;
      seenSuppliers.add(supplierKey);
      mitigations.push({
        id: `${key}:supplier:${supplierKey}`,
        kind: "distributor",
        label: `${supplier} · ${Math.floor(Number(offer.stock)).toLocaleString()} available`,
        mpn,
        manufacturer,
        supplier,
        stock: Math.floor(Number(offer.stock)),
        leadWeeks: numeric(offer.lead_time_weeks),
        unitPrice: numeric(offer.unit_price),
        currency: String(offer.currency || procurement?.currency || "USD"),
        retrievedAt: String(offer.retrieved_at || ""),
        sourceRow: offer,
      });
    }
    if (seenSuppliers.size > 1) {
      const sourceStock = sourceOffers.reduce((total, offer) => total + Number(offer.stock || 0), 0);
      const priceCurrencies = [...new Set(sourceOffers.map((offer) => String(offer.currency || "").toUpperCase()).filter(Boolean))];
      const prices = sourceOffers.map((offer) => numeric(offer.unit_price));
      const sourceLeadTimes = sourceOffers.map((offer) => numeric(offer.lead_time_weeks)).filter((value): value is number => value !== null);
      const retrievedDates = sourceOffers.map((offer) => String(offer.retrieved_at || "")).filter(Boolean).sort();
      mitigations.push({
        id: `${key}:supplier-pool`,
        kind: "distributor",
        label: `Multi-distributor pool · ${seenSuppliers.size} sources · ${sourceStock.toLocaleString()} available`,
        mpn,
        manufacturer,
        supplier: sourceOffers.map((offer) => offer.supplier || offer.distributor).filter(Boolean).join(" + "),
        stock: sourceStock,
        leadWeeks: sourceLeadTimes.length ? Math.max(...sourceLeadTimes) : null,
        // Use the highest saved unit price as a conservative blended estimate.
        unitPrice: priceCurrencies.length === 1 && prices.length && prices.every((price) => price !== null) ? Math.max(...prices as number[]) : null,
        currency: priceCurrencies.length === 1 ? priceCurrencies[0] : String(procurement?.currency || "USD"),
        retrievedAt: retrievedDates[retrievedDates.length - 1] || "",
      });
    }
    for (const record of decisionRecords) {
      if (record.decision !== "approve_alternate" || mpnKey(record.part_a) !== mpnKey(mpn)) continue;
      for (const candidate of getDecisionCandidates(record)) {
        const mitigation = candidateStock(record, candidate.mpn);
        if (mitigation) mitigations.push(mitigation);
      }
    }
    let stock = numeric(row["Scenario Stock"]);
    const originalStock = numeric(row["Original Stock"]);
    if (stressTest === "primary-outage" && primarySupplier && originalStock !== null) {
      const primaryOffer = offers.find((offer) =>
        sourceKey(offer.supplier || offer.distributor) === primarySupplier
        && offer.is_current === true
        && offer.stock_verified === true
        && numeric(offer.stock) !== null,
      );
      if (primaryOffer) stock = Math.max(0, originalStock - Number(primaryOffer.stock));
    }
    const leadWeeks = numeric(row["Lead Time Weeks"]);
    const lifecycle = String(row.Lifecycle || row["Lifecycle Status"] || procurement?.lifecycle || "Unknown");
    const evidenceClass = String(procurement?.stock_evidence_class || procurement?.evidence_class || "missing").toLowerCase();
    const stockHasSourceEvidence = Boolean(procurement && (
      evidenceClass === "live-authorized-supplier"
      || (Array.isArray(procurement.stock_evidence) && procurement.stock_evidence.length)
      || offers.some((offer) => offer.stock_verified === true)
    ));
    const unitPrice = numeric(procurement?.unit_price ?? row["Unit Price"]);
    const currency = String(procurement?.currency || "USD");
    const filteredMitigations = mitigations.filter((item) => {
      if (leadHorizon === "immediate") return item.stock > 0;
      if (item.leadWeeks === null) return false;
      return item.leadWeeks <= (leadHorizon === "8-weeks" ? 8 : 16);
    }).sort((a, b) => b.stock - a.stock);
    return {
      key,
      row,
      procurement,
      offers,
      mitigations: filteredMitigations,
      baseStock: stock,
      quantityPerBuild: Math.max(1, numeric(row["Quantity per Build"]) || 1),
      mpn,
      manufacturer,
      leadWeeks,
      sourceCount,
      lifecycle,
      currency,
      unitPrice,
      unverified: stock === null || !stockHasSourceEvidence,
    };
  }), [scenarioRows, procurementByKey, decisionRecords, leadHorizon, stressTest]);

  const partByKey = useMemo(() => new Map(parts.map((part) => [part.key, part])), [parts]);
  const selectedParts = useMemo(() => parts.flatMap((part) => {
    const optionId = selectedMitigations[part.key];
    const option = part.mitigations.find((item) => item.id === optionId);
    return option ? [{ part, option }] : [];
  }), [parts, selectedMitigations]);

  function effectiveStock(part: SupplyPart, optionId = selectedMitigations[part.key]): number | null {
    const mitigation = part.mitigations.find((item) => item.id === optionId);
    if (!mitigation) return part.baseStock;
    if (mitigation.kind === "approved-alternate") return (part.baseStock ?? 0) + mitigation.stock;
    // The scenario stock can already aggregate sources. Use the larger verified
    // source pool rather than summing it and risking double-counting inventory.
    return Math.max(part.baseStock ?? 0, mitigation.stock);
  }

  const evaluatedParts = useMemo(() => parts.map((part) => {
    const available = effectiveStock(part);
    const required = part.quantityPerBuild * buildQty;
    const selected = part.mitigations.find((item) => item.id === selectedMitigations[part.key]) || null;
    const selectedLead = selected?.leadWeeks ?? part.leadWeeks;
    const lifecycleRisk = /obsolete|eol|nrnd|not recommended/i.test(part.lifecycle);
    const shortfall = available !== null && available < required;
    return {
      ...part,
      available,
      required,
      shortage: available === null ? null : Math.max(0, required - available),
      selected,
      effectiveLeadWeeks: selectedLead,
      lifecycleRisk,
      shortfall,
      singleSource: part.sourceCount !== null && part.sourceCount <= 1,
      longLead: part.leadWeeks !== null && part.leadWeeks > 12,
      fullyCovered: available !== null && available >= required,
    };
  }), [parts, buildQty, selectedMitigations]);

  const selectedAnalysis = reports.find((row) => String(row.id || "") === selectedAnalysisId) || {};
  const knownCapacities = evaluatedParts.filter((part) => part.available !== null)
    .map((part) => Math.floor((part.available || 0) / part.quantityPerBuild));
  const displayedBuilds = knownCapacities.length ? Math.min(...knownCapacities) : 0;
  const knownPartCount = evaluatedParts.filter((part) => part.available !== null).length;
  const unknownPartCount = evaluatedParts.length - knownPartCount;
  const unverifiedPartCount = evaluatedParts.filter((part) => part.unverified).length;
  const evidenceComplete = unknownPartCount === 0 && unverifiedPartCount === 0 && evaluatedParts.length > 0;
  const rawBuildsSupported = knownPartCount ? Math.max(0, displayedBuilds) : 0;
  const buildsSupported = Math.min(buildQty, rawBuildsSupported);
  const extraCapacity = Math.max(0, rawBuildsSupported - buildQty);
  const shortfallParts = evaluatedParts.filter((part) => part.shortfall);
  const atRiskParts = evaluatedParts.filter((part) => part.shortfall || part.lifecycleRisk || part.singleSource || part.longLead || part.unverified);
  const worstLead = evaluatedParts.reduce<number | null>((worst, part) => {
    if (part.effectiveLeadWeeks === null) return worst;
    return worst === null ? part.effectiveLeadWeeks : Math.max(worst, part.effectiveLeadWeeks);
  }, null);
  const selectedCostDelta = selectedParts.length
    ? selectedParts.every(({ part, option }) => option.unitPrice !== null && part.unitPrice !== null && option.currency === part.currency)
      ? selectedParts.reduce((total, { part, option }) => total + ((option.unitPrice || 0) - (part.unitPrice || 0)) * part.quantityPerBuild * buildQty, 0)
      : null
    : 0;
  const selectedMitigationCount = selectedParts.length;
  const isReady = buildsSupported >= buildQty && evidenceComplete;
  const percentSupported = buildQty > 0 ? Math.min(100, Math.round((buildsSupported / buildQty) * 100)) : 0;
  const activePart = drawerPartKey ? partByKey.get(drawerPartKey) || null : null;
  const drawerPart = activePart ? evaluatedParts.find((part) => part.key === activePart.key) : null;
  const drawerAlternates = activePart ? decisionRecords
    .filter((record) => record.decision === "approve_alternate" && mpnKey(record.part_a) === mpnKey(activePart.mpn))
    .flatMap((record) => getDecisionCandidates(record).map((candidate) => ({
      record,
      candidate,
      mitigation: candidateStock(record, candidate.mpn),
    }))) : [];
  const drawerOfferRows: Row[] = drawerPart ? [...drawerPart.offers] : [];
  const drawerStockEvidence = drawerPart && Array.isArray(drawerPart.procurement?.stock_evidence)
    ? drawerPart.procurement.stock_evidence.filter((item): item is Row => Boolean(item && typeof item === "object"))
    : [];
  const sourcesWithStock = new Set(drawerOfferRows
    .filter((offer) => numeric(offer.stock) !== null)
    .map((offer) => sourceKey(offer.supplier || offer.distributor)));
  for (const evidence of drawerStockEvidence) {
    const supplier = String(evidence.source || evidence.supplier || "").trim();
    const supplierKey = sourceKey(supplier);
    if (!supplier || sourcesWithStock.has(supplierKey) || numeric(evidence.stock) === null) continue;
    sourcesWithStock.add(supplierKey);
    drawerOfferRows.push({
      supplier,
      offered_mpn: String(evidence.mpn || drawerPart?.mpn || ""),
      stock: evidence.stock,
      lead_time_weeks: null,
      unit_price: null,
      is_current: false,
      stock_verified: false,
      retrieved_at: evidence.retrieved_at || "",
      evidence_only: true,
    });
  }
  const visibleRows = useMemo(() => {
    if (activeTab === "shortfall") return evaluatedParts.filter((part) => part.shortfall || part.lifecycleRisk || part.singleSource || part.longLead || part.unverified);
    if (activeTab === "single-source") return evaluatedParts.filter((part) => part.singleSource);
    if (activeTab === "long-lead") return evaluatedParts.filter((part) => part.longLead);
    if (activeTab === "covered") return evaluatedParts.filter((part) => part.fullyCovered && !part.shortfall);
    return evaluatedParts.filter((part) => part.unverified);
  }, [activeTab, evaluatedParts]);
  const tabs: Array<{ id: SupplyTab; label: string; count: number }> = [
    { id: "shortfall", label: "Shortfall & At-Risk Parts", count: atRiskParts.length },
    { id: "single-source", label: "Single-Source Bottlenecks", count: evaluatedParts.filter((part) => part.singleSource).length },
    { id: "long-lead", label: "Long Lead Time >12 Wks", count: evaluatedParts.filter((part) => part.longLead).length },
    { id: "covered", label: "Fully Covered Parts", count: evaluatedParts.filter((part) => part.fullyCovered).length },
    { id: "unverified", label: "Unverified Stock", count: evaluatedParts.filter((part) => part.unverified).length },
  ];
  const supplierLossForCurrent = stressTest === "baseline" ? 0 : 1;
  const simulatedInputsMatch = Number((data?.parameters as Row | undefined)?.build_quantity) === buildQty
    && Number((data?.parameters as Row | undefined)?.supplier_loss) === supplierLossForCurrent;

  async function simulate(event?: FormEvent) {
    event?.preventDefault();
    if (!selectedAnalysisId) return;
    await loadScenario(selectedAnalysisId, buildQty, stressTest);
  }

  function updateSelectedMitigation(part: SupplyPart, mitigationId: string | null) {
    setSelectedMitigations((current) => {
      const next = { ...current };
      if (!mitigationId) delete next[part.key];
      else next[part.key] = mitigationId;
      return next;
    });
  }

  function selectAllRecommended() {
    setSelectedMitigations((current) => {
      const next = { ...current };
      for (const part of evaluatedParts) {
        if (!part.shortfall && !part.lifecycleRisk && !part.singleSource && !part.longLead) continue;
        if (part.mitigations.length) next[part.key] = part.mitigations[0].id;
      }
      return next;
    });
  }

  async function applyMitigationsToRevision() {
    if (!session || !selectedAnalysisId || !selectedParts.length) return;
    setApplying(true);
    setActionError("");
      const approvedDecisionIds = new Set<string>();
    const plan = selectedParts.map(({ part, option }) => ({
      mpn: part.mpn,
      manufacturer: part.manufacturer,
      mitigation_type: option.kind,
      mitigation: option.label,
      recommended_mpn: option.mpn,
      supplier: option.supplier,
      available_stock: option.stock,
      lead_time_weeks: option.leadWeeks,
      unit_price: option.unitPrice,
      currency: option.currency,
      rationale: `${option.kind === "approved-alternate" ? "Approved alternate" : "Verified distributor source"} selected for the ${stressTest.replaceAll("-", " ")} supply scenario. The saved scenario supports ${buildQty.toLocaleString()} builds; this option records ${option.stock.toLocaleString()} units${option.leadWeeks !== null ? ` and ${option.leadWeeks} weeks lead time` : ""}. Confirm current stock, identity, commercial terms, and qualification before release.`,
    }));
    try {
      for (const { part, option } of selectedParts) {
        if (option.decisionId) approvedDecisionIds.add(option.decisionId);
        const rationale = `Supply continuity scenario: selected ${option.label} for ${part.mpn} under the ${stressTest.replaceAll("-", " ")} scenario. Recorded stock: ${option.stock.toLocaleString()} units; recorded lead time: ${option.leadWeeks === null ? "not stated" : `${option.leadWeeks} weeks`}; recorded price: ${formatMoney(option.unitPrice, option.currency)}. This source-revision record holds the part for review; it does not approve an alternate or authorize a purchase. Confirm current quote, availability, fit, and terms in the new revision before release.${option.decisionId ? ` The alternate candidate is linked to previously approved EDR ${option.decisionId}; its approval does not transfer to the new revision.` : ""}`;
        const alreadyRecorded = decisionRecords.some((record) =>
          record.decision === "hold_for_review"
          && mpnKey(record.part_a) === mpnKey(part.mpn)
          && record.rationale === rationale,
        );
        if (alreadyRecorded) continue;
        const response = await recordDecision(session.access_token, {
          analysis_id: selectedAnalysisId,
          part_a: part.mpn,
          part_b: part.mpn,
          manufacturer_a: part.manufacturer,
          manufacturer_b: part.manufacturer,
          decision: "hold_for_review",
          reviewer: session.email || "Workspace reviewer",
          rationale,
          residual_risk: "medium",
          follow_up_action: "Confirm supplier identity, current stock, lead time, and commercial terms before release.",
        });
        if (!response.record?.id) throw new Error(`Supply review record for ${part.mpn} was not returned.`);
      }
      try {
        window.sessionStorage.setItem(`cadivor:supply-mitigation-plan:${selectedAnalysisId}`, JSON.stringify({
          created_at: new Date().toISOString(),
          build_quantity: buildQty,
          stress_test: stressTest,
          lead_time_horizon: leadHorizon,
          selected: plan,
        }));
      } catch { /* Storage is a handoff aid; EDR records above remain authoritative. */ }
      const query = new URLSearchParams({ open_revision: "1", supply_plan: "1" });
      const decisionIds = [...approvedDecisionIds];
      if (decisionIds.length) query.set("apply_decisions", decisionIds.join(","));
      router.push(`/reports/${encodeURIComponent(selectedAnalysisId)}?${query.toString()}`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "The selected supply mitigations could not be recorded.");
    } finally {
      setApplying(false);
    }
  }

  async function exportReadinessPlan(format: "xlsx" | "pdf") {
    if (!session || !selectedAnalysisId || !data) return;
    setExporting(format);
    setActionError("");
    try {
      await downloadSupplyRiskPlan(session.access_token, format, {
        analysis_id: selectedAnalysisId,
        build_quantity: buildQty,
        stock_reduction_percent: 0,
        supplier_loss: supplierLossForCurrent,
        demand_growth_percent: 0,
        stress_test: stressTest,
        lead_time_horizon: leadHorizon,
        selected_mitigations: selectedParts.map(({ part, option }) => ({
          mpn: part.mpn,
          manufacturer: part.manufacturer,
          mitigation_type: option.kind,
          recommended_mpn: option.mpn,
          supplier: option.supplier,
          available_stock: option.stock,
          lead_time_weeks: option.leadWeeks,
          unit_price: option.unitPrice,
          currency: option.currency,
          retrieved_at: option.retrievedAt,
        })),
      });
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Build readiness export could not be generated.");
    } finally {
      setExporting(null);
    }
  }

  async function onSaveScenario(event: FormEvent) {
    event.preventDefault();
    if (!session || !selectedAnalysisId || !simulatedInputsMatch) return;
    setSaving(true);
    setSavedMessage("");
    setActionError("");
    try {
      const result = await saveSupplyRiskScenario(session.access_token, {
        analysis_id: selectedAnalysisId,
        build_quantity: buildQty,
        stock_reduction_percent: 0,
        supplier_loss: supplierLossForCurrent,
        title: `${stressTest.replaceAll("-", " ")} · build ${buildQty}`,
      });
      setSavedScenarios((current) => [result.scenario, ...current.filter((item) => item.id !== result.scenario.id)]);
      setSavedMessage("Scenario saved to this BOM report.");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "The scenario could not be saved.");
    } finally {
      setSaving(false);
    }
  }

  if (!session) return null;
  const selectedCount = selectedMitigationCount;
  const unverifiedStockEvidence = String(procurementData?.stock_coverage || data?.stock_coverage || "");
  const stressDescription = stressTest === "baseline"
    ? "Uses the saved stock snapshot with no supplier loss."
    : stressTest === "primary-outage"
      ? "Removes recorded primary-distributor stock when a verified source breakdown exists; otherwise uses the backend's even-share source-count assumption."
      : "Models one source lost. This is a planning assumption from saved source counts, not a live outage feed.";

  return (
    <Shell session={session}>
      <div className="cv-cost-page cv-supply-page">
        <PageHeader
          meta={PAGE_META.supply}
          actions={selectedAnalysisId ? <PrimaryLink href={`/reports/${encodeURIComponent(selectedAnalysisId)}`}>Open selected report</PrimaryLink> : null}
        />

        <form className="cv-cost-toolbar cv-card pad" onSubmit={simulate}>
          <div className="cv-field">
            <label htmlFor="supply-analysis">BOM Analysis</label>
            <select id="supply-analysis" value={selectedAnalysisId} disabled={busy && reports.length === 0} onChange={(event) => {
              const nextId = event.target.value;
              setSelectedAnalysisId(nextId);
              setData(null);
              setProcurementData(null);
              setDecisionRecords([]);
              setSelectedMitigations({});
              const params = new URLSearchParams(searchParams.toString());
              params.delete("analysis_id");
              if (nextId) params.set("analysis_id", nextId);
              router.replace(`/supply-risk?${params.toString()}`, { scroll: false });
            }}>
              {reports.map((row) => {
                const id = String(row.id || "");
                return id ? <option key={id} value={id}>{analysisLabel(row)}</option> : null;
              })}
            </select>
          </div>
          <div className="cv-field">
            <label htmlFor="supply-build">Target Build Qty</label>
            <input id="supply-build" type="number" min={1} max={10000000} step={1} value={buildQty} onChange={(event) => setBuildQty(Math.max(1, Number(event.target.value) || 1))} />
          </div>
          <div className="cv-field">
            <label htmlFor="supply-horizon">Lead-Time Horizon</label>
            <select id="supply-horizon" value={leadHorizon} onChange={(event) => { setLeadHorizon(event.target.value as LeadHorizon); setSelectedMitigations({}); }}>
              <option value="immediate">Immediate / In-Stock Only</option>
              <option value="8-weeks">Within 8 Weeks</option>
              <option value="16-weeks">Within 16 Weeks</option>
            </select>
          </div>
          <div className="cv-field">
            <label htmlFor="supply-stress">Scenario Stress Test</label>
            <select id="supply-stress" value={stressTest} onChange={(event) => { setStressTest(event.target.value as StressTest); setSelectedMitigations({}); }}>
              <option value="baseline">Baseline Authorized Stock</option>
              <option value="primary-outage">Primary Distributor Outage</option>
              <option value="single-source-failure">Single-Source Failure</option>
            </select>
          </div>
          <button className="cv-button primary" type="submit" disabled={busy || !selectedAnalysisId}>{busy ? "Simulating…" : "Simulate"}</button>
        </form>
        <div className="cv-cost-context cv-supply-context">
          <strong className="cv-cost-context-label">{analysisLabel(selectedAnalysis)}</strong>
          <span>{stressDescription}</span>
          <span className="cv-cost-context-distributors">{unverifiedStockEvidence === "complete" ? "Saved stock coverage complete" : unverifiedStockEvidence === "partial" ? "Some part stock is unverified" : "Stock is a saved snapshot, not a live inventory check"}</span>
          {selectedAnalysisId ? <a href={`/procurement?analysis_id=${encodeURIComponent(selectedAnalysisId)}`} className="cv-link">Review source evidence →</a> : null}
        </div>

        {busy ? <LoadingCard label="Recalculating saved stock and source-loss assumptions…" /> : null}
        {error ? <div className="cv-error" role="alert">Supply Risk Scenario could not load. {error}</div> : null}
        {!busy && !reports.length ? <EmptyState icon="risk" title="Analyze a BOM to start" body="Supply scenarios need one saved BOM to calculate part quantities and build capacity. Run a BOM analysis first." action={<PrimaryLink href="/bom-analyzer">Start BOM analysis</PrimaryLink>} /> : null}
        {!busy && reports.length > 0 && !data ? <EmptyState icon="risk" title="Select a saved BOM analysis" body="Choose a saved BOM and simulate its supply readiness." /> : null}

        {!busy && data ? (
          <>
            {!simulatedInputsMatch ? <div className="cv-cost-inline-note" role="status">Inputs changed. Select <strong>Simulate</strong> to refresh the saved supply snapshot and stress assumptions. Checkbox changes below remain local to this scenario.</div> : null}
            <section className="cv-cost-kpis cv-supply-kpis">
              <article className="cv-card cv-cost-kpi">
                <div className="cv-cost-kpi-label">Builds Supported</div>
                <div className={`cv-cost-kpi-value ${isReady ? "is-green" : "is-amber"}`}>
                  {knownPartCount ? <>{buildsSupported.toLocaleString()} of {buildQty.toLocaleString()} builds <small>({percentSupported}%)</small></> : "Unknown"}
                </div>
                <div className="cv-cost-kpi-detail"><span className={`cv-cost-pill ${isReady ? "green" : "amber"}`}>{isReady ? "Build Ready" : buildsSupported >= buildQty ? "Needs verification" : `Blocked by ${Math.max(shortfallParts.length, 1)} part${Math.max(shortfallParts.length, 1) === 1 ? "" : "s"}`}</span><span>{unverifiedPartCount ? `${unverifiedPartCount} part${unverifiedPartCount === 1 ? "" : "s"} unverified` : "Verified stock across all lines"}</span>{extraCapacity ? <span>{extraCapacity.toLocaleString()} extra builds possible</span> : null}</div>
                <div className="cv-supply-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percentSupported} aria-label="Supported build percentage"><span style={{ width: `${percentSupported}%` }} /></div>
              </article>
              <article className="cv-card cv-cost-kpi">
                <div className="cv-cost-kpi-label">Bottleneck &amp; Lead-Time Exposure</div>
                <div className={`cv-cost-kpi-value ${shortfallParts.length ? "is-amber" : "is-green"}`}>{shortfallParts.length} <small>shortfall parts</small></div>
                <div className="cv-cost-kpi-detail"><span>Worst-case lead time: {worstLead === null ? "Not recorded" : `${worstLead} weeks`}</span><span>{atRiskParts.length} at risk</span></div>
                <div className="cv-cost-unit-coverage">Capacity uses the most constrained known BOM line.</div>
              </article>
              <article className="cv-card cv-cost-kpi">
                <div className="cv-cost-kpi-label">Mitigation Cost Delta</div>
                <div className={`cv-cost-kpi-value ${selectedCostDelta === null ? "" : selectedCostDelta <= 0 ? "is-green" : "is-amber"}`}>{selectedCostDelta === null ? "Not recorded" : `${selectedCostDelta >= 0 ? "+" : "−"}${formatMoney(Math.abs(selectedCostDelta), selectedParts[0]?.part.currency || "USD")}`}</div>
                <div className="cv-cost-kpi-detail"><span>{selectedCount} mitigation{selectedCount === 1 ? "" : "s"} selected</span><span>{selectedCostDelta === null ? "Price evidence incomplete" : "Estimated delta at target quantity"}</span></div>
                <div className="cv-cost-unit-coverage">Uses saved unit prices only; no freight, tax, or contract terms inferred.</div>
              </article>
            </section>

            {!evidenceComplete ? <div className="cv-cost-inline-note" role="status"><strong>Build capacity is not fully verified.</strong> {unknownPartCount ? `${unknownPartCount} BOM part${unknownPartCount === 1 ? " has" : "s have"} no usable stock quantity. ` : ""}{unverifiedPartCount ? `${unverifiedPartCount} part${unverifiedPartCount === 1 ? " has" : "s have"} stock without qualifying current source evidence. ` : ""}The displayed count is a what-if estimate and does not certify the complete BOM.</div> : null}

            <section className="cv-card cv-cost-workbench cv-supply-workbench">
              <div className="cv-cost-workbench-head">
                <div><h2>What-If Build Readiness Simulator</h2><p>Check a recorded mitigation to recalculate the BOM build ceiling instantly. This is a planning scenario; it does not place an order or modify the BOM.</p></div>
                <div className="cv-cost-workbench-actions">
                  <span className="cv-data-note">{selectedCount} selected</span>
                  <details className="cv-supply-export-menu">
                    <summary className="cv-button small secondary" aria-disabled={!selectedAnalysisId || exporting !== null || !simulatedInputsMatch} onClick={(event) => { if (!selectedAnalysisId || exporting !== null || !simulatedInputsMatch) event.preventDefault(); }}>Export Build Readiness Plan</summary>
                    <div>
                      <button type="button" disabled={!selectedAnalysisId || exporting !== null || !simulatedInputsMatch} onClick={() => void exportReadinessPlan("xlsx")}>{exporting === "xlsx" ? "Preparing Excel…" : "Download Excel"}</button>
                      <button type="button" disabled={!selectedAnalysisId || exporting !== null || !simulatedInputsMatch} onClick={() => void exportReadinessPlan("pdf")}>{exporting === "pdf" ? "Preparing PDF…" : "Download PDF"}</button>
                    </div>
                  </details>
                  <button type="button" className="cv-button primary" onClick={() => void applyMitigationsToRevision()} disabled={!selectedCount || applying || !selectedAnalysisId || !simulatedInputsMatch}>{applying ? "Preparing revision…" : `Apply Mitigations to New Revision (${selectedCount}) →`}</button>
                </div>
              </div>
              <div className="cv-cost-tabs" role="tablist" aria-label="Supply risk component categories">
                {tabs.map((tab) => <button key={tab.id} type="button" role="tab" aria-selected={activeTab === tab.id} className={activeTab === tab.id ? "active" : ""} onClick={() => setActiveTab(tab.id)}>{tab.label} ({tab.count})</button>)}
              </div>
              {simulatedInputsMatch && buildsSupported < buildQty && evaluatedParts.some((part) => (part.shortfall || part.lifecycleRisk || part.singleSource || part.longLead) && part.mitigations.length) ? <button type="button" className="cv-button small secondary cv-supply-select-all" onClick={selectAllRecommended}>Select All Recommended Mitigations</button> : null}

              {visibleRows.length ? (
                <div className="cv-cost-table-wrap cv-supply-table-wrap">
                  <table className="cv-cost-table cv-supply-table">
                    <thead><tr><th>Select</th><th>Original Part</th><th>Risk Trigger</th><th>Required vs. In Stock</th><th>Recommended Mitigation</th><th>Lead-Time Impact</th><th>Cost Delta</th><th>Guardrails</th><th>Inspect</th></tr></thead>
                    <tbody>{visibleRows.map((part) => {
                      const selected = part.selected;
                      const recommended = part.mitigations[0] || null;
                      const required = part.required;
                      const available = part.available;
                      const delta = selected && selected.unitPrice !== null && part.unitPrice !== null && selected.currency === part.currency
                        ? (selected.unitPrice - part.unitPrice) * part.quantityPerBuild * buildQty
                        : selected ? null : 0;
                      const riskBadges = [
                        part.shortfall ? "Stock shortfall" : null,
                        part.lifecycleRisk ? "Obsolete / EOL" : null,
                        part.singleSource ? part.sourceCount === 0 ? "No remaining source" : "Single-source" : null,
                        part.longLead ? `Lead time ${part.leadWeeks}w` : null,
                        part.unverified ? "Stock unverified" : null,
                      ].filter(Boolean) as string[];
                      const selectedId = selectedMitigations[part.key] || "";
                      return <tr key={part.key}>
                        <td><input type="checkbox" aria-label={`Select mitigation for ${part.mpn}`} checked={Boolean(selected)} disabled={!recommended || !simulatedInputsMatch} onChange={(event) => updateSelectedMitigation(part, event.target.checked ? recommended?.id || null : null)} /></td>
                        <td><strong>{part.mpn}</strong><small>{cleanUserText(part.manufacturer || "Manufacturer not recorded")} · {part.quantityPerBuild.toLocaleString()} per build</small></td>
                        <td><div className="cv-supply-badges">{riskBadges.length ? riskBadges.map((badge) => <span key={badge} className={`cv-cost-pill ${badge === "Stock unverified" || badge === "Obsolete / EOL" ? "amber" : "blue"}`}>{badge}</span>) : <span className="cv-cost-pill green">No active trigger</span>}</div></td>
                        <td><strong>Req: {required.toLocaleString()}</strong><small>Avail: {available === null ? "Not recorded" : available.toLocaleString()} · {part.shortage === null ? "Shortfall unknown" : `Short ${part.shortage.toLocaleString()}`}</small></td>
                        <td><strong>{selected?.label || recommended?.label || "No evidence-backed option"}</strong><small>{recommended ? `${part.mitigations.length} option${part.mitigations.length === 1 ? "" : "s"} within horizon` : "Inspect source evidence or compare an alternate"}</small>{selected ? <button type="button" className="cv-supply-inline-action" onClick={() => setDrawerPartKey(part.key)}>Change selected option</button> : null}</td>
                        <td>{part.leadWeeks === null ? "Not recorded" : selected?.leadWeeks !== null && selected?.leadWeeks !== undefined ? `${part.leadWeeks}w → ${selected.leadWeeks}w` : `${part.leadWeeks} weeks`}<small>{selected?.leadWeeks !== null && selected?.leadWeeks !== undefined ? `${selected.supplier} snapshot` : "Saved analysis"}</small></td>
                        <td><strong className={delta === null ? "" : delta <= 0 ? "cv-cost-positive" : "cv-cost-caution"}>{delta === null ? "Not recorded" : `${delta >= 0 ? "+" : "−"}${formatMoney(Math.abs(delta), part.currency)}`}</strong><small>at target build qty</small></td>
                        <td><span className={`cv-cost-pill ${part.unverified || part.lifecycleRisk ? "amber" : "green"}`}>{part.lifecycleRisk ? part.lifecycle : part.unverified ? "Needs verification" : "Recorded"}</span><small>{part.sourceCount === null ? "Source count unknown" : `${part.sourceCount} source${part.sourceCount === 1 ? "" : "s"}`} · {cleanUserText(String(part.procurement?.stock_evidence_class || "saved stock field"))}</small></td>
                        <td className="cv-cost-row-actions"><div className="cv-cost-row-actions-inner"><button type="button" className="cv-button small secondary" onClick={() => setDrawerPartKey(part.key)}>Inspect &amp; Compare</button><a className="cv-button small secondary" href={`/compare-parts?analysis_id=${encodeURIComponent(selectedAnalysisId)}&part_a=${encodeURIComponent(part.mpn)}`}>Compare &amp; Record</a></div></td>
                      </tr>;
                    })}</tbody>
                  </table>
                </div>
              ) : <EmptyState icon="risk" title={activeTab === "shortfall" ? "No shortfall or at-risk parts" : "No parts in this view"} body={activeTab === "unverified" ? "Every listed part has a usable stock quantity in the saved scenario. Review the supplier evidence date before release." : "No BOM components match this category in the selected scenario."} />}
              <div className="cv-cost-workbench-footnote">Stock, price, and lead-time observations are saved evidence. Supplier inventory can change; confirm directly with the distributor before procurement or release.</div>
              {actionError ? <div className="cv-error" role="alert" style={{ marginTop: 12 }}>{actionError}</div> : null}
            </section>

            <details className="cv-cost-saved-decisions cv-supply-saved-scenarios">
              <summary>Saved supply scenarios <span>{savedScenarios.length}</span></summary>
              <div>
                <form onSubmit={onSaveScenario}><button className="cv-button small secondary" type="submit" disabled={saving || !selectedAnalysisId || !simulatedInputsMatch}>{saving ? "Saving…" : "Save current scenario"}</button>{savedMessage ? <span className="cv-success" role="status">{savedMessage}</span> : null}</form>
                {savedScenarios.map((item) => {
                  const summary = (item.summary || {}) as Row;
                  const params = (item.parameters || {}) as Row;
                  return <article key={item.id}><strong>{cleanUserText(item.title || `Build ${String(params.build_quantity || "scenario")}`)}</strong><span>{formatCount(summary.buildable_units)} builds supported · {cleanUserText(String(summary.buildability_status || "Unknown"))}</span><small>{dateLabel(item.created_at)}</small></article>;
                })}
              </div>
            </details>
          </>
        ) : null}

        {drawerPart && typeof document !== "undefined" ? createPortal((
          <div className="cv-bento-overlay cv-cost-drawer-overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) setDrawerPartKey(null); }}>
            <aside className="cv-bento-drawer cv-cost-drawer cv-supply-drawer" role="dialog" aria-modal="true" aria-labelledby="supply-drawer-title" onMouseDown={(event) => event.stopPropagation()}>
              <header className="cv-bento-drawer-head"><div><span className="cv-eyebrow">Supply evidence &amp; what-if options</span><h2 id="supply-drawer-title">{drawerPart.mpn}</h2><p>{cleanUserText(drawerPart.manufacturer || "Manufacturer not recorded")} · {drawerPart.quantityPerBuild.toLocaleString()} required per build · scenario target {buildQty.toLocaleString()}</p></div><button type="button" className="cv-bento-close" onClick={() => setDrawerPartKey(null)} aria-label="Close supply evidence drawer">×</button></header>
              <div className="cv-bento-drawer-body cv-cost-drawer-body">
                <section className="cv-cost-drawer-section"><div className="cv-cost-drawer-section-heading"><div><h3>Distributor stock and lead-time evidence</h3><p>Exact-MPN offers retained in the selected analysis snapshot. “Current” means the saved evidence passed the source contract when recorded; it is not a real-time refresh.</p></div><span className="cv-cost-pill blue">{drawerPart.offers.length} saved offers</span></div>
                  <div className="cv-cost-table-wrap cv-supply-curve-wrap"><table className="cv-cost-table cv-supply-offer-table"><thead><tr><th>Distributor</th><th>Offered MPN</th><th>Stock</th><th>Lead time</th><th>Unit price</th><th>Evidence</th></tr></thead><tbody>
                    {drawerOfferRows.length ? drawerOfferRows.map((offer, index) => <tr key={`${String(offer.supplier || offer.distributor)}-${index}`}><td><strong>{cleanUserText(String(offer.supplier || offer.distributor || "Supplier not recorded"))}</strong></td><td>{cleanUserText(String(offer.offered_mpn || offer.mpn || drawerPart.mpn))}</td><td>{offer.stock === null || offer.stock === undefined ? "Not recorded" : formatCount(offer.stock)}</td><td>{numeric(offer.lead_time_weeks) === null ? "Not recorded" : `${numeric(offer.lead_time_weeks)} weeks`}</td><td>{formatMoney(numeric(offer.unit_price), String(offer.currency || drawerPart.currency))}</td><td><span className={`cv-cost-pill ${offer.evidence_only ? "amber" : offer.is_current === true && offer.stock_verified === true ? "green" : "amber"}`}>{offer.evidence_only ? "Saved stock evidence" : offer.is_current === true && offer.stock_verified === true ? "Verified saved snapshot" : "Needs confirmation"}</span><small>{dateLabel(offer.retrieved_at)}</small></td></tr>) : <tr><td colSpan={6} className="cv-cost-not-recorded">No distributor offer or source-specific stock rows were saved for this MPN.</td></tr>}
                  </tbody></table></div>
                  <p className="cv-cost-drawer-note">Saved aggregate stock: {drawerPart.baseStock === null ? "Not recorded" : drawerPart.baseStock.toLocaleString()} · source count: {drawerPart.sourceCount === null ? "Not recorded" : drawerPart.sourceCount}</p>
                </section>
                <section className="cv-cost-drawer-section"><div className="cv-cost-drawer-section-heading"><div><h3>Eligible mitigations</h3><p>Choose one option to add it to the what-if calculation. Distributor stock uses a conservative maximum against an aggregate BOM stock field to avoid double-counting; an approved alternate adds its separate stock pool.</p></div></div>
                  {drawerPart.mitigations.length ? <div className="cv-cost-table-wrap"><table className="cv-cost-table cv-supply-option-table"><thead><tr><th>Option</th><th>Available</th><th>Lead time</th><th>Price</th><th>Evidence</th><th></th></tr></thead><tbody>{drawerPart.mitigations.map((option) => {
                    const selected = selectedMitigations[drawerPart.key] === option.id;
                    return <tr key={option.id}><td><strong>{option.label}</strong><small>{option.kind === "approved-alternate" ? `Approved EDR alternate · ${option.mpn}` : `Exact MPN source · ${option.supplier}`}</small></td><td>{option.stock.toLocaleString()}</td><td>{option.leadWeeks === null ? "Not recorded" : `${option.leadWeeks} weeks`}</td><td>{formatMoney(option.unitPrice, option.currency)}</td><td>{option.retrievedAt ? dateLabel(option.retrievedAt) : "Saved comparison evidence"}</td><td><button type="button" className={`cv-button small ${selected ? "secondary" : "primary"}`} aria-pressed={selected} disabled={!simulatedInputsMatch} onClick={() => { updateSelectedMitigation(drawerPart, selected ? null : option.id); setDrawerPartKey(null); }}>{selected ? "Selected" : "Select mitigation"}</button></td></tr>;
                  })}</tbody></table></div> : <div className="cv-cost-drawer-empty">No eligible exact-MPN distributor stock or approved alternate stock is recorded within the selected lead-time horizon. Open Procurement Advisor to refresh or add sourcing evidence.</div>}
                  <div className="cv-cost-workbench-actions" style={{ justifyContent: "flex-start", marginTop: 12 }}><a className="cv-button small secondary" href={`/procurement?analysis_id=${encodeURIComponent(selectedAnalysisId)}&part_number=${encodeURIComponent(drawerPart.mpn)}`}>Open Procurement Advisor</a><button type="button" className="cv-button small secondary" onClick={() => setDrawerPartKey(null)}>Done</button></div>
                </section>
                {drawerAlternates.length ? <section className="cv-cost-drawer-section"><div className="cv-cost-drawer-section-heading"><div><h3>Approved EDR alternates</h3><p>Approved candidates are shown for traceability. They affect build capacity only when the signed snapshot also contains a recorded stock quantity.</p></div></div>
                  <div className="cv-supply-approved-alternates">{drawerAlternates.map(({ record, candidate, mitigation }) => <article key={`${record.id}-${candidate.mpn}`}><div><strong>{candidate.mpn}</strong><small>{cleanUserText(candidate.manufacturer || record.manufacturer_b || "Manufacturer not recorded")} · {cleanUserText(record.reviewer || "Reviewer not recorded")} · {dateLabel(record.created_at)}</small></div><span className={`cv-cost-pill ${mitigation ? "green" : "amber"}`}>{mitigation ? `${mitigation.stock.toLocaleString()} stock in saved EDR snapshot` : "Stock not recorded"}</span></article>)}</div>
                </section> : null}
              </div>
            </aside>
          </div>
        ), document.body) : null}
      </div>
    </Shell>
  );
}

export default function SupplyRiskPage() {
  return <Suspense fallback={<div className="cv-page-loading">Loading Supply Risk Scenario…</div>}><SupplyRiskInner /></Suspense>;
}
