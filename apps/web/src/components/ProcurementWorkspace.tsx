"use client";

import { formatLeadWeeks, formatPlanMoney, offerEvidenceState } from "@/lib/workbenchEvidence";
import { Suspense, useEffect, useMemo, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { EmptyState } from "@/components/EmptyState";
import { EvidenceNotice, LoadingCard } from "@/components/GapBanner";
import { Icon } from "@/components/Icons";
import { PageHeader, PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import { ProcurementSummary as ProcurementSummaryView } from "@/components/ProcurementSummary";
import {
  createProcurementQuote,
  createProcurementQuotesBulk,
  fetchProcurementWorkspace,
  fetchProcurementSummary,
  fetchApprovedBuyingEvidence,
  type ProcurementQuote,
  type ProcurementSummary,
} from "@/lib/api";
import { cleanUserText, userFacingLabel } from "@/lib/display";
import {
  buildBuyingPlan, restoreCatalogPlan, buyingVendorSplit, canUseBuyingOffer, compareBuyingPlans,
  formatBuyingPlanDelta, hasAlternateExecutableOffers, vendorSwitch, type BuyingStrategy,
} from "@/lib/buyingStrategies";
import { approvedEdrOffers, hasScopedRiskOverride, type BuyingDecision, type RefreshedEdrEvidence } from "@/lib/edrBuyingEvidence";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";
import { measureSimulationChange, useWorkspaceDetailTiming } from "@/lib/releaseTiming";
import { cachedProcurementSummary, cachedProcurementWorkspace, defaultProcurementAnalysis, rememberProcurementAnalysis } from "@/lib/procurementNavigation";

function analysisLabel(row: Record<string, unknown>) {
  const project = userFacingLabel(row.project_name, "");
  const bom = userFacingLabel(row.bom_name || row.filename, "");
  const revision = userFacingLabel(row.revision, "");
  const title = [project, bom].filter(Boolean).join(" · ") || "Saved analysis";
  return revision ? `${title} (rev ${revision})` : title;
}

function withAnalysisId(href: string, analysisId: string) {
  if (!analysisId) return href;
  const joiner = href.includes("?") ? "&" : "?";
  return `${href}${joiner}analysis_id=${encodeURIComponent(analysisId)}`;
}

function savedBomAnalysisHref(analysisId: string) {
  return analysisId
    ? `/bom-analyzer?source_analysis_id=${encodeURIComponent(analysisId)}`
    : "/bom-analyzer";
}

function supplierRefreshHref(analysisId: string, partNumber: string) {
  const query = new URLSearchParams({ analysis_id: analysisId, part_number: partNumber });
  return `/monitoring?${query.toString()}#supplier-refresh`;
}

type QuoteFormState = {
  supplier: string;
  quote_reference: string;
  offered_mpn: string;
  offered_manufacturer: string;
  currency: string;
  price_breaks: Array<{ quantity: string; unit_price: string }>;
  minimum_order_quantity: string;
  pack_quantity: string;
  lead_time_weeks: string;
  stock: string;
  valid_until: string;
  source_url: string;
  notes: string;
};

type ComparisonRow = {
  id: string;
  kind: string;
  supplier: string;
  quoteReference: string;
  offeredMpn: string;
  offeredManufacturer: string;
  identityStatus: string;
  exactPart: boolean;
  currency: string;
  unitPrice: number | null;
  priceBreakQuantity: number | null;
  priceBreaks: Array<{ quantity: number; unit_price: number }>;
  minimumOrderQuantity: number | null;
  packQuantity: number | null;
  leadTimeWeeks: number | null;
  stock: number | null;
  stockVerified: boolean;
  validUntil: string;
  sourceUrl: string;
  sourceTime: string;
  notes: string;
  canPriceCompare: boolean;
};

type ProcurementTab = "all" | "action" | "ready" | "early" | "quotes";
const PROCUREMENT_PAGE_SIZE = 25;
type BuyingOffer = {
  supplier: string;
  currency: string;
  unitPrice: number;
  extendedPrice: number | null;
  purchaseQuantity: number;
  stock: number | null;
  stockVerified: boolean;
  leadTimeWeeks: number | null;
  leadTimeVerified: boolean;
  source: string;
  verified: boolean;
  sourceUrl: string;
  quoteReference: string;
  priceBreakQuantity: number | null;
  isApprovedAlternate?: boolean;
  approvedAlternateMpn?: string;
  approvedAlternateManufacturer?: string;
  approvedDecisionId?: string;
};
type ProcurementLine = {
  key: string;
  part: Record<string, unknown>;
  requiredPerBuild: number | null;
  requiredOrderQuantity: number | null;
  options: BuyingOffer[];
  selectedOffer: BuyingOffer | null;
  verifiedOptions: BuyingOffer[];
  ready: boolean;
  obsolete: boolean;
  eligible: boolean;
  riskOverride: boolean;
  needsAction: boolean;
  longLead: boolean;
  hasQuote: boolean;
};

type PriceImportSourceRow = {
  line: number;
  partNumber: string;
  unitPrice: string;
  minimumQuantity: string;
  supplier: string;
  manufacturer: string;
  currency: string;
  quoteReference: string;
  priceDate: string;
  validUntil: string;
  sourceUrl: string;
};

type PriceImportRow = PriceImportSourceRow & {
  matchedPart: Record<string, unknown> | null;
  unitPriceValue: number | null;
  minimumQuantityValue: number | null;
  supplierValue: string;
  currencyValue: string;
  status: "ready" | "issue" | "saved" | "failed";
  message: string;
};

function partKey(part: Record<string, unknown>) {
  return `${String(part.mpn || part.MPN || "").trim().toLowerCase()}\u0000${String(part.manufacturer || "").trim().toLowerCase()}`;
}

function optionalNumber(value: unknown): number | null {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function normalizedPartNumber(value: unknown): string {
  return String(value || "").trim().toLowerCase().replace(/[^a-z0-9]/g, "");
}

function procurementVendorLabel(value: unknown): string {
  const label = String(value || "").trim();
  const key = label.toLowerCase().replace(/[^a-z0-9]/g, "");
  if (key.includes("digikey")) return "DigiKey";
  if (key.includes("mouser")) return "Mouser";
  if (key.includes("newark") || key.includes("farnell") || key.includes("element14")) return "Newark";
  return label || "Other";
}

function formatProcurementMoney(value: number | null | undefined, currency: unknown, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "Price not provided";
  const code = String(currency || "").trim().toUpperCase();
  if (digits === 2) return formatPlanMoney(value, code);
  return `${code ? `${code} ` : ""}${value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

function comparisonEvidenceState(row: ComparisonRow, quantity: number, price: number | null) {
  const validQuantity = Number.isSafeInteger(quantity) && quantity > 0;
  const purchaseQuantity = validQuantity ? procurementPurchaseQuantity(quantity, row.minimumOrderQuantity, row.packQuantity) : 0;
  return offerEvidenceState({
    exact: row.exactPart, price, currency: row.currency, priceVerified: row.canPriceCompare,
    stock: row.stock, stockVerified: row.stockVerified, purchaseQuantity,
    expired: Boolean(row.validUntil && row.validUntil < new Date().toISOString().slice(0, 10)),
  });
}

function procurementPriceBreaks(offer: Record<string, unknown>): Array<{ quantity: number; unitPrice: number }> {
  const breaks = Array.isArray(offer.price_breaks)
    ? offer.price_breaks.flatMap((raw) => {
        if (!raw || typeof raw !== "object") return [];
        const row = raw as Record<string, unknown>;
        const quantity = optionalNumber(row.quantity);
        const unitPrice = optionalNumber(row.unit_price);
        return quantity !== null && quantity > 0 && unitPrice !== null && unitPrice > 0
          ? [{ quantity, unitPrice }]
          : [];
      })
    : [];
  const breakQuantity = optionalNumber(offer.price_break_quantity);
  const unitPrice = optionalNumber(offer.unit_price);
  if (!breaks.length && breakQuantity !== null && breakQuantity > 0 && unitPrice !== null && unitPrice > 0) {
    breaks.push({ quantity: breakQuantity, unitPrice });
  }
  return breaks.sort((a, b) => a.quantity - b.quantity);
}

function procurementPurchaseQuantity(required: number, minimum: number | null, pack: number | null): number {
  let quantity = Math.max(1, required, minimum || 1);
  if (pack !== null && pack > 0) quantity = Math.ceil(quantity / pack) * pack;
  return quantity;
}

function describeCatalogIdentity(
  targetMpn: string,
  targetManufacturer: string,
  offerMpn: string,
  offerManufacturer: string,
) {
  if (!offerMpn) return "Offered MPN not recorded — verify identity";
  if (offerMpn.trim().toLowerCase() !== targetMpn.trim().toLowerCase()) {
    return "Alternate candidate — engineering review required";
  }
  if (!targetManufacturer || !offerManufacturer) {
    return "MPN matches; manufacturer unconfirmed";
  }
  if (offerManufacturer.trim().toLowerCase() !== targetManufacturer.trim().toLowerCase()) {
    return "Manufacturer differs — engineering review required";
  }
  return "Exact MPN and manufacturer";
}

function emptyQuoteForm(mpn = ""): QuoteFormState {
  return {
    supplier: "",
    quote_reference: "",
    offered_mpn: mpn,
    offered_manufacturer: "",
    currency: "USD",
    price_breaks: [{ quantity: "", unit_price: "" }],
    minimum_order_quantity: "",
    pack_quantity: "",
    lead_time_weeks: "",
    stock: "",
    valid_until: "",
    source_url: "",
    notes: "",
  };
}

function parseDelimitedRows(text: string): string[][] {
  const source = text.replace(/^\uFEFF/, "");
  const firstLine = source.split(/\r\n|\n|\r/, 1)[0] || "";
  const delimiters = [",", ";", "\t"];
  const counts = delimiters.map((delimiter) => {
    let count = 0;
    let quoted = false;
    for (let index = 0; index < firstLine.length; index += 1) {
      const character = firstLine[index];
      if (character === '"') {
        if (quoted && firstLine[index + 1] === '"') index += 1;
        else quoted = !quoted;
      } else if (character === delimiter && !quoted) count += 1;
    }
    return count;
  });
  const delimiter = delimiters[counts.indexOf(Math.max(...counts))] || ",";
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  for (let index = 0; index < source.length; index += 1) {
    const character = source[index];
    if (character === '"') {
      if (quoted && source[index + 1] === '"') {
        cell += '"';
        index += 1;
      } else {
        quoted = !quoted;
      }
    } else if (character === delimiter && !quoted) {
      row.push(cell);
      cell = "";
    } else if ((character === "\n" || character === "\r") && !quoted) {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
      if (character === "\r" && source[index + 1] === "\n") index += 1;
    } else {
      cell += character;
    }
  }
  row.push(cell);
  if (row.length || cell.length) rows.push(row);
  return rows;
}

function importHeaderKind(value: unknown): string {
  const header = String(value || "").trim().toLowerCase().replace(/[^a-z0-9]/g, "");
  const aliases: Record<string, string[]> = {
    partNumber: ["partnumber", "partno", "mpn", "manufacturerpartnumber", "manufacturerpartno", "catalognumber"],
    unitPrice: ["unitprice", "priceperunit", "unitcost", "price"],
    minimumQuantity: ["minimumquantity", "minquantity", "minqty", "minimumorderquantity", "minimumorderqty", "moq", "pricebreakquantity"],
    supplier: ["supplier", "vendor", "distributor"],
    manufacturer: ["manufacturer", "mfr", "make"],
    currency: ["currency", "currencycode", "ccy"],
    quoteReference: ["quotereference", "quoteref", "reference", "quoteid"],
    priceDate: ["pricedate", "quotedate", "datequoted", "priceasof"],
    validUntil: ["validuntil", "expirationdate", "expires", "expiry"],
    sourceUrl: ["sourceurl", "quoteurl", "listingurl", "supplierurl"],
  };
  return Object.entries(aliases).find(([, names]) => names.includes(header))?.[0] || "";
}

function spreadsheetCellText(value: unknown): string {
  if (value instanceof Date && Number.isFinite(value.getTime())) return value.toISOString().slice(0, 10);
  return value === null || value === undefined ? "" : String(value).trim();
}

function parsePriceImportTable(table: unknown[][]): PriceImportSourceRow[] {
  const headerRowIndex = table.findIndex((row) => row.some((value) => spreadsheetCellText(value)));
  if (headerRowIndex < 0) throw new Error("The file needs a header row and at least one price row.");
  const headers = table[headerRowIndex].map(importHeaderKind);
  const indexes = new Map<string, number>();
  headers.forEach((header, index) => {
    if (header && !indexes.has(header)) indexes.set(header, index);
  });
  if (!indexes.has("partNumber") || !indexes.has("unitPrice")) {
    throw new Error("Add part_number and unit_price columns to the first row. Download the template for the supported columns.");
  }
  const dataRows = table
    .slice(headerRowIndex + 1)
    .map((row, offset) => ({ row, line: headerRowIndex + offset + 2 }))
    .filter(({ row }) => row.some((value) => spreadsheetCellText(value)));
  if (dataRows.length > 1000) throw new Error("This import supports up to 1,000 price rows at a time.");
  const get = (row: unknown[], name: string) => {
    const column = indexes.get(name);
    return column === undefined ? "" : spreadsheetCellText(row[column]);
  };
  return dataRows.map(({ row, line }) => ({
    line,
    partNumber: get(row, "partNumber"),
    unitPrice: get(row, "unitPrice"),
    minimumQuantity: get(row, "minimumQuantity"),
    supplier: get(row, "supplier"),
    manufacturer: get(row, "manufacturer"),
    currency: get(row, "currency"),
    quoteReference: get(row, "quoteReference"),
    priceDate: get(row, "priceDate"),
    validUntil: get(row, "validUntil"),
    sourceUrl: get(row, "sourceUrl"),
  }));
}

function parseImportedPrice(value: string): number | null {
  let normalized = value.trim().replace(/^(USD|CAD|AUD|EUR|GBP|JPY)\s*/i, "").replace(/[$€£¥\s]/g, "");
  if (/^\d{1,3}(,\d{3})+(\.\d+)?$/.test(normalized)) normalized = normalized.replace(/,/g, "");
  if (!/^(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(normalized)) return null;
  const amount = Number(normalized);
  return Number.isFinite(amount) && amount > 0 ? amount : null;
}

function parseImportedPositiveInteger(value: string): number | null {
  if (!value.trim()) return 1;
  const normalized = value.trim();
  const grouped = /^\d{1,3}(,\d{3})+$/.test(normalized) ? normalized.replace(/,/g, "") : normalized;
  if (!/^\d+$/.test(grouped)) return null;
  const quantity = Number(grouped);
  return Number.isSafeInteger(quantity) && quantity > 0 ? quantity : null;
}

function parseImportedDate(value: string): string | null {
  if (!value.trim()) return "";
  const dateOnly = value.trim().match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/);
  if (dateOnly) {
    const year = Number(dateOnly[1]);
    const month = Number(dateOnly[2]);
    const day = Number(dateOnly[3]);
    const check = new Date(Date.UTC(year, month - 1, day));
    if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return null;
    return `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  }
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString().slice(0, 10) : null;
}

function preparePriceImport(
  sourceRows: PriceImportSourceRow[],
  parts: Array<Record<string, unknown>>,
  defaultSupplier: string,
  defaultCurrency: string,
): PriceImportRow[] {
  return sourceRows.map((row) => {
    const issues: string[] = [];
    const warnings: string[] = [];
    const unitPriceValue = parseImportedPrice(row.unitPrice);
    const minimumQuantityValue = parseImportedPositiveInteger(row.minimumQuantity);
    const supplierValue = row.supplier.trim() || defaultSupplier.trim();
    const symbolCurrency = row.unitPrice.includes("€") ? "EUR"
      : row.unitPrice.includes("£") ? "GBP"
        : row.unitPrice.includes("¥") ? "JPY"
          : "";
    const currencyValue = (row.currency.trim() || symbolCurrency || defaultCurrency.trim() || "USD").toUpperCase();
    const partMatches = parts.filter((part) =>
      String(part.mpn || part.MPN || "").trim().toLowerCase() === row.partNumber.trim().toLowerCase(),
    );
    const manufacturerMatches = row.manufacturer.trim()
      ? partMatches.filter((part) => String(part.manufacturer || "").trim().toLowerCase() === row.manufacturer.trim().toLowerCase())
      : partMatches;
    const uniqueMatches = Array.from(new Map(manufacturerMatches.map((part) => [partKey(part), part])).values());
    const matchedPart: Record<string, unknown> | null = uniqueMatches.length === 1
      ? uniqueMatches[0]
      : null;

    if (!row.partNumber.trim()) issues.push("Part number is blank.");
    else if (!partMatches.length) issues.push("Part number is not in this saved BOM.");
    else if (!manufacturerMatches.length) issues.push("Manufacturer does not match this saved BOM.");
    else if (uniqueMatches.length > 1) issues.push("Part number is ambiguous; add a manufacturer column.");
    if (unitPriceValue === null) issues.push("Enter a unit price greater than zero.");
    if (!supplierValue) issues.push("Enter a default supplier or add a supplier column.");
    if (!/^[A-Z]{3}$/.test(currencyValue)) issues.push("Currency must be a three-letter code, such as USD.");
    if (minimumQuantityValue === null) issues.push("Minimum quantity must be a positive whole number.");
    const validUntil = parseImportedDate(row.validUntil);
    if (validUntil === null) issues.push("Valid-until date could not be read.");
    if (row.sourceUrl && !/^https?:\/\//i.test(row.sourceUrl.trim())) issues.push("Source URL must start with http:// or https://.");
    if (!row.manufacturer.trim() && matchedPart) {
      warnings.push("Manufacturer comes from the matched BOM row; confirm the supplier listing is for that maker.");
    }
    if (!row.minimumQuantity.trim() && unitPriceValue !== null) {
      warnings.push("No minimum quantity supplied; this price tier starts at quantity 1.");
    }
    const priceDate = parseImportedDate(row.priceDate);
    if (priceDate === null) issues.push("Price date could not be read.");
    else if (!row.priceDate.trim()) warnings.push("No source price date supplied; Cadivor will show when this row was imported.");
    return {
      ...row,
      matchedPart,
      unitPriceValue,
      minimumQuantityValue,
      supplierValue,
      currencyValue,
      status: issues.length ? "issue" : "ready",
      message: issues.length ? issues.join(" ") : warnings.join(" "),
    };
  });
}

export type ProcurementOpenAction = { part?: Record<string, unknown>; strategy?: string; builds?: string };

export function ProcurementWorkspace({ initialAction }: { initialAction?: ProcurementOpenAction }) {
  const session = useRequireSession();
  const router = useRouter();
  const searchParams = useSearchParams();
  const initialId = session
    ? defaultProcurementAnalysis(session, undefined, (searchParams.get("analysis_id") || "").trim())
    : "";
  const initialWorkspace = session ? cachedProcurementWorkspace(session.access_token, initialId || undefined) : undefined;
  const initialSummary = session ? cachedProcurementSummary(session.access_token, initialId || undefined) : undefined;
  const [summary, setSummary] = useState<ProcurementSummary | null>(initialSummary?.summary || null);
  const [fullRequest, setFullRequest] = useState(true);
  const [loadingFull, setLoadingFull] = useState(false);
  const pendingPart = useRef(initialAction?.part ? partKey(initialAction.part) : "");
  const [data, setData] = useState<Record<string, unknown> | null>(() =>
    initialWorkspace?.procurement || null);
  const [reports, setReports] = useState<Array<Record<string, unknown>>>(initialWorkspace?.reports || []);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(!data && !initialSummary);
  const [filter, setFilter] = useState("");
  const [orderBuilds, setOrderBuilds] = useState(initialAction?.builds || "1");
  const [sourcingPriority, setSourcingPriority] = useState(initialAction?.strategy === "low-cost" ? "lowest-cost" : initialAction?.strategy || "lowest-cost");
  const [activeTab, setActiveTab] = useState<ProcurementTab>("all");
  const [linePage, setLinePage] = useState(0);
  const [selectedBuyKeys, setSelectedBuyKeys] = useState<string[]>([]);
  const [preferredSupplierByPart, setPreferredSupplierByPart] = useState<Record<string, string>>({});
  const [vendorSwitches, setVendorSwitches] = useState<Record<string, { from: string; to: string }>>({});
  const [buyPlanMessage, setBuyPlanMessage] = useState("");
  const [exportMessage, setExportMessage] = useState("");
  const [selectedAnalysisId, setSelectedAnalysisId] = useState(initialWorkspace?.analysis_id || initialId);
  const [selectedPartKey, setSelectedPartKey] = useState("");
  const [comparisonQuantity, setComparisonQuantity] = useState("");
  const [savedQuotes, setSavedQuotes] = useState<ProcurementQuote[]>([]);
  const [edrEvidence, setEdrEvidence] = useState<{ analysisId: string; records: BuyingDecision[]; error: string }>({
    analysisId: "", records: [], error: "",
  });
  const [refreshedEdr, setRefreshedEdr] = useState<{
    analysisId: string; evidence?: RefreshedEdrEvidence; error: string;
  }>({ analysisId: "", error: "" });
  const [quoteForm, setQuoteForm] = useState<QuoteFormState>(() => emptyQuoteForm());
  const [quoteSaving, setQuoteSaving] = useState(false);
  const [quoteError, setQuoteError] = useState("");
  const [quoteSaved, setQuoteSaved] = useState("");
  const [bulkDefaultSupplier, setBulkDefaultSupplier] = useState("User price sheet");
  const [bulkDefaultCurrency, setBulkDefaultCurrency] = useState("USD");
  const [bulkFileName, setBulkFileName] = useState("");
  const [bulkImportBatchId, setBulkImportBatchId] = useState("");
  const [bulkSourceRows, setBulkSourceRows] = useState<PriceImportSourceRow[]>([]);
  const [bulkPreviewRows, setBulkPreviewRows] = useState<PriceImportRow[]>([]);
  const [bulkImportError, setBulkImportError] = useState("");
  const [bulkImportResult, setBulkImportResult] = useState("");
  const [bulkImportBusy, setBulkImportBusy] = useState(false);
  const [offersDialogPart, setOffersDialogPart] = useState<Record<string, unknown> | null>(null);
  const priceImportInputRef = useRef<HTMLInputElement | null>(null);

  const requestedAnalysisId = useMemo(
    () => (searchParams.get("analysis_id") || "").trim(),
    [searchParams],
  );
  const requestedPartNumber = useMemo(
    () => (searchParams.get("part_number") || searchParams.get("mpn") || "").trim(),
    [searchParams],
  );

  useEffect(() => {
    if (!session) return;
    let active = true;
    const preferredId = defaultProcurementAnalysis(session, undefined, requestedAnalysisId);
    const cached = cachedProcurementWorkspace(session.access_token, preferredId || undefined);
    setReports(cached?.reports || []);
    setSelectedAnalysisId(cached?.analysis_id || preferredId);
    setData(fullRequest ? cached?.procurement || null : null);
    setSavedQuotes(cached?.quotes || []);
    setEdrEvidence({ analysisId: cached?.analysis_id || "", records: cached?.records || [], error: "" });
    setRefreshedEdr({ analysisId: "" , error: "" });
    setQuoteError("");
    setQuoteSaved("");
    setError("");
    const cachedSummary = cachedProcurementSummary(session.access_token, preferredId || undefined);
    setSummary(fullRequest ? summary : cachedSummary?.summary || null);
    setBusy(fullRequest ? !cached && !summary : !cachedSummary);

    const load = async () => {
      if (!fullRequest) {
        const first = await fetchProcurementSummary(session.access_token, preferredId || undefined);
        if (!active) return;
        if (!first.summary?.requires_full) {
          setReports(first.reports || []);
          setSelectedAnalysisId(first.analysis_id || "");
          setSummary(first.summary);
          if (first.analysis_id) rememberProcurementAnalysis(session, first.analysis_id);
          if (requestedAnalysisId && !first.requested_analysis_available) {
            router.replace(first.analysis_id ? `/procurement?analysis_id=${encodeURIComponent(first.analysis_id)}` : "/procurement");
          }
          return;
        }
      }
      const workspace = await fetchProcurementWorkspace(session.access_token, preferredId || undefined);
      if (!active) return;
      {
        if (!active) return;
        setReports(workspace.reports || []);
        setSelectedAnalysisId(workspace.analysis_id || "");
        setData(workspace.procurement || null);
        setSavedQuotes(workspace.quotes || []);
        setEdrEvidence({ analysisId: workspace.analysis_id || "", records: workspace.records || [], error: "" });
        if (requestedAnalysisId && !workspace.requested_analysis_available) {
          router.replace(workspace.analysis_id
            ? `/procurement?analysis_id=${encodeURIComponent(workspace.analysis_id)}`
            : "/procurement");
        }
        const procurement = workspace.procurement;
        if (procurement && procurement.ok !== false) {
          rememberProcurementAnalysis(session, workspace.analysis_id);
        }
        setError(procurement?.ok === false
          ? String(procurement.gap || "Procurement could not load that analysis.") : "");
      }
    };
    void load()
      .catch((err) => {
        if (active) {
          setError(err instanceof Error ? err.message : "Procurement data could not be loaded.");
          if (fullRequest) setFullRequest(false);
        }
      })
      .finally(() => { if (active) { setBusy(false); setLoadingFull(false); } });

    return () => { active = false; };
  // Summary state is intentionally excluded to avoid reloading after a response.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, requestedAnalysisId, router, fullRequest]);

  const allParts = useMemo(
    () => (((data?.parts || []) as Array<Record<string, unknown>>) || []),
    [data],
  );

  useEffect(() => {
    if (!allParts.length) {
      setSelectedPartKey("");
      return;
    }
    const requestedKey = requestedPartNumber.trim().toLowerCase();
    const requestedPart = requestedKey
      ? allParts.find((part) => String(part.mpn || part.MPN || "").trim().toLowerCase() === requestedKey)
      : undefined;
    const chosen = requestedPart || allParts.find((part) => partKey(part) === selectedPartKey) || allParts[0];
    if (partKey(chosen) !== selectedPartKey) {
      setSelectedPartKey(partKey(chosen));
      setQuoteForm(emptyQuoteForm(String(chosen.mpn || chosen.MPN || "")));
      setComparisonQuantity("");
    }
  }, [allParts, selectedPartKey, requestedPartNumber]);

  const evidenceSummary = (data?.evidence_summary || {}) as Record<string, unknown>;
  const liveParts = Number(evidenceSummary.live_parts || 0);
  const sampleParts = Number(evidenceSummary.sample_parts || 0);
  const unverifiedParts = Number(evidenceSummary.unverified_parts || 0);
  const unmatchedParts = Number(evidenceSummary.parts_without_supplier_match || 0);
  const partsTotal = Number(evidenceSummary.parts_total || ((data?.parts as unknown[]) || []).length || 0);
  const sourcingBadgeParts = [
    liveParts ? `Live: ${liveParts}` : "",
    sampleParts ? `Synthetic estimates: ${sampleParts}` : "",
    unverifiedParts ? `Needs supplier verification: ${unverifiedParts}` : "",
    unmatchedParts ? `No supplier match: ${unmatchedParts}` : "",
  ].filter(Boolean);
  const sourcingBadge = partsTotal
    ? `${sourcingBadgeParts.join("; ") || `${partsTotal} parts`} (of ${partsTotal})`
    : "";
  const activeAnalysisId = String(data?.analysis_id || selectedAnalysisId || "").trim();
  const selectedPart =
    allParts.find((part) => partKey(part) === selectedPartKey) || allParts[0] || null;
  const contextLabel = [
    userFacingLabel(data?.project_name, ""),
    userFacingLabel(data?.bom_name || data?.filename, ""),
    data?.revision ? `rev ${userFacingLabel(data.revision, "—")}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const parsedBuildCount = Number(orderBuilds);
  const buildCount = Number.isSafeInteger(parsedBuildCount) && parsedBuildCount > 0 ? parsedBuildCount : 1;

  useEffect(() => {
    setSelectedBuyKeys([]);
    setVendorSwitches({});
    setPreferredSupplierByPart({});
    setActiveTab("all");
    setBuyPlanMessage("");
    setExportMessage("");
  }, [activeAnalysisId]);

  const [refreshingEdr, setRefreshingEdr] = useState(false);
  const approvedDecisionIds = edrEvidence.analysisId === activeAnalysisId
    ? edrEvidence.records.filter(record => (record.decision || record.decision_type) === "approve_alternate")
        .map(record => String(record.id || record.decision_id || "")).filter(Boolean)
    : [];

  // Supplier lookups are explicit so opening the workspace uses one request.
  async function refreshApprovedAlternates() {
    if (!session || !activeAnalysisId || !approvedDecisionIds.length || refreshingEdr) return;
    const analysisId = activeAnalysisId;
    setRefreshingEdr(true);
    try {
      const evidence: RefreshedEdrEvidence = {};
      for (let i = 0; i < approvedDecisionIds.length; i += 100) {
        const result = await fetchApprovedBuyingEvidence(session.access_token, analysisId, approvedDecisionIds.slice(i, i + 100));
        Object.assign(evidence, result.evidence);
      }
      setRefreshedEdr({ analysisId, evidence, error: "" });
    } catch {
      setRefreshedEdr({ analysisId, error: "Approved alternate stock could not be refreshed. Recent saved evidence may still be available." });
    } finally {
      setRefreshingEdr(false);
    }
  }

  const savedCatalogPlans = buildCount === 1 && !savedQuotes.length
    && edrEvidence.analysisId === activeAnalysisId && !edrEvidence.records.length
    ? data?.default_catalog_plans as Record<string, unknown> | null | undefined : null;

  const procurementLines: ProcurementLine[] = useMemo(() => {
    const drafts = allParts.map((part) => {
      const key = partKey(part);
      const requiredPerBuild = optionalNumber(part.quantity ?? part.quantity_per_parent);
      const requiredOrderQuantity = requiredPerBuild !== null && requiredPerBuild > 0
        ? Math.ceil(requiredPerBuild * buildCount)
        : null;
      const requestedMpn = String(part.mpn || part.MPN || "").trim();
      const requestedManufacturer = String(part.manufacturer || "").trim();
      const partEvidenceClass = String(part.evidence_class || "").trim().toLowerCase();
      const partHasLiveSupplierEvidence = partEvidenceClass === "live-authorized-supplier" || partEvidenceClass.startsWith("live-");
      const rawOffers = Array.isArray(part.supplier_offers)
        ? part.supplier_offers as Array<Record<string, unknown>>
        : [];
      const options: BuyingOffer[] = [];
      const offerGroups = new Map<string, Array<Record<string, unknown>>>();
      for (const offer of rawOffers) {
        const groupKey = [
          offer.supplier || offer.distributor || offer.source,
          offer.offered_mpn || offer.mpn || offer.part_number || requestedMpn,
          offer.offered_manufacturer || offer.manufacturer || requestedManufacturer,
          offer.currency,
          offer.product_url,
          offer.retrieved_at,
          offer.stock,
          offer.region,
          offer.quote_reference,
        ].map((value) => String(value || "").trim().toLowerCase()).join("\u0000");
        offerGroups.set(groupKey, [...(offerGroups.get(groupKey) || []), offer]);
      }

      for (const offerGroup of offerGroups.values()) {
        const firstOffer = offerGroup[0] || {};
        const mergedBreaks = offerGroup.flatMap(procurementPriceBreaks);
        const deduplicatedBreaks = Array.from(new Map(mergedBreaks.map((priceBreak) => [priceBreak.quantity, priceBreak])).values());
        const offer: Record<string, unknown> = {
          ...firstOffer,
          price_breaks: deduplicatedBreaks.map((priceBreak) => ({ quantity: priceBreak.quantity, unit_price: priceBreak.unitPrice })),
        };
        const supplier = String(offer.supplier || offer.distributor || offer.source || "").trim();
        // Offers attached to a saved BOM line are sometimes stored without
        // repeating the line's MPN/manufacturer. In that legacy shape the
        // parent line itself is the identity anchor for the offer.
        const offerMpn = String(offer.offered_mpn || offer.mpn || offer.part_number || requestedMpn).trim();
        const offerManufacturer = String(offer.offered_manufacturer || offer.manufacturer || requestedManufacturer).trim();
        const exactPart = describeCatalogIdentity(requestedMpn, requestedManufacturer, offerMpn, offerManufacturer)
          === "Exact MPN and manufacturer";
        if (!supplier || !exactPart) continue;
        const minimum = optionalNumber(offer.minimum_order_quantity);
        const pack = optionalNumber(offer.pack_quantity);
        const purchaseQuantity = requiredOrderQuantity === null
          ? null
          : procurementPurchaseQuantity(requiredOrderQuantity, minimum, pack);
        const priceBreaks = procurementPriceBreaks(offer);
        const tier = purchaseQuantity === null
          ? null
          : priceBreaks.filter((row) => row.quantity <= purchaseQuantity).sort((a, b) => b.quantity - a.quantity)[0] || null;
        const reportedPrice = optionalNumber(offer.unit_price);
        const unitPrice = tier?.unitPrice ?? (!priceBreaks.length ? reportedPrice : null);
        if (unitPrice === null || unitPrice <= 0 || !String(offer.currency || "").trim()) continue;
        const offerEvidenceClass = String(offer.evidence_class || "").trim().toLowerCase();
        const hasLiveSupplierEvidence = offerEvidenceClass
          ? offerEvidenceClass.startsWith("live-") : partHasLiveSupplierEvidence;
        const currentSnapshot = offer.is_current === true;
        const verifiedPrice = offer.price_verified === true || ((currentSnapshot || hasLiveSupplierEvidence) && unitPrice !== null);
        const stock = optionalNumber(offer.stock);
        const leadTimeWeeks = optionalNumber(offer.lead_time_weeks);
        const stockVerified = offer.stock_verified === true || (offer.stock_verified !== false && hasLiveSupplierEvidence && stock !== null);
        const leadTimeVerified = offer.lead_time_verified === true || (hasLiveSupplierEvidence && leadTimeWeeks !== null);
        options.push({
          supplier,
          currency: String(offer.currency || "").trim().toUpperCase(),
          unitPrice,
          extendedPrice: purchaseQuantity === null ? null : unitPrice * purchaseQuantity,
          purchaseQuantity: purchaseQuantity ?? requiredOrderQuantity ?? 0,
          stock,
          stockVerified,
          leadTimeWeeks,
          leadTimeVerified,
          source: hasLiveSupplierEvidence ? "Live authorized distributor snapshot" : "Saved distributor snapshot",
          verified: verifiedPrice,
          sourceUrl: String(offer.product_url || ""),
          quoteReference: String(offer.quote_reference || ""),
          priceBreakQuantity: tier?.quantity ?? optionalNumber(offer.price_break_quantity),
        });
      }

      const matchingQuotes = savedQuotes.filter((quote) =>
        normalizedPartNumber(quote.requested_mpn) === normalizedPartNumber(requestedMpn)
        && String(quote.requested_manufacturer || "").trim().toLowerCase() === requestedManufacturer.toLowerCase()
        && quote.identity_status === "exact_part",
      );
      for (const quote of matchingQuotes) {
        const minimum = optionalNumber(quote.minimum_order_quantity);
        const pack = optionalNumber(quote.pack_quantity);
        const purchaseQuantity = requiredOrderQuantity === null
          ? null
          : procurementPurchaseQuantity(requiredOrderQuantity, minimum, pack);
        const breaks = (quote.price_breaks || []).map((row) => ({
          quantity: Number(row.quantity), unitPrice: Number(row.unit_price),
        })).filter((row) => Number.isFinite(row.quantity) && row.quantity > 0 && Number.isFinite(row.unitPrice) && row.unitPrice > 0);
        const tier = purchaseQuantity === null
          ? null
          : breaks.filter((row) => row.quantity <= purchaseQuantity).sort((a, b) => b.quantity - a.quantity)[0] || null;
        const unitPrice = tier?.unitPrice ?? (breaks.length ? null : optionalNumber(quote.unit_price));
        if (unitPrice === null || unitPrice <= 0 || !quote.currency) continue;
        options.push({
          supplier: quote.supplier,
          currency: String(quote.currency).toUpperCase(),
          unitPrice,
          extendedPrice: purchaseQuantity === null ? null : unitPrice * purchaseQuantity,
          purchaseQuantity: purchaseQuantity ?? requiredOrderQuantity ?? 0,
          stock: optionalNumber(quote.stock),
          stockVerified: false,
          leadTimeWeeks: optionalNumber(quote.lead_time_weeks),
          leadTimeVerified: false,
          source: "Recorded buyer quote",
          verified: false,
          sourceUrl: String(quote.source_url || ""),
          quoteReference: String(quote.quote_reference || ""),
          priceBreakQuantity: tier?.quantity ?? optionalNumber(quote.price_break_quantity),
        });
      }
      const lifecycle = String(part.lifecycle || part.lifecycle_status || "");
      const obsolete = /obsolete|eol|end.of.life|nrnd|not recommended/i.test(lifecycle);
      const scope = {
        analysisId: activeAnalysisId,
        revision: String(data?.revision || ""),
        mpn: requestedMpn,
        manufacturer: requestedManufacturer,
      };
      const records = edrEvidence.analysisId === activeAnalysisId ? edrEvidence.records : [];
      const riskOverride = hasScopedRiskOverride(records, scope);
      options.push(...approvedEdrOffers(records, scope, requiredOrderQuantity, Date.now(),
        refreshedEdr.analysisId === activeAnalysisId ? refreshedEdr.evidence : undefined));
      const eligible = !obsolete && !part.lifecycle_conflict;
      const hasQuote = matchingQuotes.length > 0;
      return { key, part, requiredPerBuild, requiredOrderQuantity, options, lifecycle, obsolete, eligible, riskOverride, hasQuote };
    });

    const basketLines = drafts.map(draft => ({
      key: draft.key,
      eligible: draft.eligible,
      riskOverride: draft.riskOverride,
      options: draft.options,
    }));
    const strategy = (["lowest-cost", "fastest", "single-po", "resilient"].includes(sourcingPriority)
      ? sourcingPriority === "lowest-cost" ? "low-cost" : sourcingPriority : "low-cost") as BuyingStrategy;
    const basket = restoreCatalogPlan(basketLines, strategy, savedCatalogPlans?.[strategy])
      || buildBuyingPlan(basketLines, strategy);

    return drafts.map((draft): ProcurementLine => {
      const preferred = preferredSupplierByPart[draft.key]?.toLowerCase();
      const manual = preferred ? draft.options.find(o => o.supplier.toLowerCase() === preferred && canUseBuyingOffer(draft, o)) : null;
      const selectedOffer = (manual || basket.offers.get(draft.key) || draft.options[0] || null) as BuyingOffer | null;
      const ready = Boolean(draft.requiredOrderQuantity !== null && selectedOffer && canUseBuyingOffer(draft, selectedOffer));
      return {
        key: draft.key, part: draft.part, requiredPerBuild: draft.requiredPerBuild,
        requiredOrderQuantity: draft.requiredOrderQuantity, options: draft.options,
        selectedOffer, verifiedOptions: draft.options.filter(o => o.verified),
        ready, obsolete: draft.obsolete, eligible: draft.eligible, riskOverride: draft.riskOverride, needsAction: !ready,
        longLead: selectedOffer?.leadTimeWeeks != null && selectedOffer.leadTimeWeeks > 12,
        hasQuote: draft.hasQuote,
      };
    });
  }, [allParts, buildCount, preferredSupplierByPart, savedQuotes, sourcingPriority, activeAnalysisId, data?.revision, edrEvidence, refreshedEdr, savedCatalogPlans]);

  const visibleProcurementLines = useMemo(() => {
    const query = filter.trim().toLowerCase();
    return procurementLines.filter((line) => {
      const part = line.part;
      if (query && ![part.mpn, part.manufacturer, part.category, part.supplier, part.recommendation, part.lifecycle]
        .some((value) => String(value || "").toLowerCase().includes(query))) return false;
      if (activeTab === "action") return line.needsAction;
      if (activeTab === "ready") return line.ready;
      if (activeTab === "early") return line.longLead;
      if (activeTab === "quotes") return line.hasQuote;
      return true;
    });
  }, [activeTab, filter, procurementLines]);
  const linePageCount = Math.max(1, Math.ceil(visibleProcurementLines.length / PROCUREMENT_PAGE_SIZE));
  const currentLinePage = Math.min(linePage, linePageCount - 1);
  const pageLines = visibleProcurementLines.slice(
    currentLinePage * PROCUREMENT_PAGE_SIZE, (currentLinePage + 1) * PROCUREMENT_PAGE_SIZE
  );

  const planChoices: Array<{ strategy: BuyingStrategy; label: string; description: string }> = [
    { strategy: "low-cost", label: "Low-Cost Plan", description: "Lowest recorded extended prices" },
    { strategy: "fastest", label: "Fastest-Delivery Plan", description: "Shortest verified lead times" },
    { strategy: "resilient", label: "Supply-Resilient Plan", description: "Spreads purchases across eligible sources" },
  ];
  const strategyPlans = useMemo(() => {
    const lines = procurementLines.map(line => ({
      key: line.key, eligible: line.eligible, riskOverride: line.riskOverride,
      options: line.options,
    }));
    return Object.fromEntries((["low-cost", "fastest", "resilient"] as BuyingStrategy[])
      .map(strategy => [strategy, restoreCatalogPlan(lines, strategy, savedCatalogPlans?.[strategy])
        || buildBuyingPlan(lines, strategy)])) as Record<BuyingStrategy, ReturnType<typeof buildBuyingPlan>>;
  }, [procurementLines, savedCatalogPlans]);
  const lowCostPlan = strategyPlans["low-cost"];
  const alternateOffersAvailable = hasAlternateExecutableOffers(procurementLines, lowCostPlan);
  const blockedPlanLines = procurementLines.length - lowCostPlan.ready;
  const autoPlanScope = useRef("");
  useEffect(() => {
    if (!procurementLines.length) return;
    const scope = [activeAnalysisId, buildCount, sourcingPriority, edrEvidence.analysisId].join(":");
    if (autoPlanScope.current === scope) return;
    autoPlanScope.current = scope;
    setSelectedBuyKeys(procurementLines.filter(line => line.ready).map(line => line.key));
    setBuyPlanMessage("Buy plan recalculated for the current quantity and sourcing priority.");
  }, [activeAnalysisId, buildCount, sourcingPriority, procurementLines, edrEvidence.analysisId]);

  function changeStrategy(strategy: BuyingStrategy) {
    setPreferredSupplierByPart({});
    setSourcingPriority(strategy === "low-cost" ? "lowest-cost" : strategy);
  }

  const readyLines = procurementLines.filter((line) => line.ready);
  const actionLines = procurementLines.filter((line) => line.needsAction);
  const obsoleteLineCount = procurementLines.filter((line) => line.obsolete).length;
  const needQuoteLineCount = procurementLines.filter((line) => !line.selectedOffer?.verified || !line.selectedOffer.stockVerified || (line.requiredOrderQuantity !== null && (line.selectedOffer?.stock ?? 0) < (line.selectedOffer?.purchaseQuantity ?? line.requiredOrderQuantity))).length;
  const multiSourcedPercent = procurementLines.length
    ? Math.round(procurementLines.filter((line) => new Set(line.verifiedOptions.map((offer) => offer.supplier.toLowerCase())).size >= 2).length / procurementLines.length * 100)
    : 0;
  const buyPlanVendorSplit = useMemo(() => {
    const counts = new Map<string, number>([["DigiKey", 0], ["Mouser", 0], ["Newark", 0]]);
    const selected = new Set(selectedBuyKeys);
    for (const line of procurementLines) {
      if (!selected.has(line.key) || !line.selectedOffer?.supplier) continue;
      const supplier = procurementVendorLabel(line.selectedOffer.supplier);
      counts.set(supplier, (counts.get(supplier) || 0) + 1);
    }
    const preferredOrder = ["DigiKey", "Mouser", "Newark"];
    return [...counts.entries()]
      .sort(([left], [right]) => {
        const leftIndex = preferredOrder.indexOf(left);
        const rightIndex = preferredOrder.indexOf(right);
        if (leftIndex >= 0 || rightIndex >= 0) {
          if (leftIndex < 0) return 1;
          if (rightIndex < 0) return -1;
          return leftIndex - rightIndex;
        }
        return left.localeCompare(right);
      })
      .map(([supplier, count]) => `${count} ${supplier}`);
  }, [procurementLines, selectedBuyKeys]);
  const longestLeadTime = procurementLines.reduce((longest, line) => Math.max(longest, line.selectedOffer?.leadTimeWeeks ?? optionalNumber(line.part.lead_time_weeks) ?? 0), 0);
  const readyPoTotal = readyLines.reduce((sum, line) => sum + (line.selectedOffer?.extendedPrice || 0), 0);
  const readyCurrencies = Array.from(new Set(readyLines.map((line) => line.selectedOffer?.currency).filter(Boolean)));
  const rfqSelectedCount = procurementLines.filter((line) => selectedBuyKeys.includes(line.key) && line.needsAction).length;

  const display = (value: unknown, fallback = "Not recorded") => {
    if (value === null || value === undefined || String(value).trim() === "") return fallback;
    return cleanUserText(String(value));
  };

  const comparisonRows: ComparisonRow[] = useMemo(() => {
    if (!selectedPart) return [];
    const targetMpn = String(selectedPart.mpn || "").trim();
    const targetManufacturer = String(selectedPart.manufacturer || "").trim();
    const evidenceClass = String(selectedPart.evidence_class || "").trim().toLowerCase();
    const liveCatalogEvidence = evidenceClass === "live-authorized-supplier" || evidenceClass.startsWith("live-");
    const offers = Array.isArray(selectedPart.supplier_offers)
      ? selectedPart.supplier_offers as Array<Record<string, unknown>>
      : [];
    const offerGroups = new Map<string, Array<Record<string, unknown>>>();
    for (const offer of offers) {
      const groupKey = [
        offer.supplier || offer.distributor || offer.source,
        offer.offered_mpn,
        offer.offered_manufacturer,
        offer.currency,
        offer.product_url,
        offer.retrieved_at,
        offer.stock,
        offer.region,
        offer.quote_reference,
      ].map((value) => String(value || "").trim().toLowerCase()).join("\u0000");
      offerGroups.set(groupKey, [...(offerGroups.get(groupKey) || []), offer]);
    }
    const catalogRows: ComparisonRow[] = Array.from(offerGroups.entries()).map(
      ([groupKey, groupOffers], index) => {
        const offer = groupOffers[0] || {};
        const offeredMpn = String(offer.offered_mpn || offer.mpn || offer.part_number || targetMpn).trim();
        const offeredManufacturer = String(offer.offered_manufacturer || offer.manufacturer || targetManufacturer).trim();
        const offerEvidenceClass = String(offer.evidence_class || "").trim().toLowerCase();
        const offerIsLive = offerEvidenceClass ? offerEvidenceClass.startsWith("live-") : liveCatalogEvidence;
        const identityStatus = describeCatalogIdentity(
          targetMpn,
          targetManufacturer,
          offeredMpn,
          offeredManufacturer,
        );
        const normalizedBreaks = groupOffers.flatMap((groupOffer) => {
          const breaks = Array.isArray(groupOffer.price_breaks)
            ? groupOffer.price_breaks.flatMap((raw) => {
                if (!raw || typeof raw !== "object") return [];
                const row = raw as Record<string, unknown>;
                const quantity = optionalNumber(row.quantity);
                const unitPrice = optionalNumber(row.unit_price);
                return quantity !== null && unitPrice !== null ? [{ quantity, unit_price: unitPrice }] : [];
              })
            : [];
          const breakQuantity = optionalNumber(groupOffer.price_break_quantity);
          const unitPrice = optionalNumber(groupOffer.unit_price);
          if (!breaks.length && breakQuantity !== null && unitPrice !== null) {
            breaks.push({ quantity: breakQuantity, unit_price: unitPrice });
          }
          return breaks;
        });
        const priceBreaks = Array.from(
          new Map(normalizedBreaks.map((priceBreak) => [priceBreak.quantity, priceBreak])).values(),
        ).sort((a, b) => a.quantity - b.quantity);
        const priceBreakQuantity = optionalNumber(offer.price_break_quantity);
        const unitPrice = optionalNumber(offer.unit_price);
        return {
          id: "offer-" + index + "-" + String(offer.supplier || offer.distributor || offer.source || groupKey),
          kind: "Saved catalog offer" + (offerIsLive ? " · live evidence" : " · not verified live"),
          supplier: String(offer.supplier || offer.distributor || offer.source || "Supplier not recorded"),
          quoteReference: String(offer.quote_reference || ""),
          offeredMpn,
          offeredManufacturer,
          identityStatus,
          exactPart: identityStatus === "Exact MPN and manufacturer",
          currency: String(offer.currency || "").toUpperCase(),
          unitPrice: unitPrice ?? priceBreaks[0]?.unit_price ?? null,
          priceBreakQuantity: priceBreakQuantity ?? priceBreaks[0]?.quantity ?? null,
          priceBreaks,
          minimumOrderQuantity: optionalNumber(offer.minimum_order_quantity),
          packQuantity: optionalNumber(offer.pack_quantity),
          leadTimeWeeks: optionalNumber(offer.lead_time_weeks),
          stock: optionalNumber(offer.stock),
          stockVerified: offer.stock_verified === true || (offer.stock_verified !== false && offerIsLive && optionalNumber(offer.stock) !== null),
          validUntil: String(offer.valid_until || ""),
          sourceUrl: String(offer.product_url || ""),
          sourceTime: String(offer.retrieved_at || ""),
          notes: [
            String(offer.region || ""),
            ...(!offerIsLive ? ["Saved analysis does not confirm this as a live supplier quote."] : []),
          ].filter(Boolean).join(" · "),
          canPriceCompare: offerIsLive,
        };
      },
    );
    const enteredRows: ComparisonRow[] = savedQuotes
      .filter((quote) =>
        quote.requested_mpn.trim().toLowerCase() === targetMpn.toLowerCase()
        && String(quote.requested_manufacturer || "").trim().toLowerCase() === targetManufacturer.toLowerCase(),
      )
      .map((quote) => ({
        id: quote.quote_id || quote.id,
        kind: "User-entered quote",
        supplier: quote.supplier,
        quoteReference: quote.quote_reference || "",
        offeredMpn: quote.offered_mpn,
        offeredManufacturer: quote.offered_manufacturer || "",
        identityStatus: quote.identity_status === "exact_part"
          ? "Exact MPN and manufacturer"
          : quote.identity_status === "manufacturer_unconfirmed"
            ? "MPN matches; manufacturer unconfirmed"
            : "Alternate candidate — engineering review required",
        exactPart: quote.identity_status === "exact_part",
        currency: String(quote.currency || "").toUpperCase(),
        unitPrice: optionalNumber(quote.unit_price),
        priceBreakQuantity: optionalNumber(quote.price_break_quantity),
        priceBreaks: (quote.price_breaks || []).map((row) => ({
          quantity: Number(row.quantity), unit_price: Number(row.unit_price),
        })),
        minimumOrderQuantity: optionalNumber(quote.minimum_order_quantity),
        packQuantity: optionalNumber(quote.pack_quantity),
        leadTimeWeeks: optionalNumber(quote.lead_time_weeks),
        stock: optionalNumber(quote.stock),
        stockVerified: false,
        validUntil: quote.valid_until || "",
        sourceUrl: quote.source_url || "",
        sourceTime: quote.created_at || "",
        notes: quote.notes || "",
        canPriceCompare: true,
      }));
    return [...catalogRows, ...enteredRows].sort((a, b) => Number(b.exactPart) - Number(a.exactPart));
  }, [savedQuotes, selectedPart]);

  const comparisonSummaries = useMemo(() => {
    const quantity = Number(comparisonQuantity);
    if (!Number.isSafeInteger(quantity) || quantity <= 0) return [];
    const candidates = comparisonRows.flatMap((row) => {
      if (!row.exactPart || !row.currency) return [];
      const tier = [...row.priceBreaks].filter(b => b.quantity <= quantity).sort((a, b) => b.quantity - a.quantity)[0];
      const price = tier?.unit_price ?? (row.priceBreaks.length ? null : row.unitPrice);
      return price !== null && price > 0
        ? [{ row, price, state: comparisonEvidenceState(row, quantity, price) }] : [];
    });
    return [...new Set(candidates.map(c => c.row.currency))].map(currency => {
      const matching = candidates.filter(c => c.row.currency === currency).sort((a, b) => a.price - b.price);
      return {
        currency,
        executable: matching.find(c => c.state === "executable") || null,
        quoteOnly: matching.find(c => c.state !== "executable") || null,
      };
    });
  }, [comparisonQuantity, comparisonRows]);

  function openOffersDrawer(part: Record<string, unknown>) {
    setSelectedPartKey(partKey(part));
    const partQuantity = optionalNumber(part.quantity ?? part.quantity_per_parent);
    const requestedQuantity = partQuantity !== null && partQuantity > 0
      ? Math.ceil(partQuantity * buildCount)
      : buildCount;
    setComparisonQuantity(String(requestedQuantity));
    setQuoteForm({
      ...emptyQuoteForm(String(part.mpn || part.MPN || "")),
      price_breaks: [{ quantity: String(requestedQuantity), unit_price: "" }],
      offered_manufacturer: String(part.manufacturer || ""),
    });
    setQuoteError("");
    setQuoteSaved("");
    setOffersDialogPart(part);
  }

  function selectPreferredVendor(supplier: string) {
    if (!selectedPart || !supplier.trim()) return;
    const key = partKey(selectedPart);
    setVendorSwitches({});
    setPreferredSupplierByPart((current) => ({ ...current, [key]: supplier }));
    setSelectedBuyKeys((current) => current.includes(key) ? current : [...current, key]);
    setQuoteSaved(`${supplier} selected for the buy plan. The selection is local to this workbench until you export the PO sheet.`);
  }

  function generateBuyPlan() {
    const keys = readyLines.map((line) => line.key);
    setSelectedBuyKeys(keys);
    setActiveTab(keys.length ? "ready" : "action");
    setBuyPlanMessage(keys.length
      ? `Buy plan prepared with ${keys.length} ready line${keys.length === 1 ? "" : "s"}. Review vendor, stock, and terms before exporting.`
      : "No lines currently meet the ready-to-order checks. Review action-required lines and request or record current quotes.");
    document.getElementById("procurement-buy-plan")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function downloadProcurementCsv(name: string, headers: string[], rows: Array<Array<unknown>>) {
    if (!rows.length) {
      setExportMessage("Select one or more applicable BOM lines before exporting.");
      return;
    }
    const quoteCell = (value: unknown) => `"${String(value ?? "").replace(/"/g, '""')}"`;
    const csv = [headers, ...rows].map((row) => row.map(quoteCell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob([`\uFEFF${csv}\r\n`], { type: "text/csv;charset=utf-8" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    setExportMessage(`${rows.length} line${rows.length === 1 ? "" : "s"} exported to ${name}.`);
  }

  function exportDistributorCart() {
    const lines = procurementLines
      .filter((line) => selectedBuyKeys.includes(line.key) && line.ready && line.selectedOffer?.verified)
      .sort((a, b) => (a.selectedOffer?.supplier || "").localeCompare(b.selectedOffer?.supplier || ""));
    downloadProcurementCsv(
      "cadivor-distributor-po-sheet.csv",
      ["Supplier", "Part Number", "Manufacturer", "Description", "Order Quantity", "Unit Price", "Extended Total", "Currency", "Stock Snapshot", "Lead Time (Weeks)", "Quote Reference", "Source", "Original BOM MPN", "EDR ID"],
      lines.map((line) => {
        const offer = line.selectedOffer!;
        return [offer.supplier, offer.approvedAlternateMpn || line.part.mpn || line.part.MPN,
          offer.approvedAlternateManufacturer || line.part.manufacturer, line.part.description,
          offer.purchaseQuantity, offer.unitPrice, offer.extendedPrice, offer.currency, offer.stock,
          offer.leadTimeWeeks, offer.quoteReference, offer.source, line.part.mpn || line.part.MPN,
          offer.approvedDecisionId || ""];
      }),
    );
    if (lines.length) setExportMessage(`${lines.length} ready line${lines.length === 1 ? "" : "s"} exported and grouped by supplier in the CSV.`);
  }

  function exportVendorRfq() {
    const lines = procurementLines.filter((line) => selectedBuyKeys.includes(line.key) && line.needsAction);
    downloadProcurementCsv(
      "cadivor-vendor-rfq.csv",
      ["Part Number", "Manufacturer", "Description", "Required Quantity", "Build Quantity", "Current Supplier", "RFQ Reason", "Requested Unit Price", "Requested Stock", "Requested Lead Time"],
      lines.map((line) => [line.part.mpn || line.part.MPN, line.part.manufacturer, line.part.description,
        line.requiredOrderQuantity, buildCount, line.selectedOffer?.supplier || line.part.supplier,
        line.obsolete ? "Lifecycle is obsolete or end of life; request active replacement and availability" : !line.selectedOffer?.verified ? "Current exact-part price is missing or unverified" : !line.selectedOffer.stockVerified ? "Stock is not verified" : "Verified stock does not cover requested quantity",
        line.selectedOffer?.unitPrice || "", line.selectedOffer?.stock ?? "", line.selectedOffer?.leadTimeWeeks ?? ""]),
    );
  }

  async function saveQuote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || !selectedPart || !activeAnalysisId) return;
    const hasPartialPriceBreak = quoteForm.price_breaks.some(
      (row) => Boolean(row.quantity.trim()) !== Boolean(row.unit_price.trim()),
    );
    if (hasPartialPriceBreak) {
      setQuoteError("Enter both a quantity and unit price for each price break, or leave both blank.");
      return;
    }
    setQuoteSaving(true);
    setQuoteError("");
    setQuoteSaved("");
    try {
      const priceBreaks = quoteForm.price_breaks
        .filter((row) => row.quantity.trim() || row.unit_price.trim())
        .map((row) => ({ quantity: Number(row.quantity), unit_price: Number(row.unit_price) }));
      const result = await createProcurementQuote(session.access_token, {
        analysis_id: activeAnalysisId,
        requested_mpn: String(selectedPart.mpn || ""),
        requested_manufacturer: String(selectedPart.manufacturer || ""),
        supplier: quoteForm.supplier.trim(),
        quote_reference: quoteForm.quote_reference.trim(),
        offered_mpn: quoteForm.offered_mpn.trim(),
        offered_manufacturer: quoteForm.offered_manufacturer.trim(),
        currency: quoteForm.currency.trim(),
        price_breaks: priceBreaks,
        minimum_order_quantity: quoteForm.minimum_order_quantity.trim() ? Number(quoteForm.minimum_order_quantity) : null,
        pack_quantity: quoteForm.pack_quantity.trim() ? Number(quoteForm.pack_quantity) : null,
        lead_time_weeks: quoteForm.lead_time_weeks.trim() ? Number(quoteForm.lead_time_weeks) : null,
        stock: quoteForm.stock.trim() ? Number(quoteForm.stock) : null,
        valid_until: quoteForm.valid_until,
        source_url: quoteForm.source_url.trim(),
        notes: quoteForm.notes.trim(),
      });
      setSavedQuotes((current) => [result.quote, ...current]);
      setQuoteSaved("Quote saved to this BOM revision. User-entered terms are not supplier-verified by Cadivor.");
      setQuoteForm(emptyQuoteForm(String(selectedPart.mpn || "")));
    } catch (err) {
      setQuoteError(err instanceof Error ? err.message : "Unable to save this quote.");
    } finally {
      setQuoteSaving(false);
    }
  }

  async function handlePriceImportFile(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const file = input.files?.[0];
    input.value = "";
    if (!file) return;
    setBulkImportError("");
    setBulkImportResult("");
    setBulkSourceRows([]);
    setBulkPreviewRows([]);
    setBulkFileName("");
    setBulkImportBatchId("");
    try {
      const lowerName = file.name.toLowerCase();
      if (!lowerName.endsWith(".csv") && !lowerName.endsWith(".xlsx")) {
        throw new Error("Choose a .csv or .xlsx file. Save older .xls workbooks as .xlsx first.");
      }
      if (file.size > 5 * 1024 * 1024) throw new Error("Price files must be 5 MB or smaller.");
      let table: unknown[][];
      if (lowerName.endsWith(".csv")) {
        table = parseDelimitedRows(await file.text());
      } else {
        const { readSheet } = await import("read-excel-file/browser");
        table = await readSheet(file);
      }
      const sourceRows = parsePriceImportTable(table);
      if (!sourceRows.length) throw new Error("No price rows were found below the header.");
      setBulkSourceRows(sourceRows);
      setBulkFileName(file.name);
      setBulkImportBatchId(window.crypto.randomUUID());
      setBulkImportResult(`${sourceRows.length} rows loaded from the first worksheet. Review the defaults, then preview the matches.`);
    } catch (err) {
      setBulkImportError(err instanceof Error ? err.message : "This file could not be read.");
    }
  }

  function downloadPriceImportTemplate() {
    const csv = "part_number,unit_price,minimum_quantity,currency,supplier,manufacturer,quote_reference,price_date,valid_until,source_url\r\n";
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "cadivor-price-import-template.csv";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  }

  function previewPriceImport() {
    if (!bulkSourceRows.length) return;
    setBulkPreviewRows(preparePriceImport(bulkSourceRows, allParts, bulkDefaultSupplier, bulkDefaultCurrency));
    setBulkImportError("");
    setBulkImportResult("");
  }

  async function saveBulkPriceImport() {
    if (!session || !activeAnalysisId || !bulkImportBatchId || bulkImportBusy) return;
    const rowsToSave = bulkPreviewRows.filter((row) => row.status === "ready" || row.status === "failed");
    if (!rowsToSave.length) return;
    setBulkImportBusy(true);
    setBulkImportError("");
    setBulkImportResult(`Saving ${rowsToSave.length} quote${rowsToSave.length === 1 ? "" : "s"} to this BOM revision…`);
    try {
      const quoteInputs = rowsToSave.flatMap((row) => {
        const matchedPart = row.matchedPart;
        if (!matchedPart || row.unitPriceValue === null || row.minimumQuantityValue === null) return [];
        const bomMpn = String(matchedPart.mpn || matchedPart.MPN || row.partNumber).trim();
        const bomManufacturer = String(matchedPart.manufacturer || "").trim();
        const parsedValidUntil = parseImportedDate(row.validUntil);
        const notes = [
          `Imported from ${bulkFileName}, row ${row.line}.`,
          !row.manufacturer.trim() ? "The uploaded row omitted the quoted manufacturer; verify that the supplier listing is for the saved BOM manufacturer." : "",
          !row.minimumQuantity.trim() ? "Minimum price-tier quantity defaulted to 1 from the upload." : "",
          !row.priceDate.trim() ? "The source sheet did not provide a price date; the import date is shown as the record date." : "",
        ].filter(Boolean).join(" ");
        return [{
          import_row_number: row.line,
          requested_mpn: bomMpn,
          requested_manufacturer: bomManufacturer,
          supplier: row.supplierValue,
          quote_reference: row.quoteReference.trim(),
          offered_mpn: bomMpn,
          offered_manufacturer: row.manufacturer.trim(),
          currency: row.currencyValue,
          price_breaks: [{ quantity: row.minimumQuantityValue, unit_price: row.unitPriceValue }],
          price_date: parseImportedDate(row.priceDate) || "",
          minimum_order_quantity: null,
          pack_quantity: null,
          valid_until: parsedValidUntil || "",
          source_url: row.sourceUrl.trim(),
          notes,
        }];
      });
      if (!quoteInputs.length) throw new Error("No valid matched rows are ready to import.");
      const result = await createProcurementQuotesBulk(
        session.access_token,
        activeAnalysisId,
        bulkImportBatchId,
        quoteInputs,
      );
      const savedLineNumbers = new Set(result.quotes.map((quote) => Number((quote as ProcurementQuote & { import_row_number?: number }).import_row_number)));
      setSavedQuotes((current) => [...result.quotes, ...current]);
      setBulkPreviewRows((current) => current.map((row) => savedLineNumbers.has(row.line)
        ? { ...row, status: "saved", message: "Saved to this BOM revision." }
        : row));
      setBulkImportResult(`${result.saved_count} quote${result.saved_count === 1 ? "" : "s"} saved to this BOM revision. The buy plan now includes the imported prices.`);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unable to save this price import.";
      setBulkImportError(message);
      const pendingLines = new Set(rowsToSave.map((row) => row.line));
      setBulkPreviewRows((current) => current.map((row) => pendingLines.has(row.line)
        ? { ...row, status: "failed", message }
        : row));
      setBulkImportResult("No rows were saved. Resolve the issue or retry the same import.");
    } finally {
      setBulkImportBusy(false);
    }
  }

  useEffect(() => {
    if (!data || !pendingPart.current) return;
    const key = pendingPart.current;
    pendingPart.current = "";
    const part = ((data.parts || []) as Array<Record<string, unknown>>).find(p => partKey(p) === key);
    if (part) openOffersDrawer(part);
    // The drawer is opened once after the full workspace arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  function openFullWorkspace(action?: { part?: Record<string, unknown>; strategy?: string; builds?: string }) {
    if (action?.part) pendingPart.current = partKey(action.part);
    if (action?.strategy) setSourcingPriority(action.strategy === "low-cost" ? "lowest-cost" : action.strategy);
    if (action?.builds) setOrderBuilds(action.builds);
    setLoadingFull(true);
    setFullRequest(true);
  }

  useWorkspaceDetailTiming("procurement", Boolean(data) && !busy);

  if (!session) return null;

  return (
    <Shell session={session}>
      <div className="cv-cost-page cv-procurement-page">
      <PageHeader
        meta={PAGE_META.procurement}
        actions={
          <div className="cv-page-head-actions">
            <PrimaryLink href={savedBomAnalysisHref(activeAnalysisId)}>
              {activeAnalysisId ? "Analyze this BOM again" : "Run new BOM analysis"}
            </PrimaryLink>
            <SecondaryLink href={withAnalysisId("/cost-optimization", activeAnalysisId)}>Cost optimization</SecondaryLink>
            <SecondaryLink href={withAnalysisId("/compare-parts", activeAnalysisId)}>Compare alternatives</SecondaryLink>
          </div>
        }
      />
      {<EvidenceNotice gap={data?.gap || summary?.gap} />}
      {busy ? <LoadingCard label="Loading procurement coverage…" /> : null}
      {error ? <div className="cv-error">{error}</div> : null}
      {!busy && !data && summary ? (
        <ProcurementSummaryView summary={summary} reports={reports} analysisId={selectedAnalysisId}
          loading={loadingFull} onOpen={openFullWorkspace} onAnalysis={id => {
            setFullRequest(false);
            setSummary(null);
            setLinePage(0);
            router.replace(id ? "/procurement?analysis_id=" + encodeURIComponent(id) : "/procurement");
          }} />
      ) : null}
      {!busy && data ? (
        <>
          <div className="cv-cost-toolbar cv-card pad" aria-label="Procurement controls">
            <label className="cv-field">
              <span>BOM Analysis</span>
              <select
                aria-label="Sourcing BOM context"
                value={selectedAnalysisId}
                onChange={(event) => {
                  const nextId = event.target.value;
                  setSelectedAnalysisId(nextId);
                  setLinePage(0);
                  router.replace(nextId ? "/procurement?analysis_id=" + encodeURIComponent(nextId) : "/procurement");
                }}
              >
                <option value="">Select a saved analysis</option>
                {reports.map((row) => {
                  const id = String(row.id || "").trim();
                  return id ? <option key={id} value={id}>{analysisLabel(row)}</option> : null;
                })}
              </select>
            </label>
            <label className="cv-field cv-procurement-build-field">
              <span>Order Quantity (Builds)</span>
              <input
                type="number"
                min="1"
                step="1"
                list="procurement-build-quantities"
                value={orderBuilds}
                onChangeCapture={() => measureSimulationChange("/procurement", "build-quantity")}
                onChange={(event) => { setVendorSwitches({}); setPreferredSupplierByPart({}); setOrderBuilds(event.target.value); }}
                aria-label="Order quantity in builds"
              />
              <datalist id="procurement-build-quantities">
                <option value="1" /><option value="50" /><option value="100" />
              </datalist>
            </label>
            <label className="cv-field cv-procurement-priority-field">
              <span>Sourcing Priority</span>
              <select value={sourcingPriority} onChangeCapture={() => measureSimulationChange("/procurement", "sourcing-priority")} onChange={(event) => { setVendorSwitches({}); setPreferredSupplierByPart({}); setSourcingPriority(event.target.value); }} aria-label="Sourcing priority">
                <option value="lowest-cost">Lowest Landed Cost</option>
                <option value="fastest">Fastest Delivery / In-Stock</option>
                <option value="single-po">Single-PO Consolidation</option>
                <option value="resilient">Supply-Resilient</option>
              </select>
            </label>
            <input
              ref={priceImportInputRef}
              className="cv-procurement-hidden-file"
              type="file"
              accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              onChange={handlePriceImportFile}
              aria-label="Choose a CSV or Excel price list"
            />
            <button type="button" className="cv-button small secondary cv-procurement-import-button" onClick={() => priceImportInputRef.current?.click()}>
              Import Price List (CSV)
            </button>
            <button type="button" className="cv-button primary" onClick={generateBuyPlan}>
              Generate Buy Plan
            </button>
          </div>

          <div className="cv-cost-context" data-testid="procurement-context">
            <span className="cv-cost-context-label">{contextLabel || "Selected saved BOM"}</span>
            <span data-testid="procurement-evidence-summary">{sourcingBadge ? (
              <>{sourcingBadge}</>
            ) : <>{procurementLines.length} BOM lines</>}</span>
            <input
              className="cv-procurement-filter"
              value={filter}
              onChange={(event) => { setFilter(event.target.value); setLinePage(0); }}
              placeholder="Filter MPN, manufacturer, or supplier"
              aria-label="Filter procurement lines"
            />
          </div>

          <section className="cv-cost-kpis" aria-label="Purchasing coverage and sourcing health">
            <article className="cv-cost-kpi">
              <div className="cv-metric-heading"><span className="cv-cost-kpi-label">Ready-to-Order Coverage</span><span className="cv-metric-icon emerald"><Icon name="cartCheck" /></span></div>
              <strong className="cv-cost-kpi-value">{readyLines.length} of {procurementLines.length} lines ready</strong>
              <div className="cv-cost-kpi-detail">
                <span>{readyCurrencies.length > 1 ? "Estimated PO total: multiple currencies" : "Estimated PO total: " + formatProcurementMoney(readyPoTotal, readyCurrencies[0] || "USD")}</span>
              </div>
            </article>
            <article className="cv-cost-kpi">
              <div className="cv-metric-heading"><span className="cv-cost-kpi-label">Action Required · Qualify / RFQ</span><span className="cv-metric-icon amber"><Icon name="risk" /></span></div>
              <strong className="cv-cost-kpi-value is-amber">{actionLines.length} lines blocked</strong>
              <div className="cv-cost-kpi-detail">
                <span>{obsoleteLineCount} Obsolete / EOL</span>
                <span className="cv-cost-pill amber">{needQuoteLineCount} Need RFQ / Price</span>
              </div>
            </article>
            <article className="cv-cost-kpi">
              <div className="cv-metric-heading"><span className="cv-cost-kpi-label">Lead-Time &amp; Multi-Source Health</span><span className="cv-metric-icon blue"><Icon name="shield" /></span></div>
              <strong className="cv-cost-kpi-value">{multiSourcedPercent}% Multi-Sourced</strong>
              <div className="cv-cost-kpi-detail">
                <span>Longest lead time: {longestLeadTime ? formatLeadWeeks(longestLeadTime) : "Not reported"}</span>
                <span className="cv-cost-pill blue">{procurementLines.filter((line) => line.verifiedOptions.length).length} lines with verified offers</span>
              </div>
              <div className="cv-procurement-vendor-split" title={"Buy Plan Split: " + buyPlanVendorSplit.join(" · ")}>
                <strong>Buy Plan Split</strong><div className="cv-vendor-pills">{buyPlanVendorSplit.filter(split => !split.startsWith("0 ")).map(split => <span key={split}>{split}</span>)}</div>
              </div>
            </article>
          </section>

          <section id="compare-buying-plans" className="cv-card pad cv-buying-strategies" aria-label="Compare three buying plans">
            <div className="cv-cost-workbench-head"><div><h2>Compare 3 Buying Plans</h2>
              <p>Compare eligible saved offers for {buildCount.toLocaleString()} builds. Totals cover ready lines only; confirm current quotes before ordering.</p></div></div>
            <div className="cv-buying-strategy-grid">{planChoices.map(({ strategy, label, description }) => {
              const plan = strategyPlans[strategy];
              const total = Object.entries(plan.totals).map(([currency, amount]) => formatProcurementMoney(amount, currency)).join(" + ") || "No priced lines";
              const split = buyingVendorSplit(plan);
              const comparison = compareBuyingPlans(plan, lowCostPlan);
              const sameBasket = strategy !== "low-cost" && comparison.sameBasket;
              const loaded = sourcingPriority === (strategy === "low-cost" ? "lowest-cost" : strategy)
                && !Object.keys(preferredSupplierByPart).length
                && selectedBuyKeys.length === plan.offers.size
                && selectedBuyKeys.every(key => plan.offers.has(key));
              return <article className={`cv-cost-kpi cv-plan-card${loaded ? " is-loaded" : ""}`} key={strategy}>
                <div className="cv-plan-title"><span className="cv-cost-kpi-label">{label}</span>{loaded && <span className="cv-cost-pill blue">Loaded</span>}</div>
                <div className="cv-plan-metrics">
                  <div><span>PO Total</span><strong>{total}</strong></div>
                  <div><span>Ready Lines</span><strong>{plan.ready}/{procurementLines.length}</strong></div>
                  <div><span>Vendor Split</span><div className="cv-vendor-pills">{split.length ? split.map(item => <span key={item}>{item}</span>) : "No ready lines"}</div></div>
                  <div><span>Max Lead Time</span><strong>{plan.leadComplete && plan.maxLead !== null ? formatLeadWeeks(plan.maxLead) : "Unverified"}</strong></div>
                </div>
                <p>{strategy === "low-cost" ? "Baseline" : `vs. Low-Cost: ${formatBuyingPlanDelta(comparison)}`}</p>
                {sameBasket && <div><span className="cv-cost-pill green">Same basket as Low-Cost</span>
                  <p className="cv-small-note">{alternateOffersAvailable
                    ? "Other executable offers are available, but this strategy selected the same basket."
                    : `No alternate executable offers exist on the ${lowCostPlan.ready} ready ${lowCostPlan.ready === 1 ? "line" : "lines"}; ${blockedPlanLines > 0
                      ? "resolve blocked/unverified lines to unlock multi-source splits."
                      : "additional executable offers are needed for a multi-source split."}`}</p></div>}
                <small>{description} · {plan.backedUp} lines with backup sources</small>
                <button type="button" className="cv-button small secondary" disabled={!plan.ready || loaded} onClick={() => {
                  const switches: Record<string, { from: string; to: string }> = {};
                  for (const line of procurementLines) {
                    const change = vendorSwitch(line.selectedOffer?.supplier, plan.offers.get(line.key)?.supplier);
                    if (change) switches[line.key] = change;
                  }
                  setVendorSwitches(switches);
                  changeStrategy(strategy);
                  setSelectedBuyKeys([...plan.offers.keys()]);
                  setBuyPlanMessage(label + " loaded. Review supplier terms before exporting.");
                  document.getElementById("procurement-buy-plan")?.scrollIntoView({ behavior: "smooth" });
                }}>{loaded ? "Currently Loaded" : "Load This Plan"}</button>
              </article>;
            })}</div>
          </section>
          {approvedDecisionIds.length > 0 ? <div className="cv-cost-inline-note">
            <button type="button" className="cv-button small secondary" disabled={refreshingEdr}
              onClick={() => void refreshApprovedAlternates()}>
              {refreshingEdr ? "Refreshing approved alternates…" : "Refresh approved alternate supplier evidence"}
            </button>
          </div> : null}
          {edrEvidence.analysisId === activeAnalysisId && edrEvidence.error ? <div className="cv-cost-inline-note" role="status">{edrEvidence.error}</div> : null}
          {refreshedEdr.analysisId === activeAnalysisId && refreshedEdr.error ? <div className="cv-cost-inline-note" role="status">{refreshedEdr.error}</div> : null}
          {buyPlanMessage ? <div className="cv-cost-inline-note" role="status">{buyPlanMessage}</div> : null}
          {exportMessage ? <div className="cv-cost-inline-note" role="status">{exportMessage}</div> : null}

          <section id="procurement-buy-plan" className="cv-cost-workbench cv-card pad" aria-label="Purchasing and RFQ workbench">
            <div className="cv-cost-workbench-head">
              <div>
                <h2>Purchasing &amp; RFQ execution</h2>
                <p>
                  Planning {buildCount.toLocaleString()} build{buildCount === 1 ? "" : "s"} across {procurementLines.length} BOM lines.
                  Prices and availability are saved evidence; confirm current terms with each supplier before placing an order.
                </p>
              </div>
              <div className="cv-cost-workbench-actions">
                <span className="cv-data-note">{selectedBuyKeys.length} selected</span>
                <button type="button" className="cv-button small secondary" onClick={exportDistributorCart} disabled={!selectedBuyKeys.some((key) => procurementLines.some((line) => line.key === key && line.ready))}>
                  Export Distributor Cart / PO Sheet (CSV)
                </button>
                <button type="button" className="cv-button small secondary" onClick={exportVendorRfq} disabled={rfqSelectedCount === 0}>
                  Generate Vendor RFQ ({rfqSelectedCount} selected)
                </button>
              </div>
            </div>

            <div className="cv-cost-tabs" role="tablist" aria-label="Procurement line views">
              {([
                ["all", "All Lines", procurementLines.length],
                ["action", "Action Required / RFQ", actionLines.length],
                ["ready", "Ready to Order", readyLines.length],
                ["early", "Order Early / Long Lead", procurementLines.filter((line) => line.longLead).length],
                ["quotes", "Saved Quotes", procurementLines.filter((line) => line.hasQuote).length],
              ] as Array<[ProcurementTab, string, number]>).map(([tab, label, count]) => (
                <button key={tab} type="button" role="tab" aria-selected={activeTab === tab} className={activeTab === tab ? "active" : ""} onClick={() => { setActiveTab(tab); setLinePage(0); }}>
                  {label} ({count})
                </button>
              ))}
            </div>

            {visibleProcurementLines.length ? (
              <div className="cv-cost-table-wrap">
                <table className="cv-cost-table cv-procurement-buy-table">
                  <thead>
                    <tr>
                      <th>Select</th><th>Part</th><th>Lifecycle / Risk</th><th>Required order qty</th>
                      <th>Recommended vendor</th><th>Price / line total</th><th>Stock / lead time</th><th>Evidence</th><th className="cv-procurement-sticky-actions">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pageLines.map((line) => {
                      const part = line.part;
                      const offer = line.selectedOffer;
                      const key = line.key;
                      const switched = vendorSwitches[key];
                      const selected = selectedBuyKeys.includes(key);
                      const risk = display(part.risk_level, "Needs verification");
                      const stockStatus = offer?.stockVerified && offer.stock !== null
                        ? offer.stock === 0 ? "Verified zero stock" : "Verified stock"
                        : "Stock needs confirmation";
                      const offerStatus = line.ready ? "Ready to order" : !line.eligible && !line.riskOverride ? "Lifecycle review" : offer?.verified ? "Action required" : offer ? "Quote needs review" : "RFQ / price needed";
                      return (
                        <tr key={key} className={switched ? "cv-vendor-switched" : undefined}>
                          <td>
                            <input type="checkbox" onChangeCapture={() => measureSimulationChange("/procurement", "line-checkbox")} checked={selected} aria-label={"Select " + display(part.mpn || part.MPN, "BOM line")} onChange={(event) => setSelectedBuyKeys((current) => event.target.checked ? (current.includes(key) ? current : [...current, key]) : current.filter((item) => item !== key))} />
                          </td>
                          <td>
                            <strong>{display(part.mpn || part.MPN, "MPN not recorded")}</strong>
                            <small>{display(part.manufacturer, "Manufacturer not recorded")}</small>
                            {part.description ? <small>{cleanUserText(String(part.description))}</small> : null}
                          </td>
                          <td>
                            <span className={"cv-cost-pill " + (line.ready ? "green" : line.obsolete ? "amber" : "blue")}>{offerStatus}</span>
                            {line.riskOverride && !line.eligible ? <small>EDR risk override</small> : null}
                            <small>{display(part.lifecycle || part.lifecycle_status, "Lifecycle not reported")} · {risk}</small>
                          </td>
                          <td>
                            <strong>{line.requiredOrderQuantity === null ? "Quantity missing" : line.requiredOrderQuantity.toLocaleString()}</strong>
                            <small>{line.requiredPerBuild === null ? "BOM quantity not recorded" : line.requiredPerBuild.toLocaleString() + " per build × " + buildCount.toLocaleString()}</small>
                            {offer && offer.purchaseQuantity > (line.requiredOrderQuantity || 0) ? <small>MOQ / pack rounds to {offer.purchaseQuantity.toLocaleString()}</small> : null}
                          </td>
                          <td>
                            {offer?.isApprovedAlternate
                              ? <span className="cv-cost-pill green">{offer.source.startsWith("Approved AVL Backup") ? "Approved AVL Backup" : "Approved Alt"}: {cleanUserText(offer.approvedAlternateMpn || "")} · {cleanUserText(offer.supplier)}</span>
                              : <strong>{offer ? (line.ready ? "Executable Offer: " : "Quote Only: ") + cleanUserText(offer.supplier) : "Supplier quote needed"}</strong>}
                            {switched && <span className="cv-vendor-switched-label" title={`${switched.from} → ${switched.to}`}>
                              Vendor Switched <span>{switched.from} → {switched.to}</span>
                            </span>}
                            <small>{offer?.source || "No eligible offer is saved"}</small>
                            {line.requiredOrderQuantity !== null && line.verifiedOptions.some(o =>
                              !o.isApprovedAlternate && o.stockVerified && (o.stock ?? 0) >= o.purchaseQuantity)
                              && line.verifiedOptions.some(o => o.isApprovedAlternate && o.stockVerified && (o.stock ?? 0) >= o.purchaseQuantity
                                && String(o.approvedAlternateManufacturer || "").toLowerCase() !== String(part.manufacturer || part.Manufacturer || "").toLowerCase())
                              ? <small><span className="cv-cost-pill green">Dual-sourced · approved AVL backup</span></small> : null}
                            {preferredSupplierByPart[key] ? <small>Preferred for this buy plan</small> : null}
                          </td>
                          <td>
                            {offer ? (
                              <>
                                <strong>{formatProcurementMoney(offer.unitPrice, offer.currency, 4)} / ea</strong>
                                <small>{offer.extendedPrice === null ? "Order quantity missing" : formatProcurementMoney(offer.extendedPrice, offer.currency) + " total"} · {offer.verified ? "verified supplier snapshot" : "recorded quote"}</small>
                              </>
                            ) : (
                              <strong>Price not provided</strong>
                            )}
                          </td>
                          <td>
                            <strong>{offer?.stock === null || offer?.stock === undefined ? "Stock not reported" : offer.stock.toLocaleString() + (offer.stockVerified ? " verified" : " saved")}</strong>
                            <small>{stockStatus}</small>
                            <small>{offer?.leadTimeWeeks === null || offer?.leadTimeWeeks === undefined ? "Lead time not reported" : formatLeadWeeks(offer.leadTimeWeeks)}</small>
                          </td>
                          <td>
                            <span className={"cv-cost-pill " + (line.ready ? "green" : "amber")}>{line.ready ? "Executable" : offer?.stockVerified && offer.stock === 0 ? "Unavailable" : "Quote only / needs confirmation"}</span>
                            <small>{offer?.quoteReference ? "Quote " + cleanUserText(offer.quoteReference) : display(part.price_source, "Source not recorded")}</small>
                          </td>
                          <td className="cv-cost-row-actions cv-procurement-sticky-actions">
                            <div className="cv-cost-row-actions-inner">
                              <button type="button" className="cv-button small secondary" onClick={() => openOffersDrawer(part)}>View Offers / Record Quote</button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState icon="procure" title={filter ? "No sourcing rows match this filter" : "No lines in this view"} body={filter ? "Try another part number, manufacturer, lifecycle, or coverage term." : "Choose another pill tab or record an incoming supplier quote."} />
            )}
            {linePageCount > 1 ? (
              <nav aria-label="Procurement line pages" className="cv-cost-workbench-actions">
                <button type="button" className="cv-button small secondary" disabled={currentLinePage === 0} onClick={() => setLinePage(currentLinePage - 1)}>Previous</button>
                <span className="cv-data-note">
                  Lines {currentLinePage * PROCUREMENT_PAGE_SIZE + 1}–{Math.min((currentLinePage + 1) * PROCUREMENT_PAGE_SIZE, visibleProcurementLines.length)} of {visibleProcurementLines.length}
                </span>
                <button type="button" className="cv-button small secondary" disabled={currentLinePage >= linePageCount - 1} onClick={() => setLinePage(currentLinePage + 1)}>Next</button>
              </nav>
            ) : null}
            <p className="cv-cost-workbench-footnote">Cadivor prepares a reviewable plan only. The CSV export does not submit an order or create a binding supplier commitment.</p>
          </section>

          {(bulkSourceRows.length || bulkPreviewRows.length || bulkImportError || bulkImportResult) ? (
            <section className="cv-card pad cv-procurement-import-panel" aria-labelledby="cv-procurement-import-title">
              <div className="cv-cost-workbench-head">
                <div><h2 id="cv-procurement-import-title">Import price list</h2><p>{bulkFileName || "Upload a CSV or Excel workbook and review the matched rows before saving."}</p></div>
                <div className="cv-cost-workbench-actions">
                  <button type="button" className="cv-button small secondary" onClick={downloadPriceImportTemplate}>Download CSV template</button>
                  {bulkSourceRows.length ? <button type="button" className="cv-button small secondary" onClick={previewPriceImport} disabled={bulkImportBusy}>{bulkPreviewRows.length ? "Refresh preview" : "Preview import"}</button> : null}
                </div>
              </div>
              <div className="cv-quote-form-grid cv-price-import-fields">
                <label><span>Default supplier</span><input maxLength={120} value={bulkDefaultSupplier} onChange={(event) => setBulkDefaultSupplier(event.target.value)} disabled={bulkImportBusy} /></label>
                <label><span>Default currency</span><input maxLength={3} value={bulkDefaultCurrency} onChange={(event) => setBulkDefaultCurrency(event.target.value.toUpperCase())} disabled={bulkImportBusy} /></label>
              </div>
              <p className="cv-small-note">CSV and .xlsx files are supported. Required columns: part_number and unit_price. Quotes are recorded against this saved BOM revision and are not independently verified by Cadivor.</p>
              {bulkImportError ? <div className="cv-error" role="alert">{bulkImportError}</div> : null}
              {bulkImportResult ? <div className="cv-success" role="status" aria-live="polite">{bulkImportResult}</div> : null}
              {bulkPreviewRows.length ? (
                <>
                  <div className="cv-cost-table-wrap cv-price-import-table-wrap">
                    <table className="cv-cost-table">
                      <thead><tr><th>File row</th><th>BOM part</th><th>Price</th><th>Supplier</th><th>Status / note</th></tr></thead>
                      <tbody>{bulkPreviewRows.map((row) => (
                        <tr key={"import-row-" + row.line}>
                          <td>{row.line}</td><td>{row.partNumber}{row.manufacturer ? <small>{row.manufacturer}</small> : null}</td>
                          <td>{row.unitPrice || "—"} {row.currencyValue || row.currency || bulkDefaultCurrency}</td>
                          <td>{row.supplierValue || row.supplier || "Supplier required"}</td>
                          <td><span className={"cv-cost-pill " + (row.status === "ready" || row.status === "saved" ? "green" : row.status === "failed" ? "amber" : "amber")}>{row.status === "ready" ? "Ready" : row.status === "saved" ? "Saved" : row.status === "failed" ? "Retry needed" : "Needs correction"}</span><small>{row.message}</small></td>
                        </tr>
                      ))}</tbody>
                    </table>
                  </div>
                  <button type="button" className="cv-button primary" onClick={saveBulkPriceImport} disabled={bulkImportBusy || !bulkPreviewRows.some((row) => row.status === "ready" || row.status === "failed")}>
                    {bulkImportBusy ? "Saving quotes…" : "Save " + bulkPreviewRows.filter((row) => row.status === "ready" || row.status === "failed").length + " quotes to this BOM"}
                  </button>
                </>
              ) : null}
            </section>
          ) : null}
        </>
      ) : null}

      {!busy && !data && !summary ? (
        <EmptyState
          icon="procure"
          title={reports.length ? "Select a saved BOM to begin" : "Analyze a BOM to start"}
          body={reports.length ? "Choose a saved BOM analysis from the toolbar after it loads." : "Procurement Advisor turns saved supplier evidence into a reviewable buy plan."}
          action={<PrimaryLink href={reports.length ? "/reports" : "/bom-analyzer"}>{reports.length ? "Choose a saved BOM" : "Open BOM Analyzer"}</PrimaryLink>}
        />
      ) : null}

      {!busy && data ? (
        <div className="cv-next-steps">
            <div className="cv-section-heading">
              <div>
                <h2>Next steps</h2>
                <p>
                  Keep sourcing signals connected to engineering qualification
                  and the release decision.
                </p>
              </div>
            </div>
            <div className="cv-next-steps-grid">
              <section className="cv-card pad">
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                  <div>
                    <h3 className="cv-card-title">Review lifecycle concerns</h3>
                    <p className="cv-card-subtitle">
                      Open the detailed risk report for the current analysis.
                    </p>
                  </div>
                  <span className="cv-page-head-icon" aria-hidden>
                    <Icon name="risk" />
                  </span>
                </div>
                <div style={{ marginTop: 14 }}>
                  <SecondaryLink href={withAnalysisId("/detailed-risk-report", activeAnalysisId)}>Open risk report</SecondaryLink>
                </div>
              </section>
              <section className="cv-card pad">
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                  <div>
                    <h3 className="cv-card-title">Compare an alternate</h3>
                    <p className="cv-card-subtitle">
                      Confirm package and electrical fit before substitution.
                    </p>
                  </div>
                  <span className="cv-page-head-icon" aria-hidden>
                    <Icon name="compare" />
                  </span>
                </div>
                <div style={{ marginTop: 14 }}>
                  <SecondaryLink href={withAnalysisId("/compare-parts", activeAnalysisId)}>Compare parts</SecondaryLink>
                </div>
              </section>
              <section className="cv-card pad">
                <div style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                  <div>
                    <h3 className="cv-card-title">Record sourcing decision</h3>
                    <p className="cv-card-subtitle">
                      Attach rationale to the selected BOM revision.
                    </p>
                  </div>
                  <span className="cv-page-head-icon" aria-hidden>
                    <Icon name="decisions" />
                  </span>
                </div>
                <div style={{ marginTop: 14 }}>
                  <Link className="cv-button" href={activeAnalysisId ? `/reports/${encodeURIComponent(activeAnalysisId)}?panel=decisions` : "/reports"}>
                    Open decisions
                  </Link>
                </div>
              </section>
            </div>
        </div>
      ) : null}
          {offersDialogPart ? (
            <div
              className="cv-bento-overlay cv-cost-drawer-overlay cv-procurement-drawer-overlay"
              role="presentation"
              onMouseDown={(event) => {
                if (event.target === event.currentTarget) setOffersDialogPart(null);
              }}
            >
              <aside
                id="procurement-offers-drawer"
                className="cv-bento-drawer cv-cost-drawer cv-procurement-drawer"
                role="dialog"
                aria-modal="true"
                aria-labelledby="procurement-drawer-title"
                onMouseDown={(event) => event.stopPropagation()}
              >
                <header className="cv-bento-drawer-head">
                  <div>
                    <span className="cv-eyebrow">Purchasing evidence</span>
                    <h2 id="procurement-drawer-title">{display(selectedPart?.mpn || offersDialogPart.mpn, "Part offers")}</h2>
                    <p>{display(selectedPart?.manufacturer || offersDialogPart.manufacturer, "Manufacturer not recorded")} · requested order quantity {comparisonQuantity || "—"}</p>
                  </div>
                  <button type="button" className="cv-bento-close" onClick={() => setOffersDialogPart(null)} aria-label="Close procurement offers drawer">×</button>
                </header>
                <div className="cv-bento-drawer-body cv-cost-drawer-body">
                  <section className="cv-cost-drawer-section">
                    <div className="cv-cost-drawer-section-heading">
                      <div>
                        <h3>Quote comparison</h3>
                        <p>Compare DigiKey, Mouser, Newark, and recorded buyer quotes at the requested order quantity.</p>
                      </div>
                      <span className="cv-cost-pill blue">{comparisonRows.length} offer{comparisonRows.length === 1 ? "" : "s"}</span>
                    </div>
                    <label className="cv-procurement-drawer-quantity">
                      <span>Order quantity for this line</span>
                      <input type="number" min="1" step="1" value={comparisonQuantity} onChange={(event) => setComparisonQuantity(event.target.value)} />
                    </label>
                    {selectedPart && preferredSupplierByPart[partKey(selectedPart)] ? (
                      <p className="cv-cost-drawer-note" role="status">
                        {preferredSupplierByPart[partKey(selectedPart)]} is selected for this line in the buy plan.
                      </p>
                    ) : null}
                    {comparisonRows.length ? (
                      <div className="cv-cost-table-wrap cv-procurement-offer-table-wrap">
                        <table className="cv-cost-table cv-procurement-offer-table">
                          <thead><tr><th>Supplier</th><th>Part match</th><th>Unit price</th><th>Extended price</th><th>Stock</th><th>Lead time</th><th>Terms / source</th><th>Action</th></tr></thead>
                          <tbody>
                            {comparisonRows.map((row) => {
                              const quantity = Number(comparisonQuantity);
                              const validQuantity = Number.isSafeInteger(quantity) && quantity > 0;
                              const today = new Date().toISOString().slice(0, 10);
                              const tier = validQuantity ? [...row.priceBreaks].filter((item) => item.quantity <= quantity).sort((a, b) => b.quantity - a.quantity)[0] : null;
                              const price = tier?.unit_price ?? (row.priceBreaks.length ? null : row.unitPrice);
                              const purchaseQuantity = validQuantity ? procurementPurchaseQuantity(quantity, row.minimumOrderQuantity, row.packQuantity) : quantity;
                              const expired = Boolean(row.validUntil && row.validUntil < today);
                              const evidenceState = comparisonEvidenceState(row, quantity, price);
                              const selectable = validQuantity && !expired && evidenceState === "executable";
                              return (
                                <tr key={row.id}>
                                  <td><strong>{cleanUserText(row.supplier)}</strong><small>{cleanUserText(row.kind)}</small></td>
                                  <td><span className={"cv-cost-pill " + (row.exactPart ? "green" : "amber")}>{row.identityStatus}</span><small>{row.offeredMpn || "MPN not reported"}{row.offeredManufacturer ? " · " + row.offeredManufacturer : ""}</small></td>
                                  <td><strong>{price === null ? "No tier for qty" : formatProcurementMoney(price, row.currency, 4) + " / ea"}</strong><small>{tier ? "From " + tier.quantity.toLocaleString() + "+ units" : row.unitPrice !== null ? "Price tier not recorded" : "Price not reported"}</small></td>
                                  <td><strong>{price === null ? "—" : formatProcurementMoney(price * purchaseQuantity, row.currency)}</strong><small>{purchaseQuantity.toLocaleString()} pcs incl. MOQ / pack</small></td>
                                  <td>{row.stock === null ? "Not reported" : row.stock.toLocaleString()}<small><span className={"cv-cost-pill " + (evidenceState === "executable" ? "green" : "amber")}>{evidenceState === "executable" ? "Executable offer" : evidenceState === "unavailable" ? "Unavailable · zero stock" : "Quote only / stock unverified or insufficient"}</span></small></td>
                                  <td>{row.leadTimeWeeks === null ? "Not reported" : formatLeadWeeks(row.leadTimeWeeks)}<small>{row.sourceTime ? "Retrieved: " + row.sourceTime : "Date not reported"}</small></td>
                                  <td><small>{row.minimumOrderQuantity === null ? "MOQ not reported" : "MOQ " + row.minimumOrderQuantity.toLocaleString()}{row.packQuantity === null ? "" : " · pack " + row.packQuantity.toLocaleString()}</small>{row.sourceUrl.startsWith("https://") || row.sourceUrl.startsWith("http://") ? <a href={row.sourceUrl} target="_blank" rel="noreferrer">Supplier listing</a> : <small>Source link not recorded</small>}</td>
                                  <td><button type="button" className="cv-button small secondary" disabled={!selectable} onClick={() => selectPreferredVendor(row.supplier)}>{preferredSupplierByPart[partKey(selectedPart || offersDialogPart)]?.toLowerCase() === row.supplier.toLowerCase() ? "Preferred ✓" : "Select Preferred Vendor"}</button></td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      <div className="cv-cost-drawer-empty">No exact supplier offers are saved for this part yet. Record a supplier, broker, or warehouse quote below to add a comparison row.</div>
                    )}
                    {comparisonSummaries.length ? <div className="cv-cost-drawer-note">
                      {comparisonSummaries.map(summary => <div key={summary.currency}>
                        <strong>Best executable offer: </strong>{summary.executable
                          ? `${formatProcurementMoney(summary.executable.price, summary.currency, 4)} / ea · ${summary.executable.row.supplier}`
                          : "None with verified sufficient stock"}
                        {summary.quoteOnly ? <div>Quote only / unavailable: {formatProcurementMoney(summary.quoteOnly.price, summary.currency, 4)} / ea · {summary.quoteOnly.row.supplier}</div> : null}
                      </div>)}
                      Prices exclude freight, taxes, and qualification cost.
                    </div> : <p className="cv-cost-drawer-note">Saved prices are point-in-time evidence. Confirm current price, stock, MOQ, pack size, and lead time before release.</p>}
                  </section>

                  <details className="cv-cost-drawer-section cv-procurement-quote-accordion">
                    <summary>Record a Custom / Broker Quote</summary>
                    <p>Save a quote against {display(selectedPart?.mpn, "this part")} on the selected BOM revision. Buyer-entered terms are labeled separately from verified distributor evidence.</p>
                    <form className="cv-procurement-custom-quote" onSubmit={saveQuote}>
                      <label><span>Supplier name *</span><input required maxLength={120} value={quoteForm.supplier} onChange={(event) => setQuoteForm({ ...quoteForm, supplier: event.target.value })} placeholder="Supplier or broker" /></label>
                      <label><span>Unit price *</span><input required type="number" min="0.000001" step="any" value={quoteForm.price_breaks[0]?.unit_price || ""} onChange={(event) => setQuoteForm((current) => ({ ...current, price_breaks: current.price_breaks.map((row, index) => index === 0 ? { ...row, quantity: row.quantity || comparisonQuantity || "1", unit_price: event.target.value } : row) }))} /></label>
                      <label><span>Currency</span><input maxLength={3} value={quoteForm.currency} onChange={(event) => setQuoteForm({ ...quoteForm, currency: event.target.value.toUpperCase() })} /></label>
                      <label><span>MOQ</span><input type="number" min="1" step="1" value={quoteForm.minimum_order_quantity} onChange={(event) => setQuoteForm({ ...quoteForm, minimum_order_quantity: event.target.value })} /></label>
                      <label><span>Lead time (weeks)</span><input type="number" min="0" step="any" value={quoteForm.lead_time_weeks} onChange={(event) => setQuoteForm({ ...quoteForm, lead_time_weeks: event.target.value })} /></label>
                      <label><span>Quote Ref #</span><input maxLength={160} value={quoteForm.quote_reference} onChange={(event) => setQuoteForm({ ...quoteForm, quote_reference: event.target.value })} /></label>
                      <label><span>Available stock</span><input type="number" min="0" step="1" value={quoteForm.stock} onChange={(event) => setQuoteForm({ ...quoteForm, stock: event.target.value })} /></label>
                      <label className="cv-procurement-quote-wide"><span>Quote / supplier URL</span><input type="url" maxLength={2048} placeholder="https://…" value={quoteForm.source_url} onChange={(event) => setQuoteForm({ ...quoteForm, source_url: event.target.value })} /></label>
                      <label className="cv-procurement-quote-wide"><span>Notes</span><textarea rows={2} maxLength={3000} value={quoteForm.notes} onChange={(event) => setQuoteForm({ ...quoteForm, notes: event.target.value })} /></label>
                      {quoteError ? <div className="cv-error cv-procurement-quote-wide" role="alert">{quoteError}</div> : null}
                      {quoteSaved ? <div className="cv-success cv-procurement-quote-wide" role="status">{quoteSaved}</div> : null}
                      <div className="cv-procurement-quote-wide cv-procurement-quote-actions">
                        <button type="submit" className="cv-button primary" disabled={quoteSaving || !activeAnalysisId}>{quoteSaving ? "Saving quote…" : "Save quote to this BOM revision"}</button>
                        {activeAnalysisId && String(offersDialogPart.mpn || "").trim() ? <Link className="cv-button small secondary" href={supplierRefreshHref(activeAnalysisId, String(offersDialogPart.mpn).trim())}>Refresh in Monitoring</Link> : null}
                      </div>
                    </form>
                  </details>
                  <p className="cv-cost-drawer-note">Selecting a preferred vendor updates this buy plan. Cadivor does not submit orders or issue a binding RFQ.</p>
                </div>
              </aside>
            </div>
          ) : null}
      </div>
    </Shell>
  );
}

