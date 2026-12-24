/** Display the time of the last full-BOM supplier check. */
export function formatLastChecked(value: string | null | undefined, now: number): string {
  if (!value) return "Never";
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return "Never";
  const minutes = Math.max(0, Math.floor((now - time) / 60000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(time);
}
