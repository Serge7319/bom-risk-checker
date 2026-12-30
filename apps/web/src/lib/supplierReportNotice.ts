/** A saved deferral is historical. Routine request pacing is not a cooldown. */
export function supplierReportNotice(cooldownUntil: string | null | undefined, deferred: number, now: number) {
  const until = cooldownUntil ? Date.parse(cooldownUntil) : NaN;
  if (Number.isFinite(until) && until > now) {
    return { kind: "cooldown" as const, until };
  }
  if (deferred > 0) return { kind: "incomplete" as const, until: null };
  return null;
}
