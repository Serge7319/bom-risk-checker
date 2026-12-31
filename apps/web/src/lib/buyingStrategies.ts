export type BuyingStrategy = "low-cost" | "fastest" | "resilient" | "single-po";

export type BasketOffer = {
  supplier: string;
  currency: string;
  extendedPrice: number | null;
  purchaseQuantity: number;
  stock: number | null;
  stockVerified: boolean;
  leadTimeWeeks: number | null;
  leadTimeVerified: boolean;
  verified: boolean;
  source?: string;
  sourceUrl?: string;
  quoteReference?: string;
  priceBreakQuantity?: number | null;
  isApprovedAlternate?: boolean;
  approvedAlternateMpn?: string;
  approvedAlternateManufacturer?: string;
  approvedDecisionId?: string;
};

export type BasketLine = {
  key: string;
  /** Whether the original part is eligible without an engineering override. */
  eligible: boolean;
  riskOverride?: boolean;
  options: BasketOffer[];
};
export type BasketPlan = {
  strategy: BuyingStrategy;
  offers: Map<string, BasketOffer>;
  ready: number;
  suppliers: number;
  totals: Record<string, number>;
  maxLead: number | null;
  leadComplete: boolean;
  backedUp: number;
  consolidationExact: boolean;
};

export function usableOffer(offer: BasketOffer) {
  return Boolean(offer.verified && offer.stockVerified && offer.stock !== null
    && offer.stock >= offer.purchaseQuantity && offer.purchaseQuantity > 0
    && offer.currency && offer.extendedPrice !== null && offer.extendedPrice > 0);
}

/** A blocked original can be replaced by a scoped approved alternate, or
 * retained under an explicit risk override. Neither bypasses stock/price checks. */
export function canUseBuyingOffer(line: Pick<BasketLine, "eligible" | "riskOverride">, offer: BasketOffer) {
  const approved = offer.isApprovedAlternate === true
    && Boolean(offer.approvedAlternateMpn?.trim() && offer.approvedDecisionId?.trim());
  const validIdentity = !offer.isApprovedAlternate || approved;
  return validIdentity && (line.eligible || approved || (line.riskOverride === true && !offer.isApprovedAlternate))
    && usableOffer(offer);
}

/** Restore a saved one-build catalog plan only when its offers still match. */
export function restoreCatalogPlan(
  lines: BasketLine[], strategy: BuyingStrategy, selections: unknown,
): BasketPlan | null {
  if (!Array.isArray(selections) || selections.length !== lines.length
    || new Set(lines.map(line => line.key)).size !== lines.length) return null;
  const offers = new Map<string, BasketOffer>();
  const suppliers = new Set<string>();
  const totals: Record<string, number> = {};
  let maxLead: number | null = null, leadComplete = true, backedUp = 0;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const usable = line.options.filter(o => canUseBuyingOffer(line, o));
    const names = new Set(usable.map(o => o.supplier.trim().toLowerCase()));
    if (names.size >= 2) backedUp++;
    for (const name of names) suppliers.add(name);
    const selected = selections[i];
    if (selected == null) {
      if (usable.length) return null;
      continue;
    }
    if (typeof selected !== "object" || !Number.isInteger(selected.index)) return null;
    const offer = line.options[selected.index];
    if (!offer || !canUseBuyingOffer(line, offer)
      || offer.supplier !== selected.supplier || offer.currency !== selected.currency
      || offer.extendedPrice !== selected.extendedPrice || offer.purchaseQuantity !== selected.purchaseQuantity
      || (offer.sourceUrl || "") !== selected.sourceUrl || (offer.quoteReference || "") !== selected.quoteReference) return null;
    offers.set(line.key, offer);
    totals[offer.currency] = (totals[offer.currency] || 0) + (offer.extendedPrice || 0);
    if (!offer.leadTimeVerified || offer.leadTimeWeeks === null) leadComplete = false;
    else maxLead = Math.max(maxLead ?? 0, offer.leadTimeWeeks);
  }
  // The planner reports the number of assigned suppliers.
  const assigned = new Set([...offers.values()].map(o => o.supplier.trim().toLowerCase()));
  return { strategy, offers, ready: offers.size, suppliers: assigned.size, totals, maxLead,
    leadComplete, backedUp, consolidationExact: suppliers.size <= 12 };
}

const supplierKey = (offer: BasketOffer) => offer.supplier.trim().toLowerCase();
const lead = (offer: BasketOffer) => offer.leadTimeVerified ? offer.leadTimeWeeks ?? Infinity : Infinity;

// Currencies are never added or compared as equivalent. Prefer the currency
// covering the most eligible lines, then compare offers within that currency.
export function buildBuyingPlan(lines: BasketLine[], strategy: BuyingStrategy): BasketPlan {
  const candidates = lines.map(line => ({
    key: line.key,
    options: line.options.filter(offer => canUseBuyingOffer(line, offer)),
  }));
  const currencyCounts = new Map<string, number>();
  for (const line of candidates) {
    for (const currency of new Set(line.options.map(o => o.currency))) {
      currencyCounts.set(currency, (currencyCounts.get(currency) || 0) + 1);
    }
  }
  const currency = [...currencyCounts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0]?.[0];
  // Keep lines with only another currency visible, but do not rank unlike
  // monetary amounts against one another.
  const rows = candidates;
  const costOrder = (a: BasketOffer, b: BasketOffer) => {
    if (a.currency !== b.currency) {
      if (a.currency === currency) return -1;
      if (b.currency === currency) return 1;
      return a.currency.localeCompare(b.currency);
    }
    return (a.extendedPrice ?? Infinity) - (b.extendedPrice ?? Infinity)
      || lead(a) - lead(b) || supplierKey(a).localeCompare(supplierKey(b));
  };
  const supplierNames = [...new Set(rows.flatMap(row => row.options.map(supplierKey)))].sort();
  let allowed: Set<string> | null = null;
  const exact = supplierNames.length <= 12;
  if (strategy === "single-po" && supplierNames.length) {
    // Cover the most lines first, then minimize supplier count and price.
    // Enumerate subsets for typical distributor baskets. For larger sets use
    // greedy set cover and mark the result as approximate.
    const score = (set: Set<string>) => {
      let covered = 0, cost = 0;
      for (const row of rows) {
        const best = row.options.filter(o => set.has(supplierKey(o))).sort(costOrder)[0];
        if (best) { covered++; if (best.currency === currency) cost += best.extendedPrice || 0; }
      }
      return { covered, cost };
    };
    if (exact) {
      let best = { covered: -1, count: Infinity, cost: Infinity };
      for (let mask = 1; mask < (1 << supplierNames.length); mask++) {
        const set = new Set(supplierNames.filter((_, i) => mask & (1 << i)));
        const s = score(set);
        if (s.covered > best.covered || (s.covered === best.covered
          && (set.size < best.count || (set.size === best.count && s.cost < best.cost)))) {
          best = { ...s, count: set.size }; allowed = set;
        }
      }
    } else {
      allowed = new Set<string>();
      const uncovered = new Set(rows.filter(r => r.options.length).map(r => r.key));
      while (uncovered.size) {
        const ranking = supplierNames.filter(s => !allowed!.has(s)).map(s => ({
          s, count: rows.filter(r => uncovered.has(r.key) && r.options.some(o => supplierKey(o) === s)).length,
        })).sort((a, b) => b.count - a.count || a.s.localeCompare(b.s));
        if (!ranking[0]?.count) break;
        allowed.add(ranking[0].s);
        for (const r of rows) if (r.options.some(o => supplierKey(o) === ranking[0].s)) uncovered.delete(r.key);
      }
    }
  }
  const offers = new Map<string, BasketOffer>();
  const assigned = new Map<string, number>();
  for (const row of rows) {
    const options = row.options.filter(o => !allowed || allowed.has(supplierKey(o)));
    options.sort((a, b) => {
      if (strategy === "fastest") {
        const delta = lead(a) - lead(b);
        if (delta && !Number.isNaN(delta)) return delta;
      }
      if (strategy === "resilient") {
        // All offers here have enough stock. Spread the primary basket across
        // sources while retaining other eligible vendors as backup options.
        const delta = (assigned.get(supplierKey(a)) || 0) - (assigned.get(supplierKey(b)) || 0);
        if (delta) return delta;
      }
      return costOrder(a, b);
    });
    if (options[0]) {
      offers.set(row.key, options[0]);
      const s = supplierKey(options[0]);
      assigned.set(s, (assigned.get(s) || 0) + 1);
    }
  }
  const totals: Record<string, number> = {};
  let maxLead: number | null = null, leadComplete = true;
  for (const offer of offers.values()) {
    totals[offer.currency] = (totals[offer.currency] || 0) + (offer.extendedPrice || 0);
    if (!offer.leadTimeVerified || offer.leadTimeWeeks === null) leadComplete = false;
    else maxLead = Math.max(maxLead ?? 0, offer.leadTimeWeeks);
  }
  return { strategy, offers, ready: offers.size, suppliers: assigned.size, totals, maxLead, leadComplete,
    backedUp: rows.filter(r => new Set(r.options.map(supplierKey)).size >= 2).length,
    consolidationExact: exact };
}

/** Display names for distributors that appear under several spellings. */
export function buyingSupplierLabel(value: string): string {
  const label = value.trim();
  const key = label.toLowerCase().replace(/[^a-z0-9]/g, "");
  if (key.includes("digikey")) return "DigiKey";
  if (key.includes("mouser")) return "Mouser";
  if (key.includes("newark")) return "Newark";
  return label || "Other";
}

/** Compare the selected offer on each line, including its purchasing terms. */
export function buyingOfferIdentity(offer: BasketOffer): string {
  return JSON.stringify([
    buyingSupplierLabel(offer.supplier).toLowerCase(),
    offer.currency.trim().toUpperCase(), offer.purchaseQuantity, offer.extendedPrice,
    offer.priceBreakQuantity ?? null, offer.sourceUrl?.trim() || "",
    offer.quoteReference?.trim() || "", offer.source?.trim() || "",
    offer.leadTimeVerified ? offer.leadTimeWeeks : null,
    offer.isApprovedAlternate === true, offer.approvedAlternateMpn?.trim().toUpperCase() || "",
    offer.approvedAlternateManufacturer?.trim().toLowerCase() || "", offer.approvedDecisionId || "",
  ]);
}

export function buyingVendorSplit(plan: BasketPlan): string[] {
  const counts = new Map<string, { label: string; count: number }>();
  for (const offer of plan.offers.values()) {
    const label = buyingSupplierLabel(offer.supplier);
    const key = label.toLowerCase();
    const entry = counts.get(key) || { label, count: 0 };
    entry.count++;
    counts.set(key, entry);
  }
  return [...counts.values()]
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
    .map(({ label, count }) => `${count} ${label}`);
}

export function compareBuyingPlans(plan: BasketPlan, baseline: BasketPlan) {
  const sameLines = baseline.ready > 0 && plan.offers.size === baseline.offers.size
    && [...baseline.offers.keys()].every(key => plan.offers.has(key));
  const sameBasket = sameLines && [...baseline.offers].every(([key, offer]) =>
    buyingOfferIdentity(offer) === buyingOfferIdentity(plan.offers.get(key)!));
  const sameCurrencies = sameLines && [...baseline.offers].every(([key, offer]) =>
    offer.currency.trim().toUpperCase() === plan.offers.get(key)!.currency.trim().toUpperCase());
  // Match the cents displayed on the cards and never convert currencies implicitly.
  const costDeltas = sameCurrencies ? Object.fromEntries(Object.keys(baseline.totals).sort().map(currency => [
    currency, (Math.round((plan.totals[currency] || 0) * 100) - Math.round((baseline.totals[currency] || 0) * 100)) / 100,
  ])) : null;
  const leadDelta = sameLines && plan.leadComplete && baseline.leadComplete
    && plan.maxLead !== null && baseline.maxLead !== null ? plan.maxLead - baseline.maxLead : null;
  return { sameBasket, costDeltas, leadDelta };
}

export function hasAlternateExecutableOffers(lines: BasketLine[], baseline: BasketPlan): boolean {
  return lines.some(line => {
    const chosen = baseline.offers.get(line.key);
    return chosen && line.options.some(offer => canUseBuyingOffer(line, offer)
      && buyingOfferIdentity(offer) !== buyingOfferIdentity(chosen));
  });
}

export function formatBuyingPlanDelta(comparison: ReturnType<typeof compareBuyingPlans>): string {
  const { costDeltas, leadDelta } = comparison;
  const costs = costDeltas ? Object.entries(costDeltas).map(([currency, amount]) => {
    const sign = amount > 0 ? "+" : amount < 0 ? "-" : "";
    const value = Math.abs(amount).toFixed(2);
    return currency === "USD" ? `${sign}$${value}` : `${sign}${currency} ${value}`;
  }) : ["Cost delta unavailable"];
  const weeks = leadDelta === null ? null : Number(leadDelta.toFixed(1));
  const lead = weeks === null ? "Lead-time delta unverified"
    : `${weeks > 0 ? "+" : weeks < 0 ? "-" : ""}${Math.abs(weeks)} wks lead time`;
  return [...costs, lead].join(" · ");
}

export function vendorSwitch(from?: string | null, to?: string | null) {
  if (!from?.trim() || !to?.trim()) return null;
  const previous = buyingSupplierLabel(from);
  const next = buyingSupplierLabel(to);
  return previous.toLowerCase() === next.toLowerCase() ? null : { from: previous, to: next };
}
