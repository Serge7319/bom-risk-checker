"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  createDecisionRecordShare,
  downloadDecisionRecordExport,
  fetchMonitoring,
  getDecisionCandidates,
  inviteDecisionApprover,
  listDecisionRecords,
  recordDecision,
  type DecisionRecord,
  type DecisionRecordExportTemplate,
  type Report,
  type ReportRevisionSummary,
} from "@/lib/api";
import { getReportRiskCounts } from "@/components/ReportOverview";
import { cleanUserText, evidenceSourceLabel } from "@/lib/display";
import { ComponentQualificationWorkflow } from "@/components/ComponentQualificationWorkflow";
import { DecisionRecordModal } from "@/components/DecisionRecordModal";
import { engineerVerified } from "@/lib/decisionPresentation";

type Part = Record<string, unknown>;
type DrawerKey = "summary" | "evidence" | "risk" | "lifecycle" | "sourcing" | "compliance" | "decisions" | "monitoring" | "revisions";
type DecisionPanelActionState = {
  shareBusy: string;
  shareLinks: Record<string, string>;
  shareCopied: string;
  shareError: string;
  approverEmails: Record<string, string>;
  approverBusy: string;
  approverNotice: string;
  exportError: string;
  exportingTemplate: DecisionRecordExportTemplate | "";
};

const EMPTY_DECISION_PANEL_ACTIONS: DecisionPanelActionState = {
  shareBusy: "",
  shareLinks: {},
  shareCopied: "",
  shareError: "",
  approverEmails: {},
  approverBusy: "",
  approverNotice: "",
  exportError: "",
  exportingTemplate: "",
};

type Props = {
  report: Report;
  onRequestFullReport: () => Promise<Report | null>;
  onLoadDecisionHistory: () => void;
  decisions: DecisionRecord[];
  decisionHistoryRecords: DecisionRecord[];
  decisionHistoryLoaded: boolean;
  decisionHistoryError: string;
  initialDecisionPanel?: boolean;
  accessToken: string;
  reviewer: string;
  fullTableOpen: boolean;
  onFullTableClose: () => void;
  onExport: () => void;
  onCompareRevisions: () => void;
  onOpenRevision: (decisionId?: string) => void;
  onOpenReport: (analysisId: string) => void;
  revisions: ReportRevisionSummary[];
  onDecisionRecorded: (record: DecisionRecord) => void;
};

const SUPPLIERS = ["DigiKey", "Mouser", "Newark"];
const VALIDATION_CHECKS = [
  ["manufacturer_datasheet_reviewed", "Manufacturer datasheet reviewed"],
  ["package_pinout_verified", "Package and pinout verified"],
  ["electrical_limits_verified", "Electrical limits verified"],
  ["thermal_environmental_limits_verified", "Thermal and environmental limits reviewed"],
  ["lifecycle_and_supply_reviewed", "Lifecycle and supply reviewed"],
  ["prototype_validation_completed", "Prototype validation completed"],
] as const;

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function list(value: unknown): Part[] {
  return Array.isArray(value) ? value.filter((row): row is Part => Boolean(row) && typeof row === "object" && !Array.isArray(row)) : [];
}

function partMpn(part: Part): string {
  return cleanUserText(part.MPN || part.mpn || part["Manufacturer Part Number"] || "");
}

function partManufacturer(part: Part): string {
  return cleanUserText(part["BOM Manufacturer"] || part.bom_manufacturer || part.Manufacturer || part.manufacturer || "");
}

function partRisk(part: Part): string {
  const level = cleanUserText(part["Risk Level"] || part.risk_level || part.risk_level_display || "");
  const score = part["Risk Score"] ?? part.risk_score;
  if (score !== null && score !== undefined && Number.isFinite(Number(score)) && level.toLowerCase().includes("verification")) return "Needs verification";
  return level || "Needs verification";
}

function riskTone(value: string): string {
  const lower = value.toLowerCase();
  if (lower.includes("high") || lower.includes("critical")) return "red";
  if (lower.includes("medium") || lower.includes("watch")) return "amber";
  if (lower.includes("low") || lower.includes("healthy") || lower.includes("active")) return "green";
  return "gray";
}

function riskRank(part: Part): number {
  const level = partRisk(part).toLowerCase();
  if (level.includes("high") || level.includes("critical")) return 4;
  if (level.includes("medium")) return 3;
  if (level.includes("verification") || level.includes("unknown") || level.includes("not assessed") || level.includes("not scored")) return 2;
  if (level.includes("low")) return 1;
  return 0;
}

function scoreLabel(part: Part): string | number | null {
  if (part.decision_risk) return (part.decision_risk as { level?: string }).level === "low" ? "Mitigated" : "EDR rated";
  return scoreOf(part);
}

function scoreOf(part: Part): number | null {
  const value = part["Risk Score"] ?? part.risk_score;
  const score = Number(value);
  return value !== null && value !== undefined && String(value).trim() !== "" && Number.isFinite(score) ? score : null;
}

function displayDate(value: unknown, withTime = true): string {
  if (!value) return "Not recorded";
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return "Not recorded";
  return new Intl.DateTimeFormat(undefined, withTime
    ? { dateStyle: "medium", timeStyle: "short" }
    : { dateStyle: "medium" }).format(date);
}

function numberValue(value: unknown): number | null {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? number : null;
}

function fmtNumber(value: unknown): string {
  const number = numberValue(value);
  return number === null ? "Not reported" : new Intl.NumberFormat().format(number);
}

function safeUrl(value: unknown): string {
  const url = String(value || "").trim();
  return /^https:\/\//i.test(url) ? url : "";
}

function partKey(part: Part): string {
  return partMpn(part).toLowerCase();
}

function fieldValue(part: Part, ...keys: string[]): unknown {
  for (const key of keys) if (part[key] !== undefined && part[key] !== null && String(part[key]).trim() !== "") return part[key];
  return null;
}

function evidenceRows(part: Part): Part[] {
  const stock = list(part["Stock Evidence"] || part.stock_evidence);
  const offers = list(part["Supplier Offers"] || part.supplier_offers);
  const merged = new Map<string, Part>();
  for (const row of [...stock, ...offers]) {
    const key = `${String(row.source || row.supplier || row.distributor || "").toLowerCase()}|${String(row.mpn || row.manufacturer_part_number || partMpn(part)).toLowerCase()}`;
    const prior = merged.get(key);
    if (!prior) merged.set(key, row);
    else merged.set(key, {
      ...prior,
      ...row,
      stock: row.stock ?? row.quantity_available ?? prior.stock ?? prior.quantity_available,
      unit_price: row.unit_price ?? row.price ?? prior.unit_price ?? prior.price,
      currency: row.currency ?? prior.currency,
      lead_time_weeks: row.lead_time_weeks ?? prior.lead_time_weeks,
      retrieved_at: row.retrieved_at ?? prior.retrieved_at,
      mpn: row.mpn ?? prior.mpn,
      source: row.source ?? prior.source,
    });
  }
  return Array.from(merged.values());
}

function providerName(row: Part): string {
  return cleanUserText(row.source || row.supplier || row.distributor || "Supplier");
}

function providerMatches(row: Part, supplier: string): boolean {
  return providerName(row).toLowerCase().includes(supplier.toLowerCase());
}

function verifiedEvidence(part: Part): boolean {
  const evidence = object(part.evidence);
  const cls = String(evidence.evidence_class || part.evidence_class || part.evidence_source || "");
  if (cls === "live-authorized-supplier" || cls === "authorized-supplier") return true;
  const fields = object(evidence.fields);
  return Object.values(fields).some((value) => {
    const field = object(value);
    return field.current === true && field.evidence_class === "live-authorized-supplier";
  });
}

function complianceState(part: Part, field: "RoHS" | "REACH" | "PFAS"): string {
  return cleanUserText(part[`${field} Status`] || part[`${field.toLowerCase()}_status`] || object(part.compliance_evidence)[field.toLowerCase()] || "Unknown");
}

function latestDecisionFor(decisions: DecisionRecord[], mpn: string): DecisionRecord | undefined {
  return decisions.find((decision) => decision.part_a.trim().toLowerCase() === mpn.trim().toLowerCase());
}

function decisionLabel(decision?: DecisionRecord): string {
  if (!decision) return "No decision recorded";
  if (engineerVerified(decision)) return "Engineer Verified";
  if (decision.decision === "approve_alternate") return "Alternate decision recorded";
  if (decision.decision === "accept_residual_risk") return "Risk acceptance recorded";
  if (decision.decision === "retain_current_part") return "Current part retained";
  return decision.decision_label || "Decision recorded";
}

function Card({ title, eyebrow, onClick, children, className = "" }: {
  title: string; eyebrow: string; onClick: () => void; children: ReactNode; className?: string;
}) {
  return (
    <article role="button" tabIndex={0} className={`cv-bento-card ${className}`} onClick={onClick} onKeyDown={(event) => { if (event.target !== event.currentTarget) return; if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onClick(); } }} aria-label={`Open ${title}`}>
      <span className="cv-bento-expand" aria-hidden="true">↗</span>
      <span className="cv-bento-eyebrow">{eyebrow}</span>
      <span className="cv-bento-title">{title}</span>
      <div className="cv-bento-card-content">{children}</div>
    </article>
  );
}

export function ReportBentoDashboard(props: Props) {
  const { report, onRequestFullReport, onLoadDecisionHistory, decisions, decisionHistoryRecords, decisionHistoryLoaded, decisionHistoryError, initialDecisionPanel, accessToken, reviewer, fullTableOpen, onFullTableClose, onExport, onCompareRevisions, onOpenRevision, onOpenReport, revisions, onDecisionRecorded } = props;
  const router = useRouter();
  const [drawer, setDrawer] = useState<DrawerKey | null>(null);
  const [activePart, setActivePart] = useState<Part | null>(null);
  const [incomingCandidate, setIncomingCandidate] = useState<{ source: string; mpn: string; manufacturer: string } | null>(null);
  const [carriedBackups, setCarriedBackups] = useState<DecisionRecord[]>([]);
  const [search, setSearch] = useState("");
  const [monitoringData, setMonitoringData] = useState<Record<string, unknown> | null>(null);
  const [monitoringLoading, setMonitoringLoading] = useState(false);
  const [monitoringError, setMonitoringError] = useState("");
  const [decisionKind, setDecisionKind] = useState("accept_residual_risk");
  const [selectedAlternate, setSelectedAlternate] = useState("");
  const [rationale, setRationale] = useState("");
  const [validationChecks, setValidationChecks] = useState<string[]>([]);
  const [residualRisk, setResidualRisk] = useState("medium");
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [decisionError, setDecisionError] = useState("");
  const [decisionSuccess, setDecisionSuccess] = useState("");
  const [savedDecision, setSavedDecision] = useState<DecisionRecord | null>(null);
  const [decisionPanelActions, setDecisionPanelActions] = useState<DecisionPanelActionState>(EMPTY_DECISION_PANEL_ACTIONS);
  const [detailLoadError, setDetailLoadError] = useState(false);
  const loadDetails = useCallback(async () => {
    setDetailLoadError(false);
    const full = await onRequestFullReport();
    if (!full) setDetailLoadError(true);
    return full;
  }, [onRequestFullReport]);

  const parts = useMemo(() => list(report.parts), [report.parts]);
  const summary = report.dashboard_preview ? report.bento_summary : undefined;
  useEffect(() => {
    if (fullTableOpen && report.dashboard_preview) void loadDetails();
  }, [fullTableOpen, report.dashboard_preview, loadDetails]);
  const riskCounts = useMemo(() => getReportRiskCounts(report), [report]);
  const reportId = String(report.analysis_id || report.id);
  useEffect(() => {
    let cancelled = false;
    setCarriedBackups([]);
    if (accessToken && reportId && (report.used_decision_ids?.length || report.applied_decision_ids?.length)) {
      listDecisionRecords(accessToken, reportId, true).then(({ records }) => {
        if (!cancelled) setCarriedBackups(records.filter(record => record.carried_avl_backup));
      }).catch(() => { /* The normal decision history remains available. */ });
    }
    return () => { cancelled = true; };
  }, [accessToken, reportId, report.used_decision_ids, report.applied_decision_ids]);
  useEffect(() => {
    if (drawer === "decisions") onLoadDecisionHistory();
  }, [drawer, onLoadDecisionHistory]);
  useEffect(() => {
    if (!initialDecisionPanel) return;
    let active = true;
    const open = async () => {
      if (!active) return;
      setDrawer("decisions");
      setActivePart(null);
      setSearch("");
      if (report.dashboard_preview) void loadDetails();
    };
    void open();
    return () => { active = false; };
  }, [initialDecisionPanel, reportId, report.dashboard_preview, loadDetails]);
  const flaggedParts = useMemo(() => (summary ? summary.top_risk_parts : parts)
    .filter((part) => riskRank(part) >= 2)
    .sort((a, b) => riskRank(b) - riskRank(a) || (scoreOf(b) ?? -1) - (scoreOf(a) ?? -1)), [parts, summary]);
  const riskParts = flaggedParts.slice(0, 4);
  const lifecycleCounts = useMemo(() => {
    if (summary) return summary.lifecycle;
    const result = { active: 0, nrnd: 0, obsolete: 0, unknown: 0 };
    for (const part of parts) {
      const value = String(part.Lifecycle || part.lifecycle || "").toLowerCase();
      if (!value || /unknown|unverified|not reported/.test(value)) result.unknown += 1;
      else if (/obsolete|eol|end.of.life|discontinued/.test(value)) result.obsolete += 1;
      else if (/nrnd|not recommended/.test(value)) result.nrnd += 1;
      else if (/active|production/.test(value)) result.active += 1;
      else result.unknown += 1;
    }
    return result;
  }, [parts, summary]);
  const complianceCounts = useMemo(() => {
    const topics = ["RoHS", "REACH", "PFAS"] as const;
    return topics.map((topic) => {
      if (summary?.compliance[topic]) {
        const counts = summary.compliance[topic];
        return { topic, pass: counts.pass_count, warning: counts.warning, unknown: counts.unknown };
      }
      let pass = 0; let warning = 0; let unknown = 0;
      for (const part of parts) {
        const value = complianceState(part, topic).toLowerCase();
        const valueWithoutNegativePass = value
          .replace(/\bunaffected\b|\bnot\s+affected\b|\bnot\s+detected\b|\bno\s+pfas\b/gi, "");
        if (/non.?compliant|not compliant|affected|detected|fail|restricted|nonconform/.test(valueWithoutNegativePass)) warning += 1;
        else if (/compliant|unaffected|not affected|not detected|no.{0,12}pfas|pass|complies|no restricted substances/.test(value)) pass += 1;
        else unknown += 1;
      }
      return { topic, pass, warning, unknown };
    });
  }, [parts, summary]);
  const estimatedCost = useMemo(() => {
    if (summary) return summary.cost;
    let total = 0;
    let priced = 0;
    const currencies = new Set<string>();
    for (const part of parts) {
      const price = numberValue(fieldValue(part, "Unit Price", "unit_price", "Best Price", "best_price"));
      const qty = numberValue(fieldValue(part, "Effective Quantity", "effective_quantity", "Quantity", "quantity"));
      const rawCurrency = String(fieldValue(part, "Unit Price Currency", "unit_price_currency", "Currency", "currency") || "USD").toUpperCase();
      const currency = /^[A-Z]{3}$/.test(rawCurrency) ? rawCurrency : "Mixed";
      if (price !== null && price > 0 && qty !== null && verifiedEvidence(part)) {
        total += price * qty;
        priced += 1;
        currencies.add(currency);
      }
    }
    return { total, priced, currency: currencies.size === 1 ? Array.from(currencies)[0] : currencies.size ? "Mixed" : "USD", complete: priced === parts.length && parts.length > 0 };
  }, [parts, summary]);
  const stockStats = useMemo(() => {
    if (summary) return summary.stock;
    const leadTimes = parts.map((part) => numberValue(fieldValue(part, "Lead Time Weeks", "lead_time_weeks"))).filter((value): value is number => value !== null);
    const zeroStock = parts.filter((part) => numberValue(fieldValue(part, "Total Market Stock", "Stock", "stock", "total_market_stock")) === 0).length;
    const singleSource = parts.filter((part) => {
      const rows = evidenceRows(part).filter((row) => numberValue(row.stock ?? row.quantity_available) !== null);
      return rows.length === 1;
    }).length;
    return { longest: leadTimes.length ? Math.max(...leadTimes) : null, zeroStock, singleSource };
  }, [parts, summary]);
  const totalParts = numberValue(report.total_parts) ?? parts.length;
  const scoreRaw = Number(report.health_score);
  const healthScore = report.health_score !== null && report.health_score !== undefined && String(report.health_score).trim() !== "" && Number.isFinite(scoreRaw) ? Math.max(0, Math.min(100, scoreRaw)) : null;
  const lifecycleRisk = lifecycleCounts.obsolete + lifecycleCounts.nrnd > 0 ? "Review" : lifecycleCounts.unknown > 0 ? "Unverified" : "Clear";
  const complianceRisk = complianceCounts.some((topic) => topic.warning > 0) ? "Review" : complianceCounts.some((topic) => topic.unknown > 0) ? "Unknown" : "Clear";
  const rowCount = summary?.row_count ?? parts.length;
  const liveRows = Math.min(rowCount, numberValue(report.evidence_summary?.live_count) ?? parts.filter(verifiedEvidence).length);
  const reportedMissing = (numberValue(report.evidence_summary?.missing_count) ?? 0) + (numberValue(report.evidence_summary?.unverified_count) ?? 0);
  const missingRows = Math.min(rowCount, Math.max(reportedMissing, rowCount - liveRows));
  const openDecisions = flaggedParts.filter((part) => {
    const decision = latestDecisionFor(decisions, partMpn(part));
    return !decision || decision.decision === "hold_for_review" || decision.decision === "defer_for_validation";
  }).length;
  const monitorMetrics = object(monitoringData?.metrics);
  const monitorPreferences = object(monitoringData?.preferences);
  const monitoringOptedIn = Boolean(monitorPreferences.supplier_checks);
  const monitorAlerts = numberValue(monitorMetrics.active_alerts) ?? 0;
  const monitorFreshness = object(monitoringData?.freshness);
  const monitorRefresh = object(monitoringData?.refresh);
  const alerts = list(monitoringData?.alerts);

  const nextUnresolvedPart = useCallback((currentPart: Part) => {
    const queue = flaggedParts.filter((part) => riskRank(part) >= 2);
    const currentIndex = queue.findIndex((part) => partKey(part) === partKey(currentPart));
    const ordered = [...queue.slice(currentIndex + 1), ...queue.slice(0, Math.max(0, currentIndex))];
    return ordered.find((part) => !latestDecisionFor(decisions, partMpn(part)));
  }, [decisions, flaggedParts]);

  function handleDecisionRecorded(record: DecisionRecord) {
    onDecisionRecorded(record);
  }

  const closeAll = useCallback(() => {
    setDrawer(null);
    setActivePart(null);
    setDecisionError("");
    setDecisionSuccess("");
    setSearch("");
  }, []);

  const openDrawer = useCallback((key: DrawerKey) => {
    setDrawer(key);
    setActivePart(null);
    setSearch("");
    if (report.dashboard_preview && !["summary", "monitoring", "revisions"].includes(key)) void loadDetails();
  }, [report.dashboard_preview, loadDetails]);

  const openPart = useCallback((part: Part) => {
    if (fullTableOpen) onFullTableClose();
    setIncomingCandidate(null);
    setActivePart(part);
    setDrawer(null);
    if (report.dashboard_preview) void loadDetails().then(full => {
      if (!full) return;
      const source = full.parts.find(row => partMpn(row).toLowerCase() === partMpn(part).toLowerCase());
      if (source) setActivePart(current => current && partMpn(current).toLowerCase() === partMpn(part).toLowerCase() ? source : current);
    });
  }, [fullTableOpen, onFullTableClose, report.dashboard_preview, loadDetails]);

  useEffect(() => {
    if (!parts.length) return;
    const url = new URL(window.location.href);
    const source = (url.searchParams.get("resolve_mpn") || "").trim();
    const candidate = (url.searchParams.get("candidate_mpn") || "").trim();
    if (!source) return;
    const match = parts.find(part => partMpn(part).toLowerCase() === source.toLowerCase());
    if (!match) return;
    openPart(match);
    if (candidate) setIncomingCandidate({ source, mpn: candidate, manufacturer: (url.searchParams.get("candidate_manufacturer") || "").trim() });
    for (const key of ["resolve_mpn", "candidate_mpn", "candidate_manufacturer"]) url.searchParams.delete(key);
    window.history.replaceState(window.history.state, "", url.toString());
  }, [parts, openPart]);

  const advanceToNextUnresolvedPart = () => {
    if (!activePart) return;
    const next = nextUnresolvedPart(activePart);
    if (next) openPart(next);
    else closeAll();
  };

  useEffect(() => {
    if (drawer !== "monitoring" || !accessToken) return;
    let active = true;
    setMonitoringLoading(true);
    setMonitoringError("");
    setMonitoringData(null);
    fetchMonitoring(accessToken, reportId)
      .then((data) => { if (active) setMonitoringData(data); })
      .catch((error) => { if (active) setMonitoringError(error instanceof Error ? error.message : "Monitoring could not load."); })
      .finally(() => { if (active) setMonitoringLoading(false); });
    return () => { active = false; };
  }, [accessToken, drawer, reportId]);

  useEffect(() => {
    const open = Boolean(drawer || activePart || fullTableOpen);
    if (!open) return;
    const priorOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (fullTableOpen) onFullTableClose();
      else closeAll();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = priorOverflow;
      document.removeEventListener("keydown", onKey);
    };
  }, [activePart, closeAll, drawer, fullTableOpen, onFullTableClose]);

  useEffect(() => {
    if (!activePart) return;
    const mpn = partMpn(activePart);
    const alternates = list(activePart["Alternate Candidates"] || activePart.alternate_candidates);
    const firstAlt = alternates.find((candidate) => partMpn(candidate) && partMpn(candidate).toLowerCase() !== mpn.toLowerCase());
    const altMpn = firstAlt ? partMpn(firstAlt) : "";
    setDecisionKind("accept_residual_risk");
    setSelectedAlternate(altMpn);
    setValidationChecks([]);
    setResidualRisk("medium");
    setDecisionError("");
    setDecisionSuccess("");
    setSavedDecision(null);
    setRationale(altMpn
      ? `Reviewing ${altMpn} as a possible alternate for ${mpn}. Confirm manufacturer identity, package, electrical limits, lifecycle, and current supplier evidence before using it in a new BOM revision.`
      : `Reviewing the recorded risk for ${mpn}. Confirm source evidence and document the engineering disposition. This decision will not modify or rescore the saved BOM revision.`);
  }, [activePart]);

  const filteredParts = useMemo(() => {
    const query = search.trim().toLowerCase();
    return query ? parts.filter((part) => `${partMpn(part)} ${partManufacturer(part)} ${partRisk(part)}`.toLowerCase().includes(query)) : parts;
  }, [parts, search]);

  async function saveEngineeringDecision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activePart || !accessToken) return;
    const mpn = partMpn(activePart);
    const candidates = list(activePart["Alternate Candidates"] || activePart.alternate_candidates);
    const selected = candidates.find((candidate) => partMpn(candidate).toLowerCase() === selectedAlternate.toLowerCase());
    const approve = decisionKind === "approve_alternate";
    if (approve && !selected) {
      setDecisionError("Choose a distinct candidate alternate before recording an approval decision.");
      return;
    }
    if (approve && !["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"].every((item) => validationChecks.includes(item))) {
      setDecisionError("Review the manufacturer datasheet, package and pinout, and electrical limits before recording an alternate approval.");
      return;
    }
    setDecisionBusy(true);
    setDecisionError("");
    try {
      const result = await recordDecision(accessToken, {
        analysis_id: reportId,
        part_a: mpn,
        part_b: approve && selected ? partMpn(selected) : mpn,
        manufacturer_a: partManufacturer(activePart),
        manufacturer_b: approve && selected ? partManufacturer(selected) : partManufacturer(activePart),
        decision: decisionKind,
        reviewer: reviewer || "Workspace reviewer",
        rationale: rationale.trim(),
        validation_checks: validationChecks,
        residual_risk: decisionKind === "accept_residual_risk" ? residualRisk : "unknown",
        verified_primary_evidence: false,
      });
      handleDecisionRecorded(result.record);
      setSavedDecision(result.record);
      setDecisionSuccess(`${result.record.decision_label} recorded on ${mpn}. The saved analysis remains unchanged.`);
    } catch (error) {
      setDecisionError(error instanceof Error ? error.message : "The engineering decision could not be saved.");
    } finally {
      setDecisionBusy(false);
    }
  }

  const riskLabel = cleanUserText(report.health_status || "Needs verification");
  const ringColor = healthScore === null ? "#b8c4d3" : healthScore >= 80 ? "#21966f" : healthScore >= 60 ? "#d28a18" : "#c94d52";
  const rowStatus = (text: string) => <span className={`cv-bento-badge ${riskTone(text)}`}>{text}</span>;
  const chronologicalRevisions = [...revisions].sort((a, b) => new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime());
  const latestRevision = chronologicalRevisions.at(-1);
  return (
    <>
      <section className="cv-bento-dashboard" aria-label="BOM executive dashboard">
        <Card title="BOM summary" eyebrow="OVERALL HEALTH" onClick={() => openDrawer("summary")} className="cv-bento-summary-card">
          <div className="cv-bento-health-row">
            <div className="cv-bento-gauge" style={{ background: `conic-gradient(${ringColor} ${healthScore ?? 0}%, #e5ebf3 0)` }}>
              <span>{healthScore === null ? "—" : healthScore}<small>{healthScore === null ? "No score" : "/ 100"}</small></span>
            </div>
            <div className="cv-bento-summary-copy">
              {rowStatus(healthScore === null ? "Needs verification" : riskLabel)}
              <strong>{estimatedCost.complete && estimatedCost.currency !== "Mixed" ? new Intl.NumberFormat(undefined, { style: "currency", currency: estimatedCost.currency }).format(estimatedCost.total) : "Cost not complete"}</strong>
              <small>{estimatedCost.priced}/{totalParts} rows with verified price evidence</small>
            </div>
          </div>
          <div className="cv-bento-meta-line"><span>Analyzed {displayDate(report.created_at)}</span><span>Lifecycle {lifecycleRisk}</span><span>Compliance {complianceRisk}</span></div>
        </Card>

        <Card title="Risk & evidence" eyebrow="BOM COMPOSITION" onClick={() => openDrawer("evidence")}>
          <div className="cv-bento-risk-bar" role="img" aria-label={`${riskCounts.high} high, ${riskCounts.medium} medium, ${riskCounts.low} low, ${riskCounts.unassessed} need verification`}>
            {([
              [riskCounts.high, "#c94d52"], [riskCounts.medium, "#d28a18"], [riskCounts.low, "#21966f"], [riskCounts.unassessed, "#92a0b1"],
            ] as Array<[number, string]>).map(([count, color], index) => <i key={index} style={{ width: `${totalParts ? Math.max(0, count / totalParts * 100) : 0}%`, background: color }} />)}
          </div>
          <div className="cv-bento-count-grid">
            <span><i className="red" />High <b>{riskCounts.high}</b></span><span><i className="amber" />Medium <b>{riskCounts.medium}</b></span>
            <span><i className="green" />Low <b>{riskCounts.low}</b></span><span><i className="gray" />Verify <b>{riskCounts.unassessed}</b></span>
          </div>
          <div className="cv-bento-evidence-line"><strong>{liveRows}</strong> live authorized evidence rows <span>·</span> <strong>{missingRows}</strong> missing or unverified</div>
        </Card>

        <Card title="Top risk parts" eyebrow="ACTION REQUIRED" onClick={() => openDrawer("risk")}>
          <div className="cv-bento-compact-table">
            {riskParts.length ? riskParts.map((part) => {
              const risk = partRisk(part);
              const reason = cleanUserText((Array.isArray(part.risk_reasons) ? part.risk_reasons[0] : "") || String(part["Risk Reasons"] || "").split(/[;,.]/)[0] || "Evidence review");
              const decision = latestDecisionFor(decisions, partMpn(part));
              return <span className="cv-bento-risk-row" key={partMpn(part)} onClick={(event) => { event.stopPropagation(); openPart(part); }} role="button" tabIndex={0} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); event.stopPropagation(); openPart(part); } }}>
                <strong>{partMpn(part) || "Unidentified part"}</strong><span className={`cv-bento-score ${riskTone(risk)}`}>{scoreLabel(part) ?? risk}</span><small>{reason.split(/\s+/).slice(0, 2).join(" ")}</small>
                {decision?.decision === "approve_alternate" ? <em className="cv-bento-approved-alt">Approved Alt: {cleanUserText(decision.part_b)}</em> : null}
              </span>;
            }) : <span className="cv-bento-empty">No flagged parts in this saved report.</span>}
          </div>
        </Card>

        <Card title="Lifecycle audit" eyebrow="LIFECYCLE & OBSOLESCENCE" onClick={() => openDrawer("lifecycle")}>
          <div className="cv-bento-lifecycle-row">
            <div className="cv-bento-donut" style={{ background: `conic-gradient(#26936f 0 ${lifecycleCounts.active / Math.max(1,totalParts)*100}%, #d28a18 ${lifecycleCounts.active / Math.max(1,totalParts)*100}% ${(lifecycleCounts.active+lifecycleCounts.nrnd)/Math.max(1,totalParts)*100}%, #c94d52 ${(lifecycleCounts.active+lifecycleCounts.nrnd)/Math.max(1,totalParts)*100}% ${(lifecycleCounts.active+lifecycleCounts.nrnd+lifecycleCounts.obsolete)/Math.max(1,totalParts)*100}%, #a8b3c1 0)` }}><span>{totalParts}<small>parts</small></span></div>
            <div className="cv-bento-legend"><span><i className="green" />Active <b>{lifecycleCounts.active}</b></span><span><i className="amber" />NRND <b>{lifecycleCounts.nrnd}</b></span><span><i className="red" />Obsolete / EOL <b>{lifecycleCounts.obsolete}</b></span><span><i className="gray" />Unverified <b>{lifecycleCounts.unknown}</b></span></div>
          </div>
        </Card>

        <Card title="Lead time & stock" eyebrow="SOURCING EXPOSURE" onClick={() => openDrawer("sourcing")}>
          <div className="cv-bento-kpi-row"><span><small>Longest lead time</small><strong>{stockStats.longest === null ? "—" : `${stockStats.longest} wks`}</strong></span><span><small>Zero stock</small><strong>{stockStats.zeroStock}</strong></span><span><small>Single source</small><strong>{stockStats.singleSource}</strong></span></div>
          <div className="cv-bento-mini-bars" aria-hidden="true">{summary ? summary.stock_bars.map((height, index) => <i key={index} style={{ height: `${height}%` }} />) : parts.slice(0, 10).map((part, index) => { const stock = numberValue(fieldValue(part, "Total Market Stock", "Stock", "stock")) ?? 0; const height = Math.max(5, Math.min(100, Math.log10(stock + 1) * 27)); return <i key={`${partMpn(part)}-${index}`} style={{ height: `${height}%` }} />; })}</div>
          <small className="cv-bento-disclaimer">Saved evidence snapshot · not a fresh supplier check</small>
        </Card>

        <Card title="Regulatory compliance" eyebrow="ROHS · REACH · PFAS" onClick={() => openDrawer("compliance")}>
          <div className="cv-bento-compliance-rows">{complianceCounts.map((row) => <span key={row.topic}><strong>{row.topic}</strong><em className="green">{row.pass} pass</em><em className="amber">{row.warning} warning</em><em className="gray">{row.unknown} unknown</em></span>)}</div>
          <small className="cv-bento-disclaimer">Declarations are supplier-reported evidence, not certification.</small>
        </Card>

        <Card title="Engineering decisions" eyebrow="GOVERNANCE" onClick={() => openDrawer("decisions")}>
          <div className="cv-bento-decision-kpis"><span><strong>{decisionHistoryLoaded ? openDecisions : "—"}</strong><small>Open review gates</small></span><span><strong>{decisionHistoryLoaded ? decisionHistoryRecords.length : "—"}</strong><small>Recorded for this BOM</small></span></div>
          <p className="cv-bento-snippet">{decisionHistoryRecords[0]?.rationale ? `“${cleanUserText(decisionHistoryRecords[0].rationale).slice(0, 100)}${decisionHistoryRecords[0].rationale.length > 100 ? "…" : ""}”` : "Decision history, sharing, approvers, and exports for this BOM."}</p>
          {!decisionHistoryLoaded ? <small className="cv-bento-disclaimer">Loading decision history…</small> : decisionHistoryError ? <small className="cv-bento-disclaimer">Decision history could not be loaded.</small> : null}
        </Card>

        <Card title="Monitoring & alerts" eyebrow="CONTINUOUS MONITORING" onClick={() => openDrawer("monitoring")}>
          <div className="cv-bento-monitor-status"><span className={`cv-bento-status-dot ${monitoringData && monitorAlerts ? "amber" : "green"}`} />{monitoringData ? `${monitoringOptedIn ? "Opted in" : "Paused"} · ${monitorAlerts} alert${monitorAlerts === 1 ? "" : "s"}` : "Monitoring status loads when opened"}</div>
          <div className="cv-bento-meta-line"><span>Baseline {displayDate(report.created_at, false)}</span><span>{monitoringData ? "Saved status" : "Select to review"}</span></div>
          <span className="cv-bento-card-link">Review monitor signals →</span>
        </Card>

        <Card title="Revisions & exports" eyebrow="REPORT ACTIONS" onClick={() => openDrawer("revisions")}>
          <div className="cv-bento-revision-summary"><span className="cv-bento-revision-badge">Revision {cleanUserText(report.revision || "—")}{latestRevision?.id === reportId ? " · Latest" : ""}</span><span>Saved BOM snapshot</span></div>
          <div className="cv-bento-revision-list" aria-label="Available BOM revisions">
            {chronologicalRevisions.slice().reverse().slice(0, 3).map((revision) => <button type="button" key={revision.id} className={revision.id === reportId ? "active" : ""} onClick={(event) => { event.stopPropagation(); onOpenReport(revision.id); }}>Rev {cleanUserText(revision.revision || "—")}{revision.id === latestRevision?.id ? " · Latest" : ""}</button>)}
            {!chronologicalRevisions.length ? <span>Loading revision history…</span> : null}
          </div>
          <div className="cv-bento-card-actions" onClick={(event) => event.stopPropagation()}>
            <button type="button" className="cv-button secondary" onClick={onCompareRevisions} disabled={chronologicalRevisions.length < 2}>Compare revisions</button>
            <button type="button" className="cv-button primary" onClick={onExport}>Export report</button>
          </div>
        </Card>
      </section>

      {drawer ? (
        <div className={`cv-bento-overlay${drawer === "decisions" ? " cv-bento-decision-overlay" : ""}`} onMouseDown={(event) => { if (event.target === event.currentTarget) closeAll(); }}>
          <aside className={`cv-bento-drawer${drawer === "decisions" ? " cv-bento-decisions-modal" : ""}`} role="dialog" aria-modal="true" aria-label={`${drawerTitle(drawer)} details`}>
            <header className="cv-bento-drawer-head">
              <div><span className="cv-bento-eyebrow">{cleanUserText(report.project_name || report.bom_name || report.filename || "Saved BOM report")}</span><h2>{drawerTitle(drawer)}</h2><p>Rev {cleanUserText(report.revision || "—")} · {totalParts} components · analyzed {displayDate(report.created_at)}</p></div>
              <button type="button" className="cv-bento-close" aria-label="Close details" onClick={closeAll}>×</button>
            </header>
            {drawer !== "decisions" ? <div className="cv-bento-drawer-toolbar"><label><span>Filter components</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search MPN, manufacturer, status" /></label><button type="button" className="cv-button secondary" onClick={() => { setDrawer(null); setActivePart(null); }}>Close</button></div> : null}
            <div className="cv-bento-drawer-body">
              {report.dashboard_preview && !["summary", "monitoring", "revisions"].includes(drawer) ? (
                <div role="status">{detailLoadError ? <><p>Component details could not load.</p><button type="button" className="cv-button secondary" onClick={() => void loadDetails()}>Retry</button></> : "Loading saved component details…"}</div>
              ) : <>
              {drawer === "summary" ? <SummaryDetail report={report} parts={parts} riskCounts={riskCounts} cost={estimatedCost} lifecycleRisk={lifecycleRisk} complianceRisk={complianceRisk} /> : null}
              {drawer === "evidence" ? <EvidenceDetail parts={filteredParts} openPart={openPart} /> : null}
              {drawer === "risk" ? <RiskDetail parts={filteredParts.filter((part) => riskRank(part) >= 2)} onOpenPart={openPart} decisions={decisions} /> : null}
              {drawer === "lifecycle" ? <LifecycleDetail parts={filteredParts} onOpenPart={openPart} /> : null}
              {drawer === "sourcing" ? <SourcingDetail parts={filteredParts} onOpenPart={openPart} /> : null}
              {drawer === "compliance" ? <ComplianceDetail parts={filteredParts} onOpenPart={openPart} /> : null}
              {drawer === "decisions" ? <DecisionsDetail reportId={reportId} bomId={String(report.bom_id || "")} parts={parts} decisions={decisions} records={decisionHistoryRecords} carriedBackups={carriedBackups} loaded={decisionHistoryLoaded} error={decisionHistoryError} accessToken={accessToken} actionState={decisionPanelActions} setActionState={setDecisionPanelActions} onOpenPart={openPart} onOpenRevision={(id) => { closeAll(); onOpenRevision(id); }} /> : null}
              {drawer === "monitoring" ? <MonitoringDetail loading={monitoringLoading} error={monitoringError} metrics={monitorMetrics} alerts={alerts} freshness={monitorFreshness} refresh={monitorRefresh} openMonitoring={() => router.push(`/monitoring?analysis_id=${encodeURIComponent(reportId)}`)} /> : null}
              {drawer === "revisions" ? <RevisionDetail report={report} revisions={chronologicalRevisions} latestRevisionId={latestRevision?.id || ""} onOpenReport={(id) => { closeAll(); onOpenReport(id); }} onCompare={() => { closeAll(); onCompareRevisions(); }} onExport={() => { closeAll(); onExport(); }} onOpenRevision={(id) => { closeAll(); onOpenRevision(id); }} /> : null}
              </>}
            </div>
          </aside>
        </div>
      ) : null}

      {activePart ? (
        <div className="cv-bento-overlay cv-bento-risk-overlay" onMouseDown={(event) => { if (event.target === event.currentTarget && !decisionBusy) closeAll(); }}>
          <section className="cv-bento-risk-modal" role="dialog" aria-modal="true" aria-label={`Risk review for ${partMpn(activePart)}`}>
            <header className="cv-bento-risk-head">
              <div><span className="cv-bento-eyebrow">COMPONENT RISK & RESOLUTION</span><h2>{partMpn(activePart)}</h2><p>{partManufacturer(activePart) || "Manufacturer not reported"} · Ref {cleanUserText(activePart["Reference Designators"] || activePart["Reference Designator"] || activePart.reference_designators || "—")} · Qty {fmtNumber(fieldValue(activePart, "Effective Quantity", "effective_quantity", "Quantity", "quantity"))}</p></div>
              <div className="cv-bento-risk-head-actions">{latestDecisionFor(decisions, partMpn(activePart))?.decision === "approve_alternate" ? <span className="cv-bento-approved-pill" title={`Approved alternate ${latestDecisionFor(decisions, partMpn(activePart))?.part_b}`}>Mitigated · Approved Alt</span> : <span className={`cv-bento-score large ${riskTone(partRisk(activePart))}`}>{scoreLabel(activePart) ?? partRisk(activePart)}</span>}<button type="button" className="cv-button secondary" onClick={() => moveRiskPart(flaggedParts, activePart, -1, openPart)} aria-label="Previous risk part">← Prev</button><button type="button" className="cv-button secondary" onClick={() => moveRiskPart(flaggedParts, activePart, 1, openPart)} aria-label="Next risk part">Next →</button><button type="button" className="cv-bento-close" aria-label="Close risk review" onClick={closeAll}>×</button></div>
            </header>
            {report.dashboard_preview ? (
              <div className="cv-bento-drawer-body" role="status">{detailLoadError ? <><p>Component details could not load.</p><button type="button" className="cv-button secondary" onClick={() => { if (activePart) openPart(activePart); }}>Retry</button></> : "Loading saved component evidence…"}</div>
            ) : <div className="cv-bento-risk-split">
              <section className="cv-bento-risk-left">
                <h3>Why it’s flagged</h3>
                <ul className="cv-bento-reasons">{riskReasons(activePart).map((reason, index) => <li key={`${index}-${reason}`}>{reason}</li>)}</ul>
                <h3>Authorized distributor evidence</h3>
                <SupplierComparison part={activePart} />
                <p className="cv-bento-disclaimer">Evidence shown is from this saved analysis snapshot. It may be stale; confirm supplier pages before purchase or release.</p>
              </section>
              <section className="cv-bento-risk-right">
                <h3>Resolution & decision record</h3>
                <ComponentQualificationWorkflow
                  part={activePart}
                  analysisId={reportId}
                  bomId={String(report.bom_id || reportId)}
                  initialCandidate={incomingCandidate && incomingCandidate.source.toLowerCase() === partMpn(activePart).toLowerCase() ? incomingCandidate : null}
                  accessToken={accessToken}
                  reviewer={reviewer}
                  onDecisionRecorded={handleDecisionRecorded}
                  onOpenRevision={(decisionId) => { closeAll(); onOpenRevision(decisionId); }}
                  onNextUnresolvedPart={advanceToNextUnresolvedPart}
                  hasNextUnresolvedPart={Boolean(nextUnresolvedPart(activePart))}
                  onClose={closeAll}
                />
                <details className="cv-qualification-other-disposition"><summary>Record a non-alternate disposition</summary>
                <form onSubmit={saveEngineeringDecision}>
                  
                  <label className="cv-field"><span>Decision type</span><select value={decisionKind} onChange={(event) => { setDecisionKind(event.target.value); if (event.target.value !== "approve_alternate") setRationale(`Decision for ${partMpn(activePart)}: document the evidence reviewed, residual risk, and follow-up required. The saved analysis remains unchanged.`); }}><option value="accept_residual_risk">Accept risk / last-time buy</option><option value="hold_for_review">Hold release for redesign / review</option><option value="retain_current_part">Override / retain current part</option></select></label>
                  {decisionKind === "approve_alternate" ? <div className="cv-bento-checks"><strong>Required qualification checks</strong>{VALIDATION_CHECKS.slice(0, 3).map(([value, label]) => <label key={value}><input type="checkbox" checked={validationChecks.includes(value)} onChange={(event) => setValidationChecks((current) => event.target.checked ? [...current, value] : current.filter((item) => item !== value))} />{label}</label>)}</div> : null}
                  {decisionKind === "accept_residual_risk" ? <label className="cv-field"><span>Residual risk accepted</span><select value={residualRisk} onChange={(event) => setResidualRisk(event.target.value)}><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option></select></label> : null}
                  <label className="cv-field"><span>Rationale</span><textarea value={rationale} maxLength={3000} required onChange={(event) => setRationale(event.target.value)} /></label>
                  {decisionError ? <div className="cv-error" role="alert">{decisionError}</div> : null}
                  {decisionSuccess ? <div className="cv-evidence-context" role="status">{decisionSuccess}<br /><button type="button" className="cv-link-button" onClick={() => { closeAll(); onOpenRevision(savedDecision?.id); }}>Create a new revision from this decision</button></div> : null}
                  <div className="cv-bento-decision-note">This form records a risk disposition only. Use the qualification workflow above to compare and document an alternate.</div>
                  <div className="cv-bento-form-actions"><button type="button" className="cv-button secondary" onClick={closeAll} disabled={decisionBusy}>Close</button><button type="submit" className="cv-button primary" disabled={decisionBusy || !rationale.trim()}>{decisionBusy ? "Saving disposition…" : "Save disposition"}</button></div>
                </form>
                </details>
              </section>
            </div>}
          </section>
        </div>
      ) : null}

      {fullTableOpen ? (
        <div className="cv-bento-overlay cv-bento-full-overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) onFullTableClose(); }}>
          <section className="cv-bento-full-table" role="dialog" aria-modal="true" aria-label="Full BOM table">
            <header className="cv-bento-drawer-head"><div><span className="cv-bento-eyebrow">FULL COMPONENT DATA</span><h2>{cleanUserText(report.bom_name || report.filename || "BOM report")}</h2><p>Rev {cleanUserText(report.revision || "—")} · {totalParts} components · saved analysis snapshot</p></div><button type="button" className="cv-bento-close" aria-label="Close full BOM table" onClick={onFullTableClose}>×</button></header>
            <div className="cv-bento-drawer-toolbar"><label><span>Search BOM</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search MPN, manufacturer, status" /></label></div>
            {report.dashboard_preview ? <div role="status">{detailLoadError ? <><p>Component details could not load.</p><button type="button" className="cv-button secondary" onClick={() => void loadDetails()}>Retry</button></> : "Loading saved component details…"}</div> : <VirtualPartTable parts={filteredParts} onOpenPart={openPart} decisions={decisions} />}
          </section>
        </div>
      ) : null}
    </>
  );
}

function drawerTitle(key: DrawerKey): string {
  const titles: Record<DrawerKey, string> = {
    summary: "BOM executive summary", evidence: "Evidence & provenance", risk: "Top risk parts", lifecycle: "Lifecycle audit", sourcing: "Sourcing & inventory", compliance: "Compliance & certificates", decisions: "Engineering decisions", monitoring: "Monitoring & alerts", revisions: "Revisions & exports",
  };
  return titles[key];
}

function moveRiskPart(parts: Part[], current: Part, direction: number, onSelect: (part: Part) => void) {
  if (!parts.length) return;
  const index = parts.findIndex((part) => partKey(part) === partKey(current));
  const nextIndex = Math.max(0, Math.min(parts.length - 1, index + direction));
  if (nextIndex !== index) onSelect(parts[nextIndex]);
}

function riskReasons(part: Part): string[] {
  const reasons = Array.isArray(part.risk_reasons) ? part.risk_reasons.map((value) => cleanUserText(value)).filter(Boolean) : [];
  if (reasons.length) return reasons;
  const raw = cleanUserText(part["Risk Reasons"] || "");
  return raw ? raw.split(/;\s*/).filter(Boolean) : ["The saved analysis did not include a specific risk explanation."];
}

function SummaryDetail({ report, parts, riskCounts, cost, lifecycleRisk, complianceRisk }: { report: Report; parts: Part[]; riskCounts: ReturnType<typeof getReportRiskCounts>; cost: { total: number; priced: number; currency: string; complete: boolean }; lifecycleRisk: string; complianceRisk: string }) {
  const score = Number(report.health_score);
  const count = report.bento_summary?.row_count ?? parts.length;
  const scoreExists = report.health_score !== null && report.health_score !== undefined && Number.isFinite(score);
  return <div className="cv-bento-detail-grid">
    <div className="cv-bento-stat-tile"><span>Overall health</span><strong>{scoreExists ? `${score}/100` : "Not scored"}</strong><small>{cleanUserText(report.health_status || "Needs verification")}</small></div>
    <div className="cv-bento-stat-tile"><span>Components</span><strong>{count}</strong><small>{riskCounts.unassessed} need verification</small></div>
    <div className="cv-bento-stat-tile"><span>Estimated BOM value</span><strong>{cost.complete && cost.currency !== "Mixed" ? new Intl.NumberFormat(undefined, { style: "currency", currency: cost.currency }).format(cost.total) : "Incomplete"}</strong><small>{cost.priced} of {count} rows have verified price evidence</small></div>
    <div className="cv-bento-stat-tile"><span>Lifecycle risk</span><strong>{lifecycleRisk}</strong><small>{riskCounts.high} high · {riskCounts.medium} medium · {riskCounts.low} low risk</small></div>
    <div className="cv-bento-stat-tile"><span>Compliance evidence</span><strong>{complianceRisk}</strong><small>Supplier declarations require source review</small></div>
    <div className="cv-bento-stat-tile"><span>Revision</span><strong>{cleanUserText(report.revision || "—")}</strong><small>Created {displayDate(report.created_at)}</small></div>
    {riskCounts.unassessed ? <div className="cv-bento-callout warning"><strong>Score limitation</strong><p>{riskCounts.unassessed} component(s) lack enough verified evidence for a risk score. The report does not treat missing data as low risk.</p></div> : null}
  </div>;
}

function EvidenceDetail({ parts, openPart }: { parts: Part[]; openPart: (part: Part) => void }) {
  return <div className="cv-bento-table-wrap"><table className="cv-bento-table"><thead><tr><th>Component</th><th>Identity</th><th>Coverage</th><th>Supplier evidence</th><th>Captured</th></tr></thead><tbody>{parts.map((part, index) => {
    const evidence = object(part.evidence);
    const rows = evidenceRows(part);
    const exactStatus = cleanUserText(part["Manufacturer Identity Status"] || part.identity_status || (verifiedEvidence(part) ? "Matched" : "Unverified"));
    const times = rows.map((row) => row.retrieved_at).filter(Boolean);
    return <tr key={`${partMpn(part)}-${index}`}><td><button type="button" className="cv-bento-link" onClick={() => openPart(part)}>{partMpn(part) || "Unknown MPN"}</button><small>{partManufacturer(part) || "Manufacturer not reported"}</small></td><td>{exactStatus}</td><td>{cleanUserText(part["Supplier Sources Checked"] || part.supplier_sources_checked || part["Supplier Coverage"] || part.supplier_coverage || "Not reported")}</td><td>{rows.length ? rows.map(providerName).join(", ") : evidenceSourceLabel(String(evidence.evidence_class || part.evidence_class || "missing"))}</td><td>{times.length ? displayDate(times.sort().at(-1)) : displayDate(part["Sourcing Updated At"] || part.retrieved_at)}</td></tr>;
  })}</tbody></table></div>;
}

function RiskDetail({ parts, onOpenPart, decisions }: { parts: Part[]; onOpenPart: (part: Part) => void; decisions: DecisionRecord[] }) {
  return <PartTable parts={parts} onOpenPart={onOpenPart} decisions={decisions} />;
}

type PartTableProps = { parts: Part[]; onOpenPart: (part: Part) => void; decisions: DecisionRecord[] };

function PartTableRow({ part, index, onOpenPart, decisions, measure }: {
  part: Part; index: number; onOpenPart: PartTableProps["onOpenPart"];
  decisions: DecisionRecord[]; measure?: (element: HTMLTableRowElement | null) => void;
}) {
  const risk = partRisk(part); const mpn = partMpn(part); const decision = latestDecisionFor(decisions, mpn);
  return <tr ref={measure} data-index={index}><td><button type="button" className="cv-bento-link" onClick={() => onOpenPart(part)}>{mpn || "Unknown MPN"}</button></td><td>{partManufacturer(part) || "—"}</td><td><span className={`cv-bento-badge ${riskTone(risk)}`}>{risk}</span></td><td>{scoreLabel(part) ?? "—"}</td><td>{cleanUserText(part.Lifecycle || part.lifecycle || "Unknown")}</td><td>{decisionLabel(decision)}{decision?.decision === "approve_alternate" ? <small className="cv-bento-approved-alt-inline">Approved Alt: {cleanUserText(decision.part_b)}{getDecisionCandidates(decision).length > 1 ? ` (+${getDecisionCandidates(decision).length - 1} more)` : ""}</small> : null}</td></tr>;
}

function PartTable({ parts, onOpenPart, decisions }: PartTableProps) {
  return <div className="cv-bento-table-wrap"><table className="cv-bento-table"><thead><tr><th>MPN</th><th>Manufacturer</th><th>Risk</th><th>Score</th><th>Lifecycle</th><th>Decision</th></tr></thead><tbody>
    {parts.map((part, index) => <PartTableRow key={`${partMpn(part)}-${index}`} part={part} index={index} onOpenPart={onOpenPart} decisions={decisions} />)}
    </tbody></table>{parts.length === 0 ? <p className="cv-bento-empty">No matching parts.</p> : null}</div>;
}

function VirtualPartTable({ parts, onOpenPart, decisions }: PartTableProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtual = useVirtualizer({
    count: parts.length, getScrollElement: () => scrollRef.current,
    estimateSize: () => 48, overscan: 8,
  });
  const rows = virtual.getVirtualItems();
  const top = rows.length ? rows[0].start : 0;
  const bottom = rows.length ? virtual.getTotalSize() - rows[rows.length - 1].end : 0;
  return <div className="cv-bento-full-table-scroll" ref={scrollRef}><div className="cv-bento-table-wrap">
    <table className="cv-bento-table"><thead><tr><th>MPN</th><th>Manufacturer</th><th>Risk</th><th>Score</th><th>Lifecycle</th><th>Decision</th></tr></thead>
      <tbody>
        {top > 0 ? <tr aria-hidden="true"><td colSpan={6} style={{ height: top, padding: 0, border: 0 }} /></tr> : null}
        {rows.map(row => <PartTableRow key={row.key} part={parts[row.index]} index={row.index} onOpenPart={onOpenPart} decisions={decisions} measure={virtual.measureElement} />)}
        {bottom > 0 ? <tr aria-hidden="true"><td colSpan={6} style={{ height: bottom, padding: 0, border: 0 }} /></tr> : null}
      </tbody>
    </table>{parts.length === 0 ? <p className="cv-bento-empty">No matching parts.</p> : null}
  </div></div>;
}

function LifecycleDetail({ parts, onOpenPart }: { parts: Part[]; onOpenPart: (part: Part) => void }) {
  const sorted = [...parts].sort((a,b) => {
    const lifecycle = (part: Part) => { const value = String(part.Lifecycle || part.lifecycle || "").toLowerCase(); return /obsolete|eol|discontinued/.test(value) ? 0 : /nrnd/.test(value) ? 1 : /unknown|not reported/.test(value) ? 2 : 3; };
    return lifecycle(a) - lifecycle(b);
  });
  return <div className="cv-bento-table-wrap"><table className="cv-bento-table"><thead><tr><th>MPN</th><th>Lifecycle</th><th>Evidence</th><th>PCN / dates</th><th>Datasheet</th></tr></thead><tbody>{sorted.map((part,index) => {
    const datasheet = safeUrl(part["Datasheet URL"] || part.datasheet_url);
    const lifecycleEvidence = list(part["Lifecycle Evidence"] || part.lifecycle_evidence);
    return <tr key={`${partMpn(part)}-${index}`}><td><button type="button" className="cv-bento-link" onClick={() => onOpenPart(part)}>{partMpn(part)}</button></td><td>{cleanUserText(part.Lifecycle || part.lifecycle || "Unknown")}</td><td>{lifecycleEvidence.length ? lifecycleEvidence.map((item) => cleanUserText(item.source || "Supplier source")).join(", ") : "Not verified"}</td><td>{[part.PCN || part.pcn_number, part["Last Time Buy Date"] || part.last_time_buy_date, part["End of Life Date"] || part.end_of_life_date].filter(Boolean).map(String).join(" · ") || "No notice recorded"}</td><td>{datasheet ? <a href={datasheet} target="_blank" rel="noreferrer">Open datasheet ↗</a> : "Not available"}</td></tr>;
  })}</tbody></table></div>;
}

function SourcingDetail({ parts, onOpenPart }: { parts: Part[]; onOpenPart: (part: Part) => void }) {
  return <div className="cv-bento-table-wrap"><table className="cv-bento-table"><thead><tr><th>MPN</th><th>Supplier</th><th>Stock</th><th>Price @ break</th><th>Lead time</th><th>Retrieved</th><th>Links</th></tr></thead><tbody>{parts.flatMap((part, index) => {
    const evidence = evidenceRows(part);
    const rows = evidence.length ? evidence : [{}];
    return rows.map((row, rowIndex) => {
      const product = safeUrl(row.product_url || row.product_detail_url || part["Product URL"] || part.product_url);
      const price = row.unit_price || row.price || row["Unit Price"];
      const breakQuantity = row.break_quantity || row.price_break_quantity || row.minimum_quantity || row.quantity_break;
      return <tr key={`${partMpn(part)}-${index}-${rowIndex}`}><td><button type="button" className="cv-bento-link" onClick={() => onOpenPart(part)}>{partMpn(part)}</button></td><td>{evidence.length ? providerName(row) : "No supplier offer"}</td><td>{fmtNumber(row.stock ?? row.quantity_available ?? row["Stock"] ?? (evidence.length ? null : part.Stock))}</td><td>{price ? <>{String(row.currency || row["Unit Price Currency"] || part["Unit Price Currency"] || "USD")} ${String(price)}{breakQuantity ? <small>at {fmtNumber(breakQuantity)} units</small> : null}</> : "Not reported"}</td><td>{row.lead_time_weeks || row["Lead Time Weeks"] || part["Lead Time Weeks"] ? `${String(row.lead_time_weeks || row["Lead Time Weeks"] || part["Lead Time Weeks"])} wks` : "Not reported"}</td><td>{displayDate(row.retrieved_at || row.timestamp || part["Stock Retrieved At"])}</td><td>{product ? <a href={product} target="_blank" rel="noreferrer">Supplier page ↗</a> : "—"}</td></tr>;
    });
  })}</tbody></table></div>;
}

function ComplianceDetail({ parts, onOpenPart }: { parts: Part[]; onOpenPart: (part: Part) => void }) {
  const topics = ["RoHS", "REACH", "PFAS", "Conflict Minerals"] as const;
  return <div className="cv-bento-table-wrap"><table className="cv-bento-table"><thead><tr><th>MPN</th>{topics.map((topic) => <th key={topic}>{topic}</th>)}<th>Certificate sources</th></tr></thead><tbody>{parts.map((part,index) => <tr key={`${partMpn(part)}-${index}`}><td><button type="button" className="cv-bento-link" onClick={() => onOpenPart(part)}>{partMpn(part)}</button></td>{topics.map((topic) => {
    const field = topic === "Conflict Minerals" ? "Conflict Minerals Status" : `${topic} Status`;
    const snake = topic.toLowerCase().replaceAll(" ", "_") + "_status";
    return <td key={topic}>{cleanUserText(part[field] || part[snake] || "Unknown")}</td>;
  })}<td>{topics.map((topic) => {
    const field = topic === "Conflict Minerals" ? "Conflict Minerals Source URL" : `${topic} Source URL`;
    const snake = topic.toLowerCase().replaceAll(" ", "_") + "_source_url";
    const url = safeUrl(part[field] || part[snake]);
    return url ? <a key={topic} href={url} target="_blank" rel="noreferrer">{topic} ↗ </a> : null;
  })}</td></tr>)}</tbody></table></div>;
}

function DecisionsDetail({ reportId, bomId, parts, decisions, records, carriedBackups, loaded, error, accessToken, actionState, setActionState, onOpenPart, onOpenRevision }: { reportId: string; bomId: string; parts: Part[]; decisions: DecisionRecord[]; records: DecisionRecord[]; carriedBackups: DecisionRecord[]; loaded: boolean; error: string; accessToken: string; actionState: DecisionPanelActionState; setActionState: (update: (current: DecisionPanelActionState) => DecisionPanelActionState) => void; onOpenPart: (part: Part) => void; onOpenRevision: (id?: string) => void }) {
  const { shareBusy, shareLinks, shareCopied, shareError, approverEmails, approverBusy, approverNotice, exportError, exportingTemplate } = actionState;
  const [search, setSearch] = useState("");
  const [viewRecord, setViewRecord] = useState<DecisionRecord | null>(null);
  const openGates = parts.filter((part) => riskRank(part) >= 2).filter((part) => {
    const decision = latestDecisionFor(decisions, partMpn(part));
    return !decision || decision.decision === "hold_for_review" || decision.decision === "defer_for_validation";
  }).length;
  const priorityCounts = {
    high: parts.filter((part) => riskRank(part) >= 4).length,
    medium: parts.filter((part) => riskRank(part) === 3).length,
    low: parts.filter((part) => riskRank(part) === 1).length,
  };
  const nextPartToReview = [...parts]
    .filter((part) => riskRank(part) >= 2)
    .sort((a, b) => riskRank(b) - riskRank(a) || (scoreOf(b) ?? -1) - (scoreOf(a) ?? -1))
    .find((part) => {
      const decision = latestDecisionFor(decisions, partMpn(part));
      return !decision || decision.decision === "hold_for_review" || decision.decision === "defer_for_validation";
    });
  const query = search.trim().toLowerCase();
  const visibleRecords = [...records].filter((record) => !query || `${record.part_a} ${record.part_b} ${record.reviewer} ${record.rationale} ${record.revision || ""}`.toLowerCase().includes(query));

  async function createShareLink(record: DecisionRecord) {
    const id = String(record.id || record.decision_id || "");
    if (!id || !accessToken) return;
    setActionState((current) => ({ ...current, shareBusy: id, shareCopied: "", shareError: "" }));
    try {
      const result = await createDecisionRecordShare(accessToken, id);
      setActionState((current) => ({ ...current, shareLinks: { ...current.shareLinks, [id]: `${window.location.origin}/decision-share/${encodeURIComponent(result.token)}` } }));
    } catch (err) {
      setActionState((current) => ({ ...current, shareError: err instanceof Error ? err.message : "Could not create a read-only link." }));
    } finally {
      setActionState((current) => ({ ...current, shareBusy: "" }));
    }
  }

  async function copyShareLink(id: string) {
    const link = shareLinks[id];
    if (!link) return;
    try {
      if (!navigator.clipboard?.writeText) throw new Error("Clipboard access is unavailable.");
      await navigator.clipboard.writeText(link);
      setActionState((current) => ({ ...current, shareCopied: id, shareError: "" }));
    } catch {
      setActionState((current) => ({ ...current, shareError: "Copy was unavailable. Select the read-only link and copy it manually." }));
    }
  }

  async function sendApproverInvite(record: DecisionRecord) {
    const id = String(record.id || record.decision_id || "");
    const email = String(approverEmails[id] || "").trim();
    if (!id || !email || !accessToken || approverBusy) return;
    setActionState((current) => ({ ...current, approverBusy: id, approverNotice: "", shareError: "" }));
    try {
      await inviteDecisionApprover(accessToken, id, email);
      setActionState((current) => ({ ...current, approverEmails: { ...current.approverEmails, [id]: "" }, approverNotice: `Approval invitation sent to ${email}. It grants access to this decision only and expires in seven days.` }));
    } catch (err) {
      setActionState((current) => ({ ...current, shareError: err instanceof Error ? err.message : "Could not send the approval invitation." }));
    } finally {
      setActionState((current) => ({ ...current, approverBusy: "" }));
    }
  }

  async function exportDecisionDraft(template: DecisionRecordExportTemplate) {
    if (!accessToken || exportingTemplate) return;
    setActionState((current) => ({ ...current, exportingTemplate: template, exportError: "" }));
    try {
      await downloadDecisionRecordExport(accessToken, template, bomId ? undefined : reportId, bomId || undefined);
    } catch (err) {
      setActionState((current) => ({ ...current, exportError: err instanceof Error ? err.message : "Could not export this BOM's decision records." }));
    } finally {
      setActionState((current) => ({ ...current, exportingTemplate: "" }));
    }
  }

  if (!loaded) return <div className="cv-bento-empty-panel" role="status"><strong>Loading this BOM’s decision history…</strong></div>;

  return <div className="cv-bento-decision-detail">
    {carriedBackups.length ? <section className="cv-bento-decision-record">
      <h3>Approved AVL Backups</h3>
      <p className="cv-small-note">Linked to the source engineering approval. Supplier stock is checked separately.</p>
      {carriedBackups.map(record => <p key={record.id}>
        <strong>{record.part_a}</strong> → {getDecisionCandidates(record).map(c => c.mpn).join(" · ")}
        <span className="cv-small-note"> · Source EDR {record.source_decision_id}</span>
      </p>)}
    </section> : null}
    <div className="cv-bento-decision-summary">
          <div><span>Open review gates · Revision {cleanUserText(records.find((record) => record.analysis_id === reportId)?.revision || "current")}</span><strong>{openGates}</strong></div>
      <div><span>High priority</span><strong>{priorityCounts.high}</strong></div>
      <div><span>Medium priority</span><strong>{priorityCounts.medium}</strong></div>
      <div><span>Low priority</span><strong>{priorityCounts.low}</strong></div>
      <div><span>Recorded decisions · all BOM revisions</span><strong>{records.length}</strong></div>
    </div>
    <div className="cv-bento-decision-tools">
      <div className="cv-bento-decision-tools-actions">
        <button type="button" className="cv-button primary" disabled={!nextPartToReview} onClick={() => { if (nextPartToReview) onOpenPart(nextPartToReview); }}>{nextPartToReview ? "Review next flagged part" : "No unresolved flagged parts"}</button>
        <button type="button" className="cv-button secondary" disabled={!records.length || Boolean(exportingTemplate)} onClick={() => void exportDecisionDraft("medical-device")}>{exportingTemplate === "medical-device" ? "Preparing…" : "Medical device draft CSV"}</button>
        <button type="button" className="cv-button secondary" disabled={!records.length || Boolean(exportingTemplate)} onClick={() => void exportDecisionDraft("aerospace")}>{exportingTemplate === "aerospace" ? "Preparing…" : "Aerospace draft CSV"}</button>
      </div>
      <label className="cv-bento-decision-search"><span>Find a decision</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search MPN, reviewer, rationale" /></label>
    </div>
    <p className="cv-bento-decision-note">Decisions are grouped across this BOM’s saved revisions. Prior-revision approvals are shown for traceability and do not automatically transfer to the current revision. Draft exports require compliance review before regulated use.</p>
    {error ? <div className="cv-error" role="status">{cleanUserText(error)}{records.length ? " Showing the decision records that loaded." : ""}</div> : null}
    {shareError ? <div className="cv-error" role="alert">{cleanUserText(shareError)}</div> : null}
    {exportError ? <div className="cv-error" role="alert">{cleanUserText(exportError)}</div> : null}
    {approverNotice ? <div className="cv-evidence-context" role="status">{approverNotice}</div> : null}
    {visibleRecords.length ? <div className="cv-bento-decision-record-list">{visibleRecords.map((record) => {
      const id = String(record.id || record.decision_id || "");
      const candidates = getDecisionCandidates(record);
      const snapshot = record.comparison_snapshot || {};
      const currentRevision = String(record.analysis_id || "") === reportId;
      const sourcePart = parts.find((part) => partMpn(part).toLowerCase() === String(record.part_a || "").toLowerCase());
      const evidence = record.verification_evidence || record.engineering_verification?.evidence || "";
      return <article className="cv-bento-decision-record" key={id}>
        <header>
          <div><span className="cv-bento-eyebrow">{currentRevision ? "CURRENT REVISION" : "BOM REVISION HISTORY"}</span><h3>{cleanUserText(record.part_a)}{record.manufacturer_a ? ` · ${cleanUserText(record.manufacturer_a)}` : ""}</h3><p>{candidates.length ? `Compared: ${candidates[0].mpn}` : decisionLabel(record)} · {cleanUserText(record.project_name || "Project")} · {cleanUserText(record.bom_name || "Saved BOM")}</p></div>
          <span className={`cv-bento-badge ${currentRevision ? "blue" : "gray"}`}>Rev {cleanUserText(record.revision || "—")}{currentRevision ? " · Current" : " · Prior"}</span>
        </header>
        {record.decision === "approve_alternate" && candidates.length > 1 ? <p className="cv-bento-decision-evidence"><strong>Approved alternatives:</strong> {candidates.map((candidate) => candidate.manufacturer ? `${candidate.mpn} · ${candidate.manufacturer}` : candidate.mpn).join(" / ")}</p> : null}
        <div className="cv-bento-decision-record-meta"><span className={engineerVerified(record) ? "cv-bento-badge green" : undefined}>{decisionLabel(record)}</span>{record.decision === "approve_alternate" && candidates.length > 1 ? <span className="cv-bento-badge blue">(+{candidates.length - 1} more)</span> : null}<span>{cleanUserText(record.reviewer || "Reviewer not recorded")}</span><span>{displayDate(record.created_at)}</span></div>
        <p className="cv-bento-decision-rationale">{cleanUserText(record.rationale || "No rationale recorded.")}</p>
        {record.validation_checks?.length ? <p className="cv-bento-decision-evidence"><strong>Checks:</strong> {record.validation_checks.map((item) => item.replaceAll("_", " ")).join(" · ")}</p> : null}
        {evidence ? <p className="cv-bento-decision-evidence"><strong>Verification evidence:</strong> {/^https:\/\//i.test(evidence) ? <a href={evidence} target="_blank" rel="noreferrer">Open evidence link ↗</a> : cleanUserText(evidence)}</p> : null}
        {record.follow_up_action ? <p className="cv-bento-decision-evidence"><strong>Follow-up:</strong> {cleanUserText(record.follow_up_action)}{record.follow_up_owner ? ` · ${cleanUserText(record.follow_up_owner)}` : ""}{record.follow_up_due_date ? ` · due ${record.follow_up_due_date}` : ""}</p> : null}
        <p className="cv-bento-decision-evidence"><strong>Comparison snapshot:</strong> {cleanUserText(snapshot.engineering_synthesis || snapshot.finding || record.qualification_note || "No comparison summary was saved.")}</p>
        {record.decision === "approve_alternate" && currentRevision ? <button type="button" className="cv-button primary" onClick={() => onOpenRevision(id)}>Create revision from this approval</button> : record.decision === "approve_alternate" ? <p className="cv-bento-decision-evidence">This approval belongs to a prior revision; record a new decision before applying an alternate to the current BOM.</p> : null}
        <div className="cv-bento-decision-record-actions">
        <div className="cv-bento-decision-share-actions">
            <button className="cv-button secondary" type="button" disabled={shareBusy === id} onClick={() => void createShareLink(record)}>{shareBusy === id ? "Creating link…" : shareLinks[id] ? "Create new link" : "Share read-only"}</button>
            <button className="cv-button secondary" type="button" onClick={() => setViewRecord(record)}>View Decision Record</button>
            {sourcePart ? <button className="cv-button secondary" type="button" onClick={() => onOpenPart(sourcePart)}>Open component review</button> : null}
          </div>
          {viewRecord?.id === id ? <DecisionRecordModal record={viewRecord} onClose={() => setViewRecord(null)} /> : null}
          {shareLinks[id] ? <div className="cv-decision-share-link"><label htmlFor={`decision-share-${id}`}>Read-only link · expires in 7 days</label><div><input id={`decision-share-${id}`} readOnly value={shareLinks[id]} onFocus={(event) => event.currentTarget.select()} /><button className="cv-button small" type="button" onClick={() => void copyShareLink(id)}>{shareCopied === id ? "Copied" : "Copy"}</button></div></div> : null}
          <form className="cv-decision-approver-invite" onSubmit={(event) => { event.preventDefault(); void sendApproverInvite(record); }}>
            <label htmlFor={`approver-email-${id}`}>Invite an approver</label>
            <div><input id={`approver-email-${id}`} type="email" placeholder="approver@company.com" value={approverEmails[id] || ""} onChange={(event) => setActionState((current) => ({ ...current, approverEmails: { ...current.approverEmails, [id]: event.target.value } }))} /><button className="cv-button small" type="submit" disabled={!approverEmails[id]?.trim() || approverBusy === id}>{approverBusy === id ? "Sending…" : "Send request"}</button></div>
            <small>The recipient can approve or reject this decision without joining your workspace.</small>
          </form>
        </div>
      </article>;
    })}</div> : <div className="cv-bento-empty-panel"><strong>{records.length ? "No matching decisions." : "No engineering decisions recorded for this BOM yet."}</strong><p>{records.length ? "Adjust the search or clear it to view all saved decision records." : "Open a flagged part to compare candidates, capture engineering verification, and record a decision. You can share or invite an approver after the decision is saved."}</p></div>}
  </div>;
}

function MonitoringDetail({ loading, error, metrics, alerts, freshness, refresh, openMonitoring }: { loading: boolean; error: string; metrics: Part; alerts: Part[]; freshness: Part; refresh: Part; openMonitoring: () => void }) {
  return <div className="cv-bento-monitor-detail"><div className="cv-bento-detail-grid"><div className="cv-bento-stat-tile"><span>Active alerts</span><strong>{numberValue(metrics.active_alerts) ?? "—"}</strong></div><div className="cv-bento-stat-tile"><span>High priority</span><strong>{numberValue(metrics.high_priority) ?? "—"}</strong></div><div className="cv-bento-stat-tile"><span>Lifecycle changes</span><strong>{numberValue(metrics.lifecycle_changes) ?? "—"}</strong></div><div className="cv-bento-stat-tile"><span>Last refresh</span><strong>{displayDate(refresh.created_at || refresh.refreshed_at || freshness.last_refresh_at)}</strong><small>Saved monitoring snapshot</small></div></div>
    {loading ? <p className="cv-bento-empty">Loading saved monitor alerts…</p> : error ? <div className="cv-error">Monitoring status could not be loaded. {error}</div> : alerts.length ? <div className="cv-bento-alert-list">{alerts.slice(0, 12).map((alert,index) => <div key={`${String(alert.id || alert.part_number)}-${index}`}><span className={`cv-bento-badge ${riskTone(String(alert.severity || "medium"))}`}>{cleanUserText(alert.severity || "Alert")}</span><strong>{cleanUserText(alert.part_number || "Component")}</strong><span>{cleanUserText(alert.alert_message || alert.message || alert.alert_type || "Monitoring change")}</span><small>{displayDate(alert.created_at || alert.detected_at)}</small></div>)}</div> : <div className="cv-bento-empty-panel"><strong>No active alerts returned.</strong><p>Monitoring is a read-only snapshot here. Use the monitoring workspace to review or refresh alerts; refresh actions can update saved alerts.</p></div>}
    <button className="cv-button primary" type="button" onClick={openMonitoring}>Open monitoring workspace</button>
  </div>;
}

function RevisionDetail({ report, revisions, latestRevisionId, onOpenReport, onCompare, onExport, onOpenRevision }: { report: Report; revisions: ReportRevisionSummary[]; latestRevisionId: string; onOpenReport: (id: string) => void; onCompare: () => void; onExport: () => void; onOpenRevision: (id?: string) => void }) {
  return <div className="cv-bento-revision-detail">
    <div className="cv-bento-callout"><strong>Active revision · {cleanUserText(report.revision || "—")}{latestRevisionId === String(report.analysis_id || report.id) ? " · Latest" : ""}</strong><p>The report view is an immutable analysis snapshot. Use a new revision to apply BOM edits and run fresh supplier checks.</p></div>
    <section className="cv-bento-revision-history"><strong>Available revisions</strong>{revisions.slice().reverse().map((revision) => <button type="button" key={revision.id} className={revision.id === String(report.analysis_id || report.id) ? "active" : ""} onClick={() => onOpenReport(revision.id)}><span>Rev {cleanUserText(revision.revision || "—")}{revision.id === latestRevisionId ? " · Latest" : ""}</span><small>{revision.total_parts ?? "—"} parts · {displayDate(revision.created_at)}</small></button>)}{!revisions.length ? <p>No revision history is available yet.</p> : null}</section>
    <div className="cv-bento-card-actions"><button className="cv-button secondary" type="button" onClick={onCompare} disabled={revisions.length < 2}>Compare revisions</button><button className="cv-button primary" type="button" onClick={onExport}>Build stakeholder report</button><button className="cv-button secondary" type="button" onClick={() => onOpenRevision()}>Edit BOM / create revision</button></div>
  </div>;
}

function SupplierComparison({ part }: { part: Part }) {
  const rows = evidenceRows(part);
  const requestedMpn = partMpn(part).toLowerCase();
  return <div className="cv-bento-supplier-list">{SUPPLIERS.map((supplier) => {
    const row = rows.find((item) => providerMatches(item, supplier));
    const rowMpn = String(row?.mpn || row?.manufacturer_part_number || "").trim();
    const exact = Boolean(row && rowMpn && rowMpn.toLowerCase() === requestedMpn);
    const productUrl = safeUrl(row?.product_url || row?.product_detail_url || part["Product URL"] || part.product_url);
    const datasheetUrl = safeUrl(row?.datasheet_url || part["Datasheet URL"] || part.datasheet_url);
    const stock = row?.stock ?? row?.quantity_available ?? row?.["Stock"];
    const price = row?.unit_price ?? row?.price ?? row?.["Unit Price"];
    const lead = row?.lead_time_weeks ?? row?.["Lead Time Weeks"] ?? part["Lead Time Weeks"];
    const breakQuantity = row?.break_quantity || row?.price_break_quantity || row?.minimum_quantity || row?.quantity_break;
    const lifecycle = cleanUserText(part.Lifecycle || part.lifecycle || "Unknown");
    const rohs = cleanUserText(part["RoHS Status"] || part.rohs_status || "Unknown");
    const reach = cleanUserText(part["REACH Status"] || part.reach_status || "Unknown");
    const leadSource = cleanUserText(row?.lead_time_source || part["Lead Time Source"] || "saved analysis");
    return <div className="cv-bento-supplier-row" key={supplier}><strong>{supplier}</strong><span className={`cv-bento-badge ${exact ? "green" : "gray"}`}>{exact ? "Exact MPN" : row ? "Identity unclear" : "No offer"}</span><span>Stock: {stock === undefined ? "unknown" : `${fmtNumber(stock)} units`}</span><span>Price @ BOM qty: {price ? `${String(row?.currency || "USD")} ${String(price)}${breakQuantity ? ` @ ${fmtNumber(breakQuantity)} qty` : ""}` : "unknown"}</span><span>Lead: {lead ? `${String(lead)} wks · ${leadSource}` : "unknown"}</span><span className="cv-bento-supplier-compliance">Saved part record · Lifecycle: {lifecycle} · RoHS: {rohs} · REACH: {reach}</span><small>Retrieved {displayDate(row?.retrieved_at || row?.timestamp)}</small><div>{productUrl ? <a href={productUrl} target="_blank" rel="noreferrer">Product ↗</a> : null}{datasheetUrl ? <a href={datasheetUrl} target="_blank" rel="noreferrer">Datasheet ↗</a> : null}</div></div>;
  })}</div>;
}
