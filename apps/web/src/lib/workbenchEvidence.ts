export function formatLeadWeeks(weeks: number | null | undefined): string {
  return weeks == null || !Number.isFinite(weeks) ? "Not reported" :
    `${Number(weeks.toFixed(1)).toLocaleString("en-US", { maximumFractionDigits: 1 })} weeks`;
}

export function formatPlanMoney(amount: number | null | undefined, currency: string): string {
  if (amount == null || !Number.isFinite(amount)) return "Price not provided";
  const code = /^[A-Z]{3}$/.test(currency) ? currency : "USD";
  return `${code} ${amount.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export type OfferEvidence = {
  exact: boolean; price: number | null; currency: string; priceVerified: boolean;
  stock: number | null; stockVerified: boolean; purchaseQuantity: number; expired: boolean;
};

export function offerEvidenceState(offer: OfferEvidence): "executable" | "quote-only" | "unavailable" {
  if (!offer.exact || !offer.priceVerified || !offer.currency || offer.price == null ||
      offer.price <= 0 || offer.expired || offer.purchaseQuantity <= 0) return "quote-only";
  if (offer.stockVerified && offer.stock === 0) return "unavailable";
  if (!offer.stockVerified || offer.stock == null || offer.stock < offer.purchaseQuantity) return "quote-only";
  return "executable";
}

export type CapacityLine = {
  available: number | null; quantityPerBuild: number; verified: boolean;
  lifecycleRisk: boolean; replacement: boolean;
};

export type DiscoveryBlocker = {
  key: string; stock: number | null; quantityPerBuild: number; required: number;
  lifecycleRisk: boolean; needsDiscovery: boolean; hasSufficientApprovedAlternate: boolean;
  discoveryAttemptedAt?: string;
};

export function mitigationGapReason(evidence: Record<string, unknown> | undefined): string {
  if (!evidence) return "Refresh supplier evidence · Inspect & Compare";
  const suppliers = Array.isArray(evidence.supplier_diagnostics) ? evidence.supplier_diagnostics : [];
  const limited = suppliers.find(row => row && typeof row === "object" && row.reason === "rate_limited");
  if (limited) return `${String(limited.supplier || "Supplier")} 429 throttled · Retry refresh`;
  const candidates = Array.isArray(evidence.candidate_diagnostics) ? evidence.candidate_diagnostics : [];
  if (candidates.some(row => row && typeof row === "object" && String(row.reason).includes("qualification_required")))
    return "Alternate fit needs verification · Inspect & Compare";
  if (candidates.some(row => row && typeof row === "object" && String(row.reason).includes("insufficient_stock")))
    return "Alternate stock below target · Add manual stock";
  if (suppliers.some(row => row && typeof row === "object" && row.reason === "api_timeout"))
    return "Supplier timed out · Retry refresh";
  if (evidence.discovery_status === "exact_snapshot_missing_or_stale")
    return "Exact evidence expired · Retry refresh";
  return "No qualifying stocked alternate returned · Inspect & Compare";
}

// Resume interrupted runs with unsearched lines first, then the oldest searches.
// The limit applies to a request batch, not the entire BOM.
export function rankSupplyDiscovery(lines: DiscoveryBlocker[], limit = lines.length): DiscoveryBlocker[] {
  const attempted = (line: DiscoveryBlocker) => {
    const timestamp = Date.parse(line.discoveryAttemptedAt || "");
    return Number.isFinite(timestamp) ? timestamp : 0;
  };
  return lines.filter(line => line.needsDiscovery && !line.hasSufficientApprovedAlternate)
    .sort((a, b) => {
      const capacity = (line: DiscoveryBlocker) => line.lifecycleRisk || line.stock == null || line.quantityPerBuild <= 0
        ? 0 : Math.floor(line.stock / line.quantityPerBuild);
      return attempted(a) - attempted(b) || capacity(a) - capacity(b) || a.key.localeCompare(b.key);
    }).slice(0, Math.max(0, limit));
}

export function bestBlockerMitigation<T extends { stock: number; leadWeeks: number | null; unitPrice: number | null }>(
  options: T[], quantityPerBuild: number, target: number, currentStock: number | null, lifecycleRisk: boolean,
): T | undefined {
  if (quantityPerBuild <= 0 || target <= 0) return undefined;
  return options.filter(option => Number.isFinite(option.stock) && option.stock > 0
    && (lifecycleRisk || option.stock > (currentStock ?? 0)))
    .sort((a, b) => Math.min(target, Math.floor(b.stock / quantityPerBuild))
      - Math.min(target, Math.floor(a.stock / quantityPerBuild))
      || (a.leadWeeks ?? Infinity) - (b.leadWeeks ?? Infinity)
      || (a.unitPrice ?? Infinity) - (b.unitPrice ?? Infinity))[0];
}

// Unknown stock and unresolved lifecycle risks cannot establish a verified
// whole-BOM capacity, even if the selected line has ample inventory.
export function verifiedScenarioCapacity(lines: CapacityLine[], target: number): number {
  if (!lines.length || target <= 0 || lines.some(line => !line.verified ||
    line.available === null || line.quantityPerBuild <= 0 || (line.lifecycleRisk && !line.replacement))) return 0;
  return Math.max(0, Math.min(target, ...lines.map(line =>
    Math.floor((line.available ?? 0) / line.quantityPerBuild))));
}

export function mitigationRationale(input: {
  mpn: string; original: string; target: number; supported: number;
  stock: number; required: number; scenario: string; manual: boolean;
}): string {
  const { mpn, original, target, supported, stock, required, scenario, manual } = input;
  const shortage = Math.max(0, required - stock);
  const coverage = supported >= target
    ? `The current whole-BOM scenario supports ${target.toLocaleString("en-US")} of ${target.toLocaleString("en-US")} builds.`
    : `The current whole-BOM scenario supports ${supported.toLocaleString("en-US")} of ${target.toLocaleString("en-US")} builds based on verified evidence.`;
  return `Supply continuity review for ${original}: selected ${mpn} under ${scenario}. ${coverage} This option records ${stock.toLocaleString("en-US")} units against ${required.toLocaleString("en-US")} required; the option alone is ${shortage.toLocaleString("en-US")} units short.` +
    (manual ? " Stock is user-entered and has not been independently verified." : "") +
    " This hold is for review and does not approve an alternate or authorize a purchase. Confirm stock, fit and commercial terms before release.";
}
