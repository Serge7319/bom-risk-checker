"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { PageHeader, SecondaryLink } from "@/components/PageHeader";
import { getReportRiskCounts } from "@/components/ReportOverview";
import { ReportBentoDashboard } from "@/components/ReportBentoDashboard";
import type { QualificationRevisionRequest } from "@/components/ComponentQualificationWorkflow";
import {
  analyzeBom,
  deleteReportPreset,
  downloadGuidedReport,
  fetchReport,
  fetchReportRevisions,
  getDecisionCandidates,
  listProjects,
  listReports,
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
} from "@/lib/api";
import {
  markReviewProgress,
} from "@/lib/bomDraft";
import { cleanKiCadFieldText, userFacingLabel } from "@/lib/display";
import { PAGE_META } from "@/lib/routes";
import { rememberAnalysis, useRequireSession } from "@/lib/session";
import { trackMarketingEventOnce } from "@/lib/marketingAnalytics";

type EditableBomRow = {
  mpn: string;
  manufacturer: string;
  description: string;
  parentMpn: string;
  lineType: string;
  quantity: string;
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
  const bom = String(report.bom_name || report.filename || "").trim() || "Saved BOM";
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

function revisionCandidate(current: string, used: Set<string>): string {
  const base = current.trim() || "A";
  if (/^[A-Z]$/i.test(base)) {
    for (let code = base.toUpperCase().charCodeAt(0) + 1; code <= "Z".charCodeAt(0); code += 1) {
      const candidate = String.fromCharCode(code);
      if (!used.has(candidate.toLowerCase())) return candidate;
    }
  }
  if (/^\d+$/.test(base)) {
    let number = Number(base) + 1;
    while (used.has(String(number).toLowerCase())) number += 1;
    return String(number);
  }
  let suffix = 2;
  let candidate = `${base}-next`;
  while (used.has(candidate.toLowerCase())) {
    candidate = `${base}-next-${suffix}`;
    suffix += 1;
  }
  return candidate;
}

function ReportPageInner() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const searchParams = useSearchParams();
  const session = useRequireSession();
  const requestedApplyDecisionId = (searchParams.get("apply_decision") || "").trim();
  const [report, setReport] = useState<Report | null>(null);
  const [decisions, setDecisions] = useState<DecisionRecord[]>([]);
  const [revisionDecisionRecords, setRevisionDecisionRecords] = useState<DecisionRecord[]>([]);
  const [carriedDecisionLabels, setCarriedDecisionLabels] = useState<Array<{ label: string; mpn: string }>>([]);
  const [decisionHistoryLoaded, setDecisionHistoryLoaded] = useState(false);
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
  const [reportRevisions, setReportRevisions] = useState<ReportRevisionSummary[]>([]);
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
  const [revisionError, setRevisionError] = useState("");
  const openedDecisionRequest = useRef("");

  useEffect(() => {
    if (!session) return;
    let active = true;
    const analysisKey = String(params.id || "");
    setReport(null);
    setDecisions([]);
    setError("");
    setDecisionHistoryLoaded(false);
    setDecisionHistoryError("");
    fetchReport(params.id, session.access_token)
      .then((data) => {
        if (!active) return;
        setReport(data);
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
    listDecisionRecords(session.access_token, params.id)
      .then(({ records }) => {
        if (active) {
          setDecisions(records || []);
          setDecisionHistoryLoaded(true);
        }
      })
      .catch((err) => {
        if (active) {
          setDecisionHistoryError(err instanceof Error ? err.message : "Decision history could not load.");
          setDecisionHistoryLoaded(true);
        }
      });
    return () => { active = false; };
  }, [params.id, session]);

  const selectedSourceHasHierarchy = reportRevisions.find((revision) => revision.id === sourceReportId)?.has_hierarchy
    ?? Boolean(report?.hierarchy?.has_hierarchy);

  async function openReportBuilder() {
    if (!session || !report) return;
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
      if (revisions.length > 1) {
        const other = revisions.find((revision) => revision.id !== analysisId);
        if (other) setComparisonReportId(other.id);
      }
    } catch (err) {
      setReportBuilderError(err instanceof Error ? err.message : "Report settings could not be loaded.");
    } finally {
      setReportBuilderLoading(false);
    }
  }

  async function openRevisionCompare() {
    await openReportBuilder();
    setReportBuilderConfig((current) => ({ ...current, scope: "compare" }));
    setReportBuilderStep(2);
  }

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

  const openBomEditor = useCallback(async (applyDecisionId?: string) => {
    if (!session || !report) return;
    setRevisionError("");
    setCarriedDecisionLabels([]);
    try {
      const currentId = String(report.analysis_id || report.id || "");
      const [{ reports }, { projects }, currentDecisionPayload] = await Promise.all([
        listReports(session.access_token),
        listProjects(session.access_token),
        listDecisionRecords(session.access_token, currentId).catch(() => ({ records: decisions })),
      ]);
      const currentDecisions = currentDecisionPayload.records || [];
      setDecisions(currentDecisions);
      setDecisionHistoryLoaded(true);
      const bomId = String(report.bom_id || "");
      const used = new Set(
        (reports || [])
          .filter((row) => String(row.bom_id || "") === bomId)
          .map((row) => String(row.revision || "").trim().toLowerCase())
          .filter(Boolean),
      );
      const projectName = projects.find(
        (project) => String(project.id || "") === String(report.project_id || ""),
      )?.name;
      let initialRows = editableRows(report.parts || []);
      const selectedDecision = applyDecisionId
        ? currentDecisions.find((decision) => decision.id === applyDecisionId)
        : undefined;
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
        initialCandidateSelection[recordId] = presentCandidates[0].mpn;
        initialAppliedCandidates[recordId] = presentCandidates[0].mpn;
        automaticCarryLabels.push({ label: `${sourceMpn} → ${presentCandidates[0].mpn}`, mpn: presentCandidates[0].mpn });
      }

      if (applyDecisionId) {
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
      setProjectNameDraft(userFacingLabel(projectName || String(report.project_name || "").split(" — ")[0], "General"));
      setBomNameDraft(userFacingLabel(report.bom_name || report.filename, "Saved BOM"));
      setRevisionDraft(revisionCandidate(String(report.revision || "A"), used));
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
  }, [decisions, report, session]);

  useEffect(() => {
    const reportMatchesRoute = report
      && String(report.analysis_id || report.id || "") === String(params.id || "");
    if (!requestedApplyDecisionId || !session || !reportMatchesRoute || !decisionHistoryLoaded) return;
    const requestKey = `${String(params.id || "")}:${requestedApplyDecisionId}`;
    if (openedDecisionRequest.current === requestKey) return;
    openedDecisionRequest.current = requestKey;
    void openBomEditor(requestedApplyDecisionId);
  }, [decisionHistoryLoaded, openBomEditor, params.id, report, requestedApplyDecisionId, session]);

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

  const createRevisionFromQualification = useCallback(async (request: QualificationRevisionRequest) => {
    if (!session || !report) throw new Error("Open a saved BOM report before creating a qualified revision.");
    const currentId = String(report.analysis_id || report.id || "");
    if (!currentId) throw new Error("The source report ID is unavailable.");
    setRevisionBusy(true);
    setRevisionError("");
    try {
      const [{ reports }, { projects }] = await Promise.all([
        listReports(session.access_token),
        listProjects(session.access_token),
      ]);
      const bomId = String(report.bom_id || "");
      const used = new Set(
        (reports || [])
          .filter((row) => String(row.bom_id || "") === bomId)
          .map((row) => String(row.revision || "").trim().toLowerCase())
          .filter(Boolean),
      );
      const projectName = userFacingLabel(
        projects.find((project) => String(project.id || "") === String(report.project_id || ""))?.name
          || String(report.project_name || "").split(" — ")[0],
        "General",
      );
      const bomName = userFacingLabel(report.bom_name || report.filename, "Saved BOM");
      const revision = revisionCandidate(String(report.revision || "A"), used);
      let rows = editableRows(report.parts || []).filter((row) => row.mpn.trim());
      const sourceIndex = rows.findIndex((row) => row.mpn.trim().toLowerCase() === request.originalMpn.trim().toLowerCase());
      if (sourceIndex < 0) throw new Error(`The source component ${request.originalMpn} is no longer present in this BOM.`);
      if (rows.some((row, index) => index !== sourceIndex && row.mpn.trim().toLowerCase() === request.candidateMpn.trim().toLowerCase())) {
        throw new Error(`The candidate ${request.candidateMpn} is already present in this BOM.`);
      }
      rows = rows.map((row, index) => index !== sourceIndex ? row : {
        ...row,
        mpn: request.candidateMpn,
        manufacturer: request.candidateManufacturer || "",
        description: request.candidateDescription || row.description,
      });
      const header = ["MPN", "Manufacturer", "Description", "Parent MPN", "Line Type", "Quantity"];
      const lines = [
        header.map(csvCell).join(","),
        ...rows.map((row) => [
          row.mpn,
          row.manufacturer,
          row.description,
          row.parentMpn,
          row.lineType,
          row.quantity,
        ].map(csvCell).join(",")),
      ];
      const filename = `${bomName.trim().replace(/[^a-z0-9-_]+/gi, "-")}-rev-${revision.trim()}.csv`;
      const file = new File([lines.join("\r\n")], filename, { type: "text/csv" });
      const preview = await validateBom(file, session.access_token);
      if (!preview.can_analyze) {
        throw new Error(preview.errors?.[0] || "The qualified BOM revision did not pass validation.");
      }
      const jobId = request.jobId;
      request.onProgress({
        job_id: jobId,
        status: "running",
        stage: "normalizing",
        processed: 0,
        total: rows.length,
        percent: 0,
        status_message: "Starting analysis of the revised BOM…",
        eta_seconds: null,
      } satisfies BomAnalyzeProgress);
      const created = await analyzeBom(file, session.access_token, {
        projectName,
        bomName,
        revision,
        sourceAnalysisId: currentId,
        usedDecisionIds: [request.decisionId],
      }, jobId, request.onProgress);
      request.onProgress({
        job_id: jobId,
        status: "succeeded",
        stage: "complete",
        processed: created.total_parts,
        total: created.total_parts,
        percent: 100,
        status_message: "Analysis complete. Opening the updated BOM report.",
        eta_seconds: 0,
        report_url: `/reports/${encodeURIComponent(created.analysis_id)}`,
        result: created,
      });
      await new Promise((resolve) => window.setTimeout(resolve, 400));
      router.push(`/reports/${encodeURIComponent(created.analysis_id)}`);
    } catch (err) {
      const message = err instanceof Error ? err.message : "The qualified BOM revision could not be analyzed.";
      setRevisionError(message);
      throw err;
    } finally {
      setRevisionBusy(false);
    }
  }, [report, router, session]);

  async function saveBomRevision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || !report) return;
    const cleanRows = bomEditorRows.filter((row) => row.mpn.trim());
    if (!cleanRows.length) {
      setRevisionError("Keep at least one part with a manufacturer part number.");
      return;
    }
    if (!projectNameDraft.trim() || !bomNameDraft.trim() || !revisionDraft.trim()) {
      setRevisionError("Enter a new revision label before saving.");
      return;
    }
    setRevisionBusy(true);
    setRevisionError("");
    try {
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
      const validUsedDecisionIds = [...new Set(usedDecisionIds)].filter(revisionDecisionIsStillUsed);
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
      const created = await analyzeBom(file, session.access_token, {
        projectName: projectNameDraft.trim(),
        bomName: bomNameDraft.trim(),
        revision: revisionDraft.trim(),
        sourceAnalysisId: String(report.analysis_id || report.id),
        usedDecisionIds: validUsedDecisionIds,
      });
      setBomEditorOpen(false);
      router.push(`/reports/${encodeURIComponent(created.analysis_id)}`);
    } catch (err) {
      setRevisionError(err instanceof Error ? err.message : "The new BOM revision could not be analyzed.");
    } finally {
      setRevisionBusy(false);
    }
  }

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
            <button
              type="button"
              className="cv-button secondary"
              onClick={() => setFullTableOpen(true)}
              disabled={!report}
            >
              View Full BOM Table
            </button>
            <SecondaryLink href="/engineering-decisions">
              Decision queue
            </SecondaryLink>
          </>
        }
      />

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
          <section className="cv-modal-card" role="dialog" aria-modal="true" aria-labelledby="bom-editor-title" style={{ width: "min(1100px, 100%)" }}>
            <div className="cv-modal-heading">
              <div>
                <div className="cv-eyebrow">BOM revision editor</div>
                <h2 id="bom-editor-title">Edit BOM and create a new revision</h2>
                <p>The current saved report stays unchanged. Cadivor validates and re-analyzes this part list as a new revision. Earlier decisions carry forward for context only; reapproval is required for the new revision.</p>
              </div>
              <span className="cv-badge blue">New revision</span>
            </div>
            <form onSubmit={saveBomRevision}>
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
                  <input value={revisionDraft} onChange={(event) => setRevisionDraft(event.target.value)} maxLength={80} required />
                </label>
              </div>
              <p className="cv-small-note" style={{ margin: "8px 0 12px" }}>
                Rename or move this BOM from Manage saved BOMs. New revisions stay attached to the same project and BOM history.
              </p>

              {carriedDecisionLabels.length ? (
                <div className="cv-success-note" role="status" style={{ margin: "10px 0 14px" }}>
                  <strong>Prior decisions carried forward as context:</strong>{" "}
                  {carriedDecisionLabels.map((item) => item.label).join(" · ")}. Review each BOM line before saving. These records do not approve the alternate for this revision; create a new decision after the revision is analyzed.
                </div>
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
                              <label className="cv-field" style={{ margin: 0, flex: "1 1 220px", minWidth: 0 }}>
                                <span className="cv-small-note">Choose one for this BOM</span>
                                <select
                                  value={selectedMpn}
                                  aria-label={`Choose replacement for ${decision.part_a}`}
                                  onChange={(event) => setDecisionCandidateSelection((current) => ({ ...current, [decision.id]: event.target.value }))}
                                >
                                  <option value="">Choose a replacement</option>
                                  {candidates.map((candidate) => <option key={candidate.mpn} value={candidate.mpn}>{candidate.mpn}{candidate.manufacturer ? ` · ${candidate.manufacturer}` : ""}</option>)}
                                </select>
                              </label>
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
              <div className="cv-table-wrap" style={{ maxHeight: "48vh", overflow: "auto" }}>
                <table className="cv-table">
                  <thead><tr><th>MPN</th><th>Manufacturer</th><th>Description</th><th>Parent MPN</th><th>Line type</th><th>Quantity</th><th>Action</th></tr></thead>
                  <tbody>
                    {bomEditorRows.map((row, index) => (
                      <tr key={`bom-edit-${index}`}>
                        <td><input aria-label={`Part number row ${index + 1}`} value={row.mpn} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, mpn: event.target.value } : item))} /></td>
                        <td><input aria-label={`Manufacturer row ${index + 1}`} value={row.manufacturer} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, manufacturer: event.target.value } : item))} /></td>
                        <td><input aria-label={`Description row ${index + 1}`} value={row.description} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, description: event.target.value } : item))} /></td>
                        <td><input aria-label={`Parent MPN row ${index + 1}`} value={row.parentMpn} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, parentMpn: event.target.value } : item))} /></td>
                        <td><input aria-label={`Line type row ${index + 1}`} value={row.lineType} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, lineType: event.target.value } : item))} /></td>
                        <td><input aria-label={`Quantity row ${index + 1}`} type="number" min="0" step="1" value={row.quantity} onChange={(event) => setBomEditorRows((current) => current.map((item, i) => i === index ? { ...item, quantity: event.target.value } : item))} /></td>
                        <td><button type="button" className="cv-button small" onClick={() => setBomEditorRows((current) => current.filter((_, i) => i !== index))}>Remove</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginTop: 12 }}>
                <button type="button" className="cv-button secondary" onClick={() => setBomEditorRows((current) => [...current, { mpn: "", manufacturer: "", description: "", parentMpn: "", lineType: "", quantity: "1" }])}>Add a part</button>
                <span className="cv-small-note">{bomEditorRows.filter((row) => row.mpn.trim()).length} parts · editing creates a separate saved analysis</span>
              </div>
              {revisionError ? <div className="cv-error" role="alert" style={{ marginTop: 12 }}>{revisionError}</div> : null}
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 18 }}>
                <button type="button" className="cv-button secondary" disabled={revisionBusy} onClick={() => setBomEditorOpen(false)}>Cancel</button>
                <button type="submit" className="cv-button primary" disabled={revisionBusy || !bomEditorRows.some((row) => row.mpn.trim())}>
                  {revisionBusy ? "Validating and analyzing…" : "Create new revision and report"}
                </button>
              </div>
            </form>
          </section>
        </div>
      ) : null}

      {report ? (
        <>
          <ReportBentoDashboard
            report={report}
            decisions={decisions}
            decisionHistoryLoaded={decisionHistoryLoaded}
            decisionHistoryError={decisionHistoryError}
            accessToken={session?.access_token || ""}
            reviewer={session?.email || "Workspace reviewer"}
            fullTableOpen={fullTableOpen}
            onFullTableClose={() => setFullTableOpen(false)}
            onExport={() => void openReportBuilder()}
            onCompareRevisions={() => void openRevisionCompare()}
            onOpenRevision={(decisionId) => void openBomEditor(decisionId)}
            onCreateRevisionFromDecision={createRevisionFromQualification}
            onDecisionRecorded={(record) => setDecisions((current) => [record, ...current.filter((item) => item.id !== record.id)])}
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
                          <label>Revision to report
                            <select className="cv-input" value={sourceReportId} onChange={(event) => setSourceReportId(event.target.value)}>
                              {reportRevisions.map((revision) => <option key={revision.id} value={revision.id}>Rev {revision.revision || "—"} · {revision.bom_name || report.bom_name || "BOM"} · {revision.created_at ? new Date(revision.created_at).toLocaleDateString() : "saved revision"}</option>)}
                            </select>
                          </label>
                          {reportBuilderConfig.scope === "compare" ? (
                            <label>Compare against
                              <select className="cv-input" value={comparisonReportId} onChange={(event) => setComparisonReportId(event.target.value)}>
                                <option value="">Choose another revision</option>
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

