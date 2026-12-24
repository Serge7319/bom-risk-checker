import type { DirectoryRun } from "./api";

const usdFormatter = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const dateFormatter = new Intl.DateTimeFormat("en-US", {
  month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
});

export function reportUpdatedAt(run: Pick<DirectoryRun, "updated_at" | "created_at">): number | null {
  for (const value of [run.updated_at, run.created_at]) {
    if (!value) continue;
    const timestamp = Date.parse(value);
    if (Number.isFinite(timestamp)) return timestamp;
  }
  return null;
}

export function formatDirectoryDate(timestamp: number | null): string {
  return timestamp === null || !Number.isFinite(timestamp) ? "—" : dateFormatter.format(timestamp);
}

export type DirectoryProject = { id: string; name: string; runs: DirectoryRun[]; latest: DirectoryRun; modifiedAt: number };
export function groupDirectory(runs: DirectoryRun[]): DirectoryProject[] {
  const groups = new Map<string, DirectoryProject>();
  const sorted = [...runs].sort((a, b) =>
    (Date.parse(b.revision_created_at || b.created_at) || 0) - (Date.parse(a.revision_created_at || a.created_at) || 0)
    || (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0) || b.id.localeCompare(a.id));
  for (const run of sorted) {
    let group = groups.get(run.project_id);
    if (!group) {
      group = { id: run.project_id, name: run.project_name || "Project", runs: [], latest: run, modifiedAt: 0 };
      groups.set(run.project_id, group);
    }
    group.runs.push(run);
    group.modifiedAt = Math.max(group.modifiedAt, reportUpdatedAt(run) ?? 0);
  }
  return [...groups.values()];
}
export function riskStatus(run: DirectoryRun): "High risk" | "Medium risk" | "Needs verification" | "Healthy" {
  if ((run.high_risk_count ?? 0) > 0) return "High risk";
  if ((run.medium_risk_count ?? 0) > 0) return "Medium risk";
  if (run.health_score == null || !run.total_parts) return "Needs verification";
  return "Healthy";
}
export function runTitle(run: DirectoryRun) {
  return run.display_name || run.bom_name || run.filename || "Saved BOM";
}
export function matchesDirectory(run: DirectoryRun, query: string) {
  const q = query.trim().toLowerCase();
  return !q || [run.project_name, run.bom_name, run.display_name, run.filename, run.revision, ...(run.mpns || [])]
    .some(value => String(value || "").toLowerCase().includes(q));
}
export function formatDirectoryCost(run: DirectoryRun) {
  return run.total_cost == null || !Number.isFinite(run.total_cost) ? "—" : usdFormatter.format(run.total_cost);
}

export function isExportableReport(run: Pick<DirectoryRun, "exportable">) {
  return run.exportable === true;
}

/** One current exportable run per BOM, matching the summary's BOM count. */
export function currentExportableRunIds(runs: DirectoryRun[]): Set<string> {
  const latest = new Map<string, DirectoryRun>();
  for (const run of runs) {
    const previous = latest.get(run.bom_id);
    if (!previous || Date.parse(run.created_at) > Date.parse(previous.created_at)) latest.set(run.bom_id, run);
  }
  return new Set([...latest.values()].filter(isExportableReport).map(run => run.id));
}
