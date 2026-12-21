"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type DragEvent } from "react";
import { Icon } from "@/components/Icons";
import { KpiCard } from "@/components/KpiCard";
import { Shell } from "@/components/Shell";
import { PageHeader, SecondaryLink } from "@/components/PageHeader";
import { BomIntakeReview } from "@/components/BomIntakeReview";
import {
  beginUsageOverageCheckout,
  DEFAULT_BOM_INTAKE_OPTIONS,
  fetchBillingStatus,
  fetchPlanUsage,
  fetchReport,
  listProjects,
  listReports,
  validateBom,
  type AnalyzeSummary,
  type BomIntakeOptions,
  type BomIntakeRow,
  type BomValidationPreview,
} from "@/lib/api";
import {
  clearDraftFile,
  clearDraftMeta,
  clearFinishedAnalyzeJob,
  fileIdentityKey,
  getActiveAnalyzeJob,
  identityKey,
  isInternalTestDraft,
  loadDraftFile,
  markAnalyzeJobBackground,
  materializeBomFile,
  parseAnalyzeSummary,
  readDraftMeta,
  saveDraftFile,
  startAnalyzeJob,
  subscribeAnalyzeJob,
  writeDraftMeta,
  type AnalyzeJob,
  type BomDraftMeta,
} from "@/lib/bomDraft";
import { PAGE_META } from "@/lib/routes";
import { userFacingLabel } from "@/lib/display";
import { rememberAnalysis, useRequireSession } from "@/lib/session";
import { trackMarketingEvent, trackMarketingEventOnce } from "@/lib/marketingAnalytics";

function freshIntakeOptions(): BomIntakeOptions {
  return { ...DEFAULT_BOM_INTAKE_OPTIONS, rowCorrections: {} };
}

/** Stable comparison so key order never makes a no-op edit look like a change. */
function intakeSignature(options: BomIntakeOptions): string {
  const mapping = options.columnMapping
    ? Object.entries(options.columnMapping).sort(([a], [b]) => Number(a) - Number(b))
    : null;
  const corrections = Object.entries(options.rowCorrections)
    .map(([row, fields]) => [row, Object.entries(fields).sort(([a], [b]) => a.localeCompare(b))])
    .sort(([a], [b]) => Number(a) - Number(b));
  return JSON.stringify({
    mapping,
    corrections,
    supplierSpecific: options.supplierSpecific,
    defaultSupplier: options.supplierSpecific ? options.defaultSupplier.trim() : "",
    excludeInvalidRows: options.excludeInvalidRows,
  });
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

type SavedBomPrefill = {
  projectName: string;
  bomName: string;
  revision: string;
  sourceAnalysisId: string;
  intake: BomIntakeOptions;
};

function csvCell(value: unknown): string {
  return `"${String(value ?? "").replaceAll('"', '""')}"`;
}


const RECENT_REPORTS_CACHE_PREFIX = "cadivor_bom_recent_reports_v1";

type RecentReportsSession = {
  user_id?: string;
  email?: string;
  workspace_id?: string;
  workspace?: string;
};

function recentReportsCacheKey(session: RecentReportsSession): string {
  const identity = session.user_id || session.email?.trim().toLowerCase() || "anonymous";
  const workspace = session.workspace_id || session.workspace || "no-workspace";
  return `${RECENT_REPORTS_CACHE_PREFIX}:${identity}:${workspace}`;
}

function readRecentReportsCache(session: RecentReportsSession): Array<Record<string, unknown>> | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(recentReportsCacheKey(session));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { savedAt?: number; reports?: unknown };
    if (Date.now() - Number(parsed.savedAt || 0) > 7 * 24 * 60 * 60 * 1000) return null;
    return Array.isArray(parsed.reports)
      ? parsed.reports.filter((row): row is Record<string, unknown> => Boolean(row) && typeof row === "object")
      : null;
  } catch {
    return null;
  }
}

function writeRecentReportsCache(session: RecentReportsSession, reports: Array<Record<string, unknown>>): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(
      recentReportsCacheKey(session),
      JSON.stringify({ savedAt: Date.now(), reports }),
    );
  } catch {
    // Recent reports still load from the API when session storage is unavailable.
  }
}

type BomPreviewLine = {
  row: BomIntakeRow;
  rowNumbers: number[];
  quantity: number | string;
  status: BomIntakeRow["status"];
};

function groupBomPreviewRows(rows: BomIntakeRow[], grouped: boolean): BomPreviewLine[] {
  const views = new Map<string, BomPreviewLine>();
  const statusRank: Record<BomIntakeRow["status"], number> = { ok: 0, warning: 1, excluded: 2, error: 3 };
  for (const row of rows) {
    const normalized = row.normalized || {};
    const mpn = String(normalized.mpn ?? row.raw.mpn ?? "").trim();
    const parent = String(normalized.parent_mpn ?? row.raw.parent_mpn ?? "").trim();
    const key = grouped && mpn ? `${mpn.toUpperCase()}::${parent.toUpperCase()}` : `line:${row.row_number}`;
    const rawQuantity = normalized.quantity ?? row.raw.quantity ?? "";
    const numericQuantity = rawQuantity === "" ? null : Number(rawQuantity);
    const quantity: number | string = numericQuantity !== null && Number.isFinite(numericQuantity)
      ? numericQuantity
      : String(rawQuantity || "—");
    const existing = views.get(key);
    if (!existing) {
      views.set(key, { row, rowNumbers: [row.row_number], quantity, status: row.status });
      continue;
    }
    existing.rowNumbers.push(row.row_number);
    if (typeof existing.quantity === "number" && typeof quantity === "number") {
      existing.quantity += quantity;
    }
    if (statusRank[row.status] > statusRank[existing.status]) existing.status = row.status;
  }
  return [...views.values()];
}
function clearSavedBomSourceQuery(): void {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  if (!url.searchParams.has("source_analysis_id")) return;
  url.searchParams.delete("source_analysis_id");
  url.searchParams.delete("reanalyze");
  window.history.replaceState(
    window.history.state,
    "",
    `${url.pathname}${url.search}${url.hash}`,
  );
}

function createSavedBomFile(report: Record<string, unknown>): {
  file: File;
  intake: BomIntakeOptions;
} {
  const parts = Array.isArray(report.parts) ? report.parts.map(asRecord) : [];
  const rows: Array<Record<string, string>> = [];
  for (const part of parts) {
    const sourceRows = Array.isArray(part.source_rows) ? part.source_rows.map(asRecord) : [];
    if (sourceRows.length) {
      for (const sourceRow of sourceRows) {
        const normalized = asRecord(sourceRow.normalized);
        const row: Record<string, string> = {
          mpn: String(normalized.mpn || part.MPN || part.mpn || ""),
          manufacturer: String(normalized.manufacturer || part.Manufacturer || part.manufacturer || ""),
          description: String(normalized.description || part.Description || part.description || ""),
          parent_mpn: String(normalized.parent_mpn || part["Parent MPN"] || part.parent_mpn || ""),
          line_type: String(normalized.line_type || part["Line Type"] || part.line_type || ""),
          quantity: String(normalized.quantity ?? part["Quantity"] ?? part.quantity ?? "1"),
          reference_designators: String(normalized.reference_designators || ""),
          bom_level: String(normalized.bom_level || ""),
          supplier_part_number: String(normalized.supplier_part_number || ""),
          supplier: String(normalized.supplier || ""),
        };
        if (row.mpn.trim()) rows.push(row);
      }
    } else {
      const row: Record<string, string> = {
        mpn: String(part.MPN || part.mpn || ""),
        manufacturer: String(part.Manufacturer || part.manufacturer || ""),
        description: String(part.Description || part.description || ""),
        parent_mpn: String(part["Parent MPN"] || part.parent_mpn || ""),
        line_type: String(part["Line Type"] || part.line_type || ""),
        quantity: String(part.quantity_per_parent ?? part["Quantity per Parent"] ?? part.Quantity ?? part.quantity ?? "1"),
        reference_designators: String(part.reference_designators || ""),
        bom_level: String(part.bom_level || ""),
        supplier_part_number: String(part.supplier_part_number || ""),
        supplier: String(part.supplier || ""),
      };
      if (row.mpn.trim()) rows.push(row);
    }
  }
  if (!rows.length) {
    throw new Error("This saved report does not contain reusable BOM rows. Choose the original BOM file to run a new analysis.");
  }

  const intakeRecord = asRecord(report.intake);
  const supplierSpecific = intakeRecord.supplier_specific === true;
  const headers: Array<[string, string]> = [
    ["mpn", "MPN"],
    ["manufacturer", "Manufacturer"],
    ["description", "Description"],
    ["parent_mpn", "Parent MPN"],
    ["line_type", "Line Type"],
    ["quantity", "Quantity"],
    ["reference_designators", "Reference Designators"],
    ["bom_level", "BOM Level"],
    ["supplier_part_number", "Supplier Part Number"],
    ...(supplierSpecific ? [["supplier", "Supplier"] as [string, string]] : []),
  ];
  const csv = [
    headers.map(([, label]) => csvCell(label)).join(","),
    ...rows.map((row) => headers.map(([key]) => csvCell(row[key])).join(",")),
  ].join("\r\n");
  const stem = String(report.bom_name || report.filename || "Saved-BOM")
    .replace(/\.(csv|xlsx)$/i, "")
    .replace(/[^a-z0-9-_]+/gi, "-")
    .replace(/^-+|-+$/g, "") || "Saved-BOM";
  const file = new File([csv], `${stem}-saved.csv`, { type: "text/csv" });
  const intake = { ...freshIntakeOptions(), supplierSpecific };
  return { file, intake };
}

function formatPriceFromCents(amount: unknown, currency: unknown): string {
  const cents = Number(amount);
  if (!Number.isFinite(cents) || cents <= 0) return "";
  const code = String(currency || "usd").toUpperCase();
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency: code }).format(cents / 100);
  } catch {
    return `$${(cents / 100).toFixed(2)}`;
  }
}

function numericReportValue(report: Record<string, unknown>, field: string): number | null {
  const value = report[field];
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function reportBomKey(report: Record<string, unknown>): string {
  const bomId = String(report.bom_id || "").trim();
  if (bomId) return `bom:${bomId}`;

  const project = String(report.project_id || report.project_name || report.project_label || "")
    .trim()
    .toLocaleLowerCase();
  const bom = String(report.bom_name || report.filename || "").trim().toLocaleLowerCase();
  if (project || bom) return `project-bom:${project}|${bom}`;

  return `analysis:${String(report.id || report.analysis_id || "")}`;
}

function latestReportsPerBom(reports: Array<Record<string, unknown>>): Array<Record<string, unknown>> {
  const ordered = reports
    .filter((row) => row.id || row.analysis_id)
    .sort((a, b) => {
      const aTime = Date.parse(String(a.created_at || ""));
      const bTime = Date.parse(String(b.created_at || ""));
      return (Number.isFinite(bTime) ? bTime : 0) - (Number.isFinite(aTime) ? aTime : 0);
    });
  const latestByBom = new Map<string, Record<string, unknown>>();
  for (const report of ordered) {
    const key = reportBomKey(report);
    if (!latestByBom.has(key)) latestByBom.set(key, report);
  }
  return Array.from(latestByBom.values());
}

function reportedCountTotal(reports: Array<Record<string, unknown>>, field: string): number | null {
  if (!reports.length) return 0;
  let total = 0;
  for (const report of reports) {
    const value = numericReportValue(report, field);
    if (value === null || value < 0) return null;
    total += Math.trunc(value);
  }
  return total;
}

export default function BomAnalyzerPage() {
  const session = useRequireSession();
  const router = useRouter();
  const accessToken = session?.access_token || "";
  const fileInputRef = useRef<HTMLInputElement>(null);
  const preflightDialogRef = useRef<HTMLDialogElement>(null);
  const draftFileWriteRef = useRef<Promise<void> | null>(null);
  const redirectingJobRef = useRef("");
  const redirectTimerRef = useRef<number | null>(null);
  const [recentReports, setRecentReports] = useState<Array<Record<string, unknown>>>([]);
  const [reportsBusy, setReportsBusy] = useState(true);
  const [reportsError, setReportsError] = useState("");
  const [isDraggingBom, setIsDraggingBom] = useState(false);
  const [isPreflightOpen, setIsPreflightOpen] = useState(false);
  const [groupPreviewDuplicates, setGroupPreviewDuplicates] = useState(true);
  const [analysisJob, setAnalysisJob] = useState<AnalyzeJob | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [projectName, setProjectName] = useState("");
  const [bomName, setBomName] = useState("");
  const [revision, setRevision] = useState("A");
  const [validating, setValidating] = useState(false);
  const [validation, setValidation] = useState<BomValidationPreview | null>(null);
  const [validationError, setValidationError] = useState("");
  // `intake` is what the user is editing; `appliedIntake` is what the preview
  // on screen was actually built with. Analysis only runs when they match.
  const [intake, setIntake] = useState<BomIntakeOptions>(freshIntakeOptions);
  const [appliedIntake, setAppliedIntake] = useState<BomIntakeOptions>(freshIntakeOptions);
  const [analyzing, setAnalyzing] = useState(false);
  const [analyzeError, setAnalyzeError] = useState("");
  const [oneTimeReportRequired, setOneTimeReportRequired] = useState(false);
  const [planUsageSnapshot, setPlanUsageSnapshot] = useState<Record<string, unknown> | null>(null);
  const [billingSnapshot, setBillingSnapshot] = useState<Record<string, unknown> | null>(null);
  const [analysisPackBusy, setAnalysisPackBusy] = useState(false);
  const [analysisPackError, setAnalysisPackError] = useState("");
  const [summary, setSummary] = useState<AnalyzeSummary | null>(null);
  const [analysisId, setAnalysisId] = useState<string | null>(null);
  const [sourceAnalysisId, setSourceAnalysisId] = useState<string | null>(null);
  const [savedBomNameForAnalysis, setSavedBomNameForAnalysis] = useState("");
  const [loadingSavedBom, setLoadingSavedBom] = useState(false);
  const [savedBomLoadError, setSavedBomLoadError] = useState("");
  const [draftReady, setDraftReady] = useState(false);
  const [clearingBom, setClearingBom] = useState(false);
  const [ignoredTestDraft, setIgnoredTestDraft] = useState(false);
  const ignoredTestDraftRef = useRef(false);
  const [draftPersistNotice, setDraftPersistNotice] = useState("");
  const directoryReanalysisStarted = useRef(false);
  const [validatedFileKey, setValidatedFileKey] = useState("");
  const [fileContentKey, setFileContentKey] = useState("");
  const validationRequestIdRef = useRef(0);
  const selectedFileKeyRef = useRef("");

  const persistMeta = useCallback(
    (patch: Partial<BomDraftMeta>) => {
      if (!session) return;
      const current = readDraftMeta(session);
      const next: BomDraftMeta = {
        ...current,
        projectName,
        bomName,
        revision,
        fileName: file?.name || "",
        fileSize: file?.size || 0,
        fileType: file?.type || "",
        fileKey: fileContentKey || "",
        // Row detail and column samples are rebuilt from the file after a reload.
        validation: validation ? { ...validation, rows: [] } : null,
        validationError,
        intake: appliedIntake,
        analysisId,
        sourceAnalysisId,
        summary,
        analyzeError,
        oneTimeReportRequired,
        ...patch,
      };
      writeDraftMeta(next, session);
    },
    [
      session,
      projectName,
      bomName,
      revision,
      file,
      fileContentKey,
      validation,
      validationError,
      appliedIntake,
      analysisId,
      sourceAnalysisId,
      summary,
      analyzeError,
      oneTimeReportRequired,
    ],
  );

  const refreshRecentReports = useCallback(() => {
    if (!session) return;
    const cachedReports = readRecentReportsCache(session);
    setRecentReports(cachedReports || []);
    if (cachedReports) {
      setReportsBusy(false);
    } else {
      setReportsBusy(true);
    }
    setReportsError("");
    listReports(session.access_token)
      .then((payload) => {
        const reports = payload.reports || [];
        writeRecentReportsCache(session, reports);
        setRecentReports(reports);
        setReportsError("");
      })
      .catch((err) => {
        if (!cachedReports) {
          setReportsError(err instanceof Error ? err.message : "Reports could not load.");
        }
      })
      .finally(() => {
        setReportsBusy(false);
      });
  }, [session]);

  const refreshUsageAndBilling = useCallback(async () => {
    if (!accessToken) return;
    const [usageResult, billingResult] = await Promise.allSettled([
      fetchPlanUsage(accessToken),
      fetchBillingStatus(accessToken),
    ]);
    if (usageResult.status === "fulfilled") setPlanUsageSnapshot(usageResult.value);
    if (billingResult.status === "fulfilled") setBillingSnapshot(billingResult.value);
  }, [accessToken]);

  function handleAnalyzeSuccess(job: AnalyzeJob) {
    if (redirectingJobRef.current === job.id) return;
    redirectingJobRef.current = job.id;
    const summaryResult = parseAnalyzeSummary(job.result);
    setAnalysisJob(job);
    setAnalyzing(false);
    setIsPreflightOpen(true);
    if (!summaryResult) {
      setAnalyzeError("Analyze returned an incomplete summary.");
      clearFinishedAnalyzeJob(session || undefined);
      return;
    }
    if (summaryResult.persisted === false) {
      setAnalyzeError("Analysis completed but was not saved to your workspace. Retry the analysis.");
      setSummary(null);
      setAnalysisId(null);
      clearFinishedAnalyzeJob(session || undefined);
      return;
    }

    trackMarketingEventOnce(
      "bom_uploaded",
      `bom_uploaded:${summaryResult.analysis_id}`,
      { flow: "saved-bom-analysis" },
      "/bom-analyzer",
    );
    trackMarketingEventOnce(
      "first_analysis_completed",
      `first_analysis_completed:${session?.user_id || ""}`,
      { flow: "saved-bom-analysis" },
      "/bom-analyzer",
    );
    setSummary(summaryResult);
    setAnalysisId(summaryResult.analysis_id);
    setAnalyzeError("");
    setOneTimeReportRequired(false);
    rememberAnalysis({ ...summaryResult, filename: job.fileName }, session || undefined);
    if (session) {
      writeDraftMeta(
        {
          ...readDraftMeta(session),
          summary: summaryResult,
          analysisId: summaryResult.analysis_id,
          analyzeError: "",
          oneTimeReportRequired: false,
        },
        session,
      );
    }
    clearSavedBomSourceQuery();
    refreshRecentReports();
    void refreshUsageAndBilling();

    if (job.background) return;
    setAnalysisJob({
      ...job,
      progress: {
        job_id: job.id,
        status: "succeeded",
        stage: "complete",
        processed: summaryResult.total_parts,
        total: summaryResult.total_parts,
        percent: 100,
        status_message: "Analysis complete. Opening your saved report.",
        eta_seconds: 0,
        report_url: `/reports/${encodeURIComponent(summaryResult.analysis_id)}`,
      },
    });
    redirectTimerRef.current = window.setTimeout(() => {
      if (window.location.pathname === "/bom-analyzer") {
        clearFinishedAnalyzeJob(session || undefined);
        router.push(`/reports/${encodeURIComponent(summaryResult.analysis_id)}`);
      } else {
        redirectingJobRef.current = "";
      }
    }, 400);
  }

  function handleAnalyzeFailure(job: AnalyzeJob) {
    setAnalysisJob(job);
    setAnalyzing(false);
    setAnalyzeError(job.error || "Analyze failed");
    setOneTimeReportRequired(Boolean(job.oneTimeReportRequired));
    if (session) {
      writeDraftMeta(
        {
          ...readDraftMeta(session),
          analyzeError: job.error || "Analyze failed",
          oneTimeReportRequired: Boolean(job.oneTimeReportRequired),
        },
        session,
      );
    }
    clearFinishedAnalyzeJob(session || undefined);
  }

  useEffect(() => () => {
    if (redirectTimerRef.current !== null) window.clearTimeout(redirectTimerRef.current);
  }, []);

  useEffect(() => {
    if (!accessToken) return;
    // The saved-report list powers the KPI cards and the Continue review card;
    // fetch it in parallel with the plan and billing snapshots.
    refreshRecentReports();
    void refreshUsageAndBilling();
  }, [accessToken, refreshRecentReports, refreshUsageAndBilling]);

  useEffect(() => {
    const dialog = preflightDialogRef.current;
    if (!dialog) return;
    if (isPreflightOpen && !dialog.open) dialog.showModal();
    if (!isPreflightOpen && dialog.open) dialog.close();
  }, [isPreflightOpen]);

  useEffect(() => {
    if (!session) return;
    let cancelled = false;
    (async () => {
      const sourceId = new URLSearchParams(window.location.search)
        .get("source_analysis_id")
        ?.trim();
      if (sourceId) {
        setLoadingSavedBom(true);
        setFile(null);
        setSummary(null);
        setAnalysisId(null);
        setSourceAnalysisId(sourceId);
        setSavedBomLoadError("");
        try {
          const [savedReport, projectsPayload] = await Promise.all([
            fetchReport(sourceId, session.access_token),
            listProjects(session.access_token).catch(() => ({ projects: [] })),
          ]);
          if (cancelled) return;
          const report = savedReport as unknown as Record<string, unknown>;
          const { file: savedFile, intake: savedIntake } = createSavedBomFile(report);
          const projectId = String(report.project_id || "");
          const project = (projectsPayload.projects || [])
            .find((row) => String(row.id || "") === projectId);
          const reportedProject = String(report.project_name || "");
          const projectName = String(project?.name || reportedProject.split(" — ")[0] || "");
          const bomName = String(report.bom_name || report.filename || "Saved BOM");
          const prefill: SavedBomPrefill = {
            projectName,
            bomName,
            revision: String(report.revision || "A"),
            sourceAnalysisId: String(report.analysis_id || report.id || sourceId),
            intake: savedIntake,
          };
          setSavedBomNameForAnalysis(bomName);
          await onFileChosen(savedFile, prefill);
          if (cancelled) return;
        } catch (err) {
          if (!cancelled) {
            setSavedBomLoadError(
              err instanceof Error
                ? err.message
                : "The saved BOM could not be loaded. Open Saved analyses and try again.",
            );
          }
        } finally {
          if (!cancelled) {
            setLoadingSavedBom(false);
            setDraftReady(true);
          }
        }
        return;
      }

      const meta = readDraftMeta(session);
      if (isInternalTestDraft(meta)) {
        ignoredTestDraftRef.current = true;
        setIgnoredTestDraft(true);
        setDraftReady(true);
        return;
      }
      setProjectName(meta.projectName || "");
      setBomName(meta.bomName || "");
      setRevision(meta.revision || "A");
      setValidation(meta.validation);
      setValidationError(meta.validationError || "");
      const restoredIntake: BomIntakeOptions = {
        ...freshIntakeOptions(),
        ...(meta.intake || {}),
        rowCorrections: { ...(meta.intake?.rowCorrections || {}) },
      };
      setIntake(restoredIntake);
      setAppliedIntake(restoredIntake);
      setValidatedFileKey(meta.fileKey || "");
      selectedFileKeyRef.current = meta.fileKey || "";
      setAnalyzeError(meta.analyzeError || "");
      setOneTimeReportRequired(Boolean(meta.oneTimeReportRequired));
      setSummary(meta.summary);
      setAnalysisId(meta.analysisId);
      setSourceAnalysisId(meta.sourceAnalysisId || null);
      setSavedBomNameForAnalysis(meta.sourceAnalysisId ? meta.bomName : "");
      const restored = await loadDraftFile(session);
      if (cancelled) return;
      if (restored) {
        setFile(restored);
        const key = await fileIdentityKey(restored);
        if (cancelled) return;
        selectedFileKeyRef.current = key;
        setFileContentKey(key);
        if (meta.fileKey && meta.fileKey !== key) {
          setValidation(null);
          setValidatedFileKey("");
        } else if (meta.validation && meta.fileKey === key) {
          setValidatedFileKey(key);
          // Rebuild the row-by-row review from the file with the saved choices.
          const requestId = ++validationRequestIdRef.current;
          setValidating(true);
          void runValidation(restored, requestId, key, restoredIntake);
        }
      }
      const job = getActiveAnalyzeJob(session);
      if (job) setAnalysisJob(job);
      if (job?.status === "running") {
        setAnalyzing(true);
        setIsPreflightOpen(true);
      } else if (job?.status === "succeeded" && job.result) {
        handleAnalyzeSuccess(job);
      } else if (job?.status === "failed") {
        handleAnalyzeFailure(job);
      }
      setDraftReady(true);
    })();
    return () => {
      cancelled = true;
    };
    // Restore once per session identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session]);

  useEffect(() => {
    if (!session) return;
    return subscribeAnalyzeJob((job) => {
      if (ignoredTestDraftRef.current || !job) return;
      if (job.ownerKey && job.ownerKey !== identityKey(session)) return;
      setAnalysisJob(job);
      if (job.status === "running") {
        setAnalyzing(true);
        setIsPreflightOpen(true);
        setAnalyzeError("");
        return;
      }
      if (job.status === "succeeded" && job.result) {
        handleAnalyzeSuccess(job);
        return;
      }
      if (job.status === "failed") handleAnalyzeFailure(job);
    }, session);
  // The handler closures only change when their session-scoped request helpers change.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, refreshRecentReports, refreshUsageAndBilling]);

  useEffect(() => {
    if (!session || !draftReady || ignoredTestDraftRef.current) return;
    persistMeta({});
  }, [
    session,
    draftReady,
    projectName,
    bomName,
    revision,
    file,
    validation,
    validationError,
    appliedIntake,
    analysisId,
    summary,
    analyzeError,
    oneTimeReportRequired,
    persistMeta,
  ]);

  const runValidation = useCallback(
    async (nextFile: File, requestId: number, fileKey: string, options: BomIntakeOptions) => {
      if (!session) return;
      try {
        const preview = await validateBom(nextFile, session.access_token, options);
        if (requestId !== validationRequestIdRef.current) return;
        if (selectedFileKeyRef.current !== fileKey) return;
        setValidation(preview);
        setValidatedFileKey(fileKey);
        setAppliedIntake(options);
        if (!preview.can_analyze) {
          setValidationError(
            preview.errors[0] || "Required validation did not pass. Analysis stays disabled.",
          );
        } else {
          setValidationError("");
        }
      } catch (err) {
        if (requestId !== validationRequestIdRef.current) return;
        if (selectedFileKeyRef.current !== fileKey) return;
        setValidation(null);
        setValidatedFileKey("");
        setValidationError(err instanceof Error ? err.message : "Validation failed");
      } finally {
        if (requestId === validationRequestIdRef.current) {
          setValidating(false);
        }
      }
    },
    [session],
  );

  async function onFileChosen(next: File | null, savedContext?: SavedBomPrefill) {
    // Cancelling the native file picker should leave the current BOM untouched.
    if (!session || !next || clearingBom) return;
    ignoredTestDraftRef.current = false;
    setIgnoredTestDraft(false);
    const nextIntake = savedContext?.intake || freshIntakeOptions();
    if (savedContext) {
      setProjectName(savedContext.projectName);
      setBomName(savedContext.bomName);
      setRevision(savedContext.revision);
      setSourceAnalysisId(savedContext.sourceAnalysisId);
      setSavedBomNameForAnalysis(savedContext.bomName);
      setSavedBomLoadError("");
    } else {
      setSourceAnalysisId(null);
      setSavedBomNameForAnalysis("");
      setLoadingSavedBom(false);
      setSavedBomLoadError("");
    }
    // Synchronously clear previous validation before any await.
    const requestId = ++validationRequestIdRef.current;
    selectedFileKeyRef.current = "";
    setFileContentKey("");
    setFile(next);
    setIsPreflightOpen(true);
    setGroupPreviewDuplicates(true);
    setAnalysisJob(null);
    setValidation(null);
    // A new file never inherits another file's mapping or corrections.
    setIntake(nextIntake);
    setAppliedIntake(nextIntake);
    setValidationError("");
    setValidatedFileKey("");
    setDraftPersistNotice("");
    setSummary(null);
    setAnalysisId(null);
    setAnalyzeError("");
    setAnalysisPackError("");
    setOneTimeReportRequired(false);
    setValidating(Boolean(next));
    if (!/\.(csv|xlsx)$/i.test(next.name)) {
      setValidating(false);
      setValidationError("Choose a .csv or .xlsx BOM file.");
      return;
    }
    if (next.size > 10 * 1024 * 1024) {
      setValidating(false);
      setValidationError("BOM file must be 10 MB or smaller.");
      return;
    }
    if (!(savedContext?.bomName || bomName).trim()) {
      setBomName(next.name.replace(/\.(csv|xlsx)$/i, ""));
    }
    let workingFile: File;
    let nextKey: string;
    try {
      // Materialize bytes immediately so a later NotFoundError on the picker
      // handle (or a failed IndexedDB draft write) cannot strand Validating.
      const materialized = await materializeBomFile(next);
      workingFile = materialized.file;
      nextKey = materialized.identityKey;
    } catch (err) {
      if (requestId !== validationRequestIdRef.current) return;
      setValidating(false);
      setFile(null);
      setValidation(null);
      setValidatedFileKey("");
      setFileContentKey("");
      selectedFileKeyRef.current = "";
      const message =
        err instanceof Error
          ? err.message
          : "The selected BOM file could not be read.";
      setValidationError(
        /notfound|not found|could not be found/i.test(message)
          ? "The selected BOM file became unavailable before validation. Re-select the file to continue."
          : message,
      );
      return;
    }
    if (requestId !== validationRequestIdRef.current) return;
    setFile(workingFile);
    selectedFileKeyRef.current = nextKey;
    setFileContentKey(nextKey);
    // Never gate POST /boms/validate on IndexedDB. Draft save is best-effort and
    // must not leave Validating stuck if open/put stalls.
    const previousDraftWrite = draftFileWriteRef.current || Promise.resolve();
    const draftWrite = previousDraftWrite
      .catch(() => undefined)
      .then(
        () =>
          new Promise<void>((resolve, reject) => {
            void saveDraftFile(workingFile, session).then(resolve, reject);
          }),
      );
    draftFileWriteRef.current = draftWrite;
    void draftWrite.catch((err) => {
      if (requestId !== validationRequestIdRef.current) return;
      setDraftPersistNotice(
        err instanceof Error
          ? `Draft could not be saved for later resume (${err.message}). Validation continues with the file still in memory.`
          : "Draft could not be saved for later resume. Validation continues with the file still in memory.",
      );
    });
    await runValidation(workingFile, requestId, nextKey, nextIntake);
  }

  async function onClearBom() {
    if (!session || analyzing || validating || clearingBom) return;
    setClearingBom(true);
    setIsPreflightOpen(false);
    setAnalysisJob(null);
    ++validationRequestIdRef.current;
    selectedFileKeyRef.current = "";
    if (fileInputRef.current) fileInputRef.current.value = "";
    setFile(null);
    setProjectName("");
    setBomName("");
    setRevision("A");
    setSourceAnalysisId(null);
    setSavedBomNameForAnalysis("");
    setSavedBomLoadError("");
    setValidating(false);
    setValidation(null);
    setValidationError("");
    setIntake(freshIntakeOptions());
    setAppliedIntake(freshIntakeOptions());
    setValidatedFileKey("");
    setFileContentKey("");
    setDraftPersistNotice("");
    setSummary(null);
    setAnalysisId(null);
    setAnalyzeError("");
    setAnalysisPackError("");
    setOneTimeReportRequired(false);
    ignoredTestDraftRef.current = false;
    setIgnoredTestDraft(false);
    clearDraftMeta(session);
    try {
      await draftFileWriteRef.current?.catch(() => undefined);
      await clearDraftFile(session);
      clearDraftMeta(session);
    } finally {
      setClearingBom(false);
    }
  }

  async function onSampleBom() {
    if (analyzing || validating) return;
    try {
      const response = await fetch("/sample-bom.csv", { cache: "force-cache" });
      if (!response.ok) throw new Error("The sample BOM is unavailable right now.");
      const text = await response.text();
      const sample = new File([text], "Cadivor_sample_BOM.csv", { type: "text/csv" });
      setProjectName("Sample controller project");
      setBomName("Sample controller BOM");
      await onFileChosen(sample);
    } catch (err) {
      setValidationError(err instanceof Error ? err.message : "Could not load the sample BOM.");
    }
  }

  async function onBuyAnalysisPack(placement: "near_limit" | "limit") {
    if (!session || analysisPackBusy) return;
    setAnalysisPackBusy(true);
    setAnalysisPackError("");
    trackMarketingEvent("upgrade_clicked", {
      intent: "bom-analysis-overage",
      placement,
      plan: String(billingSnapshot?.current_plan || planUsageSnapshot?.plan || "unknown").toLowerCase(),
    }, "/bom-analyzer");
    try {
      const result = await beginUsageOverageCheckout(session.access_token, "bom_analysis");
      if (!result.ok || !result.checkout?.url) {
        throw new Error(result.detail || "Billing could not be started. Please try again or contact support.");
      }
      trackMarketingEvent("checkout_started", {
        intent: "bom-analysis-overage",
        placement,
        plan: String(billingSnapshot?.current_plan || planUsageSnapshot?.plan || "unknown").toLowerCase(),
      }, "/bom-analyzer");
      window.location.assign(result.checkout.url);
    } catch (err) {
      setAnalysisPackError(err instanceof Error ? err.message : "Billing could not be started. Please try again or contact support.");
    } finally {
      setAnalysisPackBusy(false);
    }
  }

  function onRecheck() {
    if (!session || !file || validating || analyzing || !fileContentKey) return;
    const requestId = ++validationRequestIdRef.current;
    setValidating(true);
    setValidationError("");
    void runValidation(file, requestId, fileContentKey, intake);
  }

  function onColumnRoleChange(roleId: string, columnIndex: string) {
    if (!validation) return;
    const nextMapping = { ...(intake.columnMapping ?? validation.applied_mapping ?? {}) };
    for (const [index, role] of Object.entries(nextMapping)) {
      if (role === roleId) nextMapping[index] = "ignore";
    }
    if (columnIndex) nextMapping[columnIndex] = roleId;
    setIntake({ ...intake, columnMapping: nextMapping });
  }

  const intakeDirty = intakeSignature(intake) !== intakeSignature(appliedIntake);

  function onAnalyze() {
    if (!session || !file || analyzing) return;
    const matches =
      !intakeDirty &&
      Boolean(validation?.can_analyze) &&
      Boolean(fileContentKey) &&
      validatedFileKey === fileContentKey &&
      !validating;
    if (!matches) return;
    setAnalyzeError("");
    setOneTimeReportRequired(false);
    setSummary(null);
    setAnalysisId(null);
    setIsPreflightOpen(true);
    const job = startAnalyzeJob(
      file,
      session.access_token,
      {
        projectName: projectName.trim() || undefined,
        bomName: bomName.trim() || file.name.replace(/\.(csv|xlsx)$/i, ""),
        revision: revision.trim() || "A",
        sourceAnalysisId: sourceAnalysisId || undefined,
        intake: appliedIntake,
      },
      session,
    );
    setAnalysisJob(job);
    setAnalyzing(true);
  }

  useEffect(() => {
    if (directoryReanalysisStarted.current || !sourceAnalysisId || !session || !file ||
      !validation?.can_analyze || validating || analyzing || intakeDirty ||
      !fileContentKey || validatedFileKey !== fileContentKey) return;
    const params = new URLSearchParams(window.location.search);
    if (params.get("reanalyze") !== "1" || params.get("source_analysis_id") !== sourceAnalysisId) return;
    directoryReanalysisStarted.current = true;
    onAnalyze();
    // The validated file and its source determine this one-time handoff.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sourceAnalysisId, session, file, validation, validating, analyzing, intakeDirty, fileContentKey, validatedFileKey]);

  function onContinueInBackground() {
    if (!analyzing) return;
    markAnalyzeJobBackground(session || undefined);
    setIsPreflightOpen(false);
    router.push("/");
  }

  const validationMatchesFile = Boolean(
    file &&
      validation &&
      validatedFileKey &&
      fileContentKey &&
      validatedFileKey === fileContentKey,
  );

  if (!session) return null;

  const latestBomReports = latestReportsPerBom(recentReports);
  const visibleReports = recentReports
    .filter((row) => row.id || row.analysis_id)
    .sort((a, b) => Date.parse(String(b.created_at || "")) - Date.parse(String(a.created_at || "")))
    .slice(0, 5);
  const latestSavedReport = visibleReports[0];
  const scoredBomReports = latestBomReports
    .map((report) => numericReportValue(report, "health_score"))
    .filter((score): score is number => score !== null && score >= 0 && score <= 100);
  const averageHealthScore = scoredBomReports.length
    ? Math.round(scoredBomReports.reduce((sum, score) => sum + score, 0) / scoredBomReports.length)
    : null;
  const needsVerificationTotal = reportedCountTotal(latestBomReports, "needs_verification_count");
  const highRiskTotal = reportedCountTotal(latestBomReports, "high_risk_count");
  const canAnalyze = Boolean(
    file &&
      !intakeDirty &&
      validationMatchesFile &&
      validation?.can_analyze &&
      !analyzing &&
      !validating,
  );
  const hasValidationColumns = Boolean(validation && validation.columns?.length);
  const previewLines = groupBomPreviewRows(validation?.rows || [], groupPreviewDuplicates);
  const detectedRows = (validation?.row_count || 0) + (validation?.blank_rows_skipped || 0);
  const validLineCount =
    (validation?.counts?.rows_clean || 0) + (validation?.counts?.rows_with_warnings || 0);
  const needsReviewCount =
    (validation?.counts?.rows_with_warnings || 0) + (validation?.counts?.rows_with_errors || 0);
  const analysisProgress = analysisJob?.progress;
  const progressTotal = analysisProgress?.total || validation?.unique_part_count || 0;
  const progressProcessed = analysisProgress?.processed || 0;
  const progressPercent = Math.min(100, Math.max(0, analysisProgress?.percent || 0));
  const elapsedSeconds = analysisJob
    ? Math.max(1, (Date.now() - Date.parse(analysisJob.startedAt)) / 1000)
    : 1;
  const elapsedLabel = elapsedSeconds >= 60
    ? `${Math.floor(elapsedSeconds / 60)}m ${Math.floor(elapsedSeconds % 60)}s elapsed`
    : `${Math.floor(elapsedSeconds)}s elapsed`;
  const activeChecks = Math.max(0, Number(analysisProgress?.active_count || 0));
  const estimatedSeconds =
    analysisProgress?.eta_seconds ??
    (progressProcessed > 0 && progressTotal > progressProcessed
      ? Math.max(1, Math.ceil((progressTotal - progressProcessed) / (progressProcessed / elapsedSeconds)))
      : null);

  const usageLimits = asRecord(planUsageSnapshot?.limits);
  const usage = asRecord(planUsageSnapshot?.usage);
  const overageCredits = asRecord(usage.overage_credits);
  const monthlyLimit = Number(usageLimits.monthly_bom_limit);
  const monthlyUsed = Number(usage.analyses_this_month);
  const availableAnalysisCredits = Number(overageCredits.bom_analysis || 0);
  const hasFiniteMonthlyLimit = Number.isFinite(monthlyLimit) && monthlyLimit > 0;
  const reachedMonthlyLimit = hasFiniteMonthlyLimit && monthlyUsed >= monthlyLimit && availableAnalysisCredits <= 0;
  const nearMonthlyLimit = hasFiniteMonthlyLimit &&
    monthlyUsed >= Math.max(1, Math.ceil(monthlyLimit * 0.8)) &&
    monthlyUsed < monthlyLimit && availableAnalysisCredits <= 0;
  const analysisPack = asRecord(asRecord(billingSnapshot?.addons).bom_analysis);
  const analysisPackCredits = Number(analysisPack.credits);
  const analysisPackPrice = formatPriceFromCents(analysisPack.amount, analysisPack.currency);
  const canBuyAnalysisPack = billingSnapshot?.has_active_subscription === true && analysisPack.enabled === true;
  const analysisPackLabel = analysisPackCredits > 0
    ? `Buy ${analysisPackCredits.toLocaleString()} more analyses${analysisPackPrice ? ` · ${analysisPackPrice} one time` : ""}`
    : "Buy analysis pack";
  return (
    <Shell session={session}>
      <div className="cv-bom-page">
      <PageHeader
        meta={PAGE_META.bom}
        actions={
          <>
            <Link className="cv-button" href="/single-bom-report" target="_blank" rel="noreferrer">
              One-time report
            </Link>
            <SecondaryLink href="/reports">Saved analyses</SecondaryLink>
          </>
        }
      />

        <div className="cv-bom-kpis" aria-label="BOM workspace summary">
          <div className="cv-home-dashboard-kpi cv-bom-kpi-card">
            <KpiCard
              layout="dashboard"
              icon="layers"
              iconTone="blue"
              label="Active BOMs"
              value={reportsBusy ? "…" : reportsError ? "—" : latestBomReports.length.toLocaleString()}
              status={{
                label: reportsBusy ? "Loading" : reportsError ? "Unavailable" : "Workspace",
                tone: reportsBusy || reportsError ? "gray" : "blue",
              }}
              detail={reportsBusy ? "Loading saved BOMs" : reportsError ? "Saved analyses could not load" : "Latest saved revision per BOM"}
            />
          </div>
          <div className="cv-home-dashboard-kpi cv-bom-kpi-card">
            <KpiCard
              layout="dashboard"
              icon="shield"
              iconTone="amber"
              label="Parts needing verification"
              value={reportsBusy ? "…" : reportsError ? "—" : needsVerificationTotal === null ? "Not reported" : needsVerificationTotal.toLocaleString()}
              status={{
                label: reportsBusy ? "Loading" : reportsError || needsVerificationTotal === null ? "Unavailable" : needsVerificationTotal ? "Needs review" : "No pending parts",
                tone: reportsBusy || reportsError || needsVerificationTotal === null ? "gray" : needsVerificationTotal ? "amber" : "green",
              }}
              detail={reportsBusy ? "Loading saved analyses" : reportsError ? "Saved analyses could not load" : "Across the latest saved revisions"}
            />
          </div>
          <div className="cv-home-dashboard-kpi cv-bom-kpi-card">
            <KpiCard
              layout="dashboard"
              icon="risk"
              iconTone="red"
              label="High-risk components"
              value={reportsBusy ? "…" : reportsError ? "—" : highRiskTotal === null ? "Not reported" : highRiskTotal.toLocaleString()}
              status={{
                label: reportsBusy ? "Loading" : reportsError || highRiskTotal === null ? "Unavailable" : highRiskTotal ? "Critical" : "No high-risk parts",
                tone: reportsBusy || reportsError || highRiskTotal === null ? "gray" : highRiskTotal ? "red" : "green",
              }}
              detail={reportsBusy ? "Loading saved analyses" : reportsError ? "Saved analyses could not load" : "Across the latest saved revisions"}
            />
          </div>
          <div className="cv-home-dashboard-kpi cv-bom-kpi-card">
            <KpiCard
              layout="dashboard"
              icon="check"
              iconTone={averageHealthScore === null ? "blue" : averageHealthScore >= 85 ? "green" : averageHealthScore >= 60 ? "amber" : "red"}
              label="Average BOM health score"
              value={reportsBusy ? "…" : reportsError ? "—" : averageHealthScore === null ? "Not scored" : <>{averageHealthScore}<small className="cv-bom-kpi-score-suffix">/100</small></>}
              status={{
                label: reportsBusy ? "Loading" : reportsError ? "Unavailable" : averageHealthScore === null ? "No scored BOMs" : `${scoredBomReports.length} scored`,
                tone: reportsBusy || reportsError || averageHealthScore === null ? "gray" : averageHealthScore >= 85 ? "green" : averageHealthScore >= 60 ? "amber" : "red",
              }}
              detail={reportsBusy ? "Loading saved analyses" : reportsError ? "Saved analyses could not load" : "Average of latest scored revisions"}
            />
          </div>
        </div>

      <div className="cv-bom-workspace-grid">
        <section className="cv-card pad cv-bom-create-card">
          <div>
            <span className="cv-eyebrow cv-bom-create-eyebrow">New analysis</span>
            <h2 className="cv-card-title">Create a BOM analysis</h2>
            <p className="cv-card-subtitle">
              Upload a CSV or XLSX file. Preflight opens in a centered review window before analysis.
            </p>
            {loadingSavedBom ? (
              <div className="cv-evidence-context" role="status" style={{ marginTop: 10 }}>
                Loading the saved BOM and project details. No file upload is needed.
              </div>
            ) : null}
            {savedBomLoadError ? (
              <div className="cv-error" role="alert" style={{ marginTop: 10 }}>
                {savedBomLoadError} You can still choose a BOM file to continue.
              </div>
            ) : null}
            {sourceAnalysisId && file ? (
              <div className="cv-evidence-context" role="note" style={{ marginTop: 10 }}>
                <strong>Saved BOM loaded:</strong> {userFacingLabel(savedBomNameForAnalysis || bomName, "BOM")}.
                {" "}Its saved component list and project details are prefilled; no upload is needed.
                {" "}Analyzing creates a new report and leaves the current report unchanged.
              </div>
            ) : null}
          </div>

          {draftPersistNotice ? (
            <p className="cv-bom-validation-warnings" role="status">
              {draftPersistNotice}
            </p>
          ) : null}
          {ignoredTestDraft ? (
            <p className="cv-bom-guidance-note" role="status">
              A test-only draft was not loaded. Choose a BOM file to start a new analysis.
            </p>
          ) : null}

          {nearMonthlyLimit ? (
            <div className="cv-notice" role="status">
              <strong>You’ve used {monthlyUsed} of {monthlyLimit} BOM analyses this month.</strong>
              <p style={{ margin: "5px 0 10px" }}>
                The next analysis may be blocked when you reach your plan limit.
              </p>
              {canBuyAnalysisPack ? (
                <button
                  className="cv-button"
                  type="button"
                  disabled={analysisPackBusy}
                  onClick={() => void onBuyAnalysisPack("near_limit")}
                >
                  {analysisPackBusy ? "Opening checkout…" : analysisPackLabel}
                </button>
              ) : (
                <Link className="cv-button" href="/settings?tab=billing">Review plan and billing options</Link>
              )}
              {analysisPackError ? <p className="cv-error" role="alert" style={{ marginTop: 10 }}>{analysisPackError}</p> : null}
            </div>
          ) : null}

remove page metadata fields          <div
            className={`cv-upload-zone cv-bom-upload-zone cv-bom-dropzone${isDraggingBom ? " is-dragging" : ""}`}
            onDragOver={(event: DragEvent<HTMLDivElement>) => {
              event.preventDefault();
              setIsDraggingBom(true);
            }}
            onDragLeave={() => setIsDraggingBom(false)}
            onDrop={(event: DragEvent<HTMLDivElement>) => {
              event.preventDefault();
              setIsDraggingBom(false);
              const droppedFile = event.dataTransfer.files?.[0];
              if (droppedFile) void onFileChosen(droppedFile);
            }}
          >
            <div className="cv-bom-upload-icon" aria-hidden="true">
              <Icon name="upload" />
            </div>
            <h3>{file ? (sourceAnalysisId ? savedBomNameForAnalysis || bomName : file.name) : "Drop your BOM file here"}</h3>
            <p>
              {sourceAnalysisId
                ? "This saved BOM is ready to analyze. Review the part list in the preflight window or choose a different file."
                : "Choose a CSV or XLSX file, or drag it here. Preflight will open automatically so you can review the lines before analysis. Add Parent MPN and Line Type columns for assembly-level risk roll-ups."}
            </p>
            <div className="cv-bom-upload-controls">
              <label className="cv-bom-file-picker">
                <span>{file ? "Choose a different file" : "Choose file"}</span>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".csv,.xlsx"
                  disabled={analyzing || validating || clearingBom}
                  onChange={(e) => {
                    const selected = e.target.files?.[0] || null;
                    e.currentTarget.value = "";
                    if (selected) void onFileChosen(selected);
                  }}
                />
                <small>{file ? file.name : "CSV or XLSX · up to 10 MB"}</small>
              </label>
              <div className="cv-bom-upload-actions">
                {file && !isPreflightOpen ? (
                  <button
                    type="button"
                    className="cv-button small"
                    onClick={() => setIsPreflightOpen(true)}
                    disabled={analyzing || clearingBom}
                  >
                    Review preflight
                  </button>
                ) : null}
                {file ? (
                  <button
                    type="button"
                    className="cv-button secondary cv-bom-clear-button"
                    onClick={() => void onClearBom()}
                    disabled={analyzing || validating || clearingBom}
                    aria-label="Clear the selected BOM and return to a new analysis"
                  >
                    {clearingBom ? "Clearing…" : "Clear BOM"}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="cv-button cv-bom-sample-button"
                  onClick={() => void onSampleBom()}
                  disabled={analyzing || validating || clearingBom}
                >
                  {file ? "Replace with the 5-part sample BOM" : "Load the 5-part sample BOM"}
                </button>
              </div>
            </div>
            <p className="cv-small-note" data-testid="workspace-upload-privacy">
              Saved BOMs are scoped to your workspace. Part details may be sent to configured distributor APIs for supplier evidence. You can delete supported saved BOMs in the workspace or request account deletion from <a href="mailto:legal@cadivor.com">legal@cadivor.com</a>.
              {" "}<a href="https://www.cadivor.com/security/" target="_blank" rel="noopener noreferrer">Security and data handling</a>
            </p>
            <small className="cv-small-note cv-bom-evidence-note">
              Supplier evidence is fetched live when available.
            </small>
            <div className="cv-small-note cv-bom-template-links">
              <a href="/templates/cadivor-basic-bom-template.csv" download>Download basic BOM CSV template</a>
              <a href="/templates/cadivor-plm-erp-bom-template.csv" download>Download PLM / ERP item template</a>
            </div>
          </div>

          {file && !isPreflightOpen ? (
            <div className="cv-bom-preflight-reopen" role="status">
              <strong>{analyzing ? "Analysis is running in the preflight window." : "BOM file ready for review."}</strong>
              <span>
                {validationError || analyzeError ||
                  (validating ? "Checking columns and source lines…" : "Open the centered preflight window to review mappings, quantities, and source lines.")}
              </span>
              <button
                type="button"
                className="cv-button small"
                onClick={() => setIsPreflightOpen(true)}
                disabled={analyzing}
              >
                Review preflight
              </button>
            </div>
          ) : null}
        </section>

        <aside className="cv-bom-side-cards" aria-label="Saved review and getting started">
          {latestSavedReport ? (
            <section className="cv-card pad cv-bom-side-card cv-bom-resume-card" aria-labelledby="cv-bom-resume-title">
              <span className="cv-eyebrow">Continue your work</span>
              <h2 id="cv-bom-resume-title" className="cv-card-title">Continue a saved review</h2>
              <p className="cv-card-subtitle">Pick up with your most recently saved BOM analysis.</p>
              <div className="cv-bom-resume-summary">
                <strong>{userFacingLabel(latestSavedReport.project_name || latestSavedReport.bom_name || latestSavedReport.filename, "BOM analysis")}</strong>
                <span>
                  {userFacingLabel(latestSavedReport.bom_name || latestSavedReport.filename, "Saved BOM")}
                  {latestSavedReport.revision ? ` · Rev ${String(latestSavedReport.revision)}` : ""}
                </span>
                <span>
                  {latestSavedReport.total_parts != null ? `${String(latestSavedReport.total_parts)} parts` : "Part count not recorded"}
                  {" · "}
                  {latestSavedReport.health_score != null && Number.isFinite(Number(latestSavedReport.health_score))
                    ? `Health ${Math.round(Number(latestSavedReport.health_score))}`
                    : userFacingLabel(latestSavedReport.health_status, "Needs verification")}
                </span>
              </div>
              <Link
                className="cv-button primary cv-bom-resume-action"
                href={`/reports/${encodeURIComponent(String(latestSavedReport.id || latestSavedReport.analysis_id || ""))}`}
              >
                Open saved analysis <Icon name="arrow" aria-hidden="true" />
              </Link>
              <div className="cv-bom-resume-steps" aria-label="Next steps">
                <span><b>1</b> Review evidence</span>
                <span><b>2</b> Record a decision</span>
                <span><b>3</b> Monitor selected parts</span>
              </div>
            </section>
          ) : null}

          {!latestSavedReport && reportsBusy ? (
            <section
              className="cv-card pad cv-bom-side-card cv-bom-resume-card cv-bom-resume-skeleton"
              aria-label="Loading your saved review"
              aria-busy="true"
              role="status"
            >
              <span className="cv-eyebrow">Continue your work</span>
              <span className="cv-bom-skeleton-line is-heading" />
              <span className="cv-bom-skeleton-line is-subtitle" />
              <span className="cv-bom-skeleton-summary">
                <span className="cv-bom-skeleton-line" />
                <span className="cv-bom-skeleton-line is-short" />
                <span className="cv-bom-skeleton-line is-medium" />
              </span>
              <span className="cv-bom-skeleton-action" />
              <span className="cv-bom-skeleton-steps">
                <span className="cv-bom-skeleton-line is-medium" />
                <span className="cv-bom-skeleton-line is-medium" />
                <span className="cv-bom-skeleton-line is-medium" />
              </span>
            </section>
          ) : null}

          {!latestSavedReport && !reportsBusy && !reportsError ? (
            <section className="cv-card pad cv-bom-side-card cv-bom-checklist-card" aria-labelledby="cv-bom-first-run-title">
              <span className="cv-eyebrow">A simple workflow</span>
              <h2 id="cv-bom-first-run-title" className="cv-card-title">Get started</h2>
              <p className="cv-card-subtitle">From your first BOM to an evidence-backed engineering decision.</p>
              <ol className="cv-bom-checklist">
                <li>
                  <span className="cv-bom-check-icon cv-bom-check-number">1</span>
                  <div><strong>Upload a BOM</strong><small>Choose a CSV or XLSX file, or load the sample.</small></div>
                </li>
                <li>
                  <span className="cv-bom-check-icon cv-bom-check-number">2</span>
                  <div><strong>Review the top blocker</strong><small>Inspect its evidence, or review the highest-priority finding if none are blocked.</small></div>
                </li>
                <li>
                  <span className="cv-bom-check-icon cv-bom-check-number">3</span>
                  <div><strong>Ask Cadivor a question</strong><small>Get context on a part, alert, or evidence source.</small></div>
                </li>
                <li>
                  <span className="cv-bom-check-icon cv-bom-check-number">4</span>
                  <div><strong>Create a decision record</strong><small>Capture the chosen action and its rationale.</small></div>
                </li>
                <li>
                  <span className="cv-bom-check-icon cv-bom-check-number">5</span>
                  <div><strong>Turn on monitoring</strong><small>Opt in to scheduled supplier checks for selected parts.</small></div>
                </li>
              </ol>
            </section>
          ) : null}

          {!latestSavedReport && reportsError ? (
            <section className="cv-card pad cv-bom-side-card" aria-labelledby="cv-bom-recent-error-title">
              <h2 id="cv-bom-recent-error-title" className="cv-card-title">Continue your review</h2>
              <p className="cv-bom-recent-state" role="alert">
                Saved analyses could not load. <Link href="/reports">Open saved analyses</Link>.
              </p>
            </section>
          ) : null}
        </aside>

        <section className="cv-card pad cv-bom-recent-card" aria-labelledby="cv-bom-recent-title">
            <div className="cv-bom-recent-heading">
              <div>
                <span className="cv-eyebrow">Saved work</span>
                <h2 id="cv-bom-recent-title" className="cv-card-title">Recent analyses</h2>
                <p className="cv-card-subtitle">Return to a report, check its review status, or open the full report.</p>
              </div>
              <Link href="/reports" className="cv-bom-view-all">View all</Link>
            </div>

            {reportsBusy ? (
              <p className="cv-bom-recent-state" role="status">Loading saved analyses…</p>
            ) : reportsError ? (
              <p className="cv-bom-recent-state" role="alert">
                Recent analyses could not load. <Link href="/reports">Open Saved analyses</Link>.
              </p>
            ) : visibleReports.length ? (
              <div className="cv-bom-recent-table-wrap">
                <table className="cv-bom-recent-table">
                  <thead>
                    <tr><th scope="col">Project</th><th scope="col">BOM / revision</th><th scope="col">Parts</th><th scope="col">Health</th><th scope="col">Status</th><th scope="col">Report</th></tr>
                  </thead>
                  <tbody>
                    {visibleReports.map((row) => {
                      const id = String(row.id || row.analysis_id || "");
                      const projectLabel = userFacingLabel(row.project_name, String(row.bom_name || row.filename || "BOM analysis"));
                      const bomLabel = userFacingLabel(row.bom_name || row.filename, "Saved BOM");
                      const numericHealth = numericReportValue(row, "health_score");
                      const healthScore = numericHealth !== null && numericHealth >= 0 && numericHealth <= 100
                        ? Math.round(numericHealth)
                        : null;
                      const hasHealth = healthScore !== null;
                      const healthTone = healthScore === null ? "unscored" : healthScore >= 85 ? "green" : healthScore >= 60 ? "amber" : "red";
                      const healthStatus = String(row.health_status || "").trim();
                      const needsVerification = !hasHealth || /needs verification|unknown|not scored|not reported|no data/i.test(healthStatus);
                      return (
                        <tr key={id}>
                          <td>
                            <Link href={`/reports/${encodeURIComponent(id)}`} className="cv-bom-recent-project" title={projectLabel}>
                              {projectLabel}
                            </Link>
                          </td>
                          <td>
                            <span className="cv-bom-recent-bom" title={bomLabel}>{bomLabel}</span>
                            <small className="cv-bom-recent-revision">{row.revision ? `Rev ${String(row.revision)}` : "Revision not recorded"}</small>
                          </td>
                          <td>{row.total_parts != null && Number.isFinite(Number(row.total_parts)) ? Number(row.total_parts) : "—"}</td>
                          <td>
                            {healthScore === null ? (
                              <span className="cv-bom-health-unscored">Not scored</span>
                            ) : (
                              <div className={`cv-bom-health-cell is-${healthTone}`}>
                                <div
                                  className="cv-bom-health-meter"
                                  role="progressbar"
                                  aria-label={`BOM health score ${healthScore} out of 100`}
                                  aria-valuemin={0}
                                  aria-valuemax={100}
                                  aria-valuenow={healthScore}
                                >
                                  <span style={{ width: `${healthScore}%` }} />
                                </div>
                                <span className="cv-bom-health-score">{healthScore}<small>/100</small></span>
                              </div>
                            )}
                          </td>
                          <td><span className={`cv-bom-recent-badge ${needsVerification ? "is-review" : "is-complete"}`}>{needsVerification ? "Needs verification" : "Complete"}</span></td>
                          <td>
                            <Link href={`/reports/${encodeURIComponent(id)}`} className="cv-bom-report-link" aria-label={`View report for ${projectLabel}`}>
                              <Icon name="report" aria-hidden="true" /> View report <span aria-hidden="true">→</span>
                            </Link>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="cv-bom-recent-state">
                No saved reports yet. Create an analysis, then return here to continue.
              </p>
            )}
          </section>
      </div>
      <dialog
        ref={preflightDialogRef}
        className="cv-bom-import-modal"
        aria-labelledby="cv-bom-import-title"
        onCancel={(event) => {
          event.preventDefault();
          if (!analyzing) setIsPreflightOpen(false);
        }}
      >
        <div className="cv-bom-import-shell">
          <header className="cv-bom-modal-header">
            <div className="cv-bom-modal-heading">
              <span className="cv-eyebrow">{analyzing ? "BOM analysis" : "BOM import"}</span>
              <h2 id="cv-bom-import-title">{analyzing ? "Analysis in progress" : "BOM Import & Preflight"}</h2>
              <p>{file?.name || "No BOM file selected"}</p>
            </div>
            {!analyzing ? (
              <div className="cv-bom-modal-header-actions">
                <button
                  type="button"
                  className="cv-button small"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={validating || clearingBom}
                >
                  Replace File
                </button>
                <button
                  type="button"
                  className="cv-button small"
                  onClick={() => setIsPreflightOpen(false)}
                >
                  Cancel
                </button>
              </div>
            ) : null}
            {!analyzing ? (
              <div className="cv-bom-modal-fields">
                <label className="cv-field">
                  <span>Project</span>
                  <input
                    value={projectName}
                    onChange={(event) => setProjectName(event.target.value)}
                    placeholder="e.g. Motor controller"
                    disabled={clearingBom}
                  />
                </label>
                <label className="cv-field">
                  <span>BOM name</span>
                  <input
                    value={bomName}
                    onChange={(event) => setBomName(event.target.value)}
                    placeholder="Defaults to filename"
                    disabled={clearingBom}
                  />
                </label>
                <label className="cv-field">
                  <span>Revision</span>
                  <input
                    value={revision}
                    onChange={(event) => setRevision(event.target.value)}
                    placeholder="e.g. A"
                    disabled={clearingBom}
                  />
                </label>
              </div>
            ) : null}
          </header>

          {analysisJob?.status === "succeeded" && summary ? (
            <div className="cv-bom-analysis-complete" role="status">
              <span className="cv-bom-analysis-complete-mark" aria-hidden="true">✓</span>
              <p className="cv-eyebrow">Analysis complete</p>
              <h3>Analysis Complete!</h3>
              <p>
                {summary.total_parts} components checked. Your report is saved and ready.
              </p>
              <Link className="cv-button primary small" href={`/reports/${encodeURIComponent(summary.analysis_id)}`}>
                View Report <span aria-hidden="true">→</span>
              </Link>
            </div>
          ) : analyzing ? (
            <section className="cv-bom-progress-view" aria-label="BOM analysis progress">
              <div className="cv-bom-progress-intro">
                <span className="cv-bom-progress-orbit" aria-hidden="true"><span /></span>
                <div>
                  <p className="cv-eyebrow">Live analysis</p>
                  <h3>Analyzing {bomName || file?.name || "BOM"} ({progressTotal || "…"} components)...</h3>
                  <p className="cv-bom-eta">
                    {estimatedSeconds !== null
                      ? `Estimated time remaining: ~${estimatedSeconds} seconds`
                      : analysisProgress?.stage === "suppliers"
                        ? `${elapsedLabel} · ${activeChecks} component checks active · estimate updates after the first supplier results`
                        : analysisProgress?.stage === "finalizing"
                          ? `${elapsedLabel} · ${analysisProgress.status_message || "Finishing the report"}`
                          : `${elapsedLabel} · Preparing supplier checks`}
                  </p>
                </div>
              </div>

              <div className="cv-bom-progress-meter-row">
                <div
                  className="cv-bom-progress-meter"
                  role="progressbar"
                  aria-label="BOM analysis progress"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={progressPercent}
                >
                  <span style={{ width: `${progressPercent}%` }} />
                </div>
                <strong>{progressPercent}%</strong>
              </div>
              <p className="cv-bom-progress-counter">
                <strong>{progressPercent}%</strong> · {progressProcessed.toLocaleString()} of {progressTotal.toLocaleString()} parts checked
                {analysisProgress?.stage === "suppliers" && activeChecks > 0 ? ` · ${activeChecks} checks active` : ""}
              </p>

              <ol className="cv-bom-progress-stages" aria-label="Analysis stages">
                <li className={analysisProgress?.stage === "normalizing" ? "is-active" : "is-complete"}>
                  <span className="cv-bom-progress-stage-mark" aria-hidden="true">{analysisProgress?.stage === "normalizing" ? "⟳" : "✓"}</span>
                  <span><strong>Stage 1: Normalizing MPNs & manufacturer aliases</strong><small>Preparing component identities and duplicate lines.</small></span>
                </li>
                <li className={analysisProgress?.stage === "suppliers" ? "is-active" : ["finalizing", "complete"].includes(analysisProgress?.stage || "") ? "is-complete" : ""}>
                  <span className="cv-bom-progress-stage-mark" aria-hidden="true">{analysisProgress?.stage === "suppliers" ? "⟳" : ["finalizing", "complete"].includes(analysisProgress?.stage || "") ? "✓" : "2"}</span>
                  <span><strong>Stage 2: Querying authorized suppliers (DigiKey, Mouser, Newark)</strong><small>
                    {progressProcessed.toLocaleString()} of {progressTotal.toLocaleString()} components checked
                    {analysisProgress?.stage === "suppliers" && activeChecks > 0 ? ` · ${activeChecks} active` : ""}
                  </small></span>
                </li>
                <li className={analysisProgress?.stage === "finalizing" ? "is-active" : analysisProgress?.stage === "complete" ? "is-complete" : ""}>
                  <span className="cv-bom-progress-stage-mark" aria-hidden="true">{analysisProgress?.stage === "finalizing" ? "⟳" : analysisProgress?.stage === "complete" ? "✓" : "3"}</span>
                  <span><strong>Stage 3: Calculating risk scores, compliance & alternates</strong><small>Finalizing risk scoring, report checks, and saved analysis.</small></span>
                </li>
              </ol>

              <p className="cv-bom-progress-ticker" role="status" aria-live="polite">
                <span className="cv-bom-progress-ticker-dot" aria-hidden="true" />
                {analysisProgress?.status_message || "Preparing the first component checks…"}
              </p>
              <button type="button" className="cv-bom-background-link" onClick={onContinueInBackground}>
                Continue in Background <span aria-hidden="true">→</span>
              </button>
            </section>
          ) : (
            <>
              <div className="cv-bom-preflight-summary" aria-label="BOM preflight summary">
                <div><span>Detected rows</span><strong>{validation ? detectedRows.toLocaleString() : "—"}</strong></div>
                <div><span>Valid lines</span><strong>{validation ? validLineCount.toLocaleString() : "—"}</strong></div>
                <div><span>Blank rows</span><strong>{validation ? (validation.blank_rows_skipped || 0).toLocaleString() : "—"}</strong></div>
                <div><span>Needs review</span><strong>{validation ? needsReviewCount.toLocaleString() : "—"}</strong></div>
                <div><span>Total BOM Qty</span><strong>{validation?.total_quantity != null ? validation.total_quantity.toLocaleString() : "—"}</strong></div>
              </div>

              <div className="cv-bom-preflight-content">
                <section className="cv-bom-preflight-step" aria-labelledby="cv-bom-mapping-heading">
                  <div className="cv-bom-preflight-step-heading">
                    <span className="cv-bom-step-number">1</span>
                    <div><h3 id="cv-bom-mapping-heading">Column role mapping</h3><p>Confirm which source columns identify each component field.</p></div>
                  </div>
                  {hasValidationColumns ? (
                    <div className="cv-bom-role-map-wrap">
                      <table className="cv-bom-role-map">
                        <thead><tr><th>Field</th><th>Column from file</th><th>Match status</th></tr></thead>
                        <tbody>
                          {[
                            { id: "mpn", label: "MPN" },
                            { id: "manufacturer", label: "Manufacturer" },
                            { id: "quantity", label: "Quantity" },
                            { id: "description", label: "Description" },
                          ].map((role) => {
                            const effectiveMapping = intake.columnMapping ?? validation?.applied_mapping ?? {};
                            const mappedColumn = validation?.columns?.find((column) => effectiveMapping[String(column.index)] === role.id);
                            const statusLabel = !mappedColumn
                              ? "Needs mapping"
                              : intake.columnMapping
                                ? "Manually mapped"
                                : validation?.mapping_source === "user"
                                  ? "Confirmed"
                                  : "Auto-matched";
                            const statusClass = !mappedColumn ? "is-review" : intake.columnMapping || validation?.mapping_source === "user" ? "is-manual" : "is-matched";
                            return (
                              <tr key={role.id}>
                                <th scope="row">{role.label}</th>
                                <td>
                                  <select
                                    aria-label={`Source column for ${role.label}`}
                                    value={mappedColumn ? String(mappedColumn.index) : ""}
                                    disabled={validating || analyzing}
                                    onChange={(event) => onColumnRoleChange(role.id, event.target.value)}
                                  >
                                    <option value="">Select a column</option>
                                    {validation?.columns?.map((column) => (
                                      <option key={column.index} value={String(column.index)}>{column.source}</option>
                                    ))}
                                  </select>
                                </td>
                                <td><span className={`cv-bom-match-pill ${statusClass}`}>{statusLabel}</span></td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  ) : validating ? (
                    <p className="cv-bom-preflight-loading" role="status">Checking column headers and source rows…</p>
                  ) : (
                    <p className="cv-bom-preflight-loading">No column mapping is available yet. Replace the file or retry validation.</p>
                  )}
                </section>

                <section className="cv-bom-preflight-step" aria-labelledby="cv-bom-preview-heading">
                  <div className="cv-bom-preflight-step-heading cv-bom-preview-heading-row">
                    <span className="cv-bom-step-number">2</span>
                    <div><h3 id="cv-bom-preview-heading">Preview parsed lines</h3><p>Check quantities and part identities before the analysis starts.</p></div>
                    <label className="cv-bom-group-toggle">
                      <input
                        type="checkbox"
                        checked={groupPreviewDuplicates}
                        onChange={(event) => setGroupPreviewDuplicates(event.target.checked)}
                        disabled={!validation?.rows?.length}
                      />
                      <span>Group duplicate parts in preview</span>
                    </label>
                  </div>
                  <p className="cv-bom-preview-note">Grouping summarizes repeated MPN + Parent MPN lines in this preview. The saved analysis retains the original source lines.</p>
                  {validating ? <p className="cv-bom-preflight-loading" role="status">Updating the preview with your latest choices…</p> : null}
                  {validation?.rows?.length ? (
                    <>
                      <div className="cv-bom-preview-count">
                        Showing {validation.rows_shown ?? validation.rows.length} of {validation.rows_total ?? validation.rows.length} source lines · {previewLines.length} preview rows
                        {validation.rows_truncated ? " · flagged rows are included first" : ""}
                      </div>
                      <div className="cv-bom-preview-scroll">
                        <table className="cv-bom-preview-table">
                          <thead><tr><th>Source line</th><th>Status</th><th>MPN</th><th>Manufacturer</th><th>Qty</th><th>Description</th></tr></thead>
                          <tbody>
                            {previewLines.map((line) => {
                              const normalized = line.row.normalized || {};
                              const mpn = String(normalized.mpn ?? line.row.raw.mpn ?? "—");
                              const manufacturer = String(normalized.manufacturer ?? line.row.raw.manufacturer ?? "—");
                              const description = String(normalized.description ?? line.row.raw.description ?? "—");
                              const statusLabel = line.status === "error" ? "Fix needed" : line.status === "warning" || line.status === "excluded" ? "Review" : "Ready";
                              return (
                                <tr key={line.rowNumbers.join("-")} className={`is-${line.status}`}>
                                  <td>{line.rowNumbers.join(", ")}</td>
                                  <td><span className={`cv-bom-preview-status is-${line.status}`}>{statusLabel}</span></td>
                                  <td className="cv-bom-preview-mpn">{mpn}</td>
                                  <td>{manufacturer}</td>
                                  <td>{typeof line.quantity === "number" ? line.quantity.toLocaleString() : line.quantity}</td>
                                  <td className="cv-bom-preview-description" title={description}>{description}</td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    </>
                  ) : validating ? null : <p className="cv-bom-preflight-loading">No source lines are ready to preview.</p>}
                  {validation?.errors?.length ? (
                    <div className="cv-error cv-bom-modal-validation-errors" role="alert">
                      <strong>Fix before analysis</strong>
                      <ul>{validation.errors.map((message) => <li key={message}>{message}</li>)}</ul>
                    </div>
                  ) : null}
                  {validation?.warnings?.length ? (
                    <details className="cv-bom-modal-validation-warnings">
                      <summary>Validation notes ({validation.warnings.length})</summary>
                      <ul>{validation.warnings.map((message) => <li key={message}>{message}</li>)}</ul>
                    </details>
                  ) : null}
                  {validationError && !validation?.errors?.length ? <p className="cv-error" role="alert">{validationError}</p> : null}
                  {intakeDirty ? (
                    <div className="cv-bom-preflight-dirty" role="status">
                      <span>Column roles or line corrections changed. Re-check to apply them before analysis.</span>
                      <button type="button" className="cv-button small" disabled={validating || analyzing} onClick={onRecheck}>
                        Re-check with my changes
                      </button>
                    </div>
                  ) : null}
                  {validation?.rows?.length ? (
                    <details className="cv-bom-line-details">
                      <summary>Review or correct individual source lines ({validation.rows_total ?? validation.rows.length})</summary>
                      <BomIntakeReview
                        validation={validation}
                        options={intake}
                        onChange={setIntake}
                        onApply={onRecheck}
                        dirty={intakeDirty}
                        busy={validating || analyzing}
                        showHeader={false}
                        showStats={false}
                        showMapping={false}
                        showOptions={true}
                        showIssues={false}
                        showRows={true}
                        showNotes={true}
                        showApply={false}
                      />
                    </details>
                  ) : null}
                </section>

                {analyzeError ? (
                  <div className="cv-error cv-bom-modal-analyze-error" role="alert">
                    <strong>Analysis could not be completed</strong>
                    <p>{analyzeError}</p>
                    <p className="cv-small-note">Your selected file and project details are still available. Resolve the issue, then retry.</p>
                    {oneTimeReportRequired || reachedMonthlyLimit ? (
                      <div className="cv-bom-analysis-limit-actions">
                        {canBuyAnalysisPack ? (
                          <div>
                            <button className="cv-button small" type="button" disabled={analysisPackBusy} onClick={() => void onBuyAnalysisPack("limit")}>
                              {analysisPackBusy ? "Opening checkout…" : analysisPackLabel}
                            </button>
                            <p className="cv-small-note">Add analysis capacity to your subscription, then retry this BOM.</p>
                          </div>
                        ) : reachedMonthlyLimit ? <p><Link href="/settings?tab=billing">Review plan and usage options</Link></p> : null}
                        {analysisPackError ? <p role="alert">{analysisPackError}</p> : null}
                        {oneTimeReportRequired ? (
                          <div>
                            <Link className="cv-button small" href="/single-bom-report" target="_blank" rel="noreferrer">Open one-time report purchase</Link>
                            <p className="cv-small-note">Keep this BOM open. Return here after checkout, then retry the analysis.</p>
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>

              <footer className="cv-bom-modal-footer">
                <p>
                  {validating
                    ? "Preflight is updating. Analysis will unlock when checks finish."
                    : intakeDirty
                      ? "Re-check your changes before running the analysis."
                      : validation?.can_analyze
                        ? `${validation.unique_part_count.toLocaleString()} unique components are ready to analyze.`
                        : validationError || "Resolve required column or line issues before analysis."}
                </p>
                <button
                  type="button"
                  className="cv-button primary cv-bom-run-analysis"
                  onClick={onAnalyze}
                  disabled={!canAnalyze}
                >
                  {analyzeError ? "Retry BOM Analysis →" : "Run BOM Analysis →"}
                </button>
              </footer>
            </>
          )}
        </div>
      </dialog>
      </div>
    </Shell>
  );
}
