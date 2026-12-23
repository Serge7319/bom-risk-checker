import type { DecisionRecord } from "./api";

type Obj = Record<string, unknown>;
export function decisionBOMSearchHref(mpn?: string | null): string {
  const query = (mpn || "").trim();
  return query ? `/reports?search=${encodeURIComponent(query)}` : "/reports";
}
export type DecisionFilter = "all" | "approved" | "hold" | "override";
export type MoneyDelta = { amount: number; currency: string; percent: number | null };

function object(value: unknown): Obj {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Obj : {};
}
function number(value: unknown): number | null {
  if (typeof value !== "number" && typeof value !== "string") return null;
  if (typeof value === "string" && !value.trim()) return null;
  const result = Number(value);
  return Number.isFinite(result) && result >= 0 ? result : null;
}
function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}
function verified(side: Obj): boolean {
  return side.supplier_data_verified === true || side.identity_status === "verified";
}
function comparison(record: DecisionRecord): Obj {
  const snapshot = object(record.comparison_snapshot);
  const candidates = Array.isArray(snapshot.candidate_snapshots) ? snapshot.candidate_snapshots.map(object) : [];
  return candidates.find(candidate => text(candidate.part_b).toLowerCase() === text(record.part_b).toLowerCase())
    || (candidates.length ? {} : snapshot);
}
function price(side: Obj): { value: number; currency: string } | null {
  if (!verified(side)) return null;
  const offers = (Array.isArray(side.supplier_offers) ? side.supplier_offers : []).map(object)
    .filter(offer => {
      const minimum = number(offer.minimum_order_quantity);
      const threshold = number(offer.price_break_quantity);
      return (minimum === null || minimum <= 1) && (threshold === null || threshold <= 1);
    });
  const priced = offers.filter(item => number(item.unit_price) !== null && /^[A-Z]{3}$/.test(text(item.currency).toUpperCase()));
  if (new Set(priced.map(item => text(item.currency).toUpperCase())).size > 1) return null;
  if (Array.isArray(side.supplier_offers) && side.supplier_offers.length && !priced.length) return null;
  const offer = priced.sort((a, b) => (number(a.unit_price) ?? Infinity) - (number(b.unit_price) ?? Infinity))[0];
  const value = number(offer?.unit_price ?? side.unit_price);
  const currency = text(offer?.currency || side.unit_price_currency || side.currency).toUpperCase();
  return value !== null && value > 0 && /^[A-Z]{3}$/.test(currency) ? { value, currency } : null;
}

export function decisionMetrics(record: DecisionRecord) {
  const evidence = object(comparison(record).supplier_evidence);
  const original = object(evidence.part_a);
  const candidate = object(evidence.part_b);
  const before = price(original);
  const after = price(candidate);
  const delta: MoneyDelta | null = before && after && before.currency === after.currency
    ? { amount: after.value - before.value, currency: before.currency,
        percent: (after.value - before.value) / before.value * 100 }
    : null;
  if (!verified(candidate)) return { delta, stock: null, lead: null, baselineLead: null, compliance: [] as string[] };
  const stock = number(candidate.total_market_stock ?? candidate.stock_total);
  const leadFor = (side: Obj) => {
    if (!verified(side)) return null;
    const leads = (Array.isArray(side.lead_time_evidence) ? side.lead_time_evidence : [])
      .map(row => number(object(row).weeks)).filter((value): value is number => value !== null);
    return leads.length ? Math.max(...leads) : number(side.lead_time_weeks);
  };
  const lead = leadFor(candidate);
  const baselineLead = leadFor(original);
  const compliance = object(candidate.compliance_evidence);
  const hasCompliance = Object.keys(compliance).some(key => ["rohs", "reach"].includes(key.toLowerCase()));
  const labels = hasCompliance ? ["rohs", "reach"].map(kind => {
    const key = Object.keys(compliance).find(name => name.toLowerCase() === kind);
    const proof = object(key ? compliance[key] : undefined);
    const status = text(proof.reported_value).toLowerCase().replace(/^supplier reports (?:rohs|reach)\s+/, "");
    const positive = !proof.conflict && !proof.partial &&
      (/^(compliant|yes|true|rohs\s*3(?:\s+compliant)?|fully compliant)$/.test(status)
        || (kind === "reach" && /^(unaffected|not affected)$/.test(status)));
    const negative = !proof.conflict && !proof.partial && /^(non[- ]compliant|not compliant|no|false|affected)$/.test(status);
    return `${kind === "rohs" ? "RoHS" : "REACH"} ${positive ? "✓" : negative ? "Non-compliant" : "Unknown"}`;
  }) : [];
  return { delta, stock, lead, baselineLead, compliance: labels };
}

export function formatDelta(delta: MoneyDelta): string {
  const sign = delta.amount < -0.0000001 ? "−" : delta.amount > 0.0000001 ? "+" : "";
  const magnitude = Math.abs(delta.amount);
  const amount = magnitude.toFixed(magnitude > 0 && magnitude < 0.01 ? 4 : 2);
  const symbol = delta.currency === "USD" ? "$" : `${delta.currency} `;
  return `${sign}${symbol}${amount}`;
}

export function netDecisionImpact(records: DecisionRecord[]) {
  const totals = new Map<string, number>();
  let comparable = 0;
  for (const record of records) {
    if (record.decision !== "approve_alternate") continue;
    const delta = decisionMetrics(record).delta;
    if (!delta) continue;
    comparable++;
    totals.set(delta.currency, (totals.get(delta.currency) || 0) + delta.amount);
  }
  return { comparable, totals: Array.from(totals, ([currency, amount]) => ({ currency, amount, percent: null })) };
}

export function displayRationale(rationale: string): string {
  const value = (rationale || "").trim();
  if (value === "Review the decision record for comparison evidence.") return "";
  // The original workflow generated this full evidence dump as its default rationale.
  if (/^Compared .+ with original .+ using .+ parameters\. Current evidence reports .+; confirm datasheet, footprint, and system compatibility before release\.$/.test(value)) return "";
  return value;
}
