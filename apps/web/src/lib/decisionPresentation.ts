import type { DecisionRecord } from "@/lib/api";

export function engineerVerified(record?: Partial<DecisionRecord> | null): boolean {
  if (!record || record.decision !== "approve_alternate" || !record.reviewer?.trim()) return false;
  const checks = new Set([...(record.validation_checks || []), ...(record.engineering_verification?.checks || [])]);
  // Older signed records may have checks without a separate evidence note.
  return ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"]
    .every((check) => checks.has(check));
}
