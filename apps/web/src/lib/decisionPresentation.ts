import type { DecisionRecord } from "@/lib/api";

export function engineerVerified(record?: Partial<DecisionRecord> | null): boolean {
  if (!record || record.decision !== "approve_alternate" || !record.reviewer?.trim()) return false;
  const checks = new Set([...(record.validation_checks || []), ...(record.engineering_verification?.checks || [])]);
  // Older signed records may have checks without a separate evidence note.
  return ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"]
    .every((check) => checks.has(check));
}

export function decisionAppearance(decision: string, fallback: string) {
  if (decision === "approve_alternate") return { tone: "approved", label: "Approved Alternate" };
  if (["accept_residual_risk", "override_safe", "conditional_approval"].includes(decision))
    return { tone: "override", label: decision === "conditional_approval" ? "Conditional Approval" : "Risk Accepted / Override" };
  if (["hold_for_review", "defer_for_validation", "reject_alternate"].includes(decision))
    return { tone: "hold", label: decision === "reject_alternate" ? "Rejected Alternate" : "Hold for Review" };
  return { tone: "neutral", label: fallback || "Decision" };
}
