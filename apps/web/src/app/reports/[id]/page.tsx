"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { markWorkspaceDetailOpen, useReleaseTiming, useWorkspaceDetailTiming } from "@/lib/releaseTiming";
import { invalidateWorkspaceQueries } from "@/lib/queryCache";
import { PageHeader, SecondaryLink } from "@/components/PageHeader";
import { getReportRiskCounts } from "@/components/ReportOverview";
import { ReportBentoDashboard } from "@/components/ReportBentoDashboard";
import { ComponentQualificationWorkflow } from "@/components/ComponentQualificationWorkflow";
import {
  analyzeBom,
  checkBomRevision,
  deleteReportPreset,
  downloadGuidedReport,
  fetchReport,
  fetchReportDashboard,
  fetchSupplierRuntime,
  fetchDiscoveryStatus,
  fetchReportRevisions,
  getDecisionCandidates,
  listProjects,
  listCostOptimizationDecisions,
  listReportPresets,
  listDecisionRecords,
  saveReportPreset,
  validateBom,
  type DecisionRecord,
  type BomAnalyzeProgress,
  type GuidedReportConfig,
  type GuidedReportFormat,
  type GuidedReportScope,
  type GuidedReportTemplate,
  type ReportExportFormat,
  type Report,
  type ReportPreset,
  type ReportRevisionSummary,
  type CostOptimizationDecision,
} from "@/lib/api";
import {
  markReviewProgress,
} from "@/lib/bomDraft";
import { cleanKiCadFieldText, userFacingLabel } from "@/lib/display";
import { PAGE_META } from "@/lib/routes";
import { rememberAnalysis, useRequireSession } from "@/lib/session";
import { trackMarketingEventOnce } from "@/lib/marketingAnalytics";
import { supplierReportNotice } from "@/lib/supplierReportNotice";

type EditableBomRow = {
  mpn: string;
  manufacturer: string;
  description: string;
  parentMpn: string;
  lineType: string;
  quantity: string;
};

type SupplyMitigationPlan = {
  build_quantity?: number;
  stress_test?: string;
  lead_time_horizon?: string;
  selected?: Array<Record<string, unknown>>;
};

const REPORT_TEMPLATES: Array<{
  id: GuidedReportTemplate;
  title: string;
  description: string;
  formats: GuidedReportFormat[];
}> = [
  { id: "executive", title: "Executive / Management", description: "Health, cost exposure, risk distribution, and the five most critical blockers.", formats: ["pdf"] },
  { id: "engineering", title: "Engineering View", description: "Lifecycle, PCNs, datasheets, evidence gaps, and recorded alternate leads.", formats: ["pdf", "xlsx"] },
  { id: "procurement", title: "Procurement / Sourcing", description: "Stock, lead-time, available price breaks, source coverage, and supplier bottlenecks.", formats: ["pdf", "xlsx"] },
  { id: "compliance", title: "Compliance Audit", description: "RoHS, REACH, PFAS, and Conflict Minerals declarations with source and retrieval time.", formats: ["pdf", "csv"] },
  { id: "full", title: "Full Raw Data", description: "A clean, single-header CSV or a structured workbook with all BOM rows.", formats: ["csv", "xlsx"] },
];

const REPORT_EXTRA_COLUMNS = [
  "Description", "Reference Designators", "Parent MPN", "Line Type", "Quantity per Parent", "Risk Score", "Risk Reasons",
  "Last Time Buy Date", "End of Life Date", "Estimated EOL Years", "PCN Number", "PCN Date",
  "PCN Status", "PCN Source URL", "Alternative Part Numbers", "Supplier Sources Checked",
  "Supplier Coverage", "Stock Aggregation", "Stock Evidence", "Price Break Quantity",
  "Price Quantity Applicability", "Supplier Offers", "RoHS Status", "RoHS Source URL",
  "RoHS Evidence Details", "REACH Status", "REACH Source URL", "REACH Evidence Details",
  "PFAS Status", "PFAS Source URL", "PFAS Evidence Details", "Conflict Minerals Status",
  "Conflict Minerals Source URL", "Conflict Minerals Evidence Details",
];

const DEFAULT_REPORT_COLUMNS: Record<GuidedReportTemplate, string[]> = {
  executive: [],
  engineering: ["Description", "Risk Score", "Risk Reasons", "Last Time Buy Date", "End of Life Date", "Estimated EOL Years", "PCN Number", "PCN Date", "PCN Status", "PCN Source URL", "Alternative Part Numbers"],
  procurement: ["Description", "Risk Score", "Risk Reasons", "Supplier Sources Checked", "Supplier Coverage", "Stock Aggregation", "Stock Evidence", "Price Break Quantity", "Price Quantity Applicability", "Supplier Offers"],
  compliance: ["Description", "RoHS Status", "RoHS Evidence Details", "REACH Status", "REACH Evidence Details", "PFAS Status", "PFAS Evidence Details", "Conflict Minerals Status", "Conflict Minerals Evidence Details"],
  full: REPORT_EXTRA_COLUMNS.filter((column) => column !== "Risk Reasons"),
};

const initialReportConfig: GuidedReportConfig = {
  template: "engineering",
  scope: "single",
  format: "pdf",
  filters: { high_eol: true, medium_long_lead: true, low_active: false, needs_verification: true },
  columns: [...DEFAULT_REPORT_COLUMNS.engineering],
};

const REPORT_TITLE_SUGGESTIONS = [
  "PDU Rev A — Hardware Release Readiness Audit",
  "SPY-8 — PDU Supply Chain & Obsolescence Review",
  "PDU Rev A BOM Risk Snapshot (2026-12-12)",
] as const;

function defaultReportTitle(report: Report, template: GuidedReportTemplate): string {
  const project = String(report.project_name || "").trim() || "Engineering workspace";
  const bom = String((report as Report & { display_name?: string }).display_name || report.bom_name || report.filename || "").trim() || "Saved BOM";
  const templateTitle = REPORT_TEMPLATES.find((item) => item.id === template)?.title || template;
  const titleKey = (value: string) => value
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
  const projectKey = titleKey(project);
  const bomKey = titleKey(bom);
  const projectAlreadyIncludesBom = projectKey === bomKey || projectKey.endsWith(` ${bomKey}`);
  const subject = projectAlreadyIncludesBom ? project : `${project} — ${bom}`;
  return `${subject} (${templateTitle})`;
}

function editableRows(parts: Array<Record<string, unknown>>): EditableBomRow[] {
  return parts.map((part) => ({
    mpn: cleanKiCadFieldText(part.MPN || part.mpn || ""),
    manufacturer: cleanKiCadFieldText(part.Manufacturer || part.manufacturer || ""),
    description: cleanKiCadFieldText(part.Description || part.description || ""),
    parentMpn: cleanKiCadFieldText(part["Parent MPN"] || part.parent_mpn || ""),
    lineType: cleanKiCadFieldText(part["Line Type"] || part.line_type || ""),
    quantity: String(
      part.quantity_per_parent ?? part["Quantity per Parent"] ?? part.Quantity ?? part.quantity ?? "1",
    ),
  }));
}

function csvCell(value: string): string {
  return `"${value.replaceAll('"', '""')}"`;
}

function ReportPageInner() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const searchParams = useSearchParams();
  const session = useRequireSession();
  const requestedApplyDecisionId = (searchParams.get("apply_decision") || "").trim();
  const requestedApplyDecisionIds = [
    ...new Set([
      ...((searchParams.get("apply_decisions") || "").split(",").map((value) => value.trim()).filter(Boolean)),
      ...(requestedApplyDecisionId ? [requestedApplyDecisionId] : []),
    ]),
  ];
  const requestedOpenRevision = searchParams.get("open_revision") === "1";
  const requestedSupplyPlan = searchParams.get("supply_plan") === "1";
  const requestedCostDecisionIds = [...new Set(
    (searchParams.get("cost_decisions") || "").split(",").map((value) => value.trim()).filter(Boolean),
  )];
  const openDecisionPanel = searchParams.get("panel") === "decisions";
  const [report, setReport] = useState<Report | null>(null);
  const [supplierRuntime, setSupplierRuntime] = useState<Report["supplier_runtime"]>();
  const [telemetryOpen, setTelemetryOpen] = useState(false);
  const [noticeNow, setNoticeNow] = useState(() => Date.now());
  const [reportRevisions, setReportRevisions] = useState<ReportRevisionSummary[]>([]);
  const [decisions, setDecisions] = useState<DecisionRecord[]>([]);
  const [decisionHistoryRecords, setDecisionHistoryRecords] = useState<DecisionRecord[]>([]);
  const [revisionDecisionRecords, setRevisionDecisionRecords] = useState<DecisionRecord[]>([]);
  const [revisionCostDecisions, setRevisionCostDecisions] = useState<CostOptimizationDecision[]>([]);
  const [revisionCostPlanMissing, setRevisionCostPlanMissing] = useState(0);
  const [revisionSupplyPlan, setRevisionSupplyPlan] = useState<SupplyMitigationPlan | null>(null);
  const [carriedDecisionLabels, setCarriedDecisionLabels] = useState<Array<{ label: string; mpn: string }>>([]);
  const [decisionHistoryLoaded, setDecisionHistoryLoaded] = useState(false);
  const [historyRequested, setHistoryRequested] = useState(false);
  const [decisionHistoryError, setDecisionHistoryError] = useState("");
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState<ReportExportFormat | null>(null);
  const [fullTableOpen, setFullTableOpen] = useState(false);
  const [reportBuilderOpen, setReportBuilderOpen] = useState(false);
  const [reportBuilderStep, setReportBuilderStep] = useState(1);
  const [reportBuilderConfig, setReportBuilderConfig] = useState<GuidedReportConfig>(initialReportConfig);
  const [reportTitle, setReportTitle] = useState("");
  const [reportTitleEdited, setReportTitleEdited] = useState(false);
  const [reportBuilderError, setReportBuilderError] = useState("");
  const [reportBuilderLoading, setReportBuilderLoading] = useState(false);
  const [sourceReportId, setSourceReportId] = useState("");
  const [comparisonReportId, setComparisonReportId] = useState("");
  const [reportPresets, setReportPresets] = useState<ReportPreset[]>([]);
  const [reportPresetName, setReportPresetName] = useState("");
  const [reportPresetBusy, setReportPresetBusy] = useState(false);
  const [bomEditorOpen, setBomEditorOpen] = useState(false);
  const [bomEditorRows, setBomEditorRows] = useState<EditableBomRow[]>([]);
  const [projectNameDraft, setProjectNameDraft] = useState("");
  const [bomNameDraft, setBomNameDraft] = useState("");
  const [revisionDraft, setRevisionDraft] = useState("");
  const [usedDecisionIds, setUsedDecisionIds] = useState<string[]>([]);
  const [decisionCandidateSelection, setDecisionCandidateSelection] = useState<Record<string, string>>({});
  const [decisionAppliedCandidates, setDecisionAppliedCandidates] = useState<Record<string, string>>({});
  const [revisionBusy, setRevisionBusy] = useState(false);
  const [forceSupplierRefresh, setForceSupplierRefresh] = useState(false);
  const [revisionError, setRevisionError] = useState("");
  const [revisionNotice, setRevisionNotice] = useState("");
  const [revisionProgress, setRevisionProgress] = useState<BomAnalyzeProgress | null>(null);
  const [qualificationPart, setQualificationPart] = useState<Record<string, unknown> | null>(null);
  const [decisionToast, setDecisionToast] = useState("");
  const decisionToastTimer = useRef<number | null>(null);
  const decisionRefreshSequence = useRef(0);
  const openedDecisionRequest = useRef("");
  const fullReportCache = useRef<{ id: string; promise: Promise<Report> } | null>(null);
  const currentReportId = useRef("");
  const [detailError, setDetailError] = useState("");
  useEffect(() => {
    currentReportId.current = String(params.id || "");
    fullReportCache.current = null;
  }, [params.id, session?.access_token]);

  const ensureFullReport = useCallback(async (): Promise<Report | null> => {
    if (!session) return null;
    const id = String(params.id || "");
    if (!fullReportCache.current || fullReportCache.current.id !== id) {
      markWorkspaceDetailOpen("report-components");
      fullReportCache.current = { id, promise: fetchReport(id, session.access_token) };
    }
    const pending = fullReportCache.current;
    try {
      const full = await pending.promise;
      if (currentReportId.current !== id) return null;
      setReport(full);
      setDetailError("");
      return full;
    } catch (err) {
      if (fullReportCache.current === pending) fullReportCache.current = null;
      if (currentReportId.current === id) setDetailError(err instanceof Error ? err.message : "Component details could not load. Try again.");
      return null;
    }
  }, [params.id, session]);


  useEffect(() => {
    if (!session) return;
    let active = true;
    const analysisKey = String(params.id || "");
    setReport(null);
    setDetailError("");
    setReportRevisions([]);
    setDecisions([]);
    setDecisionHistoryRecords([]);
    setError("");
    setDecisionHistoryLoaded(false);
    setHistoryRequested(false);
    setDecisionHistoryError("");
    let currentDecisionHistoryError = "";
    const loadCurrentRecords = () => listDecisionRecords(session.access_token, params.id)
      .then(({ records }) => {
        const currentRecords = records || [];
        if (active) setDecisions((current) => {
          const merged = new Map<string, DecisionRecord>();
          for (const record of [...current, ...currentRecords]) {
            const recordId = String(record.id || record.decision_id || "").trim();
            if (recordId) merged.set(recordId, record);
          }
          return Array.from(merged.values());
        });
        return currentRecords;
      })
      .catch((err) => {
        currentDecisionHistoryError = err instanceof Error ? err.message : "Decision history could not load.";
        return [] as DecisionRecord[];
      });
    fetchReportDashboard(params.id, session.access_token)
      .then(async (data) => {
        if (!active) return;
        setReport(data);
        // Let the saved summary paint before requesting revision and decision history.
        await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
        if (!active) return;
        const currentRecordsPromise = loadCurrentRecords();
        const resolvedId = String(data.analysis_id || data.id || analysisKey);
        void (async () => {
          let revisions: ReportRevisionSummary[];
          let revisionsUnavailable = false;
          try {
            revisions = await fetchReportRevisions(resolvedId, session.access_token);
          } catch {
            revisionsUnavailable = true;
            revisions = [{ id: resolvedId, revision: String(data.revision || "A"), created_at: data.created_at, bom_name: data.bom_name || data.filename, total_parts: data.total_parts }];
          }
          if (!active) return;
          setReportRevisions(revisions);
          const currentRecords = await currentRecordsPromise;
          if (!active) return;
          setDecisionHistoryRecords(current => {
            const merged = new Map<string, DecisionRecord>();
            for (const record of [...currentRecords, ...current]) {
              const id = String(record.id || record.decision_id || "");
              if (id) merged.set(id, record);
            }
            return Array.from(merged.values()).sort((a, b) => Date.parse(b.created_at || "") - Date.parse(a.created_at || ""));
          });
          setDecisionHistoryError(currentDecisionHistoryError || (revisionsUnavailable ? "Prior revision history could not load." : ""));
          setDecisionHistoryLoaded(true);
        })();
        const riskCounts = getReportRiskCounts(data);
        if (riskCounts.high > 0) {
          trackMarketingEventOnce(
            "first_blocker_viewed",
            `first_blocker_viewed:${String(data.analysis_id || data.id || analysisKey)}`,
            { flow: "saved-bom-analysis" },
            "/reports",
          );
        }
        const id = String(data.analysis_id || data.id || analysisKey);
        markReviewProgress(id, { risksOpenedAt: new Date().toISOString() }, session);
        rememberAnalysis({
          analysis_id: data.analysis_id || data.id,
          total_parts: data.total_parts,
          health_score: data.health_score,
          health_status: data.health_status,
          high_risk_count: data.high_risk_count,
          medium_risk_count: data.medium_risk_count,
          low_risk_count: data.low_risk_count,
          mode: data.mode,
          filename: data.filename,
        }, session);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load report");
      });
    return () => { active = false; };
  }, [params.id, session]);

  // Fetch older decision records only when the decisions drawer is opened.
  useEffect(() => {
    if (!historyRequested || !session || !reportRevisions.length) return;
    let active = true;
    const currentId = String(params.id || "");
    const ids = Array.from(new Set(reportRevisions.map(revision => revision.id))).filter(id => id && id !== currentId);
    setDecisionHistoryLoaded(false);
    void (async () => {
      const records: DecisionRecord[] = [];
      let failures = 0;
      for (let offset = 0; offset < ids.length && active; offset += 3) {
        const batch = await Promise.all(ids.slice(offset, offset + 3).map(async id => {
          try { return (await listDecisionRecords(session.access_token, id)).records || []; }
          catch { failures += 1; return [] as DecisionRecord[]; }
        }));
        records.push(...batch.flat());
      }
      if (!active) return;
      setDecisionHistoryRecords(current => {
        const merged = new Map<string, DecisionRecord>();
        for (const record of [...current, ...records]) {
          const id = String(record.id || record.decision_id || "");
          if (id) merged.set(id, record);
        }
        return Array.from(merged.values()).sort((a, b) => Date.parse(b.created_at || "") - Date.parse(a.created_at || ""));
      });
      if (failures) setDecisionHistoryError(`Decision history could not load for ${failures} prior revision${failures === 1 ? "" : "s"}.`);
      setDecisionHistoryLoaded(true);
    })();
    return () => { active = false; };
  }, [historyRequested, session, params.id, reportRevisions]);

  const discoveryId = String(report?.analysis_id || report?.id || "");
  const discoveryState = report?.alternate_discovery?.status;
  const discoveryProcessed = report?.alternate_discovery?.processed ?? 0;
  const recoveryState = report?.primary_recovery?.status;
  useEffect(() => {
    if (!session || !discoveryId || !["queued", "waiting"].includes(recoveryState || "")) return;
    let active = true;
    let inFlight = false;
    const poll = async () => {
      if (inFlight || document.visibilityState !== "visible") return;
      inFlight = true;
      try {
        const updated = await fetchReport(discoveryId, session.access_token);
        if (active) { fullReportCache.current = null; setReport(current => String(current?.analysis_id || current?.id) === discoveryId ? updated : current); }
      } catch {
        // Keep the saved report and retry on the next poll.
      } finally { inFlight = false; }
    };
    const timer = window.setInterval(() => void poll(), 60000);
    return () => { active = false; window.clearInterval(timer); };
  }, [session, discoveryId, recoveryState]);
  useEffect(() => {
    if (!session || !discoveryId || !["pending", "running", "waiting"].includes(discoveryState || "")) return;
    let active = true;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const status = await fetchDiscoveryStatus(discoveryId, session.access_token);
        if (active && (status.status !== discoveryState || status.processed !== discoveryProcessed)) {
          const updated = await fetchReport(discoveryId, session.access_token);
          if (active) { fullReportCache.current = null; setReport(current => String(current?.analysis_id || current?.id) === discoveryId ? updated : current); }
        }
      } catch {
        // Retain the saved report and retry on the next poll.
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => void poll(), 15000);
    return () => { active = false; window.clearInterval(timer); };
  }, [session, discoveryId, discoveryState, discoveryProcessed]);

  useEffect(() => () => {
    if (decisionToastTimer.current !== null) window.clearTimeout(decisionToastTimer.current);
  }, []);

  const selectedSourceHasHierarchy = reportRevisions.find((revision) => revision.id === sourceReportId)?.has_hierarchy
    ?? Boolean(report?.hierarchy?.has_hierarchy);

  function handleDecisionRecorded(record: DecisionRecord) {
    // Refresh the saved report after the EDR is committed. The server applies
    // the same revision-scoped disposition to rows, counts, and exports.
    invalidateWorkspaceQueries();
    if (session && record.analysis_id) {
      const analysisId = record.analysis_id;
      const sequence = ++decisionRefreshSequence.current;
      const refresh = async () => {
        let updated;
        try {
          updated = await fetchReport(analysisId, session.access_token);
        } catch {
          updated = await fetchReport(analysisId, session.access_token);
        }
        if (sequence !== decisionRefreshSequence.current) return;
        fullReportCache.current = null;
        setReport(current => current && String(current.analysis_id || current.id) === analysisId ? updated : current);
      };
      void refresh().catch(() => {
        if (sequence === decisionRefreshSequence.current) {
          setDecisionToast("Decision saved. Report refresh failed; reopen the report to see the updated risk.");
        }
      });
    }
    const id = String(record.id || record.decision_id || "");
    setDecisions((current) => [record, ...current.filter((item) => String(item.id || item.decision_id || "") !== id)]);
    setDecisionHistoryRecords((current) => [record, ...current.filter((item) => String(item.id || item.decision_id || "") !== id)]);
    setDecisionHistoryLoaded(true);
    setDecisionHistoryError("");
    setRevisionDecisionRecords((current) => [record, ...current.filter((item) => String(item.id || item.decision_id || "") !== id)]);
    if (record.decision === "approve_alternate") {
      setDecisionCandidateSelection((current) => ({ ...current, [id]: record.part_b }));
      setDecisionToast(`✓ Decision logged: Approved ${record.part_b} for ${record.part_a}`);
      if (decisionToastTimer.current !== null) window.clearTimeout(decisionToastTimer.current);
      decisionToastTimer.current = window.setTimeout(() => {
        decisionToastTimer.current = null;
        setDecisionToast("");
      }, 5000);
    }
  }

  async function openReportBuilder(): Promise<ReportRevisionSummary[]> {
    if (!session || !report) return [];
    const analysisId = String(report.analysis_id || report.id);
    setReportBuilderOpen(true);
    setReportBuilderStep(1);
    setReportTitle(defaultReportTitle(report, reportBuilderConfig.template));
    setReportTitleEdited(false);
    setReportBuilderLoading(true);
    setReportBuilderError("");
    setSourceReportId(analysisId);
    setComparisonReportId("");
    try {
      const [revisions, presets] = await Promise.all([
        fetchReportRevisions(analysisId, session.access_token),
        listReportPresets(session.access_token),
      ]);
      setReportRevisions(revisions);
      setReportPresets(presets);
      const currentRevisionId = revisions.some((revision) => revision.id === String(params.id))
        ? String(params.id)
        : analysisId;
      setSourceReportId(currentRevisionId);
      if (revisions.length > 1) {
        const chronological = [...revisions].sort((a, b) => new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime());
        if (reportBuilderConfig.scope === "compare") {
          setSourceReportId(chronological.at(-2)!.id);
          setComparisonReportId(chronological.at(-1)!.id);
        } else {
          const other = chronological.find((revision) => revision.id !== currentRevisionId);
          if (other) setComparisonReportId(other.id);
        }
      } else if (reportBuilderConfig.scope === "compare") {
        setReportBuilderConfig((current) => ({ ...current, scope: "single" }));
      }
      return revisions;
    } catch (err) {
      setReportBuilderError(err instanceof Error ? err.message : "Report settings could not be loaded.");
      return [];
    } finally {
      setReportBuilderLoading(false);
    }
  }

  async function openRevisionCompare() {
    const revisions = await openReportBuilder();
    const chronological = [...revisions].sort((a, b) => new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime());
    if (chronological.length > 1) {
      setSourceReportId(chronological.at(-2)!.id);
      setComparisonReportId(chronological.at(-1)!.id);
    }
    setReportBuilderConfig((current) => ({ ...current, scope: "compare" }));
    setReportBuilderStep(2);
  }

  const directoryActionHandled = useRef("");
  useEffect(() => {
    if (!report || !session) return;
    const action = searchParams.get("export") === "1" ? "export" : searchParams.get("compare") === "1" ? "compare" : "";
    const key = String(report.id) + ":" + action;
    if (!action || directoryActionHandled.current === key) return;
    directoryActionHandled.current = key;
    if (action === "compare") void openRevisionCompare();
    else void openReportBuilder();
  }, [report, session, searchParams]);

  function updateReportTemplate(template: GuidedReportTemplate) {
    const selected = REPORT_TEMPLATES.find((item) => item.id === template)!;
    setReportBuilderConfig((current) => ({
      ...current,
      template,
      format: selected.formats.find((format) => current.scope === "single" || format !== "csv") || selected.formats[0],
      columns: [...DEFAULT_REPORT_COLUMNS[template]],
    }));
    if (report && !reportTitleEdited) setReportTitle(defaultReportTitle(report, template));
  }

  function updateReportScope(scope: GuidedReportScope) {
    setReportBuilderConfig((current) => ({
      ...current,
      scope,
      format: scope !== "single" && current.format === "csv"
        ? current.template === "compliance" ? "pdf" : "xlsx"
        : current.format,
    }));
    if (scope === "compare" && !comparisonReportId) {
      const other = [...reportRevisions]
        .sort((a, b) => new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime())
        .find((revision) => revision.id !== sourceReportId);
      if (other) setComparisonReportId(other.id);
    }
  }

  async function generateGuidedReport(config: GuidedReportConfig = reportBuilderConfig) {
    if (!session || !report) return;
    setExporting(config.format);
    setReportBuilderError("");
    try {
      await downloadGuidedReport(
        String(report.analysis_id || report.id),
        session.access_token,
        {
          ...config,
          report_title: (reportTitleEdited ? reportTitle.trim() : defaultReportTitle(report, config.template)) || defaultReportTitle(report, config.template),
          source_analysis_id: sourceReportId || String(report.analysis_id || report.id),
          comparison_analysis_id: config.scope === "compare" ? comparisonReportId : undefined,
        },
      );
      setReportBuilderOpen(false);
    } catch (err) {
      setReportBuilderError(err instanceof Error ? err.message : "The report could not be generated.");
    } finally {
      setExporting(null);
    }
  }

  async function saveCurrentReportPreset() {
    if (!session) return;
    setReportPresetBusy(true);
    setReportBuilderError("");
    try {
      const preset = await saveReportPreset(session.access_token, reportPresetName, reportBuilderConfig);
      setReportPresets((current) => [preset, ...current]);
      setReportPresetName("");
    } catch (err) {
      setReportBuilderError(err instanceof Error ? err.message : "The preset could not be saved.");
    } finally {
      setReportPresetBusy(false);
    }
  }

  async function onUseReportPreset(preset: ReportPreset) {
    const config = preset.config;
    setReportBuilderConfig(config);
    if (config.scope === "compare") {
      setReportBuilderStep(2);
      setReportBuilderError("Choose the two revisions to compare, then continue.");
      return;
    }
    await generateGuidedReport(config);
  }

  async function onDeleteReportPreset(presetId: string) {
    if (!session) return;
    setReportPresetBusy(true);
    setReportBuilderError("");
    try {
      await deleteReportPreset(session.access_token, presetId);
      setReportPresets((current) => current.filter((preset) => preset.id !== presetId));
    } catch (err) {
      setReportBuilderError(err instanceof Error ? err.message : "The preset could not be deleted.");
    } finally {
      setReportPresetBusy(false);
    }
  }

  const openBomEditor = useCallback(async (applyDecisionIds?: string | string[], costDecisionIds?: string[], freshSuppliers = false) => {
    if (!session || !report) return;
    const fullReport = await ensureFullReport();
    if (!fullReport) return;
    setForceSupplierRefresh(freshSuppliers);
    setRevisionError("");
    setRevisionNotice("");
    setRevisionProgress(null);
    setCarriedDecisionLabels([]);
    setRevisionCostDecisions([]);
    setRevisionCostPlanMissing(0);
    setRevisionSupplyPlan(null);
    let supplyPlanForDraft: SupplyMitigationPlan | null = null;
    try {
      const currentId = String(report.analysis_id || report.id || "");
      if (requestedSupplyPlan && typeof window !== "undefined") {
        try {
          const storedPlan = window.sessionStorage.getItem(`cadivor:supply-mitigation-plan:${currentId}`);
          if (storedPlan) {
            const parsed = JSON.parse(storedPlan) as SupplyMitigationPlan;
            if (Array.isArray(parsed.selected) && parsed.selected.length) {
              supplyPlanForDraft = parsed;
              setRevisionSupplyPlan(parsed);
            }
          }
        } catch {
          setRevisionSupplyPlan(null);
        }
      }
      const [{ projects }, currentDecisionPayload, costDecisionPayload] = await Promise.all([
        listProjects(session.access_token),
        listDecisionRecords(session.access_token, currentId).catch(() => ({ records: decisions })),
        listCostOptimizationDecisions(session.access_token, currentId).catch(() => ({ decisions: [] })),
      ]);
      const currentDecisions = currentDecisionPayload.records || [];
      setDecisions(currentDecisions);
      setDecisionHistoryRecords((current) => [
        ...current.filter((record) => String(record.analysis_id || "") !== currentId),
        ...currentDecisions,
      ]);
      setDecisionHistoryLoaded(true);
      const bomId = String(report.bom_id || "");
      const projectName = projects.find(
        (project) => String(project.id || "") === String(report.project_id || ""),
      )?.name;
      const draftProject = userFacingLabel(projectName || String(report.project_name || "").split(" — ")[0], "General");
      const draftBom = userFacingLabel(report.bom_name || report.filename, "Saved BOM");
      const revisionCheck = await checkBomRevision(
        session.access_token, draftProject, draftBom, String(report.revision || "A"),
      );
      let initialRows = editableRows(fullReport.parts || []);
      const proposedAlternateRows = (supplyPlanForDraft?.selected || []).filter((item) =>
        String(item.mitigation_type || "") === "live-alternate"
        && String(item.mpn || "").trim()
        && String(item.recommended_mpn || "").trim()
        && String(item.recommended_mpn).trim().toLowerCase() !== String(item.mpn).trim().toLowerCase(),
      );
      for (const item of proposedAlternateRows) {
        const original = String(item.mpn || "").trim().toLowerCase();
        const replacement = String(item.recommended_mpn || "").trim();
        if (initialRows.some((row) => row.mpn.trim().toLowerCase() === replacement.toLowerCase())) continue;
        initialRows = initialRows.map((row) => row.mpn.trim().toLowerCase() !== original
          ? row
          : { ...row, mpn: replacement, manufacturer: String(item.recommended_manufacturer || "").trim() || row.manufacturer });
      }
      const requestedIds = (Array.isArray(applyDecisionIds) ? applyDecisionIds : applyDecisionIds ? [applyDecisionIds] : [])
        .map((value) => String(value || "").trim())
        .filter(Boolean);
      const requestedCostIds = new Set((costDecisionIds || []).map((value) => String(value || "").trim()).filter(Boolean));
      const availableCostDecisions = costDecisionPayload.decisions || [];
      const selectedCostDecisions = requestedCostIds.size
        ? availableCostDecisions.filter((decision) => requestedCostIds.has(String(decision.id || "")))
        : [];
      setRevisionCostDecisions(selectedCostDecisions);
      setRevisionCostPlanMissing(Math.max(0, requestedCostIds.size - new Set(selectedCostDecisions.map((decision) => String(decision.id || ""))).size));
      const selectedDecisions = requestedIds.map((id) => currentDecisions.find((decision) => String(decision.id || decision.decision_id || "") === id));
      if (requestedIds.length && selectedDecisions.some((decision) => !decision)) {
        throw new Error("One or more approved alternate decisions are not available for this BOM report.");
      }
      let initialUsedDecisionIds: string[] = [];
      const initialCandidateSelection: Record<string, string> = {};
      const initialAppliedCandidates: Record<string, string> = {};

      // Carry earlier decision records forward as traceability context. Their
      // approval belongs to the earlier BOM revision and must not transfer.
      const inheritedDecisionIds = new Set([
        ...(report.used_decision_ids || []),
        ...(report.applied_decision_ids || []),
      ]);
      const sourceChainRecords: DecisionRecord[] = [];
      let sourceCursor: Report | null = report;
      const seenSourceIds = new Set([currentId]);
      for (let depth = 0; depth < 12 && sourceCursor?.derived_from_analysis_id; depth += 1) {
        const sourceId = String(sourceCursor.derived_from_analysis_id || "").trim();
        if (!sourceId || seenSourceIds.has(sourceId)) break;
        seenSourceIds.add(sourceId);
        let ancestor: Report;
        try {
          ancestor = await fetchReport(sourceId, session.access_token);
        } catch {
          break;
        }
        if (String(ancestor.bom_id || "") !== bomId) break;
        try {
          const payload = await listDecisionRecords(session.access_token, sourceId);
          sourceChainRecords.push(...(payload.records || []).filter((record) =>
            inheritedDecisionIds.has(record.id || record.decision_id),
          ));
        } catch {
          // A missing ancestor history does not prevent an ordinary BOM edit.
        }
        sourceCursor = ancestor;
      }

      const recordById = new Map<string, DecisionRecord>();
      for (const record of [...currentDecisions, ...sourceChainRecords]) {
        const recordId = String(record.id || record.decision_id || "").trim();
        if (recordId) recordById.set(recordId, record);
      }
      const initialMpnKeys = new Set(initialRows.map((row) => row.mpn.trim().toLowerCase()).filter(Boolean));
      const automaticCarryLabels: Array<{ label: string; mpn: string }> = [];
      const carriedSourceMpns = new Set<string>();
      for (const record of recordById.values()) {
        if (record.decision !== "approve_alternate") continue;
        const recordId = String(record.id || record.decision_id || "").trim();
        const sourceMpn = String(record.part_a || "").trim();
        const primaryCandidate = String(record.part_b || "").trim();
        if (!recordId || !sourceMpn || !primaryCandidate) continue;
        const candidates = getDecisionCandidates(record);
        const presentCandidates = candidates.filter((candidate) => initialMpnKeys.has(candidate.mpn.trim().toLowerCase()));
        if (presentCandidates.length !== 1) continue;
        if (initialMpnKeys.has(sourceMpn.toLowerCase())) continue;
        if (carriedSourceMpns.has(sourceMpn.toLowerCase())) continue;
        carriedSourceMpns.add(sourceMpn.toLowerCase());
        if (!initialUsedDecisionIds.includes(recordId)) initialUsedDecisionIds.push(recordId);
        initialCandidateSelection[recordId] = presentCandidates[0].mpn || primaryCandidate;
        initialAppliedCandidates[recordId] = presentCandidates[0].mpn;
        automaticCarryLabels.push({ label: `${sourceMpn} → ${presentCandidates[0].mpn}`, mpn: presentCandidates[0].mpn });
      }

      for (const selectedDecision of selectedDecisions) {
        if (!selectedDecision || selectedDecision.decision !== "approve_alternate") {
          throw new Error("This approved replacement is not available in the selected BOM report.");
        }
        const currentMpn = selectedDecision.part_a.trim().toLowerCase();
        const candidates = getDecisionCandidates(selectedDecision);
        if (!candidates.length || candidates.some((candidate) => candidate.mpn.toLowerCase() === currentMpn)) {
          throw new Error("This decision does not contain a distinct replacement part number.");
        }
        if (!initialRows.some((row) => row.mpn.trim().toLowerCase() === currentMpn)) {
          throw new Error(`The current part ${selectedDecision.part_a} is not present in this saved BOM report.`);
        }
        initialCandidateSelection[selectedDecision.id] = candidates.length === 1 ? candidates[0].mpn : "";
        if (candidates.length === 1) {
          const candidate = candidates[0];
          if (initialRows.some((row) => row.mpn.trim().toLowerCase() === candidate.mpn.toLowerCase())) {
            throw new Error(`The candidate ${candidate.mpn} is already in this BOM. Review the existing line before creating a revision.`);
          }
          initialRows = initialRows.map((row) => row.mpn.trim().toLowerCase() !== currentMpn
            ? row
            : {
                ...row,
                mpn: candidate.mpn,
                manufacturer: candidate.manufacturer || "",
              });
          const sameSourceDecisionIds = new Set(
            Array.from(recordById.values())
              .filter((record) => record.part_a.trim().toLowerCase() === currentMpn)
              .map((record) => record.id || record.decision_id),
          );
          initialUsedDecisionIds = initialUsedDecisionIds.filter((id) => !sameSourceDecisionIds.has(id));
          initialUsedDecisionIds.push(selectedDecision.id);
          initialAppliedCandidates[selectedDecision.id] = candidate.mpn;
        }
      }
      setProjectNameDraft(draftProject);
      setBomNameDraft(draftBom);
      setRevisionDraft(revisionCheck.suggested_revision);
      setBomEditorRows(initialRows);
      setUsedDecisionIds(initialUsedDecisionIds);
      setDecisionCandidateSelection(initialCandidateSelection);
      setDecisionAppliedCandidates(initialAppliedCandidates);
      setRevisionDecisionRecords(Array.from(recordById.values()));
      setCarriedDecisionLabels(automaticCarryLabels);
      setBomEditorOpen(true);
    } catch (err) {
      setRevisionError(err instanceof Error ? err.message : "Saved BOM details could not be loaded.");
    }
  }, [ensureFullReport, decisions, report, requestedSupplyPlan, session]);

  useEffect(() => {
    const reportMatchesRoute = report
      && String(report.analysis_id || report.id || "") === String(params.id || "");
    if ((!requestedApplyDecisionIds.length && !requestedOpenRevision) || !session || !reportMatchesRoute || !decisionHistoryLoaded) return;
    const requestKey = `${String(params.id || "")}:${requestedApplyDecisionIds.join(",")}:${requestedCostDecisionIds.join(",")}:${requestedOpenRevision}:${requestedSupplyPlan}`;
    if (openedDecisionRequest.current === requestKey) return;
    openedDecisionRequest.current = requestKey;
    void openBomEditor(requestedApplyDecisionIds, requestedCostDecisionIds);
  }, [decisionHistoryLoaded, openBomEditor, params.id, report, requestedApplyDecisionIds.join(","), requestedCostDecisionIds.join(","), requestedOpenRevision, requestedSupplyPlan, session]);

  function applyDecisionCandidate(decision: DecisionRecord, candidateMpnValue?: string) {
    const currentMpn = decision.part_a.trim().toLowerCase();
    const candidates = getDecisionCandidates(decision);
    const selectedMpn = String(
      candidateMpnValue
      || decisionCandidateSelection[decision.id]
      || (candidates.length === 1 ? candidates[0].mpn : ""),
    ).trim();
    const candidate = candidates.find((item) => item.mpn.toLowerCase() === selectedMpn.toLowerCase());
    if (!candidate || candidate.mpn.toLowerCase() === currentMpn) {
      setRevisionError("This decision does not contain a distinct replacement part number.");
      return;
    }
    const previouslyAppliedMpn = decisionAppliedCandidates[decision.id] || "";
    const rowToReplace = previouslyAppliedMpn || currentMpn;
    const rowIndex = bomEditorRows.findIndex((row) => row.mpn.trim().toLowerCase() === rowToReplace.toLowerCase());
    if (rowIndex < 0) {
      setRevisionError(`The current part ${decision.part_a} is not present in this saved BOM revision.`);
      return;
    }
    if (bomEditorRows.some((row, index) => index !== rowIndex && row.mpn.trim().toLowerCase() === candidate.mpn.toLowerCase())) {
      setRevisionError(`The candidate ${candidate.mpn} is already present in this BOM revision.`);
      return;
    }
    setBomEditorRows((current) => current.map((row, index) => index !== rowIndex
      ? row
      : {
          ...row,
          mpn: candidate.mpn,
          manufacturer: candidate.manufacturer || "",
        }));
    setRevisionError("");
    setRevisionNotice("Applied an alternate to the revision draft. The source report stays unchanged.");
    const decisionsForPart = new Set(
      revisionDecisionRecords
        .filter((item) => item.part_a.trim().toLowerCase() === currentMpn)
        .map((item) => item.id || item.decision_id),
    );
    // The chosen alternate can be put into the draft, but the source report's
    // approval is not an approval for this new revision.
    setUsedDecisionIds((current) => [
      ...current.filter((id) => !decisionsForPart.has(id)),
      decision.id,
    ]);
    setDecisionCandidateSelection((current) => ({ ...current, [decision.id]: candidate.mpn }));
    setDecisionAppliedCandidates((current) => {
      const next = { ...current };
      decisionsForPart.forEach((id) => { delete next[id]; });
      next[decision.id] = candidate.mpn;
      return next;
    });
  }

  function applyAllApprovedAlternates() {
    const rows = [...bomEditorRows];
    const applied = { ...decisionAppliedCandidates };
    const selected = { ...decisionCandidateSelection };
    const used = new Set(usedDecisionIds);
    const currentRecordIds = new Set(decisions.map((decision) => String(decision.id || decision.decision_id || "")));
    const approvals = revisionDecisionRecords.filter((decision) =>
      decision.decision === "approve_alternate"
      && currentRecordIds.has(String(decision.id || decision.decision_id || "")),
    );
    let count = 0;
    let skipped = 0;
    for (const decision of approvals) {
      const id = String(decision.id || decision.decision_id || "");
      const candidates = getDecisionCandidates(decision);
      const candidate = candidates.find((item) => item.mpn.toLowerCase() === String(selected[id] || "").toLowerCase())
        || candidates.find((item) => item.mpn.toLowerCase() === decision.part_b.trim().toLowerCase())
        || candidates[0];
      if (!id || !candidate) { skipped += 1; continue; }
      const currentMpn = applied[id] || decision.part_a;
      const rowIndex = rows.findIndex((row) => row.mpn.trim().toLowerCase() === currentMpn.trim().toLowerCase());
      if (rowIndex < 0 || candidate.mpn.trim().toLowerCase() === decision.part_a.trim().toLowerCase()) { skipped += 1; continue; }
      if (applied[id] && rows[rowIndex].mpn.trim().toLowerCase() === candidate.mpn.trim().toLowerCase()) continue;
      if (rows.some((row, index) => index !== rowIndex && row.mpn.trim().toLowerCase() === candidate.mpn.trim().toLowerCase())) { skipped += 1; continue; }
      rows[rowIndex] = { ...rows[rowIndex], mpn: candidate.mpn, manufacturer: candidate.manufacturer || "" };
      selected[id] = candidate.mpn;
      applied[id] = candidate.mpn;
      for (const samePart of approvals) {
        if (samePart.part_a.trim().toLowerCase() === decision.part_a.trim().toLowerCase()) used.delete(String(samePart.id || samePart.decision_id || ""));
      }
      used.add(id);
      count += 1;
    }
    if (!count) {
      setRevisionError("No approved alternates could be applied. Check that each source part is still in the draft and that no replacement MPN is duplicated.");
      setRevisionNotice("");
      return;
    }
    setBomEditorRows(rows);
    setDecisionAppliedCandidates(applied);
    setDecisionCandidateSelection(selected);
    setUsedDecisionIds(Array.from(used));
    setRevisionError("");
    setRevisionNotice(`Applied ${count} approved alternate${count === 1 ? "" : "s"}${skipped ? `; skipped ${skipped} row${skipped === 1 ? "" : "s"} that need review` : ""}.`);
  }

  function openRowComparison(row: EditableBomRow) {
    const source = (report?.parts || []).find((part) =>
      cleanKiCadFieldText(part.MPN || part.mpn || "").trim().toLowerCase() === row.mpn.trim().toLowerCase(),
    );
    setQualificationPart({
      ...(source || {}),
      MPN: row.mpn,
      Manufacturer: row.manufacturer,
      Description: row.description,
      Quantity: row.quantity,
      "Alternate Candidates": source?.["Alternate Candidates"] || source?.alternate_candidates || [],
    });
  }

  async function saveBomRevision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || !report) return;
    const cleanRows = bomEditorRows.filter((row) => row.mpn.trim());
    if (!cleanRows.length) {
      setRevisionError("Keep at least one part with a manufacturer part number.");
      return;
    }
    const plannedApprovals: string[] = [];
    for (const item of revisionSupplyPlan?.selected || []) {
      if (item.mitigation_type !== "live-alternate") continue;
      const original = String(item.mpn || "").trim().toLowerCase();
      const alternate = String(item.recommended_mpn || "").trim().toLowerCase();
      if (!alternate || !cleanRows.some(row => row.mpn.trim().toLowerCase() === alternate)) continue;
      const approval = revisionDecisionRecords.find(record =>
        record.decision === "approve_alternate"
        && String(record.analysis_id || "") === String(report.analysis_id || report.id)
        && record.part_a.trim().toLowerCase() === original
        && getDecisionCandidates(record).some(candidate => candidate.mpn.trim().toLowerCase() === alternate));
      if (!approval) {
        setRevisionError(`Qualify ${String(item.recommended_mpn)} for ${String(item.mpn)} and save an approved EDR before creating this revision, or remove the proposed swap.`);
        return;
      }
      plannedApprovals.push(String(approval.id || approval.decision_id));
    }
    if (!projectNameDraft.trim() || !bomNameDraft.trim() || !revisionDraft.trim()) {
      setRevisionError("Enter a new revision label before saving.");
      return;
    }
    setRevisionBusy(true);
    setRevisionError("");
    setRevisionNotice("");
    setRevisionProgress(null);
    try {
      const revisionCheck = await checkBomRevision(
        session.access_token, projectNameDraft.trim(), bomNameDraft.trim(), revisionDraft.trim(),
      );
      if (!revisionCheck.available) {
        throw new Error(revisionCheck.detail || "This revision already exists. Enter a unique revision name.");
      }
      const currentMpns = new Set(cleanRows.map((row) => row.mpn.trim().toLowerCase()));
      const decisionById = new Map<string, DecisionRecord>(
        revisionDecisionRecords.map((decision): [string, DecisionRecord] => [decision.id || decision.decision_id, decision]),
      );
      const revisionDecisionIsStillUsed = (decisionId: string) => {
        const decision = decisionById.get(decisionId);
        if (!decision) return false;
        const sourceMpn = decision.part_a.trim().toLowerCase();
        const presentCandidates = getDecisionCandidates(decision).filter((candidate) =>
          currentMpns.has(candidate.mpn.trim().toLowerCase()),
        );
        return Boolean(sourceMpn && !currentMpns.has(sourceMpn) && presentCandidates.length === 1);
      };
      const validUsedDecisionIds = [...new Set([...usedDecisionIds, ...plannedApprovals])].filter(revisionDecisionIsStillUsed);
      const header = ["MPN", "Manufacturer", "Description", "Parent MPN", "Line Type", "Quantity"];
      const lines = [
        header.map(csvCell).join(","),
        ...cleanRows.map((row) => [
          row.mpn,
          row.manufacturer,
          row.description,
          row.parentMpn,
          row.lineType,
          row.quantity,
        ].map(csvCell).join(",")),
      ];
      const filename = `${bomNameDraft.trim().replace(/[^a-z0-9-_]+/gi, "-")}-rev-${revisionDraft.trim()}.csv`;
      const file = new File([lines.join("\r\n")], filename, { type: "text/csv" });
      const preview = await validateBom(file, session.access_token);
      if (!preview.can_analyze) {
        throw new Error(preview.errors?.[0] || "The edited BOM did not pass validation.");
      }
      const jobId = globalThis.crypto.randomUUID();
      setRevisionProgress({
        job_id: jobId,
        status: "running",
        stage: "normalizing",
        processed: 0,
        total: cleanRows.length,
        percent: 0,
        status_message: "Starting live analysis for the new BOM revision…",
        eta_seconds: null,
      });
      const created = await analyzeBom(file, session.access_token, {
        projectName: projectNameDraft.trim(),
        bomName: bomNameDraft.trim(),
        revision: revisionDraft.trim(),
        sourceAnalysisId: String(report.analysis_id || report.id),
        forceSupplierRefresh,
        usedDecisionIds: validUsedDecisionIds,
      }, jobId, setRevisionProgress);
      await new Promise((resolve) => window.setTimeout(resolve, 400));
      setBomEditorOpen(false);
      router.push(`/reports/${encodeURIComponent(created.analysis_id)}`);
    } catch (err) {
      setRevisionError(err instanceof Error ? err.message : "The new BOM revision could not be analyzed.");
    } finally {
      setRevisionBusy(false);
    }
  }

  const currentAnalysisId = String(report?.analysis_id || report?.id || "");
  const deferredRequests = report?.supplier_pipeline?.deferred_requests ?? Object.values(report?.supplier_pipeline?.providers || {})
    .flatMap((stages) => Object.values(stages))
    .reduce((total, counts) => total + (counts.locally_deferred || 0), 0);
  useEffect(() => {
    setSupplierRuntime(undefined);
    setTelemetryOpen(false);
  }, [params.id, session?.access_token]);
  useEffect(() => {
    if (!session || !report?.supplier_pipeline || report.supplier_runtime ||
        (!telemetryOpen && !deferredRequests)) return;
    let active = true;
    void fetchSupplierRuntime(session.access_token)
      .then(value => { if (active) setSupplierRuntime(value); })
      .catch(() => { /* Live quota status is optional for the saved report. */ });
    return () => { active = false; };
  }, [session, report?.supplier_pipeline, report?.supplier_runtime, telemetryOpen, deferredRequests]);
  const digikeyRuntime = (report?.supplier_runtime || supplierRuntime)?.digikey;
  const notice = supplierReportNotice(digikeyRuntime?.cooldown_until, deferredRequests, noticeNow);
  const currentDecisionIds = new Set(decisions.map((decision) => String(decision.id || decision.decision_id || "")).filter(Boolean));
  const approvedCurrentAlternates = revisionDecisionRecords.filter((decision) =>
    decision.decision === "approve_alternate"
    && currentDecisionIds.has(String(decision.id || decision.decision_id || "")),
  );
  const approvedAlternatesReadyCount = approvedCurrentAlternates.filter((decision) => {
    const id = String(decision.id || decision.decision_id || "");
    const replacement = decisionAppliedCandidates[id] || "";
    return bomEditorRows.some((row) => row.mpn.trim().toLowerCase() === decision.part_a.trim().toLowerCase())
      && (!replacement || !bomEditorRows.some((row) => row.mpn.trim().toLowerCase() === replacement.toLowerCase()));
  }).length;

  useEffect(() => {
    const until = Date.parse(digikeyRuntime?.cooldown_until || "");
    if (!Number.isFinite(until)) return;
    let active = true;
    const remaining = until - Date.now();
    const timer = window.setTimeout(() => {
      setNoticeNow(Date.now());
      if (remaining > 0 && session && discoveryId) {
        void fetchReport(discoveryId, session.access_token).then(updated => {
          if (active) { fullReportCache.current = null; setReport(current => String(current?.analysis_id || current?.id) === discoveryId ? updated : current); }
        }).catch(() => { /* Keep the saved report available. */ });
      }
    }, Math.min(Math.max(0, remaining) + 250, 2147483647));
    return () => { active = false; window.clearTimeout(timer); };
  }, [digikeyRuntime?.cooldown_until, session, discoveryId]);

  useReleaseTiming("/reports/" + String(params.id || ""), Boolean(report));
  useWorkspaceDetailTiming("report-components", Boolean(report && !report.dashboard_preview));
  if (!session) return null;

  const meta = {
    ...PAGE_META.ei,
    title: report?.filename && userFacingLabel(report.filename, "")
      ? `Report · ${userFacingLabel(report.filename, "Saved analysis")}`
      : PAGE_META.ei.title,
  };
  const legacyKiCadMetadataCount = (report?.parts || []).filter((part) =>
    [part.MPN, part.mpn, part.Manufacturer, part.manufacturer].some((value) =>
      /BoardText\(value=[\s\S]*?Vector2\(/.test(String(value || "")),
    ),
  ).length;
  const chronologicalReportRevisions = [...reportRevisions].sort((a, b) => new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime());
  const latestReportRevision = chronologicalReportRevisions.at(-1);
  const comparisonBaseRevision = chronologicalReportRevisions.at(-2);
  const exportRevisionSelectorValue = reportBuilderConfig.scope === "compare" ? "__compare__" : sourceReportId;

  function selectExportRevision(value: string) {
    if (value === "__compare__" && comparisonBaseRevision && latestReportRevision) {
      setSourceReportId(comparisonBaseRevision.id);
      setComparisonReportId(latestReportRevision.id);
      setReportBuilderConfig((current) => ({
        ...current,
        scope: "compare",
        format: current.format === "csv" ? "xlsx" : current.format,
      }));
      return;
    }
    setSourceReportId(value);
    setComparisonReportId("");
    setReportBuilderConfig((current) => ({ ...current, scope: "single" }));
  }

  return (
    <Shell session={session}>
      <PageHeader
        meta={meta}
        record
        actions={
          <>
            <SecondaryLink href="/bom-analyzer">New analysis</SecondaryLink>
            <button
              type="button"
              className="cv-button secondary"
              onClick={() => void openBomEditor()}
              disabled={!report}
            >
              Edit BOM / new revision
            </button>
            {!notice && (
              <button type="button" className="cv-button secondary"
                onClick={() => void openBomEditor(undefined, undefined, true)} disabled={!report}>
                Re-verify
              </button>
            )}
            <button
              type="button"
              className="cv-button secondary"
              onClick={() => setFullTableOpen(true)}
              disabled={!report}
            >
              View Full BOM Table
            </button>
            <SecondaryLink href={`/reports/${encodeURIComponent(String(params.id))}?panel=decisions`}>
              BOM decisions
            </SecondaryLink>
          </>
        }
      />

      {report?.primary_recovery && !report.primary_recovery.source_report_id ? (
        <section className="cv-card pad" role="status" style={{ marginBottom: 14 }}>
          <strong>Deferred supplier checks</strong>
          <p className="cv-card-subtitle">
            {recoveryState === "complete" ? "A recovered revision is ready."
              : recoveryState === "unavailable" ? "Automatic recovery is unavailable. Re-verify when capacity is available."
              : `${report.primary_recovery.pending_identities ?? ""} unique parts are queued for background recovery.`}
            {report.primary_recovery.retry_at ? ` Next retry after ${new Date(report.primary_recovery.retry_at).toLocaleString()}.` : ""}
          </p>
          {report.primary_recovery.report_id && (
            <SecondaryLink href={`/reports/${encodeURIComponent(report.primary_recovery.report_id)}`}>Open recovered revision</SecondaryLink>
          )}
        </section>
      ) : null}

      {notice ? (
        <section className="cv-card pad" role="status" style={{ marginBottom: 14, background: "#fffbeb", borderColor: "#fde68a" }}>
          <strong>{notice.kind === "cooldown" ? "DigiKey checks are temporarily paused" : "Supplier evidence may be incomplete"}</strong>
          <p className="cv-card-subtitle">
            {notice.kind === "cooldown"
              ? `Try re-verifying after ${new Date(notice.until).toLocaleString()}. The saved report remains available.`
              : "Some supplier checks were deferred when this report was saved. Re-verify to request fresh evidence."}
          </p>
          {!["queued", "waiting"].includes(recoveryState || "") && (
            <button type="button" className="cv-button secondary" disabled={notice.kind === "cooldown"}
              onClick={() => void openBomEditor(undefined, undefined, true)}>
              Re-verify
            </button>
          )}
        </section>
      ) : null}

      {report?.alternate_discovery && report.alternate_discovery.status !== "complete" ? (
        <section className="cv-card pad" role="status" style={{ marginBottom: 14 }}>
          <strong>Alternate discovery</strong>
          <p className="cv-card-subtitle">
            {report.alternate_discovery.status === "waiting"
              ? `The report is ready. Interrupted alternate searches are waiting for a supplier retry · ${report.alternate_discovery.processed}/${report.alternate_discovery.total} unique parts.`
              : report.alternate_discovery.status === "pending" || report.alternate_discovery.status === "running"
              ? `The report is ready. Searching alternates in the background · ${report.alternate_discovery.processed}/${report.alternate_discovery.total} unique parts.`
              : "Alternate discovery is incomplete. Review the saved evidence before relying on candidate coverage."}
          </p>
        </section>
      ) : null}

      {report?.supplier_pipeline && session.platform_role === "admin" ? (
        <details className="cv-card pad" style={{ marginBottom: 14 }} onToggle={event => setTelemetryOpen(event.currentTarget.open)}>
          <summary style={{ cursor: "pointer", fontWeight: 600 }}>Supplier analysis telemetry</summary>
          <p className="cv-card-subtitle" style={{ marginTop: 8 }}>
            {Object.entries(report.supplier_pipeline.stage_ms || {}).map(([stage, ms]) =>
              `${stage}: ${(ms / 1000).toFixed(1)}s`).join(" · ")}
          </p>
          {report.supplier_pipeline.primary_bom ? (
            <p className="cv-card-subtitle">
              {report.supplier_pipeline.primary_bom.rows} rows · {report.supplier_pipeline.primary_bom.unique_identities} unique identities · {report.supplier_pipeline.primary_bom.duplicate_rows} duplicate rows
            </p>
          ) : null}
          <p className="cv-card-subtitle">
            {digikeyRuntime?.reset_at
              ? `Last recorded DigiKey ${digikeyRuntime.window || "quota"} reset: ${new Date(digikeyRuntime.reset_at).toISOString()} (${digikeyRuntime.source === "reset_time_header" ? "provider timestamp" : "estimated from provider seconds"}).`
              : "No DigiKey provider reset timestamp has been recorded."}
            {digikeyRuntime?.retry_at ? ` Local retry allowed after ${new Date(digikeyRuntime.retry_at).toISOString()}.` : ""}
          </p>
          {Object.entries(report.supplier_pipeline.providers || {}).map(([provider, stages]) => (
            <div key={provider} className="cv-card-subtitle" style={{ marginTop: 6 }}>
              <strong>{provider}</strong>{" · "}
              {Object.entries(stages).map(([stage, counts]) =>
                `${stage}: ${counts.http_requests || 0} requests, ${counts.cache_hit || 0} cache hits, ${counts.rate_limited || 0} HTTP 429s` +
                (counts.locally_deferred ? `, ${counts.locally_deferred} locally deferred` : "")
              ).join(" | ")}
              {stages.primary?.lookup_started != null || stages.primary?.lookup_skipped_by_policy ? (
                <div>
                  Exact lookups: {stages.primary.lookup_started || 0} ·
                  {" "}{stages.primary.lookup_available || 0} available ·
                  {" "}{stages.primary.lookup_part_not_found || 0} not found ·
                  {" "}{stages.primary.lookup_provider_error || 0} provider errors ·
                  {" "}{stages.primary.lookup_timeout || 0} timeouts ·
                  {" "}{stages.primary.lookup_rate_limited || 0} rate limited ·
                  {" "}{stages.primary.lookup_not_configured || 0} unconfigured ·
                  {" "}{stages.primary.lookup_skipped_by_policy || 0} skipped by policy
                  {stages.primary.lookup_local_cooldown || stages.primary.lookup_local_queue ? (
                    <> · {stages.primary.lookup_local_cooldown || 0} cooldown · {stages.primary.lookup_local_queue || 0} local queue</>
                  ) : null}
                </div>
              ) : null}
              {Object.entries(stages).map(([stage, counts]) => (
                counts.http_status || counts.transport_errors ? (
                  <div key={stage}>
                    {stage} HTTP statuses: {Object.entries(counts.http_status || {}).map(([status, count]) => `${status} × ${count}`).join(" · ") || "none"}
                    {counts.transport_errors ? ` · ${counts.transport_errors} transport errors` : ""}
                  </div>
                ) : null
              ))}
            </div>
          ))}
        </details>
      ) : null}

      {decisionToast ? <div className="cv-decision-toast" role="status" aria-live="polite">{decisionToast}</div> : null}

      {error ? (
        <div className="cv-error" role="alert">
          This saved report could not be opened. {error} <Link href="/reports">Return to saved reports</Link>
        </div>
      ) : null}
      {revisionError && !bomEditorOpen ? (
        <div className="cv-error" role="alert" style={{ marginBottom: 14 }}>
          The revision draft could not be prepared. {revisionError} You can open “Edit BOM / new revision” to review it manually.
        </div>
      ) : null}

      {legacyKiCadMetadataCount > 0 ? (
        <section className="cv-card pad" role="alert" data-testid="legacy-kicad-bom-warning" style={{ borderColor: "#f0bb72", background: "#fffaf1", marginBottom: 14 }}>
          <div className="cv-eyebrow">BOM identity needs correction</div>
          <h2 className="cv-card-title" style={{ marginTop: 4 }}>This report contains KiCad text-object metadata</h2>
          <p className="cv-card-subtitle" style={{ marginTop: 6 }}>
            {legacyKiCadMetadataCount} component row(s) contain older KiCad text-object data in the part number or manufacturer. Cadivor recovered the visible field text for review, but the supplier checks in this saved analysis used the malformed value. Open “Edit BOM / new revision” to verify the recovered part numbers and rerun supplier checks before using the results.
          </p>
          <button type="button" className="cv-button primary" style={{ marginTop: 12 }} onClick={() => void openBomEditor()}>
            Review values and rerun checks
          </button>
        </section>
      ) : null}

      {bomEditorOpen ? (
        <div
          className="cv-modal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !revisionBusy) setBomEditorOpen(false);
          }}
        >
          <section className="cv-modal-card cv-bom-editor-modal" role="dialog" aria-modal="true" aria-labelledby="bom-editor-title">
            <div className="cv-modal-heading">
              <div>
                <div className="cv-eyebrow">BOM revision editor</div>
                <h2 id="bom-editor-title">Edit BOM and create a new revision</h2>
                <p>The current saved report stays unchanged. Cadivor validates and re-analyzes this part list as a new revision. Earlier decisions carry forward for context only; reapproval is required for the new revision.</p>
              </div>
              <span className="cv-badge blue">New revision</span>
            </div>
            <form className="cv-bom-editor-form" onSubmit={saveBomRevision}>
              <div className="cv-form-grid cv-form-grid-two">
                <div className="cv-field">
                  <span>Project</span>
                  <input value={projectNameDraft} readOnly aria-label="Project for this revision" />
                </div>
                <div className="cv-field">
                  <span>BOM</span>
                  <input value={bomNameDraft} readOnly aria-label="BOM for this revision" />
                </div>
                <label className="cv-field">
                  <span>New revision</span>
                  <input value={revisionDraft} onChange={(event) => { setRevisionDraft(event.target.value); setRevisionError(""); }} maxLength={80} required />
                </label>
              </div>
              <p className="cv-small-note" style={{ margin: "8px 0 12px" }}>
                Rename or move this BOM from Manage saved BOMs. New revisions stay attached to the same project and BOM history.
              </p>
              {forceSupplierRefresh ? (
                <p className="cv-small-note" role="status">
                  Re-verification requests fresh supplier evidence for the new revision. DigiKey is checked for missing or unresolved parts. This uses live API quota.
                </p>
              ) : null}

              {carriedDecisionLabels.length ? (
                <div className="cv-success-note" role="status" style={{ margin: "10px 0 14px" }}>
                  <strong>Prior decisions carried forward as context:</strong>{" "}
                  {carriedDecisionLabels.map((item) => item.label).join(" · ")}. Review each BOM line before saving. These records do not approve the alternate for this revision; create a new decision after the revision is analyzed.
                </div>
              ) : null}

              {approvedAlternatesReadyCount > 0 ? (
                <div className="cv-revision-approved-banner" role="status">
                  <div><strong>{approvedAlternatesReadyCount} approved alternate decision{approvedAlternatesReadyCount === 1 ? "" : "s"} ready to apply to Revision {revisionDraft}</strong><span>Each approved MPN and manufacturer can be copied into this draft before its fresh analysis.</span></div>
                  <button type="button" className="cv-button primary" onClick={applyAllApprovedAlternates} disabled={revisionBusy}>Apply All Approved Alternates</button>
                </div>
              ) : null}

              {revisionCostDecisions.length || revisionCostPlanMissing ? (
                <section className="cv-card pad cv-revision-cost-plan" aria-label="Selected cost optimization plan">
                  <h3 className="cv-card-title">Selected Cost Optimization plan</h3>
                  <p className="cv-card-subtitle">These saved sourcing and price-break choices are attached to this revision workflow with their review rationale. They do not change BOM quantities or supplier records; approved alternate MPN changes are shown in the BOM rows above.</p>
                  {revisionCostDecisions.length ? <div className="cv-revision-cost-plan-list">{revisionCostDecisions.map((decision) => (
                    <article key={decision.id}>
                      <div><strong>{decision.part_number || "Part"}{decision.recommended_part_number && decision.recommended_part_number !== decision.part_number ? ` → ${decision.recommended_part_number}` : ""}</strong><span>{decision.recommended_supplier || "Supplier not recorded"} · {decision.title || "Cost optimization"}</span></div>
                      <strong className="cv-revision-cost-plan-savings">{decision.currency || ""} {Number(decision.estimated_net_savings || 0).toFixed(2)}</strong>
                      <small>{decision.rationale || "No rationale recorded."}</small>
                    </article>
                  ))}</div> : null}
                  {revisionCostPlanMissing ? <div className="cv-error" role="alert">{revisionCostPlanMissing} selected cost decision{revisionCostPlanMissing === 1 ? " was" : "s were"} not available to preload. Reopen the Cost Optimization plan and try again.</div> : null}
                </section>
              ) : null}

              {revisionSupplyPlan?.selected?.length ? (
                <section className="cv-card pad cv-revision-cost-plan cv-revision-supply-plan" aria-label="Selected supply mitigation plan">
                  <h3 className="cv-card-title">What-If supply mitigation plan</h3>
                  <p className="cv-card-subtitle">These choices were recorded in the source revision&apos;s Engineering Decision history and are carried here for review. Previously approved alternates are preloaded; selected live drop-in candidates are prefilled as draft changes and still require engineering approval before release. Distributor and manual stock choices do not change the BOM part number.</p>
                  <div className="cv-revision-cost-plan-list">
                    {revisionSupplyPlan.selected.map((item, index) => (
                      <article key={`${String(item.mpn || "part")}-${index}`}>
                        <div>
                          <strong>{String(item.mpn || "Part")}{item.recommended_mpn && String(item.recommended_mpn).toLowerCase() !== String(item.mpn || "").toLowerCase() ? ` → ${String(item.recommended_mpn)}` : ""}</strong>
                          <span>{String(item.supplier || item.mitigation || "Selected mitigation")} · {String(item.mitigation_type || "Supply source")}</span>
                        </div>
                        <strong className="cv-revision-cost-plan-savings">{item.available_stock === undefined ? "Stock n/r" : `${Number(item.available_stock || 0).toLocaleString()} units`}</strong>
                        <small>{String(item.rationale || "Confirm the saved source evidence before release.")}</small>
                        {item.mitigation_type === "live-alternate" ? (
                          <button type="button" className="cv-button small secondary" onClick={() => {
                            const original = String(item.mpn || "").trim().toLowerCase();
                            const source = (report?.parts || []).find(part => String(part.MPN || part.mpn || "").trim().toLowerCase() === original);
                            setQualificationPart({ ...(source || {}), MPN: String(item.mpn || ""),
                              Manufacturer: String(item.manufacturer || source?.Manufacturer || ""),
                              "Alternate Candidates": [{ "Alternative Part": String(item.recommended_mpn || ""),
                                Manufacturer: String(item.recommended_manufacturer || "") }] });
                          }}>Qualify proposed alternate</button>
                        ) : null}
                      </article>
                    ))}
                  </div>
                </section>
              ) : null}

              {revisionDecisionRecords.some((decision) => decision.decision !== "reject_alternate" && getDecisionCandidates(decision).length > 0) ? (
                <section className="cv-card pad" style={{ margin: "14px 0", background: "#f8fbff" }}>
                  <h3 className="cv-card-title">Choose replacement options for this revision</h3>
                  <p className="cv-card-subtitle">A decision can include multiple approved alternatives. Choose one option for each source part in this BOM revision. You can apply replacements for different source parts in the same revision. The source report stays unchanged, and creating a revision does not independently qualify a part.</p>
                  <div style={{ display: "grid", gap: 8, marginTop: 10 }}>
                    {revisionDecisionRecords
                      .filter((decision) => decision.decision !== "reject_alternate" && getDecisionCandidates(decision).length > 0)
                      .map((decision) => {
                        const candidates = getDecisionCandidates(decision);
                        const selectedMpn = decisionCandidateSelection[decision.id]
                          || (candidates.length === 1 ? candidates[0]?.mpn || "" : "");
                        const appliedMpn = decisionAppliedCandidates[decision.id] || "";
                        const rowToReplace = appliedMpn || decision.part_a;
                        const sourcePresent = bomEditorRows.some(
                          (row) => row.mpn.trim().toLowerCase() === rowToReplace.trim().toLowerCase(),
                        );
                        const selectedCandidateInDraft = selectedMpn && bomEditorRows.some(
                          (row) => row.mpn.trim().toLowerCase() === selectedMpn.toLowerCase(),
                        );
                        const alreadyApplied = Boolean(appliedMpn && selectedMpn.toLowerCase() === appliedMpn.toLowerCase());
                        const canApply = Boolean(selectedMpn && sourcePresent && !alreadyApplied && !selectedCandidateInDraft);
                        const alternativeLabel = candidates.map((candidate) => candidate.manufacturer
                          ? `${candidate.mpn} · ${candidate.manufacturer}`
                          : candidate.mpn).join("; ");
                        return (
                          <div key={decision.id} style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
                            <span style={{ flex: "1 1 260px", minWidth: 0 }}>
                              <strong>{decision.part_a}</strong> → {candidates.length > 1 ? `${candidates.length} alternatives` : <strong>{candidates[0]?.mpn || decision.part_b}</strong>}
                              <span className="cv-small-note" style={{ display: "block" }}>{alternativeLabel} · {decision.reviewer} · {decision.decision === "approve_alternate" ? "Approved" : "Not approved"}</span>
                            </span>
                            {candidates.length > 1 ? (
                              <fieldset className="cv-qualification-checks" style={{ flex: "1 1 260px" }}>
                                <legend>Set Primary MPN</legend>
                                {candidates.map((candidate) => <label key={candidate.mpn}>
                                  <input type="radio" name={`primary-${decision.id}`}
                                    checked={selectedMpn.toLowerCase() === candidate.mpn.toLowerCase()}
                                    onChange={() => {
                                      setDecisionCandidateSelection(current => ({ ...current, [decision.id]: candidate.mpn }));
                                      applyDecisionCandidate(decision, candidate.mpn);
                                    }} />
                                  Set Primary MPN: {candidate.mpn}
                                </label>)}
                                {selectedMpn ? <small>Other approved candidates remain linked as AVL backups.</small> : null}
                              </fieldset>
                            ) : <span className="cv-small-note">One available candidate</span>}
                            <button
                              type="button"
                              className="cv-button small secondary"
                              onClick={() => applyDecisionCandidate(decision, selectedMpn)}
                              disabled={!canApply}
                            >
                              {alreadyApplied ? "In draft · prior approval does not transfer" : selectedCandidateInDraft ? "Already in this BOM" : !sourcePresent ? "Source part missing" : !selectedMpn ? "Choose an option" : appliedMpn ? "Change selected option" : decision.decision === "approve_alternate" ? "Use candidate · reapproval required" : "Use candidate for evaluation"}
                            </button>
                          </div>
                        );
                      })}
                  </div>
                </section>
              ) : null}

              <div className="cv-small-note" style={{ margin: "10px 0" }}>
                Creating a revision runs a new analysis and counts toward your workspace plan. If a one-time report is required, Cadivor will show that requirement before saving the analysis.
              </div>
              {revisionBusy && revisionProgress ? (
                <div className="cv-qualification-analysis-progress" role="status" aria-live="polite">
                  <strong>{revisionProgress.status_message || "Analyzing the new BOM revision…"}</strong>
                  <div className="cv-qualification-progress-track" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.max(0, Math.min(100, revisionProgress.percent))} aria-label="New revision analysis progress"><span style={{ width: `${Math.max(0, Math.min(100, revisionProgress.percent))}%` }} /></div>
                  <div className="cv-qualification-progress-meta"><b>{Math.max(0, Math.min(100, Math.round(revisionProgress.percent)))}%</b><span>{revisionProgress.processed} of {revisionProgress.total} parts checked</span>{revisionProgress.eta_seconds && revisionProgress.eta_seconds > 0 ? <span>About {Math.ceil(revisionProgress.eta_seconds)} sec remaining</span> : null}</div>
                  <div className="cv-qualification-milestones"><span className={revisionProgress.stage === "normalizing" ? "active" : "complete"}>1. Normalize part identities</span><span className={revisionProgress.stage === "suppliers" ? "active" : ["finalizing", "complete"].includes(revisionProgress.stage) ? "complete" : ""}>2. Verify supplier evidence</span><span className={["finalizing", "complete"].includes(revisionProgress.stage) ? "active" : ""}>3. Recalculate risk and health</span></div>
                </div>
              ) : null}
              <div className="cv-table-wrap cv-bom-revision-table-wrap">
                <table className="cv-table cv-bom-revision-table">
                  <colgroup>
                    <col className="cv-bom-col-mpn" />
                    <col className="cv-bom-col-manufacturer" />
                    <col className="cv-bom-col-description" />
                    <col className="cv-bom-col-parent" />
                    <col className="cv-bom-col-line-type" />
                    <col className="cv-bom-col-quantity" />
                    <col className="cv-bom-col-actions" />
                  </colgroup>
                  <thead><tr><th>MPN</th><th>Manufacturer</th><th>Description</th><th>Parent MPN</th><th>Line type</th><th>Quantity</th><th>Actions</th></tr></thead>
                  <tbody>
                    {bomEditorRows.map((row, index) => {
                      const approvalForSource = approvedCurrentAlternates.find((decision) => decision.part_a.trim().toLowerCase() === row.mpn.trim().toLowerCase());
                      const approvalForReplacement = approvedCurrentAlternates.find((decision) => decisionAppliedCandidates[String(decision.id || decision.decision_id || "")]?.trim().toLowerCase() === row.mpn.trim().toLowerCase());
                      const rowApproval = approvalForReplacement || approvalForSource;
                      const rowApprovalId = String(rowApproval?.id || rowApproval?.decision_id || "");
                      const selectedAlternateMpn = rowApproval ? decisionCandidateSelection[rowApprovalId] || rowApproval.part_b : "";
                      const wasReplacedViaEdr = Boolean(approvalForReplacement);
                      const replacementAlreadyInDraft = Boolean(selectedAlternateMpn && bomEditorRows.some((item, otherIndex) => otherIndex !== index && item.mpn.trim().toLowerCase() === selectedAlternateMpn.trim().toLowerCase()));
                      return (
                      <tr key={`bom-edit-${index}`} className={wasReplacedViaEdr ? "cv-revision-row-replaced" : ""}>
                        <td><input aria-label={`Part number row ${index + 1}`} value={row.mpn} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, mpn: event.target.value } : item))} /></td>
                        <td><input aria-label={`Manufacturer row ${index + 1}`} value={row.manufacturer} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, manufacturer: event.target.value } : item))} /></td>
                        <td><input aria-label={`Description row ${index + 1}`} value={row.description} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, description: event.target.value } : item))} /></td>
                        <td><input aria-label={`Parent MPN row ${index + 1}`} value={row.parentMpn} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, parentMpn: event.target.value } : item))} /></td>
                        <td><input aria-label={`Line type row ${index + 1}`} value={row.lineType} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, lineType: event.target.value } : item))} /></td>
                        <td><input aria-label={`Quantity row ${index + 1}`} type="number" min="0" step="1" value={row.quantity} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, quantity: event.target.value } : item))} /></td>
                        <td className="cv-revision-row-actions">
                          <div className="cv-revision-row-actions-inner">
                            {wasReplacedViaEdr ? <span className="cv-revision-replaced-badge">Replaced via EDR</span> : approvalForSource ? <button type="button" className="cv-button small secondary" onClick={() => applyDecisionCandidate(approvalForSource, selectedAlternateMpn)} disabled={revisionBusy || replacementAlreadyInDraft}>{replacementAlreadyInDraft ? "Already in this BOM" : `Swap to ${selectedAlternateMpn}`}</button> : <button type="button" className="cv-button small secondary" onClick={() => openRowComparison(row)} disabled={revisionBusy}>Compare (1–3)</button>}
                            <button type="button" className="cv-button small" onClick={() => setBomEditorRows((current) => current.filter((_, i) => i !== index))} disabled={revisionBusy}>Remove</button>
                          </div>
                        </td>
                      </tr>
                    );})}
                  </tbody>
                </table>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginTop: 12 }}>
                <button type="button" className="cv-button secondary" onClick={() => setBomEditorRows((current) => [...current, { mpn: "", manufacturer: "", description: "", parentMpn: "", lineType: "", quantity: "1" }])}>Add a part</button>
                <span className="cv-small-note">{bomEditorRows.filter((row) => row.mpn.trim()).length} parts · editing creates a separate saved analysis</span>
              </div>
              {revisionNotice ? <div className="cv-success-note" role="status" style={{ marginTop: 12 }}>{revisionNotice}</div> : null}
              {revisionError ? <div className="cv-error" role="alert" style={{ marginTop: 12 }}>{revisionError}</div> : null}
              <div className="cv-revision-modal-footer">
                <button type="button" className="cv-button secondary" disabled={revisionBusy} onClick={() => setBomEditorOpen(false)}>Cancel</button>
                <button type="submit" className="cv-button primary" disabled={revisionBusy || !bomEditorRows.some((row) => row.mpn.trim())}>
                  {revisionBusy ? "Validating and analyzing…" : "Create new revision and report"}
                </button>
              </div>
            </form>
          </section>
        </div>
      ) : null}

      {qualificationPart ? (
        <div className="cv-modal-backdrop cv-revision-qualification-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setQualificationPart(null); }}>
          <section className="cv-modal-card cv-revision-qualification-modal" role="dialog" aria-modal="true" aria-labelledby="revision-qualification-title">
            <div className="cv-modal-heading">
              <div><div className="cv-eyebrow">QUALIFY A BOM LINE</div><h2 id="revision-qualification-title">Compare alternates for {String(qualificationPart.MPN || "this part")}</h2><p>Record a signed EDR, then return to the revision draft to swap in the approved part.</p></div>
              <button type="button" className="cv-report-close" aria-label="Close alternate comparison" onClick={() => setQualificationPart(null)}>×</button>
            </div>
            <ComponentQualificationWorkflow
              part={qualificationPart}
              analysisId={currentAnalysisId}
              accessToken={session.access_token}
              reviewer={session.email || "Workspace reviewer"}
              onDecisionRecorded={handleDecisionRecorded}
              onClose={() => setQualificationPart(null)}
            />
          </section>
        </div>
      ) : null}

      {detailError ? <p className="cv-error" role="alert">{detailError}</p> : null}
      {report ? (
        <>
          <ReportBentoDashboard
            onRequestFullReport={ensureFullReport}
            onLoadDecisionHistory={() => setHistoryRequested(true)}
            report={report}
            decisions={decisions}
            decisionHistoryRecords={decisionHistoryRecords}
            decisionHistoryLoaded={decisionHistoryLoaded}
            decisionHistoryError={decisionHistoryError}
            initialDecisionPanel={openDecisionPanel}
            accessToken={session?.access_token || ""}
            reviewer={session?.email || "Workspace reviewer"}
            fullTableOpen={fullTableOpen}
            onFullTableClose={() => setFullTableOpen(false)}
            onExport={() => void openReportBuilder()}
            onCompareRevisions={() => void openRevisionCompare()}
            onOpenRevision={(decisionId) => void openBomEditor(decisionId)}
            onOpenReport={(analysisId) => router.push(`/reports/${encodeURIComponent(analysisId)}`)}
            revisions={reportRevisions}
            onDecisionRecorded={handleDecisionRecorded}
          />

          {reportBuilderOpen ? (
            <div className="cv-modal-backdrop cv-report-builder-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget && !exporting) setReportBuilderOpen(false); }}>
              <section className="cv-modal-card cv-report-builder" role="dialog" aria-modal="true" aria-labelledby="report-builder-title">
                <div className="cv-modal-heading">
                  <div>
                    <div className="cv-eyebrow">REPORT BUILDER · STEP {reportBuilderStep} OF 4</div>
                    <h2 id="report-builder-title">Build a report for your team</h2>
                    <p>Prepare an evidence-linked deliverable from {report.bom_name || report.filename || "this BOM"}.</p>
                  </div>
                  <button type="button" className="cv-report-close" aria-label="Close report builder" onClick={() => setReportBuilderOpen(false)} disabled={exporting !== null}>×</button>
                </div>

                <div className="cv-report-builder-progress" aria-label={`Step ${reportBuilderStep} of 4`}>
                  {["Stakeholder", "BOM scope", "Filters", "Output"].map((step, index) => (
                    <button key={step} type="button" className={index + 1 === reportBuilderStep ? "active" : index + 1 < reportBuilderStep ? "complete" : ""} onClick={() => setReportBuilderStep(index + 1)}>
                      <span>{index + 1}</span>{step}
                    </button>
                  ))}
                </div>

                {!reportBuilderLoading && reportRevisions.length ? (
                  <div className="cv-report-revision-selector">
                    <label htmlFor="report-bom-revision"><span>BOM Revision</span>
                      <select id="report-bom-revision" className="cv-input" value={exportRevisionSelectorValue} onChange={(event) => selectExportRevision(event.target.value)}>
                        {chronologicalReportRevisions.map((revision) => <option key={revision.id} value={revision.id}>Revision {revision.revision || "—"}{revision.id === latestReportRevision?.id ? " (Latest)" : ""}</option>)}
                        {comparisonBaseRevision && latestReportRevision ? <option value="__compare__">Revision {comparisonBaseRevision.revision || "—"} → {latestReportRevision.revision || "—"} Comparison</option> : null}
                      </select>
                    </label>
                    <small>{reportBuilderConfig.scope === "compare" ? "The report will compare the selected revision pair." : `The report will use Revision ${reportRevisions.find((revision) => revision.id === sourceReportId)?.revision || report.revision || "—"}.`}</small>
                  </div>
                ) : null}

                {reportBuilderLoading ? (
                  <div className="cv-report-builder-loading" role="status">Loading revisions and saved presets…</div>
                ) : (
                  <>
                    {reportBuilderStep === 1 ? (
                      <div className="cv-report-builder-step">
                        <h3>Select a stakeholder template</h3>
                        <p className="cv-small-note">Each template keeps evidence gaps visible and formats the report for its audience.</p>
                        <div className="cv-report-template-grid">
                          {REPORT_TEMPLATES.map((template) => (
                            <button key={template.id} type="button" className={`cv-report-template-card ${reportBuilderConfig.template === template.id ? "selected" : ""}`} aria-pressed={reportBuilderConfig.template === template.id} onClick={() => updateReportTemplate(template.id)}>
                              <strong>{template.title}</strong>
                              <span>{template.description}</span>
                              <small>{template.formats.map((format) => format.toUpperCase()).join(" · ")}</small>
                            </button>
                          ))}
                        </div>
                        {reportPresets.length ? (
                          <div className="cv-report-presets">
                            <h4>Saved report presets</h4>
                            {reportPresets.map((preset) => (
                              <div className="cv-report-preset-row" key={preset.id}>
                                <div><strong>{preset.name}</strong><small>{preset.config.template} · {preset.config.format.toUpperCase()}</small></div>
                                <div>
                                  <button type="button" className="cv-button secondary compact" onClick={() => { setReportBuilderConfig(preset.config); if (!reportTitleEdited) setReportTitle(defaultReportTitle(report, preset.config.template)); setReportBuilderStep(1); }}>Load</button>
                                  <button type="button" className="cv-button primary compact" disabled={Boolean(exporting) || reportPresetBusy} onClick={() => void onUseReportPreset(preset)}>{exporting === preset.config.format ? "Generating…" : "Use preset"}</button>
                                  <button type="button" className="cv-link-button" disabled={reportPresetBusy} onClick={() => void onDeleteReportPreset(preset.id)}>Delete</button>
                                </div>
                              </div>
                            ))}
                          </div>
                        ) : null}
                      </div>
                    ) : null}

                    {reportBuilderStep === 2 ? (
                      <div className="cv-report-builder-step">
                        <h3>Select BOM scope</h3>
                        <p className="cv-small-note">Choose one saved revision, compare two revisions of the same BOM, or include assembly roll-up findings.</p>
                        <div className="cv-report-scope-options">
                          {([
                            ["single", "One BOM revision", "Generate from a single saved revision."],
                            ["compare", "Compare two revisions", "Show MPN additions, removals, and changes between revisions."],
                            ["rollup", "Multi-level assembly roll-up", "Include parent assemblies and their rolled risk contributors."],
                          ] as Array<[GuidedReportScope, string, string]>).map(([scope, title, description]) => (
                            <label key={scope} className={`cv-report-scope-card ${reportBuilderConfig.scope === scope ? "selected" : ""}`}>
                              <input type="radio" name="report-scope" value={scope} checked={reportBuilderConfig.scope === scope} disabled={scope === "rollup" && !selectedSourceHasHierarchy} onChange={() => updateReportScope(scope)} />
                              <span><strong>{title}</strong><small>{scope === "rollup" && !selectedSourceHasHierarchy ? "This revision has no saved multi-level hierarchy." : description}</small></span>
                            </label>
                          ))}
                        </div>
                        <div className="cv-report-revision-grid">
                          {reportBuilderConfig.scope !== "compare" ? <div><span className="cv-small-note">Selected revision</span><strong>Revision {reportRevisions.find((revision) => revision.id === sourceReportId)?.revision || report.revision || "—"}{sourceReportId === latestReportRevision?.id ? " · Latest" : ""}</strong></div> : null}
                          {reportBuilderConfig.scope === "compare" ? (
                            <label>Compare against
                              <select className="cv-input" value={comparisonReportId} onChange={(event) => setComparisonReportId(event.target.value)}>
                                <option value="">Choose a revision</option>
                                {reportRevisions.filter((revision) => revision.id !== sourceReportId).map((revision) => <option key={revision.id} value={revision.id}>Rev {revision.revision || "—"} · {revision.created_at ? new Date(revision.created_at).toLocaleDateString() : "saved revision"}</option>)}
                              </select>
                            </label>
                          ) : null}
                        </div>
                        {reportBuilderConfig.scope === "compare" && reportRevisions.length < 2 ? <p className="cv-report-builder-note">A comparison needs at least two saved revisions for the same BOM.</p> : null}
                      </div>
                    ) : null}

                    {reportBuilderStep === 3 ? (
                      <div className="cv-report-builder-step">
                        <h3>Apply risk and status filters</h3>
                        <p className="cv-small-note">These filters shape action lists, role reports, and compliance exports. Full raw CSV and the workbook’s Full_BOM_Data tab retain every BOM row.</p>
                        <div className="cv-report-filter-grid">
                          {([
                            ["high_eol", "High risk or EOL / NRND / obsolete", "Critical risks and lifecycle blockers."],
                            ["medium_long_lead", "Medium risk or lead time over 12 weeks", "Parts that may need sourcing follow-up."],
                            ["low_active", "Low risk and active", "Healthy parts with active lifecycle."],
                            ["needs_verification", "Parts needing verification", "Unmatched identity or unresolved supplier evidence."],
                          ] as const).map(([key, title, description]) => (
                            <label key={key} className="cv-report-filter-card">
                              <input type="checkbox" checked={reportBuilderConfig.filters[key]} onChange={(event) => setReportBuilderConfig((current) => ({ ...current, filters: { ...current.filters, [key]: event.target.checked } }))} />
                              <span><strong>{title}</strong><small>{description}</small></span>
                            </label>
                          ))}
                        </div>
                        {["engineering", "procurement", "full"].includes(reportBuilderConfig.template) ? (
                          <details className="cv-report-columns">
                            <summary>Customize additional workbook columns</summary>
                            <div>
                              {REPORT_EXTRA_COLUMNS.map((column) => (
                                <label key={column}><input type="checkbox" checked={reportBuilderConfig.columns.includes(column)} onChange={(event) => setReportBuilderConfig((current) => ({ ...current, columns: event.target.checked ? [...current.columns, column] : current.columns.filter((item) => item !== column) }))} />{column}</label>
                              ))}
                            </div>
                          </details>
                        ) : null}
                      </div>
                    ) : null}

                    {reportBuilderStep === 4 ? (
                      <div className="cv-report-builder-step">
                        <h3>Choose output and generate</h3>
                        <p className="cv-small-note">{REPORT_TEMPLATES.find((item) => item.id === reportBuilderConfig.template)?.title} · {reportBuilderConfig.scope === "compare" ? "two revisions" : reportBuilderConfig.scope === "rollup" ? "assembly roll-up" : "one revision"}</p>
                        <label className="cv-report-title-field" htmlFor="guided-report-title">
                          <span>Report title</span>
                          <input
                            id="guided-report-title"
                            className="cv-input"
                            type="text"
                            maxLength={180}
                            value={reportTitle}
                            onChange={(event) => { setReportTitle(event.target.value); setReportTitleEdited(true); }}
                            placeholder={defaultReportTitle(report, reportBuilderConfig.template)}
                          />
                        </label>
                        <div className="cv-report-title-suggestions" aria-label="Suggested report titles">
                          <span>Suggestions</span>
                          {REPORT_TITLE_SUGGESTIONS.map((suggestion) => (
                            <button
                              key={suggestion}
                              type="button"
                              className={reportTitle === suggestion ? "selected" : ""}
                              onClick={() => { setReportTitle(suggestion); setReportTitleEdited(true); }}
                            >
                              {suggestion}
                            </button>
                          ))}
                        </div>
                        <div className="cv-report-format-grid">
                          {REPORT_TEMPLATES.find((item) => item.id === reportBuilderConfig.template)?.formats.filter((format) => reportBuilderConfig.scope === "single" || format !== "csv").map((format) => (
                            <button key={format} type="button" className={`cv-report-format-card ${reportBuilderConfig.format === format ? "selected" : ""}`} aria-pressed={reportBuilderConfig.format === format} onClick={() => setReportBuilderConfig((current) => ({ ...current, format }))}>
                              <strong>{format === "pdf" ? "Polished PDF" : format === "xlsx" ? "Structured Excel workbook" : "Clean CSV"}</strong>
                              <small>{format === "pdf" ? "Share with executives, engineering, or clients." : format === "xlsx" ? "Summary, action items, and full BOM data tabs." : "A single header row for filtering and pivots."}</small>
                            </button>
                          ))}
                        </div>
                        <div className="cv-report-save-preset">
                          <label htmlFor="report-preset-name">Save these choices as a reusable preset</label>
                          <div><input id="report-preset-name" className="cv-input" maxLength={80} value={reportPresetName} onChange={(event) => setReportPresetName(event.target.value)} placeholder="e.g. Weekly Sourcing Sync" /><button type="button" className="cv-button secondary" disabled={!reportPresetName.trim() || reportPresetBusy} onClick={() => void saveCurrentReportPreset()}>{reportPresetBusy ? "Saving…" : "Save preset"}</button></div>
                        </div>
                      </div>
                    ) : null}
                  </>
                )}

                {reportBuilderError ? <div className="cv-error cv-report-builder-error" role="alert">{reportBuilderError}</div> : null}
                <div className="cv-modal-actions cv-report-builder-actions">
                  <button type="button" className="cv-button secondary" onClick={() => reportBuilderStep === 1 ? setReportBuilderOpen(false) : setReportBuilderStep((step) => Math.max(1, step - 1))} disabled={exporting !== null}>{reportBuilderStep === 1 ? "Cancel" : "Back"}</button>
                  {reportBuilderStep < 4 ? (
                    <button type="button" className="cv-button primary" onClick={() => setReportBuilderStep((step) => Math.min(4, step + 1))} disabled={reportBuilderLoading || (reportBuilderStep === 2 && (reportBuilderConfig.scope === "compare" && (!comparisonReportId || comparisonReportId === sourceReportId)))}>{reportBuilderStep === 3 ? "Choose output" : "Continue"}</button>
                  ) : (
                    <button type="button" className="cv-button primary" onClick={() => void generateGuidedReport()} disabled={Boolean(exporting) || (reportBuilderConfig.scope === "compare" && (!comparisonReportId || comparisonReportId === sourceReportId))}>{exporting ? `Generating ${exporting.toUpperCase()}…` : "Generate report"}</button>
                  )}
                </div>
              </section>
            </div>
          ) : null}
        </>
      ) : !error ? (
        <section className="cv-loading">
          Loading saved report…
          <div className="cv-progress" aria-hidden>
            <i />
          </div>
        </section>
      ) : (
        <button
          type="button"
          className="cv-button"
          onClick={() => router.push("/bom-analyzer")}
        >
          Return to BOM Analyzer
        </button>
      )}
    </Shell>
  );
}

export default function ReportPage() {
  return (
    <Suspense fallback={<div className="cv-loading">Loading saved report…</div>}>
      <ReportPageInner />
    </Suspense>
  );
}
