"use client";

import { measureSimulationChange } from "@/lib/releaseTiming";

import { bestBlockerMitigation, formatLeadWeeks, mitigationGapReason, mitigationRationale, verifiedScenarioCapacity } from "@/lib/workbenchEvidence";
import { approvedEdrOffers, type RefreshedEdrEvidence } from "@/lib/edrBuyingEvidence";
import { FormEvent, Suspense, memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter, useSearchParams } from "next/navigation";
import { EmptyState } from "@/components/EmptyState";
import { Shell } from "@/components/Shell";
import { LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink } from "@/components/PageHeader";
import {
  downloadSupplyRiskPlan,
  createProcurementQuote,
  fetchProcurement,
  fetchApprovedBuyingEvidence,
  getDecisionCandidates,
  listProcurementQuotes,
  listDecisionRecords,
  listReports,
  listSupplyRiskScenarios,
  recordDecision,
  startSupplyRefreshJob,
  latestSupplyRefreshJob,
  getSupplyRefreshJob,
  runSupplyRisk,
  saveSupplyRiskScenario,
  type DecisionRecord,
  type ProcurementQuote,
  type SavedSupplyScenario,
} from "@/lib/api";
import { cleanUserText, userFacingLabel } from "@/lib/display";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";

type Row = Record<string, unknown>;
const EMPTY_ROWS: Row[] = [];
type StressTest = "baseline" | "primary-outage" | "single-source-failure";
type LeadHorizon = "immediate" | "8-weeks" | "16-weeks";
type SupplyTab = "shortfall" | "single-source" | "long-lead" | "covered" | "unverified";
type Mitigation = {
  id: string;
  kind: "distributor" | "approved-alternate" | "live-alternate" | "manual-stock";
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
  manual?: boolean;
  dropInVerified?: boolean;
  rohsStatus?: string;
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
  lifecycleConflict: boolean;
  currency: string;
  unitPrice: number | null;
  unverified: boolean;
  stockVerified: boolean;
  stockEvidenceStatus: string;
  refreshRequired: boolean;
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

const moneyFormatters = new Map<string, Intl.NumberFormat>();

function formatMoney(value: number | null, currency = "USD") {
  if (value === null || !Number.isFinite(value)) return "Not recorded";
  try {
    const code = /^[A-Z]{3}$/.test(currency) ? currency : "USD";
    let formatter = moneyFormatters.get(code);
    if (!formatter) {
      formatter = new Intl.NumberFormat("en-US", {
        style: "currency", currency: code, minimumFractionDigits: 2, maximumFractionDigits: 2,
      });
      moneyFormatters.set(code, formatter);
    }
    return formatter.format(value);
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

function stockEvidenceIsStale(value: unknown) {
  const date = new Date(String(value || ""));
  if (Number.isNaN(date.getTime())) return true;
  return Date.now() - date.getTime() > 30 * 24 * 60 * 60 * 1000;
}

function rohsDeclaration(candidate: Row) {
  const compliance = candidate.compliance_evidence && typeof candidate.compliance_evidence === "object"
    ? candidate.compliance_evidence as Row
    : {};
  const rohs = compliance.rohs && typeof compliance.rohs === "object" ? compliance.rohs as Row : {};
  const status = String(candidate.rohs_status || rohs.reported_value || rohs.status || "").trim();
  const evidenceClass = String(rohs.evidence_class || candidate.rohs_evidence_class || "").trim().toLowerCase();
  const compliant = /compliant|pass|meets/i.test(status)
    && !rohs.conflict && !rohs.partial
    && !/non.?compliant|not.?compliant|fail|does not meet|conflict|unverified|unknown|partial|exemption/i.test(status);
  return { status, verified: compliant && evidenceClass === "live-authorized-supplier" };
}

function alternateRejectionReasons(candidate: Row, required = 1): string[] {
  const reasons: string[] = [];
  if (!candidate.source_identity_verified) reasons.push("identity unverified");
  if (!candidate.drop_in_verified && !candidate.simulation_fit_verified) reasons.push("key specifications unverified");
  if (!candidate.stock_verified || (numeric(candidate.stock) ?? 0) < required) reasons.push("stock unverified or insufficient");
  const lifecycle = String(candidate.lifecycle_status || "").trim();
  if (candidate.lifecycle_conflict || /obsolete|eol|nrnd|not recommended|discontinued/i.test(lifecycle))
    reasons.push("lifecycle risk or conflict");
  const rohs = rohsDeclaration(candidate);
  const compliance = candidate.compliance_evidence as Row | undefined;
  const rohsEvidence = compliance?.rohs as Row | undefined;
  if (rohsEvidence?.conflict || /non.?compliant|not.?compliant|fail|does not meet|conflict/i.test(rohs.status))
    reasons.push("RoHS noncompliant or conflicting");
  // Verified on-hand stock can serve this build immediately. The supplier's
  // replenishment lead time remains visible as a separate exposure.
  if (stockEvidenceIsStale(candidate.retrieved_at)) reasons.push("stock evidence stale");
  return reasons;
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

function approvedSupplyOptions(records: DecisionRecord[], analysisId: string, revision: string,
  mpn: string, manufacturer: string, evidence?: RefreshedEdrEvidence): Mitigation[] {
  return approvedEdrOffers(records, { analysisId, revision, mpn, manufacturer }, 1, Date.now(), evidence)
    .map(offer => ({ id: `edr:${offer.approvedDecisionId}:${offer.approvedAlternateMpn}:${offer.supplier}`,
      kind: "approved-alternate", label: `${offer.source.startsWith("Approved AVL Backup") ? "Approved AVL Backup · " : ""}${offer.approvedAlternateMpn} · ${offer.supplier}`,
      mpn: offer.approvedAlternateMpn || "", manufacturer: offer.approvedAlternateManufacturer || "",
      supplier: offer.supplier, stock: offer.stock || 0, leadWeeks: offer.leadTimeWeeks,
      unitPrice: offer.unitPrice, currency: offer.currency, retrievedAt: offer.retrievedAt,
      decisionId: offer.approvedDecisionId }));
}

type EvaluatedSupplyPart = SupplyPart & {
  selected: Mitigation | null; required: number; available: number | null;
  shortage: number | null; lifecycleRisk: boolean; shortfall: boolean;
  singleSource: boolean; longLead: boolean;
};
type SupplyRowProps = {
  part: EvaluatedSupplyPart; buildQty: number; simulatedInputsMatch: boolean;
  selectedAnalysisId: string; gapReason: string;
  updateSelectedMitigation: (part: SupplyPart, id: string | null) => void;
  openSupplyDrawer: (key: string) => void;
};
// Unchanged rows retain their DOM when a single mitigation is toggled.
const SupplyTableRow = memo(function SupplyTableRow({
  part, buildQty, simulatedInputsMatch, selectedAnalysisId, gapReason,
  updateSelectedMitigation, openSupplyDrawer,
}: SupplyRowProps) {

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
                        part.longLead ? `Lead time ${formatLeadWeeks(part.leadWeeks)}` : null,
                        part.unverified ? "Stock unverified" : null,
                      ].filter(Boolean) as string[];
                      return <tr>
                        <td><input type="checkbox" onChangeCapture={() => measureSimulationChange("/supply-risk", "mitigation-checkbox")} aria-label={`Select mitigation for ${part.mpn}`} checked={Boolean(selected)} disabled={!simulatedInputsMatch} onChange={(event) => {
                          if (!event.target.checked) updateSelectedMitigation(part, null);
                          else if (recommended) updateSelectedMitigation(part, recommended.id);
                          else openSupplyDrawer(part.key);
                        }} /></td>
                        <td><strong>{part.mpn}</strong><small>{cleanUserText(part.manufacturer || "Manufacturer not recorded")} · {part.quantityPerBuild.toLocaleString()} per build</small>
                          {part.stockVerified && (part.baseStock ?? 0) >= required && part.mitigations.some(option =>
                            option.kind === "approved-alternate" && option.stock >= required && option.manufacturer.toLowerCase() !== part.manufacturer.toLowerCase())
                            ? <small><span className="cv-cost-pill green">Dual-sourced · approved AVL backup</span></small> : null}</td>
                        <td><div className="cv-supply-badges">{riskBadges.length ? riskBadges.map((badge) => <span key={badge} className={`cv-cost-pill ${badge === "Stock unverified" || badge === "Obsolete / EOL" ? "amber" : "blue"}`}>{badge}</span>) : <span className="cv-cost-pill green">No active trigger</span>}</div></td>
                        <td><strong>Req: {required.toLocaleString()}</strong><small>Avail: {available === null ? "Not recorded" : available.toLocaleString()} · {part.shortage === null ? "Shortfall unknown" : `Short ${part.shortage.toLocaleString()}`}</small></td>
                        <td><strong>{selected?.label || recommended?.label || "No eligible mitigation"}</strong><small>{recommended ? `${part.mitigations.length} option${part.mitigations.length === 1 ? "" : "s"} available for simulation` : gapReason}</small>{selected ? <button type="button" className="cv-supply-inline-action" onClick={() => openSupplyDrawer(part.key)}>Change selected option</button> : null}{!selected && (part.shortfall || part.lifecycleRisk || part.unverified || !recommended) ? <button type="button" className="cv-supply-inline-action" onClick={() => openSupplyDrawer(part.key)}>Enter Warehouse / Broker Stock</button> : null}</td>
                        <td>{part.leadWeeks === null ? "Not recorded" : selected?.leadWeeks !== null && selected?.leadWeeks !== undefined ? `${formatLeadWeeks(part.leadWeeks)} → ${formatLeadWeeks(selected.leadWeeks)}` : formatLeadWeeks(part.leadWeeks)}<small>{selected?.leadWeeks !== null && selected?.leadWeeks !== undefined ? `${selected.supplier} snapshot` : "Saved analysis"}</small></td>
                        <td><strong className={delta === null ? "" : delta <= 0 ? "cv-cost-positive" : "cv-cost-caution"}>{delta === null ? "Not recorded" : `${delta >= 0 ? "+" : "−"}${formatMoney(Math.abs(delta), part.currency)}`}</strong><small>at target build qty</small></td>
                        <td><span className={`cv-cost-pill ${part.unverified || part.lifecycleRisk || selected?.manual ? "amber" : "green"}`}>{part.lifecycleRisk ? part.lifecycle : selected?.manual ? "User-entered · verify" : part.unverified ? "Needs verification" : "Recorded"}</span><small>{part.sourceCount === null ? "Source count unknown" : `${part.sourceCount} source${part.sourceCount === 1 ? "" : "s"}`} · {cleanUserText(selected?.manual ? "manual stock is not verified" : part.stockEvidenceStatus)}</small></td>
                        <td className="cv-cost-row-actions"><div className="cv-cost-row-actions-inner"><button type="button" className="cv-button small secondary" onClick={() => openSupplyDrawer(part.key)}>Inspect &amp; Compare</button><a className="cv-button small secondary" href={`/compare-parts?analysis_id=${encodeURIComponent(selectedAnalysisId)}&part_a=${encodeURIComponent(part.mpn)}`}>Compare &amp; Record</a></div></td>
                      </tr>;
                    
}, (previous, next) => {
  if (previous.buildQty !== next.buildQty || previous.simulatedInputsMatch !== next.simulatedInputsMatch
    || previous.selectedAnalysisId !== next.selectedAnalysisId || previous.gapReason !== next.gapReason
    || previous.updateSelectedMitigation !== next.updateSelectedMitigation || previous.openSupplyDrawer !== next.openSupplyDrawer) return false;
  const a = previous.part as unknown as Record<string, unknown>;
  const b = next.part as unknown as Record<string, unknown>;
  return Object.keys(a).every(key => Object.is(a[key], b[key]));
});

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
  const [liveEvidenceByKey, setLiveEvidenceByKey] = useState<Record<string, Row>>({});
  const [userQuotes, setUserQuotes] = useState<ProcurementQuote[]>([]);
  const [reports, setReports] = useState<Row[]>([]);
  const [decisionRecords, setDecisionRecords] = useState<DecisionRecord[]>([]);
  const [refreshedEdr, setRefreshedEdr] = useState<{ analysisId: string; evidence: RefreshedEdrEvidence } | null>(null);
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
  const [refreshing, setRefreshing] = useState(false);
  const [cooldowns, setCooldowns] = useState<Record<string, number>>({});
  const [refreshProgress, setRefreshProgress] = useState({ completed: 0, total: 0 });
  const [refreshMessage, setRefreshMessage] = useState("");
  const [refreshError, setRefreshError] = useState("");
  const [autoSelectionMessage, setAutoSelectionMessage] = useState("");
  const [savingManualStock, setSavingManualStock] = useState(false);
  const [manualStockMessage, setManualStockMessage] = useState("");
  const [manualStockDraft, setManualStockDraft] = useState({ quantity: "", unitCost: "", leadWeeks: "0", sourceNote: "" });
  const autoRefreshAttempted = useRef(new Set<string>());
  const refreshRun = useRef(0);
  const scenarioRun = useRef(0);
  const [dataAnalysisId, setDataAnalysisId] = useState("");

  useEffect(() => {
    refreshRun.current += 1;
    setRefreshing(false);
    autoRefreshAttempted.current.delete(selectedAnalysisId);
    return () => { refreshRun.current += 1; };
  }, [selectedAnalysisId]);

  const loadScenario = useCallback(async (analysisId: string, quantity: number, stress: StressTest) => {
    const run = ++scenarioRun.current;
    if (!session || !analysisId) {
      setData(null);
      setProcurementData(null);
      setBusy(false);
      return;
    }
    setBusy(true);
    setError("");
    setActionError("");
    setDrawerPartKey(null);
    setRefreshedEdr(null);
    const supplierLoss = stress === "baseline" ? 0 : 1;
    const [scenarioResult, procurementResult, decisionsResult, savedResult, quotesResult] = await Promise.allSettled([
      runSupplyRisk(session.access_token, {
        analysis_id: analysisId,
        build_quantity: quantity,
        stock_reduction_percent: 0,
        supplier_loss: supplierLoss,
        demand_growth_percent: 0,
        include_lifecycle_event: false,
      }),
      fetchProcurement(session.access_token, analysisId),
      listDecisionRecords(session.access_token, analysisId, true),
      listSupplyRiskScenarios(session.access_token, analysisId),
      listProcurementQuotes(session.access_token, analysisId),
    ]);
    if (run !== scenarioRun.current) return;
    if (scenarioResult.status === "fulfilled") {
      setData(scenarioResult.value);
      setDataAnalysisId(analysisId);
      const savedLiveEvidence = scenarioResult.value.live_evidence;
      setLiveEvidenceByKey(savedLiveEvidence && typeof savedLiveEvidence === "object"
        ? savedLiveEvidence as Record<string, Row>
        : {});
    }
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
    if (quotesResult.status === "fulfilled") setUserQuotes(quotesResult.value.quotes || []);
    else setUserQuotes([]);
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
  const scenarioRows = Array.isArray(scenario.rows) ? scenario.rows as Row[] : EMPTY_ROWS;
  const procurementRows = Array.isArray(procurementData?.parts) ? procurementData.parts as Row[] : EMPTY_ROWS;
  const revision = String(reports.find(row => String(row.id || "") === selectedAnalysisId)?.revision || "");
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
    const live = liveEvidenceByKey[key] || null;
    const savedOffers = supplierOffers(procurement);
    const liveOffers = Array.isArray(live?.offers) ? live.offers.filter((item): item is Row => Boolean(item && typeof item === "object")) : [];
    const offerMap = new Map<string, Row>();
    for (const offer of [...savedOffers, ...liveOffers]) {
      const supplier = sourceKey(offer.supplier || offer.distributor);
      const offeredMpn = String(offer.offered_mpn || offer.mpn || mpn);
      const evidenceFresh = offer.is_current === true && offer.stock_verified === true && !stockEvidenceIsStale(offer.retrieved_at);
      if (!supplier || mpnKey(offeredMpn) !== mpnKey(mpn) || !evidenceFresh || numeric(offer.stock) === null) continue;
      const existing = offerMap.get(supplier);
      if (!existing || String(offer.retrieved_at || "") > String(existing.retrieved_at || "")) offerMap.set(supplier, offer);
    }
    const offers = [...offerMap.values()];
    const originalSourceCount = numeric(live?.supplier_count ?? row["Original Sources"]);
    const sourceCount = numeric(live?.supplier_count ?? row["Scenario Sources"] ?? row["Original Sources"]);
    const primarySupplier = sourceKey(procurement?.supplier || offers[0]?.supplier || offers[0]?.distributor);
    const lostSupplier = stressTest === "primary-outage"
      ? primarySupplier
      : stressTest === "single-source-failure" && originalSourceCount === 1
        ? primarySupplier
        : "";
    const mitigations: Mitigation[] = [];
    const horizon = leadHorizon === "immediate" ? 0 : leadHorizon === "8-weeks" ? 8 : 16;
    const eligibleSourceOffers = offers
      .filter((offer) => {
        const supplier = sourceKey(offer.supplier || offer.distributor);
        const lead = numeric(offer.lead_time_weeks);
        return (!lostSupplier || supplier !== lostSupplier) && Number(offer.stock) > 0
          && (horizon === 0 || (lead !== null && lead <= horizon));
      })
      .sort((a, b) => Number(b.stock || 0) - Number(a.stock || 0));
    const sourceOffers = eligibleSourceOffers;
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
        id: `${key}:supplier-pool`, kind: "distributor",
        label: `Multi-distributor pool · ${seenSuppliers.size} sources · ${sourceStock.toLocaleString()} available`,
        mpn, manufacturer,
        supplier: sourceOffers.map((offer) => offer.supplier || offer.distributor).filter(Boolean).join(" + "),
        stock: sourceStock,
        leadWeeks: sourceLeadTimes.length ? Math.max(...sourceLeadTimes) : null,
        unitPrice: priceCurrencies.length === 1 && prices.length && prices.every((price) => price !== null) ? Math.max(...prices as number[]) : null,
        currency: priceCurrencies.length === 1 ? priceCurrencies[0] : String(procurement?.currency || "USD"),
        retrievedAt: retrievedDates[retrievedDates.length - 1] || "",
      });
    }
    const requiredUnits = Math.max(1, numeric(row["Quantity per Build"]) || 1) * buildQty;
    const liveAlternates = Array.isArray(live?.alternates) ? live.alternates.filter((item): item is Row => Boolean(item && typeof item === "object")) : [];
    for (const candidate of liveAlternates) {
      const rohs = rohsDeclaration(candidate);
      const stock = numeric(candidate.stock);
      const lead = numeric(candidate.lead_time_weeks);
      if (!String(candidate.mpn || "").trim() || alternateRejectionReasons(candidate, requiredUnits).length || stock === null) continue;
      const fullyVerified = candidate.drop_in_verified === true
        && /^(active|in production)$/i.test(String(candidate.lifecycle_status || "").trim())
        && rohs.verified;
      mitigations.push({
        id: `${key}:live-alternate:${mpnKey(candidate.mpn)}`,
        kind: "live-alternate",
        label: `${String(candidate.mpn)} · ${fullyVerified ? "verified drop-in" : "Provisional · Verify Specs"} · ${Math.floor(stock).toLocaleString()} available`,
        mpn: String(candidate.mpn),
        manufacturer: String(candidate.manufacturer || ""),
        supplier: String(candidate.source || "Authorized supplier"),
        stock: Math.floor(stock),
        leadWeeks: lead,
        unitPrice: numeric(candidate.unit_price),
        currency: String(candidate.currency || "USD"),
        retrievedAt: String(candidate.retrieved_at || ""),
        dropInVerified: fullyVerified,
        rohsStatus: rohs.status,
        sourceRow: candidate,
      });
    }
    mitigations.push(...approvedSupplyOptions(decisionRecords, selectedAnalysisId, revision, mpn, manufacturer,
      refreshedEdr?.analysisId === selectedAnalysisId ? refreshedEdr.evidence : undefined));
    for (const quote of userQuotes) {
      if (quote.evidence_kind !== "user_entered_inventory_override" || mpnKey(quote.requested_mpn) !== mpnKey(mpn)) continue;
      if (quote.requested_manufacturer && manufacturer && quote.requested_manufacturer.toLowerCase() !== manufacturer.toLowerCase()) continue;
      const stock = numeric(quote.stock);
      if (stock === null || stock <= 0) continue;
      mitigations.push({
        id: `manual:${quote.id}`,
        kind: "manual-stock",
        label: `${quote.supplier} · ${Math.floor(stock).toLocaleString()} entered units`,
        mpn,
        manufacturer,
        supplier: quote.supplier,
        stock: Math.floor(stock),
        leadWeeks: numeric(quote.lead_time_weeks),
        unitPrice: numeric(quote.unit_price),
        currency: String(quote.currency || "USD"),
        retrievedAt: String(quote.created_at || ""),
        manual: true,
        sourceRow: quote as unknown as Row,
      });
    }
    const originalStock = numeric(row["Original Stock"]);
    let stock = originalStock ?? numeric(row["Scenario Stock"]);
    const liveStock = live?.stock_verified === true ? numeric(live.stock_total) : null;
    if (liveStock !== null) stock = liveStock;
    // Capacity must use the same horizon and outage assumptions as the offers.
    if (offers.length) stock = sourceOffers.reduce((total, offer) => total + Math.max(0, Number(offer.stock || 0)), 0);
    if (!offers.length && (stressTest === "primary-outage" || (stressTest === "single-source-failure" && originalSourceCount === 1))) {
      // Without a source-level split, an outage cannot safely be subtracted
      // from an aggregate. A known single-source loss removes all stock.
      stock = originalSourceCount === 1 ? 0 : null;
    }
    const leadWeeks = numeric(live?.lead_time_weeks ?? row["Lead Time Weeks"]);
    const lifecycle = String(live?.lifecycle_status || row.Lifecycle || row["Lifecycle Status"] || procurement?.lifecycle || "Unknown");
    const evidenceClass = String(procurement?.stock_evidence_class || procurement?.evidence_class || "missing").toLowerCase();
    const liveVerified = live?.stock_verified === true && liveStock !== null && !stockEvidenceIsStale(live.retrieved_at);
    const stockRetrievedAt = live?.retrieved_at || procurement?.stock_retrieved_at || procurement?.retrieved_at || offers[0]?.retrieved_at || "";
    const savedSourceEvidence = Boolean(procurement && (
      evidenceClass === "live-authorized-supplier"
      || (Array.isArray(procurement.stock_evidence) && procurement.stock_evidence.length)
      || offers.some((offer) => offer.stock_verified === true)
    ));
    const stockHasSourceEvidence = liveVerified || (savedSourceEvidence && !stockEvidenceIsStale(stockRetrievedAt));
    const stockVerified = stock !== null && stockHasSourceEvidence;
    const unitPrice = numeric(live?.unit_price ?? procurement?.unit_price ?? row["Unit Price"]);
    const currency = String(live?.currency || procurement?.currency || "USD");
    const filteredMitigations = mitigations.filter((item) => {
      if (item.kind === "live-alternate" || item.kind === "approved-alternate") return item.stock > 0;
      if (leadHorizon === "immediate") return item.stock > 0 && (item.kind === "distributor" || item.leadWeeks === 0);
      if (item.leadWeeks === null) return false;
      return item.leadWeeks <= (leadHorizon === "8-weeks" ? 8 : 16);
    }).sort((a, b) => {
      const aFit = a.stock >= requiredUnits ? 1 : 0;
      const bFit = b.stock >= requiredUnits ? 1 : 0;
      return bFit - aFit || b.stock - a.stock;
    });
    return {
      key, row, procurement, offers, mitigations: filteredMitigations, baseStock: stock,
      quantityPerBuild: Math.max(1, numeric(row["Quantity per Build"]) || 1),
      mpn, manufacturer, leadWeeks, sourceCount, lifecycle, lifecycleConflict: Boolean(live?.lifecycle_conflict || procurement?.lifecycle_conflict), currency, unitPrice,
      unverified: !stockVerified,
      stockVerified,
      stockEvidenceStatus: liveVerified ? "Live authorized supplier" : stockHasSourceEvidence ? "Recent saved source evidence" : "Missing, stale, or user-entered only",
      refreshRequired: stock === null || stock <= 0 || (stock !== null && stock < requiredUnits) || !stockHasSourceEvidence || Boolean(live?.lifecycle_conflict || procurement?.lifecycle_conflict)
        || /obsolete|eol|nrnd|not recommended/i.test(lifecycle)
        || (leadWeeks !== null && leadWeeks > (leadHorizon === "8-weeks" ? 8 : leadHorizon === "16-weeks" ? 16 : 0)),
    };
  }), [scenarioRows, procurementByKey, decisionRecords, leadHorizon, stressTest, liveEvidenceByKey, userQuotes, buildQty, selectedAnalysisId, revision, refreshedEdr]);

  const refreshLiveEvidence = useCallback(async (targetParts: SupplyPart[] = parts) => {
    if (!session || !selectedAnalysisId || !targetParts.length) return;
    const run = ++refreshRun.current;
    const current = () => refreshRun.current === run;
    const uniqueParts = [...new Map(targetParts.map(part => [part.key, part])).values()];
    const requestParts = uniqueParts.map(part => ({
      mpn: part.mpn, manufacturer: part.manufacturer,
      required_units: part.quantityPerBuild * buildQty,
      lead_time_horizon_weeks: leadHorizon === "immediate" ? 0 : leadHorizon === "8-weeks" ? 8 : 16,
    }));
    setRefreshing(true);
    setRefreshProgress({ completed: 0, total: requestParts.length });
    setRefreshError("");
    setCooldowns({});
    setAutoSelectionMessage("");
    setRefreshMessage("Starting supplier refresh in the background…");
    try {
      const latest = await latestSupplyRefreshJob(session.access_token, selectedAnalysisId);
      if (!current()) return;
      const signature = (rows: typeof requestParts) => JSON.stringify(rows.map(r =>
        [mpnKey(r.mpn), r.manufacturer.toLowerCase(), r.required_units, r.lead_time_horizon_weeks].join("|")).sort());
      let job = latest.job && signature(latest.job.request_parts) === signature(requestParts)
        ? latest.job : (await startSupplyRefreshJob(session.access_token, {
          analysis_id: selectedAnalysisId, parts: requestParts,
        })).job;
      let pollFailures = 0;
      const pollStarted = Date.now();
      while (current()) {
        setRefreshProgress({ completed: job.processed, total: job.total });
        setCooldowns(job.provider_cooldowns || {});
        setRefreshMessage(job.status === "queued" ? "Supplier refresh queued in the background…"
          : job.stage === "mitigations" ? `Discovering mitigations: ${job.processed} / ${job.total} parts…`
          : `Checking exact supplier evidence: ${job.processed} / ${job.total} parts…`);
        const partResults = job.parts;
        setLiveEvidenceByKey(existing => {
          const next = { ...existing };
          for (const item of partResults) {
            const key = partKey(item.mpn, item.manufacturer);
            next[key] = { ...next[key], ...item };
          }
          return next;
        });
        if (job.status === "queued" && job.retry_at) {
          setRefreshMessage(`Partial results are ready. Throttled suppliers will be retried after ${new Date(job.retry_at).toLocaleTimeString()}.`);
          if (Date.now() - pollStarted > 120_000) {
            setRefreshMessage("Partial results are ready. Refresh to reconnect to the background job.");
            return;
          }
        }
        if (job.status === "failed") throw new Error(job.error || "Supplier refresh failed.");
        if (job.status === "succeeded") {
          const { invalidateWorkspaceQueries } = await import("@/lib/queryCache");
          invalidateWorkspaceQueries();
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!current()) return;
        try {
          job = (await getSupplyRefreshJob(session.access_token, job.job_id)).job;
          pollFailures = 0;
        } catch (err) {
          if (++pollFailures >= 5) throw err;
        }
      }
      if (!current()) return;
      const relevantMpns = new Set(uniqueParts.map(part => mpnKey(part.mpn)));
      const approvedIds = [...new Set(decisionRecords.filter(record => record.decision === "approve_alternate"
        && record.analysis_id === selectedAnalysisId && (!record.revision || !revision || record.revision === revision)
        && relevantMpns.has(mpnKey(record.part_a))).map(record => record.id).filter(Boolean))];
      if (approvedIds.length) {
        const evidence: RefreshedEdrEvidence = {};
        for (let index = 0; index < approvedIds.length; index += 15) {
          try {
            const result = await fetchApprovedBuyingEvidence(session.access_token, selectedAnalysisId, approvedIds.slice(index, index + 15), "supply-risk");
            Object.assign(evidence, result.evidence);
          } catch {
            if (current()) setRefreshError("Some approved alternate stock could not be refreshed.");
          }
        }
        if (!current()) return;
        setRefreshedEdr({ analysisId: selectedAnalysisId, evidence });
      }
      const verified = job.parts.filter(item => item.stock_verified).length;
      const elapsed = typeof job.timings.elapsed_ms === "number" ? ` Server total: ${(job.timings.elapsed_ms / 1000).toFixed(1)}s.` : "";
      setRefreshMessage(`${verified} of ${uniqueParts.length} parts returned verified exact-MPN stock readings. Exact stage: ${((job.timings.stage1_exact_ms || 0) / 1000).toFixed(1)}s · Mitigation stage: ${((job.timings.stage2_mitigation_ms || 0) / 1000).toFixed(1)}s (stages may overlap).${elapsed} ${job.deferred} searches deferred. Review individual parts for details.`);
    } catch (err) {
      if (current()) {
        setRefreshError(err instanceof Error ? err.message : "Supplier refresh failed.");
        setRefreshMessage("Refresh status unavailable. The background job may still be running; refresh to reconnect.");
      }
    } finally {
      if (current()) setRefreshing(false);
    }
  }, [session, selectedAnalysisId, parts, buildQty, leadHorizon, decisionRecords, revision]);

  useEffect(() => {
    if (!data || busy || !selectedAnalysisId || dataAnalysisId !== selectedAnalysisId || !parts.length || autoRefreshAttempted.current.has(selectedAnalysisId)) return;
    autoRefreshAttempted.current.add(selectedAnalysisId);
    const unresolved = parts.filter((part) => part.refreshRequired);
    if (unresolved.length) void refreshLiveEvidence(unresolved);
  }, [data, busy, selectedAnalysisId, dataAnalysisId, parts, refreshLiveEvidence]);

  const partByKey = useMemo(() => new Map(parts.map((part) => [part.key, part])), [parts]);
  const selectedParts = useMemo(() => parts.flatMap((part) => {
    const optionId = selectedMitigations[part.key];
    const option = part.mitigations.find((item) => item.id === optionId);
    return option ? [{ part, option }] : [];
  }), [parts, selectedMitigations]);

  const effectiveStock = useCallback((part: SupplyPart, optionId = selectedMitigations[part.key]): number | null => {
    const mitigation = part.mitigations.find((item) => item.id === optionId);
    if (!mitigation) return part.lifecycleConflict || /obsolete|eol|nrnd|not recommended/i.test(part.lifecycle) ? 0 : part.baseStock;
    if (mitigation.kind === "approved-alternate" || mitigation.kind === "live-alternate") {
      // An alternate is a replacement. Combining it with original stock would
      // assume a mixed BOM without an explicit split plan.
      return mitigation.stock;
    }
    if (mitigation.kind === "manual-stock") return (part.stockVerified ? part.baseStock ?? 0 : 0) + mitigation.stock;
    // The scenario stock can already aggregate sources. Use the larger verified
    // source pool rather than summing it and risking double-counting inventory.
    return Math.max(part.stockVerified ? part.baseStock ?? 0 : 0, mitigation.stock);
  }, [selectedMitigations]);

  const evaluatedParts = useMemo(() => parts.map((part) => {
    const available = effectiveStock(part);
    const required = part.quantityPerBuild * buildQty;
    const selected = part.mitigations.find((item) => item.id === selectedMitigations[part.key]) || null;
    const selectedLead = selected?.leadWeeks ?? part.leadWeeks;
    const selectedOptionVerified = Boolean(selected
      && !selected.manual
      && ["distributor", "live-alternate", "approved-alternate"].includes(selected.kind)
      && !stockEvidenceIsStale(selected.retrievedAt));
    const stockVerified = selected ? selectedOptionVerified : part.stockVerified;
    const lifecycleRisk = part.lifecycleConflict || /obsolete|eol|nrnd|not recommended/i.test(part.lifecycle);
    const shortfall = available !== null && available < required;
    return {
      ...part,
      stockVerified,
      unverified: !stockVerified,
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
  }), [parts, buildQty, selectedMitigations, effectiveStock]);

  // Keep the baseline blocker set stable while selections change so progress
  // remains visible even when another component still caps the whole build.
  const blockers = evaluatedParts.filter(part => part.baseStock === null
    || !partByKey.get(part.key)?.stockVerified || Math.floor(part.baseStock / part.quantityPerBuild) < buildQty || part.lifecycleRisk);
  const resolvedBlockers = blockers.filter(part => part.available !== null
    && part.available >= part.required && !part.unverified
    && (!part.lifecycleRisk || part.selected?.kind === "live-alternate" || part.selected?.kind === "approved-alternate"));
  const rankedBlockers = [...blockers].sort((a, b) =>
    (a.available === null ? -1 : Math.floor(a.available / a.quantityPerBuild))
    - (b.available === null ? -1 : Math.floor(b.available / b.quantityPerBuild)));
  const remainingBlockers = rankedBlockers.filter(part => !resolvedBlockers.some(r => r.key === part.key));
  const selectedAnalysis = reports.find((row) => String(row.id || "") === selectedAnalysisId) || {};
  const knownCapacities = evaluatedParts.filter((part) => part.available !== null)
    .map((part) => Math.floor((part.available || 0) / part.quantityPerBuild));
  const displayedBuilds = knownCapacities.length ? Math.min(...knownCapacities) : 0;
  const knownPartCount = evaluatedParts.filter((part) => part.available !== null).length;
  const unknownPartCount = evaluatedParts.length - knownPartCount;
  const unverifiedPartCount = evaluatedParts.filter((part) => part.unverified).length;
  const evidenceComplete = unknownPartCount === 0 && unverifiedPartCount === 0 && evaluatedParts.length > 0;
  const rawBuildsSupported = knownPartCount ? Math.max(0, displayedBuilds) : 0;
  const maxBuildableUnitsToday = unknownPartCount === 0 && evaluatedParts.length ? rawBuildsSupported : null;
  const maxBuildableIsVerified = maxBuildableUnitsToday !== null
    && evaluatedParts.every((part) => part.stockVerified
      && (!part.selected || (part.selected.kind !== "manual-stock" && part.selected.kind !== "approved-alternate"
        && (part.selected.kind !== "live-alternate" || part.selected.dropInVerified))));
  const buildsSupported = Math.min(buildQty, rawBuildsSupported);
  const extraCapacity = Math.max(0, rawBuildsSupported - buildQty);
  const shortfallParts = evaluatedParts.filter((part) => part.shortfall);
  const atRiskParts = evaluatedParts.filter((part) => part.shortfall || part.lifecycleRisk || part.singleSource || part.longLead || part.unverified);
  const worstLead = evaluatedParts.reduce<number | null>((worst, part) => {
    if (part.effectiveLeadWeeks === null) return worst;
    return worst === null ? part.effectiveLeadWeeks : Math.max(worst, part.effectiveLeadWeeks);
  }, null);
  const planLeadComplete = evaluatedParts.every(part => part.effectiveLeadWeeks !== null);
  const planStart = remainingBlockers.length ? "Not established until blockers are resolved"
    : !planLeadComplete ? "Lead-time evidence incomplete"
    : worstLead === null || worstLead === 0 ? "In stock / immediate" : `Approximately ${formatLeadWeeks(worstLead)} after ordering`;
  const selectedCostDelta = selectedParts.length
    ? selectedParts.every(({ part, option }) => option.unitPrice !== null && part.unitPrice !== null && option.currency === part.currency)
      ? selectedParts.reduce((total, { part, option }) => total + ((option.unitPrice || 0) - (part.unitPrice || 0)) * part.quantityPerBuild * buildQty, 0)
      : null
    : 0;
  const selectedMitigationCount = selectedParts.length;
  const hasProvisionalSelection = selectedParts.some(({ option }) => option.kind === "live-alternate" && !option.dropInVerified);
  const isReady = buildsSupported >= buildQty && evidenceComplete && !remainingBlockers.length && !hasProvisionalSelection;
  const percentSupported = buildQty > 0 ? Math.min(100, Math.round((buildsSupported / buildQty) * 100)) : 0;
  const activePart = drawerPartKey ? partByKey.get(drawerPartKey) || null : null;
  const drawerPart = activePart ? evaluatedParts.find((part) => part.key === activePart.key) : null;
  const drawerAlternates = activePart ? decisionRecords
    .filter((record) => record.decision === "approve_alternate" && mpnKey(record.part_a) === mpnKey(activePart.mpn))
    .flatMap((record) => getDecisionCandidates(record).map((candidate) => ({
      record,
      candidate,
      mitigation: activePart.mitigations.find(option => option.kind === "approved-alternate"
        && option.decisionId === record.id && mpnKey(option.mpn) === mpnKey(candidate.mpn)) || null,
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
    if (activeTab === "shortfall") return evaluatedParts.filter((part) => part.shortfall || part.lifecycleRisk || part.singleSource || part.longLead || part.unverified)
      .sort((a, b) => (a.available === null ? -1 : Math.floor(a.available / a.quantityPerBuild))
        - (b.available === null ? -1 : Math.floor(b.available / b.quantityPerBuild)));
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
  // Quantities and stress losses are evaluated from the current BOM evidence
  // above. Keep local selections responsive while the saved scenario catches up.
  const canSimulateLocally = Boolean(data && selectedAnalysisId && dataAnalysisId === selectedAnalysisId && !busy);
  useEffect(() => {
    if (!session || !data || !selectedAnalysisId || busy || simulatedInputsMatch) return;
    let active = true;
    const timer = window.setTimeout(() => {
      void runSupplyRisk(session.access_token, {
        analysis_id: selectedAnalysisId, build_quantity: buildQty, stock_reduction_percent: 0,
        supplier_loss: supplierLossForCurrent, demand_growth_percent: 0, include_lifecycle_event: false,
      }).then(result => { if (active) { setData(result); setActionError(""); } })
        .catch(err => { if (active) setActionError(err instanceof Error ? err.message : "Supply scenario could not load."); });
    }, 30);
    return () => { active = false; window.clearTimeout(timer); };
  }, [session, selectedAnalysisId, buildQty, supplierLossForCurrent, simulatedInputsMatch, busy, data]);

  async function simulate(event?: FormEvent) {
    event?.preventDefault();
    if (!selectedAnalysisId) return;
    await loadScenario(selectedAnalysisId, buildQty, stressTest);
  }

  const updateSelectedMitigation = useCallback((part: SupplyPart, mitigationId: string | null) => {
    setSelectedMitigations((current) => {
      const next = { ...current };
      if (!mitigationId) delete next[part.key];
      else next[part.key] = mitigationId;
      return next;
    });
  }, []);

  const openSupplyDrawer = useCallback((partKeyValue: string) => {
    setManualStockMessage("");
    setManualStockDraft({ quantity: "", unitCost: "", leadWeeks: "0", sourceNote: "" });
    setDrawerPartKey(partKeyValue);
  }, []);

  async function saveManualStock(event: FormEvent) {
    event.preventDefault();
    if (!session || !selectedAnalysisId || !drawerPart) return;
    const quantity = Number(manualStockDraft.quantity);
    const unitCost = Number(manualStockDraft.unitCost);
    const leadWeeks = Number(manualStockDraft.leadWeeks);
    const sourceNote = manualStockDraft.sourceNote.trim();
    if (!Number.isInteger(quantity) || quantity <= 0) {
      setManualStockMessage("Enter a positive whole-number quantity.");
      return;
    }
    if (!Number.isFinite(unitCost) || unitCost < 0) {
      setManualStockMessage("Enter a unit cost of zero or more.");
      return;
    }
    if (!Number.isFinite(leadWeeks) || leadWeeks < 0 || !sourceNote) {
      setManualStockMessage("Enter a non-negative lead time and the warehouse or broker source.");
      return;
    }
    setSavingManualStock(true);
    setManualStockMessage("");
    try {
      const result = await createProcurementQuote(session.access_token, {
        analysis_id: selectedAnalysisId,
        requested_mpn: drawerPart.mpn,
        requested_manufacturer: drawerPart.manufacturer,
        offered_mpn: drawerPart.mpn,
        offered_manufacturer: drawerPart.manufacturer,
        supplier: sourceNote.slice(0, 120),
        quote_reference: sourceNote.slice(0, 160),
        currency: "USD",
        price_breaks: [{ quantity: 1, unit_price: unitCost }],
        stock: quantity,
        lead_time_weeks: leadWeeks,
        price_date: new Date().toISOString().slice(0, 10),
        notes: `User-entered inventory planning input. Source / note: ${sourceNote}. This stock and price have not been independently verified by Cadivor.`,
        stock_override: true,
      });
      setUserQuotes((current) => [result.quote, ...current.filter((quote) => quote.id !== result.quote.id)]);
      setSelectedMitigations((current) => ({ ...current, [drawerPart.key]: `manual:${result.quote.id}` }));
      setManualStockMessage("Saved as user-entered planning stock and selected in the simulation. It is not supplier-verified.");
      setDrawerPartKey(null);
    } catch (err) {
      setManualStockMessage(err instanceof Error ? err.message : "This on-hand or broker stock entry could not be saved.");
    } finally {
      setSavingManualStock(false);
    }
  }

  function autoSelectMitigationsToReachTarget() {
    const next = { ...selectedMitigations };
    for (const part of evaluatedParts) {
      const currentStock = effectiveStock(part, next[part.key]);
      const currentCapacity = currentStock === null ? 0 : Math.floor(currentStock / part.quantityPerBuild);
      const selected = part.mitigations.find(option => option.id === next[part.key]);
      const qualifiedReplacement = selected?.kind === "live-alternate" || selected?.kind === "approved-alternate";
      if (currentCapacity >= buildQty && (!part.lifecycleRisk || qualifiedReplacement)
        && (!part.unverified || Boolean(selected && !selected.manual))) continue;

      const options = part.mitigations
        .filter(option => !option.manual && !stockEvidenceIsStale(option.retrievedAt)
          && (!part.lifecycleRisk || option.kind === "live-alternate" || option.kind === "approved-alternate"))
        .map(option => ({ option, stock: effectiveStock(part, option.id) ?? 0,
          leadWeeks: option.leadWeeks, unitPrice: option.unitPrice }));
      const comparisonStock = part.unverified && !selected ? 0 : currentStock;
      const bestOption = bestBlockerMitigation(options, part.quantityPerBuild, buildQty, comparisonStock,
        part.lifecycleRisk && !qualifiedReplacement);
      if (bestOption) next[part.key] = bestOption.option.id;
    }

    const capacities = evaluatedParts.map((part) => {
      const stock = effectiveStock(part, next[part.key]);
      return stock === null ? 0 : Math.floor(stock / part.quantityPerBuild);
    });
    const unresolved = evaluatedParts.filter(part => {
      const option = part.mitigations.find(item => item.id === next[part.key]);
      const stock = effectiveStock(part, next[part.key]);
      return stock === null || stock < part.required
        || (part.lifecycleRisk && option?.kind !== "live-alternate" && option?.kind !== "approved-alternate")
        || (part.unverified && !option);
    });
    const resultingBuilds = capacities.length ? Math.min(...capacities) : 0;
    const newlySelected = Object.keys(next).filter((key) => next[key] && next[key] !== selectedMitigations[key]).length;
    setSelectedMitigations(next);
    setAutoSelectionMessage(resultingBuilds >= buildQty && !unresolved.length
      ? `Selected ${newlySelected} mitigation${newlySelected === 1 ? "" : "s"}. The scenario now supports the full ${buildQty.toLocaleString()}-build target; review evidence and guardrails before applying.`
      : `Selected ${newlySelected} available mitigation${newlySelected === 1 ? "" : "s"}. Current options support up to ${resultingBuilds.toLocaleString()} of ${buildQty.toLocaleString()} builds; ${unresolved.length} blockers remain. Use Inspect & Compare to review alternatives or enter warehouse or broker stock.`);
  }

  const verifiedSupportedBuilds = verifiedScenarioCapacity(evaluatedParts.map(part => ({
    available: part.available,
    quantityPerBuild: part.quantityPerBuild,
    verified: part.stockVerified && (!part.selected || (!part.selected.manual
      && (part.selected.kind !== "live-alternate" || part.selected.dropInVerified === true)
      && !stockEvidenceIsStale(part.selected.retrievedAt))),
    lifecycleRisk: part.lifecycleRisk,
    replacement: part.selected?.kind === "live-alternate" || part.selected?.kind === "approved-alternate",
  })), buildQty);

  function selectedRationale(part: SupplyPart, option: Mitigation) {
    return mitigationRationale({
      mpn: option.mpn, original: part.mpn, target: buildQty, supported: verifiedSupportedBuilds,
      stock: option.stock, required: part.quantityPerBuild * buildQty,
      scenario: stressTest.replaceAll("-", " "), manual: Boolean(option.manual),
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
      recommended_manufacturer: option.manufacturer,
      supplier: option.supplier,
      available_stock: option.stock,
      lead_time_weeks: option.leadWeeks,
      unit_price: option.unitPrice,
      currency: option.currency,
      rationale: selectedRationale(part, option),
    }));
    try {
      for (const { part, option } of selectedParts) {
        if (option.decisionId) approvedDecisionIds.add(option.decisionId);
        const rationale = selectedRationale(part, option) +
          (option.decisionId ? ` Previously approved EDR ${option.decisionId} does not transfer approval to the new revision.` : "");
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
          follow_up_action: option.manual ? "Verify physical inventory or broker quote, source, price, and delivery commitment before release." : "Confirm supplier identity, current stock, lead time, fit, and commercial terms before release.",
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
  const liveStockLineCount = new Set(Object.values(liveEvidenceByKey)
    .filter((item) => item.stock_verified === true && Array.isArray(item.offers) && item.offers.some((offer) => offer && typeof offer === "object" && (offer as Row).stock_verified === true))
    .map((item) => partKey(item.mpn, item.manufacturer))).size;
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

        <div className="cv-cost-inline-note"><a href={`/procurement?analysis_id=${encodeURIComponent(selectedAnalysisId)}#compare-buying-plans`}>Compare 3 Buying Plans →</a></div>
        <form className="cv-cost-toolbar cv-card pad" onSubmit={simulate}>
          <div className="cv-field">
            <label htmlFor="supply-analysis">BOM Analysis</label>
            <select id="supply-analysis" value={selectedAnalysisId} disabled={busy && reports.length === 0} onChange={(event) => {
              const nextId = event.target.value;
              ++scenarioRun.current;
              ++refreshRun.current;
              setRefreshing(false);
              setBusy(true);
              setDataAnalysisId("");
              setSelectedAnalysisId(nextId);
              setData(null);
              setProcurementData(null);
              setLiveEvidenceByKey({});
              setUserQuotes([]);
              setAutoSelectionMessage("");
              setRefreshMessage("");
              setRefreshError("");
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
            <input id="supply-build" onChangeCapture={() => measureSimulationChange("/supply-risk", "build-quantity")} type="number" min={1} max={10000000} step={1} value={buildQty} onChange={(event) => { setBuildQty(Math.max(1, Number(event.target.value) || 1)); setAutoSelectionMessage(""); }} />
          </div>
          <div className="cv-field">
            <label htmlFor="supply-horizon">Lead-Time Horizon</label>
            <select id="supply-horizon" value={leadHorizon} onChangeCapture={() => measureSimulationChange("/supply-risk", "lead-time-horizon")} onChange={(event) => { setLeadHorizon(event.target.value as LeadHorizon); setSelectedMitigations({}); setAutoSelectionMessage(""); }}>
              <option value="immediate">Immediate / In-Stock Only</option>
              <option value="8-weeks">Within 8 Weeks</option>
              <option value="16-weeks">Within 16 Weeks</option>
            </select>
          </div>
          <div className="cv-field">
            <label htmlFor="supply-stress">Scenario Stress Test</label>
            <select id="supply-stress" value={stressTest} onChangeCapture={() => measureSimulationChange("/supply-risk", "stress-test")} onChange={(event) => { setStressTest(event.target.value as StressTest); setSelectedMitigations({}); setAutoSelectionMessage(""); }}>
              <option value="baseline">Baseline Authorized Stock</option>
              <option value="primary-outage">Primary Distributor Outage</option>
              <option value="single-source-failure">Single-Source Failure</option>
            </select>
          </div>
          <button className="cv-button primary" type="submit" disabled={busy || !selectedAnalysisId}>{busy ? "Simulating…" : "Simulate"}</button>
          <button className="cv-button small secondary" type="button" disabled={refreshing || busy || !selectedAnalysisId || !parts.length} onClick={() => void refreshLiveEvidence(parts)}>{refreshing ? `Refreshing ${refreshProgress.completed} / ${refreshProgress.total} parts…` : "Refresh Live Quotes & Stock"}</button>
        </form>
        <div className="cv-cost-context cv-supply-context">
          <strong className="cv-cost-context-label">{analysisLabel(selectedAnalysis)}</strong>
          <span>{stressDescription}</span>
          <span className="cv-cost-context-distributors">{refreshing ? "Refreshing current authorized supplier stock" : liveStockLineCount ? `Live stock snapshot verified for ${liveStockLineCount} line${liveStockLineCount === 1 ? "" : "s"}` : unverifiedStockEvidence === "complete" ? "Saved stock coverage complete" : unverifiedStockEvidence === "partial" ? "Some part stock is unverified" : "Stock is a saved snapshot, not a live inventory check"}</span>
          {selectedAnalysisId ? <a href={`/procurement?analysis_id=${encodeURIComponent(selectedAnalysisId)}`} className="cv-link">Review source evidence →</a> : null}
        </div>

        {busy ? <LoadingCard label="Recalculating saved stock and source-loss assumptions…" /> : null}
        {Object.entries(cooldowns).map(([provider, seconds]) => <span key={provider} className="cv-bento-badge amber" role="status">
          {provider === "digikey" ? "DigiKey" : provider} quota cooling down · Retry in {seconds}s
        </span>)}
        {refreshing ? <div className="cv-cost-inline-note" role="status"><strong>{refreshMessage}</strong><div className="cv-supply-refresh-progress" role="progressbar" aria-label="Live supplier refresh progress" aria-valuemin={0} aria-valuemax={refreshProgress.total} aria-valuenow={refreshProgress.completed}><span style={{ width: `${refreshProgress.total ? Math.round((refreshProgress.completed / refreshProgress.total) * 100) : 0}%` }} /></div></div> : null}
        {refreshMessage && !refreshing ? <div className={`cv-cost-inline-note ${refreshError ? "cv-error" : ""}`} role={refreshError ? "alert" : "status"}>{refreshMessage}</div> : null}
        {refreshError ? <div className="cv-error" role="alert">Live supplier refresh failed. {refreshError} You can still add warehouse or broker stock from Inspect &amp; Compare.</div> : null}
        {manualStockMessage && !drawerPart ? <div className="cv-cost-inline-note" role="status">{manualStockMessage}</div> : null}
        {error ? <div className="cv-error" role="alert">Supply Risk Scenario could not load. {error}</div> : null}
        {!busy && !reports.length ? <EmptyState icon="risk" title="Analyze a BOM to start" body="Supply scenarios need one saved BOM to calculate part quantities and build capacity. Run a BOM analysis first." action={<PrimaryLink href="/bom-analyzer">Start BOM analysis</PrimaryLink>} /> : null}
        {!busy && reports.length > 0 && !data ? <EmptyState icon="risk" title="Select a saved BOM analysis" body="Choose a saved BOM and simulate its supply readiness." /> : null}

        {!busy && data ? (
          <>
            {!simulatedInputsMatch ? <div className="cv-cost-inline-note" role="status">The scenario is recalculated locally from saved evidence while the server snapshot updates.</div> : null}
            <section className="cv-cost-kpis cv-supply-kpis">
              <article className="cv-card cv-cost-kpi">
                <div className="cv-cost-kpi-label">Builds Supported</div>
                <div className={`cv-cost-kpi-value ${isReady ? "is-green" : "is-amber"}`}>
                  {knownPartCount ? <>{buildsSupported.toLocaleString()} of {buildQty.toLocaleString()} builds <small>({percentSupported}%)</small></> : "Unknown"}
                </div>
                <div className="cv-cost-kpi-detail"><span className={`cv-cost-pill ${isReady ? "green" : "amber"}`}>{isReady ? "Build Ready" : buildsSupported >= buildQty ? "Needs verification" : `Blocked by ${Math.max(shortfallParts.length, 1)} part${Math.max(shortfallParts.length, 1) === 1 ? "" : "s"}`}</span><span>{unverifiedPartCount ? `${unverifiedPartCount} part${unverifiedPartCount === 1 ? "" : "s"} unverified` : "Verified stock across all lines"}</span>{extraCapacity ? <span>{extraCapacity.toLocaleString()} extra builds possible</span> : null}</div>
                <div className="cv-cost-kpi-detail"><strong>{resolvedBlockers.length} of {blockers.length} production blockers resolved</strong></div>
                <div className="cv-supply-max-build-callout">
                  <strong>Max buildable units today: {maxBuildableUnitsToday === null ? "Unknown" : maxBuildableUnitsToday.toLocaleString()}</strong>
                  <span>{maxBuildableUnitsToday === null
                    ? `Refresh or enter stock for ${unknownPartCount} line${unknownPartCount === 1 ? "" : "s"} to calculate complete-BOM capacity.`
                    : maxBuildableIsVerified
                      ? `You can build ${maxBuildableUnitsToday.toLocaleString()} units today with current verified stock.${buildsSupported < buildQty ? ` Review the remaining blockers to reach the target.` : ""}`
                      : `Current entries support a planning ceiling of ${maxBuildableUnitsToday.toLocaleString()} units. ${hasProvisionalSelection ? "Selected provisional alternates require engineering qualification." : "Verify unconfirmed sourcing and approval evidence before production."}`}</span>
                </div>
                <div className="cv-supply-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percentSupported} aria-label="Supported build percentage"><span style={{ width: `${percentSupported}%` }} /></div>
              </article>
              <article className="cv-card cv-cost-kpi">
                <div className="cv-cost-kpi-label">Bottleneck &amp; Lead-Time Exposure</div>
                <div className={`cv-cost-kpi-value ${shortfallParts.length ? "is-amber" : "is-green"}`}>{shortfallParts.length} <small>shortfall parts</small></div>
                <div className="cv-cost-kpi-detail"><span>Worst-case lead time: {worstLead === null ? "Not recorded" : formatLeadWeeks(worstLead)}</span><span>{atRiskParts.length} at risk</span></div>
                <div className="cv-cost-unit-coverage">Capacity uses the most constrained known BOM line.</div>
              </article>
              <article className="cv-card cv-cost-kpi">
                <div className="cv-cost-kpi-label">Mitigation Cost Delta</div>
                <div className={`cv-cost-kpi-value ${selectedCostDelta === null ? "" : selectedCostDelta <= 0 ? "is-green" : "is-amber"}`}>{selectedCostDelta === null ? "Not recorded" : `${selectedCostDelta >= 0 ? "+" : "−"}${formatMoney(Math.abs(selectedCostDelta), selectedParts[0]?.part.currency || "USD")}`}</div>
                <div className="cv-cost-kpi-detail"><span>{selectedCount} mitigation{selectedCount === 1 ? "" : "s"} selected</span><span>{selectedCostDelta === null ? "Price evidence incomplete" : "Estimated delta at target quantity"}</span></div>
                <div className="cv-cost-unit-coverage">Uses saved unit prices only; no freight, tax, or contract terms inferred.</div>
              </article>
            </section>

            {!evidenceComplete ? <div className="cv-cost-inline-note" role="status"><strong>Build capacity is not fully verified.</strong> {unknownPartCount ? `${unknownPartCount} BOM part${unknownPartCount === 1 ? " has" : "s have"} no usable stock quantity. ` : ""}{unverifiedPartCount ? `${unverifiedPartCount} part${unverifiedPartCount === 1 ? " has" : "s have"} stock without qualifying current source evidence. ` : ""}Live refresh is attempted automatically for stale, unverified, and zero-stock lines. Use Inspect &amp; Compare to record warehouse or broker stock where supplier coverage is unavailable.</div> : null}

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
                  <button type="button" className="cv-button small secondary" onClick={autoSelectMitigationsToReachTarget} disabled={!selectedAnalysisId || !simulatedInputsMatch || refreshing || busy || isReady} title="Selects the highest-capacity recorded option for each remaining bottleneck. It reports any shortfall that still needs warehouse or broker stock.">Auto-Select Mitigations (Reach 100%)</button>
                  <button type="button" className="cv-button primary" onClick={() => void applyMitigationsToRevision()} disabled={!selectedCount || applying || !selectedAnalysisId || !simulatedInputsMatch}>{applying ? "Preparing revision…" : `Apply Mitigations to New Revision (${selectedCount}) →`}</button>
                </div>
              </div>
              {autoSelectionMessage ? <div className="cv-cost-inline-note" role="status">{autoSelectionMessage}</div> : null}
              <section className="cv-supply-plan-summary" aria-label="Mitigation plan summary">
                <strong>Mitigation plan summary</strong>
                <p>Top remaining blockers: {remainingBlockers.slice(0, 5).map(part => part.mpn).join(", ") || "None in the current scenario"}.</p>
                <p>Added build cost: {selectedCostDelta === null ? "Not fully priced" : formatMoney(selectedCostDelta)} · Full-batch start estimate: {planStart}.</p>
                <small>Planning estimate assumes selected options can be qualified and purchased. Unknown stock or lead times can delay production.</small>
              </section>
              <div className="cv-cost-tabs" role="tablist" aria-label="Supply risk component categories">
                {tabs.map((tab) => <button key={tab.id} type="button" role="tab" aria-selected={activeTab === tab.id} className={activeTab === tab.id ? "active" : ""} onClick={() => setActiveTab(tab.id)}>{tab.label} ({tab.count})</button>)}
              </div>

              {visibleRows.length ? (
                <div className="cv-cost-table-wrap cv-supply-table-wrap">
                  <table className="cv-cost-table cv-supply-table">
                    <thead><tr><th>Select</th><th>Original Part</th><th>Risk Trigger</th><th>Required vs. In Stock</th><th>Recommended Mitigation</th><th>Lead-Time Impact</th><th>Cost Delta</th><th>Guardrails</th><th>Inspect</th></tr></thead>
                    <tbody>{visibleRows.map(part => <SupplyTableRow key={part.key} part={part}
                      buildQty={buildQty} simulatedInputsMatch={canSimulateLocally} selectedAnalysisId={selectedAnalysisId}
                      gapReason={mitigationGapReason(liveEvidenceByKey[part.key])}
                      updateSelectedMitigation={updateSelectedMitigation} openSupplyDrawer={openSupplyDrawer} />)}</tbody>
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
                <section className="cv-cost-drawer-section"><div className="cv-cost-drawer-section-heading"><div><h3>Distributor stock and lead-time evidence</h3><p>Exact-MPN offers from authorized supplier integrations. Current rows were refreshed live; older saved evidence is shown only when it passes freshness checks.</p></div><span className="cv-cost-pill blue">{drawerPart.offers.length} verified offers</span></div>
                  <button type="button" className="cv-button small secondary" disabled={refreshing} onClick={() => void refreshLiveEvidence([drawerPart])}>{refreshing ? "Refreshing…" : "Refresh this part"}</button>
                  <div className="cv-cost-table-wrap cv-supply-curve-wrap"><table className="cv-cost-table cv-supply-offer-table"><thead><tr><th>Distributor</th><th>Offered MPN</th><th>Stock</th><th>Lead time</th><th>Unit price</th><th>Evidence</th></tr></thead><tbody>
                    {drawerOfferRows.length ? drawerOfferRows.map((offer, index) => <tr key={`${String(offer.supplier || offer.distributor)}-${index}`}><td><strong>{cleanUserText(String(offer.supplier || offer.distributor || "Supplier not recorded"))}</strong></td><td>{cleanUserText(String(offer.offered_mpn || offer.mpn || drawerPart.mpn))}</td><td>{offer.stock === null || offer.stock === undefined ? "Not recorded" : formatCount(offer.stock)}</td><td>{numeric(offer.lead_time_weeks) === null ? "Not recorded" : formatLeadWeeks(numeric(offer.lead_time_weeks))}</td><td>{formatMoney(numeric(offer.unit_price), String(offer.currency || drawerPart.currency))}</td><td><span className={`cv-cost-pill ${offer.evidence_only ? "amber" : offer.is_current === true && offer.stock_verified === true ? "green" : "amber"}`}>{offer.evidence_only ? "Saved stock evidence" : offer.is_current === true && offer.stock_verified === true ? "Verified saved snapshot" : "Needs confirmation"}</span><small>{dateLabel(offer.retrieved_at)}</small></td></tr>) : <tr><td colSpan={6} className="cv-cost-not-recorded">No distributor offer or source-specific stock rows were saved for this MPN.</td></tr>}
                  </tbody></table></div>
                  {Array.isArray(liveEvidenceByKey[drawerPart.key]?.supplier_diagnostics) ? (
                    <div className="cv-cost-drawer-note"><strong>Supplier refresh diagnostics</strong>
                      {(liveEvidenceByKey[drawerPart.key].supplier_diagnostics as Row[]).map((diagnostic, index) => (
                        <div key={index}>{String(diagnostic.supplier)} · {String(diagnostic.reason).replaceAll("_", " ")} · {dateLabel(diagnostic.retrieved_at)}
                          {diagnostic.returned_mpn ? ` · Returned MPN: ${String(diagnostic.returned_mpn)}` : ""}</div>
                      ))}
                    </div>
                  ) : null}
                  {liveEvidenceByKey[drawerPart.key] ? <div className="cv-cost-drawer-note">
                    <strong>Mitigation discovery diagnostics</strong>
                    <div>{String(liveEvidenceByKey[drawerPart.key].discovery_status || "Not searched in this refresh").replaceAll("_", " ")}</div>
                    {(Array.isArray(liveEvidenceByKey[drawerPart.key].candidate_diagnostics) ? liveEvidenceByKey[drawerPart.key].candidate_diagnostics as Row[] : []).map((item, index) =>
                      <div key={`hydration-${index}`}>{String(item.mpn || "Candidate")} · {String(item.reason).replaceAll("_", " ")}</div>)}
                    {(Array.isArray(liveEvidenceByKey[drawerPart.key].alternates) ? liveEvidenceByKey[drawerPart.key].alternates as Row[] : []).map((candidate, index) => {
                      const reasons = alternateRejectionReasons(candidate, drawerPart.quantityPerBuild * buildQty);
                      const query = new URLSearchParams({ analysis_id: selectedAnalysisId, part_a: drawerPart.mpn,
                        manufacturer_a: drawerPart.manufacturer, part_b: String(candidate.mpn || ""), manufacturer_b: String(candidate.manufacturer || "") });
                      return reasons.length ? <div key={`rejection-${index}`}>{String(candidate.mpn || "Candidate")} · {numeric(candidate.stock) === null ? "Stock unverified" : `${formatCount(candidate.stock)} units observed`} · Lifecycle: {String(candidate.lifecycle_status || "Unknown")} · RoHS: {rohsDeclaration(candidate).status || "Not recorded"} · Lead: {formatLeadWeeks(numeric(candidate.lead_time_weeks))} · {reasons.join(" · ")}{candidate.mpn ? <> · <a href={`/compare-parts?${query.toString()}`}>Review comparison</a></> : null}</div> : null;
                    })}
                  </div> : null}
                  <p className="cv-cost-drawer-note">Saved aggregate stock: {drawerPart.baseStock === null ? "Not recorded" : drawerPart.baseStock.toLocaleString()} · source count: {drawerPart.sourceCount === null ? "Not recorded" : drawerPart.sourceCount}</p>
                </section>
                <section className="cv-cost-drawer-section"><div className="cv-cost-drawer-section-heading"><div><h3>Eligible mitigations</h3><p>Choose one option for the what-if calculation. Alternate stock replaces the original stock; entered inventory is modeled as an additional planning pool.</p></div></div>
                  {drawerPart.mitigations.length ? <div className="cv-cost-table-wrap"><table className="cv-cost-table cv-supply-option-table"><thead><tr><th>Option</th><th>Available</th><th>Lead time</th><th>Price</th><th>Evidence</th><th></th></tr></thead><tbody>{drawerPart.mitigations.map((option) => {
                    const selected = selectedMitigations[drawerPart.key] === option.id;
                    const evidenceLabel = option.manual ? "User-entered; verify source" : option.kind === "live-alternate" ? `${option.dropInVerified ? "Verified drop-in" : "Provisional fit · review required"} · ${option.rohsStatus || "RoHS evidence"}` : option.kind === "approved-alternate" ? "Approved EDR snapshot" : "Current authorized exact-MPN stock";
                    return <tr key={option.id}><td><strong>{option.label}</strong><small>{option.kind === "approved-alternate" ? `Approved EDR alternate · ${option.mpn}` : option.kind === "live-alternate" ? `${option.dropInVerified ? "Verified drop-in" : "Provisional · Verify Specs"} · ${option.mpn}` : option.kind === "manual-stock" ? `On-hand / broker entry · ${option.supplier}` : `Exact MPN source · ${option.supplier}`}</small></td><td>{option.stock.toLocaleString()}</td><td>{option.leadWeeks === null ? "Not recorded" : formatLeadWeeks(option.leadWeeks)}</td><td>{formatMoney(option.unitPrice, option.currency)}</td><td><span className={`cv-cost-pill ${option.manual || (option.kind === "live-alternate" && !option.dropInVerified) ? "amber" : "green"}`}>{evidenceLabel}</span><small>{option.retrievedAt ? dateLabel(option.retrievedAt) : "Saved comparison evidence"}</small></td><td><button type="button" className={`cv-button small ${selected ? "secondary" : "primary"}`} aria-pressed={selected} disabled={!canSimulateLocally} onClick={() => updateSelectedMitigation(drawerPart, selected ? null : option.id)}>{selected ? "Selected" : "Select mitigation"}</button></td></tr>;
                  })}</tbody></table></div> : <div className="cv-cost-drawer-empty">No eligible stock or alternate is recorded for this scenario. Open Procurement Advisor to refresh or add sourcing evidence.</div>}
                  <div className="cv-cost-workbench-actions" style={{ justifyContent: "flex-start", marginTop: 12 }}><a className="cv-button small secondary" href={`/procurement?analysis_id=${encodeURIComponent(selectedAnalysisId)}&part_number=${encodeURIComponent(drawerPart.mpn)}`}>Open Procurement Advisor</a><button type="button" className="cv-button small secondary" onClick={() => setDrawerPartKey(null)}>Done</button></div>
                </section>
                <section className="cv-cost-drawer-section cv-supply-manual-stock">
                  <div className="cv-cost-drawer-section-heading"><div><h3>Add On-Hand / Broker Stock</h3><p>Use this when supplier APIs return no usable stock. This is a user-entered planning input, not independently verified supplier evidence.</p></div></div>
                  <form onSubmit={(event) => void saveManualStock(event)}>
                    <label>Available Quantity<input type="number" min={1} step={1} required value={manualStockDraft.quantity} onChange={(event) => setManualStockDraft((current) => ({ ...current, quantity: event.target.value }))} placeholder="500" /></label>
                    <label>Unit Cost (USD)<input type="number" min={0} step="0.0001" required value={manualStockDraft.unitCost} onChange={(event) => setManualStockDraft((current) => ({ ...current, unitCost: event.target.value }))} placeholder="1.45" /></label>
                    <label>Lead Time (Weeks)<input type="number" min={0} step="0.1" required value={manualStockDraft.leadWeeks} onChange={(event) => setManualStockDraft((current) => ({ ...current, leadWeeks: event.target.value }))} placeholder="0" /></label>
                    <label className="cv-supply-manual-source">Source / Note<input type="text" maxLength={300} required value={manualStockDraft.sourceNote} onChange={(event) => setManualStockDraft((current) => ({ ...current, sourceNote: event.target.value }))} placeholder="In-house warehouse bin A4 or broker quote #8821" /></label>
                    <div className="cv-cost-workbench-actions"><button type="submit" className="cv-button primary" disabled={savingManualStock || !simulatedInputsMatch}>{savingManualStock ? "Saving stock…" : "Save & Select Stock"}</button></div>
                    {manualStockMessage ? <div className="cv-cost-inline-note" role={manualStockMessage.startsWith("Saved") ? "status" : "alert"}>{manualStockMessage}</div> : null}
                  </form>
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

