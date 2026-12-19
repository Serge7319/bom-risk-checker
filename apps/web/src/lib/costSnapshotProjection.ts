type Row = Record<string, unknown>;

function number(value: unknown): number | null {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const parsed = Number(String(value).replace(/,/g, ""));
  return Number.isFinite(parsed) ? parsed : null;
}

// Project only snapshots whose recorded baseline can be reproduced. More complex
// quotes stay with the server calculation, including user-entered pricing.
export function projectSavedCost(
  rows: Row[], quantity: number, recordedQuantity: number, recordedRunCost: number | null, currency: string,
): number | null {
  if (!rows.length || !currency || !recordedRunCost || quantity < 1 || recordedQuantity < 1) return null;
  const groups = new Map<string, { rows: Row[]; perBuild: number }>();
  for (const row of rows) {
    if (String(row["Price Evidence"] || "").startsWith("User-entered")) return null;
    if (number(row["Unit Price"]) === null) {
      // An unpriced row with offers may acquire an applicable tier at the new
      // quantity. Leave that coverage change to the full calculation.
      if (Array.isArray(row["All Verified Offers"]) && row["All Verified Offers"].length) return null;
      continue;
    }
    if (String(row.Currency || "").toUpperCase() !== currency.toUpperCase()) return null;
    const key = JSON.stringify([row["Part Number"], row.Manufacturer, row["Price Source"]]);
    const count = number(row["Quantity per Build"]);
    if (count === null || count < 0 || !row["Price Source"]) return null;
    const group = groups.get(key) || { rows: [], perBuild: 0 };
    group.rows.push(row);
    group.perBuild += count;
    groups.set(key, group);
  }
  function total(builds: number): number | null {
    let cost = 0;
    for (const group of groups.values()) {
      const row = group.rows[0];
      const source = String(row["Price Source"] || "").toLowerCase();
      const offers = Array.isArray(row["All Verified Offers"]) ? row["All Verified Offers"] as Row[] : [];
      const required = group.perBuild * builds;
      const candidates = offers.filter(offer =>
        String(offer.distributor || "").toLowerCase() === source &&
        String(offer.currency || "").toUpperCase() === currency.toUpperCase(),
      ).flatMap(offer => {
        const minimum = Math.ceil(number(offer.minimum_order_quantity) || 0);
        const pack = Math.max(1, Math.ceil(number(offer.pack_quantity) || 1));
        const purchase = Math.ceil(Math.max(required, minimum) / pack) * pack;
        const tier = number(offer.price_break_quantity) || 0;
        const price = number(offer.unit_price);
        return price !== null && price > 0 && tier <= purchase
          ? [{ price, tier, purchase, stamp: String(offer.retrieved_at || "") }] : [];
      }).sort((a, b) => b.tier - a.tier || b.stamp.localeCompare(a.stamp));
      const selected = candidates[0];
      if (!selected) return null;
      cost += selected.price * selected.purchase;
    }
    return Number.isFinite(cost) ? cost : null;
  }
  const baseline = total(recordedQuantity);
  if (baseline === null || Math.abs(baseline - recordedRunCost) > Math.max(0.01, recordedRunCost * 0.000001)) return null;
  return total(quantity);
}
