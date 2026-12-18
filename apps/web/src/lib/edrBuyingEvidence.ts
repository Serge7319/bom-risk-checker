import type { BasketOffer } from "./buyingStrategies";

type Row = Record<string, unknown>;
export type BuyingDecision = {
  id?: string;
  decision_id?: string;
  analysis_id?: string | null;
  revision?: string | null;
  part_a?: string;
  part_b?: string;
  manufacturer_a?: string | null;
  manufacturer_b?: string | null;
  decision?: string;
  decision_type?: string;
  reviewer?: string;
  rationale?: string;
  created_at?: string;
  decision_candidate_scope?: string;
  decision_candidate_mpns?: string[];
  carried_avl_backup?: boolean;
  validation_checks?: string[];
  residual_risk?: string;
  comparison_snapshot?: Row;
};

export type EdrBuyingOffer = BasketOffer & {
  unitPrice: number;
  source: string;
  sourceUrl: string;
  quoteReference: string;
  priceBreakQuantity: number | null;
  retrievedAt: string;
};

type Scope = { analysisId: string; revision?: string; mpn: string; manufacturer: string };
export type RefreshedEdrEvidence = Record<string, Record<string, Row>>;
const row = (value: unknown): Row => value && typeof value === "object" && !Array.isArray(value) ? value as Row : {};
const list = (value: unknown): Row[] => Array.isArray(value) ? value.filter(v => v && typeof v === "object" && !Array.isArray(v)) as Row[] : [];
const identity = (value: unknown) => String(value || "").trim().toUpperCase();
const number = (value: unknown): number | null => {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};
const kind = (record: BuyingDecision) => String(record.decision || record.decision_type || "").toLowerCase();
const id = (record: BuyingDecision) => String(record.id || record.decision_id || "").trim();
const approvedKinds = new Set(["approve_alternate"]);
const overrideKinds = new Set(["accept_risk", "accept_residual_risk", "override_safe"]);
const approvalChecks = ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"];
const maxOfferAgeMs = 24 * 60 * 60 * 1000;

function scopedRecords(records: BuyingDecision[], scope: Scope) {
  if (!scope.analysisId || !scope.mpn) return [];
  return records.filter(record => id(record)
    && record.analysis_id === scope.analysisId
    && (!record.revision || !scope.revision || identity(record.revision) === identity(scope.revision))
    && identity(record.part_a) === identity(scope.mpn)
    && (!scope.manufacturer || identity(record.manufacturer_a) === identity(scope.manufacturer)))
    .sort((a, b) => (Date.parse(b.created_at || "") || 0) - (Date.parse(a.created_at || "") || 0));
}

function authorizedUrl(value: unknown, supplier: string) {
  try {
    const url = new URL(String(value || ""));
    if (url.protocol !== "https:" || url.username || url.password) return false;
    const host = url.hostname.toLowerCase().replace(/\.$/, "");
    const key = supplier.toLowerCase().replace(/[^a-z0-9]/g, "");
    // Keep these domains aligned with src/supplier_source_identity.py.
    const domains = ["digikey", "digikeyelectronics"].includes(key)
      ? ["digikey.com", "digikey.ca", "digikey.co.uk", "digikey.de", "digikey.fr", "digikey.it",
        "digikey.jp", "digikey.kr", "digikey.in", "digikey.sg", "digikey.com.au"]
      : ["mouser", "mouserelectronics"].includes(key) ? ["mouser.com"]
      : ["newark", "farnell", "element14"].includes(key) ? ["newark.com", "newark.com.cn", "farnell.com", "element14.com"]
      : ["nexar", "nexarsupply", "octopart"].includes(key) ? ["nexar.com", "octopart.com"] : [];
    return domains.some(domain => host === domain || host.endsWith("." + domain));
  } catch { return false; }
}

export function hasScopedRiskOverride(records: BuyingDecision[], scope: Scope) {
  const latest = scopedRecords(records, scope).find(record =>
    identity(record.part_b) === identity(scope.mpn));
  return Boolean(latest && overrideKinds.has(kind(latest)) && latest.reviewer?.trim()
    && latest.rationale?.trim()
    && (kind(latest) !== "accept_residual_risk" || (latest.residual_risk && latest.residual_risk !== "unknown")));
}

/** Convert only the approved candidate's own recent authorized offers. EDRs
 * are read from the authenticated, analysis-scoped decision endpoint. */
export function approvedEdrOffers(
  records: BuyingDecision[], scope: Scope, required: number | null, now = Date.now(),
  refreshed?: RefreshedEdrEvidence,
): EdrBuyingOffer[] {
  if (required === null || !Number.isSafeInteger(required) || required <= 0) return [];
  const seen = new Set<string>();
  const result: EdrBuyingOffer[] = [];
  for (const record of scopedRecords(records, scope)) {
    const selected = record.decision_candidate_scope === "all_selected"
      ? (record.decision_candidate_mpns || []) : [record.part_b || ""];
    // A newer rejection or hold supersedes an older approval of the same candidate.
    const fresh = selected.filter(mpn => {
      const key = identity(mpn);
      if (!key || key === identity(scope.mpn) || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    if (!approvedKinds.has(kind(record)) || !record.reviewer?.trim()
      || !approvalChecks.every(check => record.validation_checks?.includes(check))) continue;
    const snapshot = record.comparison_snapshot || {};
    const entries = [...list(snapshot.candidate_snapshots), {
      part_b: record.part_b, manufacturer_b: record.manufacturer_b,
      supplier_evidence: snapshot.supplier_evidence,
    }];
    for (const mpn of fresh) {
      const entry = entries.find(e => identity(e.part_b) === identity(mpn));
      if (!entry) continue;
      const evidence = refreshed
        ? row(refreshed[id(record)]?.[identity(mpn)])
        : row(row(entry.supplier_evidence).part_b);
      const lifecycle = identity(evidence.lifecycle_status);
      const manufacturer = String(entry.manufacturer_b || evidence.manufacturer || "").trim();
      if (evidence.supplier_data_verified !== true || !manufacturer
        || !["ACTIVE", "IN PRODUCTION"].includes(lifecycle)
        || (evidence.identity_status && identity(evidence.identity_status) !== "VERIFIED")
        || (evidence.manufacturer && identity(evidence.manufacturer) !== identity(manufacturer))) continue;
      const offers = list(evidence.supplier_offers).flatMap(offer => {
        const supplier = String(offer.distributor || offer.supplier || "").trim();
        const timestamp = Date.parse(String(offer.retrieved_at || evidence.retrieved_at || ""));
        const price = number(offer.unit_price);
        const stock = number(offer.stock);
        const tier = number(offer.price_break_quantity);
        const min = Math.max(1, number(offer.minimum_order_quantity) || 1);
        const pack = Math.max(1, number(offer.pack_quantity) || 1);
        const qty = Math.ceil(Math.max(required, min) / pack) * pack;
        const currency = String(offer.currency || "").trim().toUpperCase();
        if (identity(offer.mpn || offer.offered_mpn) !== identity(mpn)
          || !authorizedUrl(offer.product_url, supplier)
          || !Number.isFinite(timestamp) || timestamp > now || now - timestamp > maxOfferAgeMs
          || price === null || price <= 0 || stock === null || stock < qty
          || (tier !== null && (tier > qty || tier < 1)) || !/^[A-Z]{3}$/.test(currency)) return [];
        const lead = number(offer.lead_time_weeks);
        return [{
          supplier, currency, unitPrice: price, extendedPrice: price * qty, purchaseQuantity: qty,
          stock, stockVerified: true, verified: true,
          leadTimeWeeks: lead !== null && lead >= 0 ? lead : null,
          leadTimeVerified: lead !== null && lead >= 0,
          source: record.carried_avl_backup ? "Approved AVL Backup · linked source EDR" : "Approved EDR alternate · saved authorized offer",
          retrievedAt: String(offer.retrieved_at || evidence.retrieved_at || ""),
          sourceUrl: String(offer.product_url), quoteReference: "",
          priceBreakQuantity: tier, isApprovedAlternate: true, approvedAlternateMpn: mpn,
          approvedAlternateManufacturer: manufacturer, approvedDecisionId: id(record),
        } satisfies EdrBuyingOffer];
      });
      // Select the applicable price tier for each distributor and order quantity.
      const tiers = new Map<string, EdrBuyingOffer>();
      for (const offer of offers) {
        const key = [offer.supplier.toLowerCase(), offer.currency, offer.purchaseQuantity].join(":");
        const previous = tiers.get(key);
        if (!previous || (offer.priceBreakQuantity || 0) > (previous.priceBreakQuantity || 0)) tiers.set(key, offer);
      }
      result.push(...tiers.values());
    }
  }
  return result;
}
