"use client";

import { invalidateWorkspaceQueries } from "@/lib/queryCache";
import {
  analyzeBom,
  ApiError,
  DEFAULT_BOM_INTAKE_OPTIONS,
  type AnalyzeSummary,
  type BomIntakeOptions,
  type BomValidationPreview,
  type Session,
} from "@/lib/api";
import {
  clearFinishedAnalyzeJob as clearFinishedAnalyzeJobBase,
  getActiveAnalyzeJob as getActiveAnalyzeJobBase,
  markAnalyzeJobBackground as markAnalyzeJobBackgroundBase,
  markAnalyzeJobNotificationShown as markAnalyzeJobNotificationShownBase,
  identityKey as jobIdentityKey,
  parseAnalyzeSummary,
  resetAnalyzeJobsForTests as resetAnalyzeJobsForTestsBase,
  startAnalyzeJobWithRunner,
  subscribeAnalyzeJob as subscribeAnalyzeJobBase,
  type AnalyzeJob as AnalyzeJobBase,
  type AnalyzeJobStatus as AnalyzeJobStatusBase,
  type JobSessionIdentity,
} from "@/lib/bomAnalyzeJobs";
import {
  draftFileRecordId,
  draftMetaStorageKey,
  fileContentDigest,
  fileIdentityKey,
  materializeBomFile,
} from "@/lib/bomFileIdentity";

export {
  draftFileRecordId,
  draftMetaStorageKey,
  fileContentDigest,
  fileIdentityKey,
  materializeBomFile,
};

export type { BomValidationPreview };
export { parseAnalyzeSummary };

export type SessionIdentity = Pick<Session, "user_id" | "email" | "workspace_id">;
export type AnalyzeJobStatus = AnalyzeJobStatusBase;
export type AnalyzeJob = AnalyzeJobBase;

export function getActiveAnalyzeJob(session?: SessionIdentity) {
  return getActiveAnalyzeJobBase(session);
}
export function subscribeAnalyzeJob(
  listener: (job: AnalyzeJob | null) => void,
  session?: SessionIdentity,
) {
  return subscribeAnalyzeJobBase(listener, session);
}
export function markAnalyzeJobBackground(session?: SessionIdentity): void {
  markAnalyzeJobBackgroundBase(session);
}
export function markAnalyzeJobNotificationShown(session?: SessionIdentity): void {
  markAnalyzeJobNotificationShownBase(session);
}
export function clearFinishedAnalyzeJob(session?: SessionIdentity): void {
  clearFinishedAnalyzeJobBase(session);
}
export function resetAnalyzeJobsForTests(): void {
  resetAnalyzeJobsForTestsBase();
}

const REVIEW_KEY = "cadivor_bom_review_progress";
const DB_NAME = "cadivor_bom_analyzer_draft";
const STORE = "files";

export type BomDraftMeta = {
  projectName: string;
  bomName: string;
  revision: string;
  fileName: string;
  fileSize: number;
  fileType: string;
  fileKey: string;
  updatedAt: string;
  validation: BomValidationPreview | null;
  validationError: string;
  /** The mapping, corrections, and options the saved validation was run with. */
  intake: BomIntakeOptions;
  analysisId: string | null;
  sourceAnalysisId: string | null;
  summary: AnalyzeSummary | null;
  analyzeError: string;
  oneTimeReportRequired: boolean;
};

const INTERNAL_TEST_DRAFT_MARKER =
  /(?<![a-z0-9])(?:synthetic|preview|fixture|e2e|qa)(?![a-z0-9])/i;
const INTERNAL_TEST_BOM_MARKER =
  /(?<![a-z0-9])test[\s_-]*bom(?:[\s_-]*\d+)?(?![a-z0-9])/i;
const INTERNAL_SMOKE_MARKER =
  /(?<![a-z0-9])(?:smoke[\s_-]+(?:test|nested|flat)|(?:nested|flat)[\s_-]+smoke)(?![a-z0-9])/i;

export function isInternalTestDraft(meta: Partial<BomDraftMeta>): boolean {
  const label = [meta.projectName, meta.bomName, meta.fileName, meta.revision]
    .map((value) => String(value || "").trim())
    .filter(Boolean)
    .join(" ");
  return Boolean(
    INTERNAL_TEST_DRAFT_MARKER.test(label) ||
      INTERNAL_TEST_BOM_MARKER.test(label) ||
      INTERNAL_SMOKE_MARKER.test(label),
  );
}

export type BomReviewProgress = {
  analysisId: string;
  risksOpenedAt?: string;
  evidenceReviewedAt?: string;
  decisionRecordedAt?: string;
  monitorOpenedAt?: string;
};

type DraftFileRecord = {
  id: string;
  name: string;
  type: string;
  lastModified: number;
  blob: Blob;
};

/** Scope drafts/jobs by authenticated user AND workspace. */
export function identityKey(session?: SessionIdentity | JobSessionIdentity): string {
  return jobIdentityKey(session);
}

function reviewStorageKey(analysisId: string, session?: SessionIdentity): string {
  return `${REVIEW_KEY}:${identityKey(session)}:${analysisId}`;
}

export function emptyDraftMeta(): BomDraftMeta {
  return {
    projectName: "",
    bomName: "",
    revision: "A",
    fileName: "",
    fileSize: 0,
    fileType: "",
    fileKey: "",
    updatedAt: new Date().toISOString(),
    validation: null,
    validationError: "",
    intake: { ...DEFAULT_BOM_INTAKE_OPTIONS, rowCorrections: {} },
    analysisId: null,
    sourceAnalysisId: null,
    summary: null,
    analyzeError: "",
    oneTimeReportRequired: false,
  };
}

/** Drop upload cell samples before browser metadata is stored or restored.

The column-role table uses samples only while the current preview is on screen.
After a reload the review is rebuilt from the file, so keeping them would leave
unassigned price, stock, and inventory values in localStorage.
*/
export function validationWithoutCellSamples(
  validation: BomValidationPreview | null | undefined,
): BomValidationPreview | null {
  if (!validation) return null;
  const columns = Array.isArray(validation.columns)
    ? validation.columns.map((column) => ({ ...column, sample: [] as string[] }))
    : validation.columns;
  return { ...validation, columns, rows: [] };
}

export function readDraftMeta(session?: SessionIdentity): BomDraftMeta {
  if (typeof window === "undefined") return emptyDraftMeta();
  try {
    const raw = window.localStorage.getItem(draftMetaStorageKey(session));
    if (!raw) return emptyDraftMeta();
    const parsed = JSON.parse(raw) as BomDraftMeta;
    const summary = parsed.summary ? parseAnalyzeSummary(parsed.summary) : null;
    return {
      ...emptyDraftMeta(),
      ...parsed,
      summary,
      validation: validationWithoutCellSamples(parsed.validation),
    };
  } catch {
    return emptyDraftMeta();
  }
}

export function writeDraftMeta(meta: BomDraftMeta, session?: SessionIdentity): void {
  if (typeof window === "undefined") return;
  const summary = meta.summary ? parseAnalyzeSummary(meta.summary) : null;
  const next = {
    ...meta,
    summary,
    validation: validationWithoutCellSamples(meta.validation),
    updatedAt: new Date().toISOString(),
  };
  try {
    window.localStorage.setItem(draftMetaStorageKey(session), JSON.stringify(next));
  } catch {
    // Draft metadata is best-effort; a full browser quota must not break intake.
  }
}

export function clearDraftMeta(session?: SessionIdentity): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(draftMetaStorageKey(session));
}

const DRAFT_SAVE_TIMEOUT_MS = 2000;

function withTimeout<T>(promise: Promise<T>, ms: number, message: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error(message)), ms);
    promise.then(
      (value) => {
        window.clearTimeout(timer);
        resolve(value);
      },
      (error) => {
        window.clearTimeout(timer);
        reject(error);
      },
    );
  });
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = window.indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE, { keyPath: "id" });
      }
    };
    request.onblocked = () =>
      reject(new Error("BOM draft storage is blocked by another browser tab."));
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error("IndexedDB unavailable"));
  });
}

export async function saveDraftFile(file: File, session?: SessionIdentity): Promise<void> {
  if (typeof window === "undefined") {
    throw new Error("Draft persistence is only available in the browser.");
  }
  if (!window.indexedDB) {
    throw new Error("This browser does not support draft file persistence.");
  }
  const db = await withTimeout(
    openDb(),
    DRAFT_SAVE_TIMEOUT_MS,
    "Timed out opening BOM draft storage.",
  );
  try {
    await withTimeout(
      new Promise<void>((resolve, reject) => {
        try {
          const tx = db.transaction(STORE, "readwrite");
          tx.objectStore(STORE).put({
            id: draftFileRecordId(session),
            name: file.name,
            type: file.type,
            lastModified: file.lastModified,
            blob: file,
          } satisfies DraftFileRecord);
          tx.oncomplete = () => resolve();
          tx.onerror = () => reject(tx.error || new Error("Could not save BOM draft file"));
          tx.onabort = () => reject(tx.error || new Error("BOM draft save was aborted"));
        } catch (error) {
          reject(error instanceof Error ? error : new Error("Could not save BOM draft file"));
        }
      }),
      DRAFT_SAVE_TIMEOUT_MS,
      "Timed out saving BOM draft file.",
    );
  } finally {
    db.close();
  }
}

export async function loadDraftFile(session?: SessionIdentity): Promise<File | null> {
  if (typeof window === "undefined" || !window.indexedDB) return null;
  try {
    const db = await openDb();
    try {
      const record = await new Promise<DraftFileRecord | undefined>((resolve, reject) => {
        const tx = db.transaction(STORE, "readonly");
        const request = tx.objectStore(STORE).get(draftFileRecordId(session));
        request.onsuccess = () => resolve(request.result as DraftFileRecord | undefined);
        request.onerror = () =>
          reject(request.error || new Error("Could not load BOM draft file"));
      });
      if (!record?.blob) return null;
      return new File([record.blob], record.name, {
        type: record.type,
        lastModified: record.lastModified,
      });
    } finally {
      db.close();
    }
  } catch {
    return null;
  }
}

export async function clearDraftFile(session?: SessionIdentity): Promise<void> {
  if (typeof window === "undefined" || !window.indexedDB) return;
  try {
    const db = await openDb();
    try {
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(STORE, "readwrite");
        tx.objectStore(STORE).delete(draftFileRecordId(session));
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Could not clear BOM draft file"));
      });
    } finally {
      db.close();
    }
  } catch {
    // Draft cleanup is best-effort.
  }
}

export function readReviewProgress(
  analysisId: string,
  session?: SessionIdentity,
): BomReviewProgress {
  if (typeof window === "undefined") return { analysisId };
  try {
    const raw = window.localStorage.getItem(reviewStorageKey(analysisId, session));
    if (!raw) return { analysisId };
    const parsed = JSON.parse(raw) as BomReviewProgress;
    return { ...parsed, analysisId };
  } catch {
    return { analysisId };
  }
}

export function markReviewProgress(
  analysisId: string,
  patch: Partial<BomReviewProgress>,
  session?: SessionIdentity,
): BomReviewProgress {
  const next = { ...readReviewProgress(analysisId, session), ...patch, analysisId };
  if (typeof window !== "undefined") {
    window.localStorage.setItem(reviewStorageKey(analysisId, session), JSON.stringify(next));
  }
  return next;
}

export function startAnalyzeJob(
  file: File,
  token: string,
  meta: {
    projectName?: string;
    bomName?: string;
    revision?: string;
    sourceAnalysisId?: string;
    intake?: BomIntakeOptions;
  },
  session?: SessionIdentity,
): AnalyzeJob {
  return startAnalyzeJobWithRunner(
    file,
    token,
    meta,
    session,
    async (f, t, m, onProgress, jobId) => {
      const result = await analyzeBom(f as File, t, m, jobId, onProgress);
      invalidateWorkspaceQueries();
      return result;
    },
    (err) => ({
      message: err instanceof Error ? err.message : "Analyze failed",
      oneTimeReportRequired:
        err instanceof ApiError && ["one_time_report_required", "one_time_report_size_limit"].includes(String(err.payload.code)),
    }),
  );
}
