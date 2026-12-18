"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import Link from "next/link";
import {
  ApiError,
  compareBomParts,
  recordDecision,
  type DecisionRecord,
} from "@/lib/api";

type Part = Record<string, unknown>;
type Candidate = { mpn: string; manufacturer: string; description: string; category: string };
type ComparisonItem = { candidate: Candidate; comparison: Record<string, unknown> };
type Props = {
  part: Part;
  analysisId: string;
  bomId?: string;
  initialCandidate?: { mpn: string; manufacturer: string } | null;
  accessToken: string;
  reviewer: string;
  onDecisionRecorded: (record: DecisionRecord) => void;
  onOpenRevision?: (decisionId?: string) => void;
  onNextUnresolvedPart?: () => void;
  hasNextUnresolvedPart?: boolean;
  onClose?: () => void;
};
type MatrixRow = { label: string; values: string[]; tones?: string[] };

function obj(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}
function arr(value: unknown): unknown[] { return Array.isArray(value) ? value : []; }
function text(value: unknown, fallback = "Not reported"): string {
  const result = String(value ?? "").trim();
  return result || fallback;
}
function mpnOf(value: Part): string {
  return text(value.MPN || value.mpn || value["Manufacturer Part Number"], "");
}
function manufacturerOf(value: Part): string {
  return text(value.Manufacturer || value.manufacturer || value["BOM Manufacturer"] || value.bom_manufacturer, "");
}
function categoryOf(value: Part): string {
  return text(value.family_id || value.component_family_id || value.category_id, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}
function isNonComponent(mpn: string, description: string, category: string): boolean {
  const identity = `${mpn} ${description} ${category}`;
  const evaluationMarker = /(?:^|[-_./\s])(?:EVKIT|EV(?:M|B|K)?|EVAL(?:UATION)?|KIT)(?=$|[-_./\s]|\d)/i;
  return evaluationMarker.test(mpn)
    || /evaluation(?:[-\s]+)(board|kit|module)|development(?:[-\s]+)(board|kit|platform)|demo board|\bassembly\b|\bmodule\b/i.test(identity);
}
function currency(value: unknown): string {
  const code = text(value, "USD").toUpperCase();
  return /^[A-Z]{3}$/.test(code) ? code : "USD";
}
function numberOrNull(value: unknown): number | null {
  if (value === null || value === undefined || String(value).trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}
function safeLink(value: unknown): string {
  const url = String(value || "").trim();
  return /^https:\/\//i.test(url) ? url : "";
}
function pairPart(pair: ComparisonItem, side: "a" | "b"): Part {
  return obj(obj(pair.comparison.part_cards)[side]);
}
function hasSignedComparisonScope(
  comparison: Record<string, unknown>,
  analysisId: string,
  partA: string,
  partB: string,
): boolean {
  return Boolean(String(comparison.snapshot_token || "").trim())
    && text(comparison.analysis_id, "") === analysisId
    && text(comparison.part_a, "").toLowerCase() === partA.toLowerCase()
    && text(comparison.part_b, "").toLowerCase() === partB.toLowerCase();
}
function supplierSide(pair: ComparisonItem, side: "part_a" | "part_b"): Part {
  return obj(obj(pair.comparison.supplier_evidence)[side]);
}
function evidenceConfirmed(evidence: Part): boolean {
  return evidence.supplier_data_verified === true || evidence.identity_status === "verified";
}
function worstLead(evidence: Part): number | null {
  const values = arr(evidence.lead_time_evidence).map((row) => numberOrNull(obj(row).weeks)).filter((n): n is number => n !== null);
  if (values.length) return Math.max(...values);
  return numberOrNull(evidence.lead_time_weeks);
}
function stockValue(evidence: Part): string {
  if (!evidenceConfirmed(evidence)) return "Unverified";
  const stock = numberOrNull(evidence.total_market_stock ?? evidence.stock_total);
  return stock === null ? "Not reported" : new Intl.NumberFormat().format(stock);
}
function offerAtQuantity(evidence: Part, quantity: number): Part | null {
  if (!evidenceConfirmed(evidence)) return null;
  const offers = arr(evidence.supplier_offers).map(obj)
    .filter((offer) => numberOrNull(offer.unit_price) !== null);
  const eligible = offers.filter((offer) => {
    const breakQty = numberOrNull(offer.price_break_quantity);
    return breakQty === null || breakQty <= quantity;
  });
  const pool = eligible.length ? eligible : offers;
  return pool.sort((a, b) => (numberOrNull(a.unit_price) ?? Infinity) - (numberOrNull(b.unit_price) ?? Infinity))[0] || null;
}
function priceLabel(evidence: Part, quantity: number): string {
  const offer = offerAtQuantity(evidence, quantity);
  if (offer) return `${currency(offer.currency)} ${Number(offer.unit_price).toFixed(4)} @ ${text(offer.distributor, "supplier")}`;
  if (!evidenceConfirmed(evidence)) return "Unverified";
  const price = numberOrNull(evidence.unit_price);
  return price === null || price <= 0 ? "Not reported" : `${currency(evidence.unit_price_currency || evidence.currency)} ${price.toFixed(4)}`;
}
function priceDeltaLabel(baseline: Part, candidate: Part, quantity: number): string {
  const baseOffer = offerAtQuantity(baseline, quantity);
  const candidateOffer = offerAtQuantity(candidate, quantity);
  if (!baseOffer || !candidateOffer) return priceLabel(candidate, quantity);
  const basePrice = numberOrNull(baseOffer.unit_price);
  const candidatePrice = numberOrNull(candidateOffer.unit_price);
  const baseCurrency = currency(baseOffer.currency);
  const candidateCurrency = currency(candidateOffer.currency);
  if (basePrice === null || candidatePrice === null || baseCurrency !== candidateCurrency) {
    return `${priceLabel(candidate, quantity)} · currency or baseline price unavailable for delta`;
  }
  const unitDelta = candidatePrice - basePrice;
  const bomDelta = unitDelta * quantity;
  const percent = basePrice > 0 ? unitDelta / basePrice * 100 : null;
  const sign = unitDelta < 0 ? "−" : "+";
  return `${priceLabel(candidate, quantity)} · Δ ${sign}${baseCurrency} ${Math.abs(unitDelta).toFixed(4)}/ea${percent === null ? "" : ` (${sign}${Math.abs(percent).toFixed(1)}%)`} · BOM Δ ${sign}${baseCurrency} ${Math.abs(bomDelta).toFixed(2)}`;
}
function stockDeltaLabel(baseline: Part, candidate: Part): string {
  if (!evidenceConfirmed(candidate)) return "Unverified";
  const before = numberOrNull(baseline.total_market_stock ?? baseline.stock_total);
  const after = numberOrNull(candidate.total_market_stock ?? candidate.stock_total);
  if (after === null) return "Not reported";
  if (before === null) return stockValue(candidate);
  const delta = after - before;
  return `${new Intl.NumberFormat().format(after)} (Δ ${delta < 0 ? "−" : "+"}${new Intl.NumberFormat().format(Math.abs(delta))})`;
}
function leadDeltaLabel(baseline: Part, candidate: Part): string {
  const before = worstLead(baseline);
  const after = worstLead(candidate);
  if (after === null) return "Not reported";
  if (before === null) return `${after} weeks`;
  const delta = after - before;
  return `${after} weeks (Δ ${delta < 0 ? "−" : "+"}${Math.abs(delta)} wks)`;
}
function packageTone(baseline: string, candidate: string): string {
  if (baseline === "Not reported" || candidate === "Not reported") return "unknown";
  return baseline.trim().toLowerCase() === candidate.trim().toLowerCase() ? "match" : "delta";
}

function complianceValue(evidence: Part, kind: "rohs" | "reach"): string {
  const compliance = obj(evidence.compliance_evidence);
  const matched = Object.entries(compliance).find(([key]) => key.toLowerCase() === kind);
  const proof = obj(matched?.[1]);
  return text(proof.reported_value || evidence[`${kind}_status`], "Not reported");
}
function dynamicValue(pair: ComparisonItem, attribute: string, side: "Part A" | "Part B"): string {
  const row = arr(pair.comparison.rows).map(obj).find((item) => text(item.Attribute, "").toLowerCase() === attribute.toLowerCase());
  return row ? text(row[side], "Not reported") : "Not reported";
}
function statusTone(value: string): string {
  const lower = value.toLowerCase();
  if (/match|compatible|equal|same|exact/.test(lower)) return "match";
  if (/different|mismatch|conflict|material difference|incompatible/.test(lower)) return "delta";
  return "unknown";
}
function generatedRationale(pair: ComparisonItem, quantity: number, originalMpn: string): string {
  const comparison = pair.comparison;
  const evidence = supplierSide(pair, "part_b");
  const lifecycle = text(evidence.lifecycle_status || pairPart(pair, "b").lifecycle, "unknown lifecycle");
  const stock = stockValue(evidence);
  const lead = worstLead(evidence);
  const price = priceDeltaLabel(supplierSide(pair, "part_a"), evidence, quantity);
  const rohs = complianceValue(evidence, "rohs");
  const reach = complianceValue(evidence, "reach");
  const finding = text(comparison.finding, "needs engineering review");
  return `Compared ${pair.candidate.mpn} with original ${originalMpn} using ${text(comparison.family_display_name || comparison.family, "category-specific")} parameters. Current evidence reports ${finding}, lifecycle ${lifecycle}, RoHS ${rohs}, REACH ${reach}, authorized stock ${stock}, worst-case lead time ${lead === null ? "not reported" : `${lead} weeks`}, and ${price}; confirm datasheet, footprint, and system compatibility before release.`;
}

const VERIFY_CHECKS = [
  ["manufacturer_datasheet_reviewed", "Reviewed the exact manufacturer datasheet and its ratings"],
  ["electrical_limits_verified", "Verified electrical, thermal, and parametric ratings"],
  ["package_pinout_verified", "Verified PCB footprint, pinout, and mechanical fit"],
  ["system_firmware_assembly_verified", "Verified system, firmware, and assembly compatibility where applicable"],
] as const;

export function ComponentQualificationWorkflow({
  part, analysisId, bomId, initialCandidate, accessToken, reviewer, onDecisionRecorded, onOpenRevision, onNextUnresolvedPart, hasNextUnresolvedPart, onClose,
}: Props) {
  const originalMpn = mpnOf(part);
  const originalManufacturer = manufacturerOf(part);
  const quantity = Math.max(1, numberOrNull(part["Effective Quantity"] || part.effective_quantity || part.Quantity || part.quantity) || 1);
  const availableCandidates = useMemo(() => {
    const seen = new Set<string>([originalMpn.toLowerCase()]);
    return arr(part["Alternate Candidates"] || part.alternate_candidates).map((raw) => {
      const item = obj(raw);
      return {
        mpn: mpnOf(item),
        manufacturer: manufacturerOf(item),
        description: text(item.Description || item.description, ""),
        category: categoryOf(item),
      };
    }).filter((candidate) => {
      const key = candidate.mpn.toLowerCase();
      if (!candidate.mpn || seen.has(key) || isNonComponent(candidate.mpn, candidate.description, candidate.category)) return false;
      const originalCategory = categoryOf(part);
      if (originalCategory && candidate.category && originalCategory !== candidate.category) return false;
      seen.add(key);
      return true;
    });
  }, [originalMpn, part]);

  const [selectedMpns, setSelectedMpns] = useState<string[]>([]);
  const [customMpn, setCustomMpn] = useState("");
  const [customManufacturer, setCustomManufacturer] = useState("");
  const [selectedCandidates, setSelectedCandidates] = useState<Candidate[]>([]);
  const [comparisons, setComparisons] = useState<ComparisonItem[]>([]);
  const [excluded, setExcluded] = useState<Array<{ mpn: string; reason: string }>>([]);
  const [synthesisNotice, setSynthesisNotice] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [selectedForApproval, setSelectedForApproval] = useState("");
  const [checks, setChecks] = useState<string[]>([]);
  const [approveBackups, setApproveBackups] = useState(false);
  const [evidence, setEvidence] = useState("");
  const [residualRisk, setResidualRisk] = useState("unknown");
  const [rationale, setRationale] = useState("");
  const [savedDecision, setSavedDecision] = useState<DecisionRecord | null>(null);
  
  useEffect(() => {
    setSelectedMpns([]);
    setSelectedCandidates([]);
    setComparisons([]);
    setApproveBackups(false);
    setExcluded([]);
    setSynthesisNotice("");
    setSelectedForApproval("");
    setChecks([]);
    setEvidence("");
    setRationale("");
    setSavedDecision(null);
    setError("");
  }, [analysisId, originalMpn]);

  const incomingMpn = String(initialCandidate?.mpn || "").trim();
  const incomingMaker = String(initialCandidate?.manufacturer || "").trim();
  useEffect(() => {
    if (!incomingMpn || incomingMpn.toLowerCase() === originalMpn.toLowerCase()
        || isNonComponent(incomingMpn, "", "")) return;
    const existing = availableCandidates.find(c => c.mpn.toLowerCase() === incomingMpn.toLowerCase());
    if (!existing) setSelectedCandidates([{ mpn: incomingMpn, manufacturer: incomingMaker, description: "", category: "" }]);
    setSelectedMpns([existing?.mpn || incomingMpn]);
  }, [analysisId, originalMpn, incomingMpn, incomingMaker, availableCandidates]);

  const replacementSearchQuery = new URLSearchParams({
    mpn: originalMpn, manufacturer: originalManufacturer, bomId: bomId || analysisId,
    analysis_id: analysisId, autoSearch: "true",
  });
  const replacementSearchHref = `/find-replacement?${replacementSearchQuery.toString()}`;

  const candidateByMpn = useMemo(() => {
    const map = new Map<string, Candidate>();
    for (const candidate of availableCandidates) map.set(candidate.mpn.toLowerCase(), candidate);
    return map;
  }, [availableCandidates]);

  function toggleCandidate(candidate: Candidate, checked: boolean) {
    setError("");
    setComparisons([]);
    setApproveBackups(false);
    setSelectedForApproval("");
    if (checked && !selectedMpns.some((mpn) => mpn.toLowerCase() === candidate.mpn.toLowerCase())) {
      if (selectedMpns.length >= 3) {
        setError("Select no more than three candidates at a time.");
        return;
      }
      setSelectedMpns((current) => [...current, candidate.mpn]);
    } else if (!checked) {
      setSelectedMpns((current) => current.filter((mpn) => mpn.toLowerCase() !== candidate.mpn.toLowerCase()));
    }
  }

  function addCustomCandidate() {
    const candidate: Candidate = {
      mpn: customMpn.trim(),
      manufacturer: customManufacturer.trim(),
      description: "",
      category: "",
    };
    if (!candidate.mpn) return;
    if (isNonComponent(candidate.mpn, "", "")) {
      setError("Evaluation kits, boards, assemblies, and module candidates are excluded from component qualification.");
      return;
    }
    if (candidate.mpn.toLowerCase() === originalMpn.toLowerCase() || [...candidateByMpn.values(), ...selectedCandidates].some((item) => item.mpn.toLowerCase() === candidate.mpn.toLowerCase())) {
      setError("That MPN is already in this comparison.");
      return;
    }
    if (selectedMpns.length >= 3) {
      setError("Remove a candidate before adding another; up to three can be compared.");
      return;
    }
    setSelectedCandidates((current) => [...current, candidate]);
    setSelectedMpns((current) => [...current, candidate.mpn]);
    setCustomMpn("");
    setCustomManufacturer("");
    setComparisons([]);
    setApproveBackups(false);
    setError("");
  }

  const selection = useMemo(() => selectedMpns.map((mpn) =>
    [...availableCandidates, ...selectedCandidates].find((item) => item.mpn.toLowerCase() === mpn.toLowerCase())
  ).filter((item): item is Candidate => Boolean(item)), [availableCandidates, selectedCandidates, selectedMpns]);

  async function compareSelected() {
    if (!selection.length || !accessToken) return;
    setLoading(true);
    setError("");
    setComparisons([]);
    setApproveBackups(false);
    setSelectedForApproval("");
    setSynthesisNotice("");
    setChecks([]);
    setEvidence("");
    setRationale("");
    try {
      const result = await compareBomParts(accessToken, {
        analysis_id: analysisId,
        part_a: originalMpn,
        manufacturer_a: originalManufacturer,
        candidates: selection.map(({ mpn, manufacturer, description, category }) => ({ mpn, manufacturer, description, category })),
      });
      const returned = arr(result.candidates).map((raw) => {
        const row = obj(raw);
        return { candidate: obj(row.candidate) as Candidate, comparison: obj(row.comparison) };
      });
      const expectedScope = String(analysisId || "").trim();
      const invalidScope = returned.find(({ candidate, comparison }) =>
        !hasSignedComparisonScope(comparison, expectedScope, originalMpn, candidate.mpn),
      );
      if (invalidScope) {
        setError(
          `Cadivor could not verify the signed comparison for ${invalidScope.candidate.mpn} against this BOM revision. The result is not ready for engineering sign-off; compare again or contact support if it repeats.`,
        );
        setExcluded([]);
        setComparisons([]);
    setApproveBackups(false);
        return;
      }
      const dropped = arr(result.excluded_candidates).map((raw) => ({
        mpn: text(obj(raw).mpn, ""),
        reason: text(obj(raw).reason, "Filtered by component category or form factor."),
      })).filter((item) => item.mpn);
      setComparisons(returned);
      setApproveBackups(false);
      setExcluded(dropped);
      setSynthesisNotice(text(result.synthesis_notice, ""));
      // Keep sign-off hidden until the engineer explicitly selects a candidate for approval.
      if (!returned.length) setError("No candidates passed the component and category checks. Add a verified component MPN and compare again.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Candidate comparison failed. Try again.");
    } finally {
      setLoading(false);
    }
  }

  const matrixRows = useMemo(() => {
    if (!comparisons.length) return [] as MatrixRow[];
    const first = comparisons[0];
    const baselineCard = pairPart(first, "a");
    const baselineEvidence = supplierSide(first, "part_a");
    const staticRows: MatrixRow[] = [
      { label: "Lifecycle status", values: [text(baselineEvidence.lifecycle_status || baselineCard.lifecycle, "Unknown"), ...comparisons.map((pair) => text(supplierSide(pair, "part_b").lifecycle_status || pairPart(pair, "b").lifecycle, "Unknown"))] },
      { label: "Compatibility verdict", values: ["Baseline", ...comparisons.map((pair) => text(pair.comparison.finding, "Needs verification"))], tones: ["", ...comparisons.map((pair) => statusTone(text(pair.comparison.finding, "")))] },
      { label: "Package / footprint", values: [text(baselineEvidence.package || baselineCard.package), ...comparisons.map((pair) => text(supplierSide(pair, "part_b").package || pairPart(pair, "b").package))], tones: ["", ...comparisons.map((pair) => packageTone(text(baselineEvidence.package || baselineCard.package), text(supplierSide(pair, "part_b").package || pairPart(pair, "b").package)))] },
    ];
    const attributes = Array.from(new Set(comparisons.flatMap((pair) => arr(pair.comparison.rows).map((row) => text(obj(row).Attribute, "")).filter(Boolean))));
    const categoryRows = attributes.map((attribute) => ({
      label: attribute,
      values: [dynamicValue(first, attribute, "Part A"), ...comparisons.map((pair) => dynamicValue(pair, attribute, "Part B"))],
      tones: ["", ...comparisons.map((pair) => {
        const row = arr(pair.comparison.rows).map(obj).find((item) => text(item.Attribute, "").toLowerCase() === attribute.toLowerCase());
        return statusTone(text(row?.Assessment, ""));
      })],
    }));
    const complianceRows: MatrixRow[] = [
      { label: "RoHS", values: [complianceValue(baselineEvidence, "rohs"), ...comparisons.map((pair) => complianceValue(supplierSide(pair, "part_b"), "rohs"))] },
      { label: "REACH", values: [complianceValue(baselineEvidence, "reach"), ...comparisons.map((pair) => complianceValue(supplierSide(pair, "part_b"), "reach"))] },
      { label: "Authorized stock (total)", values: [stockValue(baselineEvidence), ...comparisons.map((pair) => stockDeltaLabel(baselineEvidence, supplierSide(pair, "part_b")))] },
      { label: "Worst-case lead time", values: [worstLead(baselineEvidence) === null ? "Not reported" : `${worstLead(baselineEvidence)} weeks`, ...comparisons.map((pair) => leadDeltaLabel(baselineEvidence, supplierSide(pair, "part_b")))] },
      { label: `Unit price & BOM delta (qty ${quantity})`, values: [priceLabel(baselineEvidence, quantity), ...comparisons.map((pair) => priceDeltaLabel(baselineEvidence, supplierSide(pair, "part_b"), quantity))] },
      { label: "Datasheet and supplier", values: [
        [safeLink(baselineEvidence.datasheet_url || baselineCard.datasheet_url), safeLink(baselineEvidence.product_detail_url || baselineCard.supplier_url)].filter(Boolean).join(" · ") || "No verified source links",
        ...comparisons.map((pair) => [safeLink(supplierSide(pair, "part_b").datasheet_url || pairPart(pair, "b").datasheet_url), safeLink(supplierSide(pair, "part_b").product_detail_url || pairPart(pair, "b").supplier_url)].filter(Boolean).join(" · ") || "No verified source links"),
      ] },
    ];
    return [...staticRows, ...categoryRows, ...complianceRows];
  }, [comparisons, quantity]);

  const selectedPair = comparisons.find((pair) => pair.candidate.mpn.toLowerCase() === selectedForApproval.toLowerCase());

  async function saveDecision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedPair) return;
    if (!savedDecision) {
      const requiredChecks = VERIFY_CHECKS.map(([key]) => key);
      if (!requiredChecks.every((key) => checks.includes(key))) {
        setError("Complete all four engineering verification checks before saving.");
        return;
      }
      if (!evidence.trim()) {
        setError("Add a verification evidence reference, test note, datasheet section, or ECO link.");
        return;
      }
    }

    setSaving(true);
    setError("");
    let decisionRecord = savedDecision;
    try {
      if (!decisionRecord) {
        const invalidScope = comparisons.find(({ candidate, comparison }) =>
          !hasSignedComparisonScope(comparison, analysisId.trim(), originalMpn, candidate.mpn),
        );
        if (invalidScope) {
          setSelectedForApproval("");
          setChecks([]);
          setEvidence("");
          setRationale("");
          throw new Error(
            `The signed comparison for ${invalidScope.candidate.mpn} no longer matches this BOM revision. Compare the candidates again before signing off.`,
          );
        }
        const chosen = selectedPair.comparison;
        const orderedPairs = [chosen, ...comparisons.filter((pair) => pair.candidate.mpn.toLowerCase() !== selectedForApproval.toLowerCase()).map((pair) => pair.comparison)];
        const comparisonSnapshot = orderedPairs.length === 1
          ? chosen
          : { ok: true, part_a: originalMpn, part_b: selectedForApproval, analysis_id: analysisId, candidate_snapshots: orderedPairs };
        const result = await recordDecision(accessToken, {
          analysis_id: analysisId,
          part_a: originalMpn,
          part_b: selectedForApproval,
          manufacturer_a: originalManufacturer,
          manufacturer_b: selectedPair.candidate.manufacturer,
          decision: "approve_alternate",
          reviewer: reviewer || "Workspace reviewer",
          rationale: rationale.trim(),
          validation_checks: checks,
          verification_evidence: evidence.trim(),
          qualification_workflow: "component-qualification-v1",
          residual_risk: residualRisk,
          decision_candidate_scope: approveBackups && comparisons.length > 1 ? "all_selected" : "primary",
          comparison_snapshot: comparisonSnapshot,
        });
        decisionRecord = result.record;
        setSavedDecision(decisionRecord);
        onDecisionRecorded(decisionRecord);
      }
    } catch (err) {
      if (
        !decisionRecord
        && err instanceof ApiError
        && err.status === 409
        && err.payload.code === "comparison_refresh_required"
        && comparisons.length > 1
        && accessToken
      ) {
        try {
          const refreshed = await compareBomParts(accessToken, {
            analysis_id: analysisId,
            part_a: originalMpn,
            manufacturer_a: originalManufacturer,
            candidates: comparisons.map(({ candidate }) => ({
              mpn: candidate.mpn,
              manufacturer: candidate.manufacturer,
              description: candidate.description,
              category: candidate.category,
            })),
          });
          const freshComparisons = arr(refreshed.candidates).map((raw) => {
            const row = obj(raw);
            return { candidate: obj(row.candidate) as Candidate, comparison: obj(row.comparison) };
          });
          const allFreshAndScoped = freshComparisons.length === comparisons.length
            && freshComparisons.every(({ candidate, comparison }) =>
              hasSignedComparisonScope(comparison, analysisId.trim(), originalMpn, candidate.mpn),
            );
          if (!allFreshAndScoped) {
            setComparisons([]);
    setApproveBackups(false);
            setSelectedForApproval("");
            setChecks([]);
            setEvidence("");
            setRationale("");
            setError(
              "The comparison could not be signed for this BOM revision, so no decision was saved. Please retry the comparison; if this repeats, contact support.",
            );
            return;
          }
          setComparisons(freshComparisons);
          setApproveBackups(false);
          setSelectedForApproval("");
          setChecks([]);
          setEvidence("");
          setRationale("");
          setSynthesisNotice(
            "The first comparison snapshot did not match this BOM revision. Cadivor refreshed every candidate; review the refreshed matrix, then select and sign off again. No decision was saved.",
          );
          setError("");
          return;
        } catch (refreshError) {
          setError(
            refreshError instanceof Error
              ? `The decision was not saved. Cadivor could not refresh every candidate comparison: ${refreshError.message}`
              : "The decision was not saved. Cadivor could not refresh every candidate comparison.",
          );
          return;
        }
      }
      const detail = err instanceof Error ? err.message : "The BOM revision could not be created.";
      setError(decisionRecord
        ? `The EDR is saved, but the updated BOM was not created: ${detail}`
        : detail);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="cv-qualification" aria-label="Engineering alternate qualification">
      <div className="cv-qualification-step-head">
        <span className="cv-qualification-step-number">1</span>
        <div><h3>Select candidate alternates</h3><p>Choose one to three components in the same detected category. Kits, boards, assemblies, and modules are filtered.</p></div>
      </div>
      <div className="cv-qualification-candidates">
        {availableCandidates.length ? availableCandidates.map((candidate) => (
          <label className={`cv-qualification-candidate ${selectedMpns.some((mpn) => mpn.toLowerCase() === candidate.mpn.toLowerCase()) ? "selected" : ""}`} key={candidate.mpn}>
            <input type="checkbox" checked={selectedMpns.some((mpn) => mpn.toLowerCase() === candidate.mpn.toLowerCase())} disabled={Boolean(savedDecision) || saving} onChange={(event) => toggleCandidate(candidate, event.target.checked)} />
            <span><strong>{candidate.mpn}</strong><small>{candidate.manufacturer || "Manufacturer unconfirmed"}{candidate.description ? ` · ${candidate.description}` : ""}</small></span>
          </label>
        )) : <div className="cv-qualification-empty">
          <p>No prelisted alternate passed the component filter. Search for candidates or add a custom MPN below.</p>
          <Link className="cv-button cv-qualification-primary" href={replacementSearchHref}>Search in Find a Replacement ({originalMpn}) →</Link>
        </div>}
      </div>
      {availableCandidates.length ? <Link className="cv-link-button" href={replacementSearchHref}>Search more replacements →</Link> : null}
      <div className="cv-qualification-custom">
        <label><span>Custom MPN</span><input value={customMpn} onChange={(event) => setCustomMpn(event.target.value)} disabled={Boolean(savedDecision) || saving} placeholder="Enter an AVL or engineer-sourced MPN" maxLength={160} /></label>
        <label><span>Manufacturer (optional)</span><input value={customManufacturer} onChange={(event) => setCustomManufacturer(event.target.value)} disabled={Boolean(savedDecision) || saving} placeholder="Manufacturer" maxLength={120} /></label>
        <button type="button" className="cv-button cv-qualification-secondary" onClick={addCustomCandidate} disabled={Boolean(savedDecision) || saving}>+ Add Custom MPN to Compare</button>
      </div>
      {selectedCandidates.length ? <div className="cv-qualification-custom-added">
        <strong>Custom candidates</strong>
        {selectedCandidates.map((candidate) => <label className="cv-qualification-candidate" key={candidate.mpn}>
          <input type="checkbox" checked={selectedMpns.some((mpn) => mpn.toLowerCase() === candidate.mpn.toLowerCase())} disabled={Boolean(savedDecision) || saving} onChange={(event) => toggleCandidate(candidate, event.target.checked)} />
          <span><strong>{candidate.mpn}</strong><small>{candidate.manufacturer || "Manufacturer unconfirmed"} · engineer-sourced MPN</small></span>
        </label>)}
      </div> : null}
      <div className="cv-qualification-actions">
        <span>{selectedMpns.length} / 3 selected</span>
        <button type="button" className="cv-button cv-qualification-primary" onClick={compareSelected} disabled={loading || Boolean(savedDecision) || !selection.length}>
          {loading ? "Comparing live evidence…" : `Compare Selected Candidates (${selection.length || "1–3"}) vs. Original →`}
        </button>
      </div>
      {error ? <div className="cv-error" role="alert">{error}</div> : null}
      {loading ? <div className="cv-qualification-progress" role="status"><i /><span>Checking exact MPN identity, supplier evidence, package, lifecycle, and category-specific specifications for {selection.length} candidate{selection.length === 1 ? "" : "s"}…</span></div> : null}
      {excluded.length ? <div className="cv-qualification-excluded"><strong>Filtered from comparison</strong>{excluded.map((item) => <span key={item.mpn}>{item.mpn}: {item.reason}</span>)}</div> : null}

      {comparisons.length ? (
        <>
          <section className="cv-qualification-section">
            <div className="cv-qualification-step-head">
              <span className="cv-qualification-step-number">2</span>
              <div><h3>Side-by-side engineering comparison</h3><p>Original: {originalMpn} · {text(comparisons[0].comparison.family_display_name || comparisons[0].comparison.family, "General electronic component")} profile. Green cells indicate matching evidence; amber cells need review.</p></div>
            </div>
            {text(obj(comparisons[0].comparison).engineering_synthesis, "") ? <div className="cv-qualification-synthesis"><strong>Engineering synthesis · {text(comparisons[0].comparison.synthesis_source, "AI review")}</strong><p>{text(comparisons[0].comparison.engineering_synthesis, "")}</p></div> : null}
            {synthesisNotice ? <p className="cv-qualification-update-note" role="status">{synthesisNotice}</p> : null}
            <div className="cv-qualification-table-wrap">
              <table className="cv-qualification-table">
                <thead><tr><th>Attribute</th><th>Original · {originalMpn}</th>{comparisons.map((pair, index) => <th key={pair.candidate.mpn}>Candidate {index + 1} · {pair.candidate.mpn}</th>)}</tr></thead>
                <tbody>{matrixRows.map((row) => <tr key={row.label}><th scope="row">{row.label}</th>{row.values.map((value, index) => <td className={row.tones?.[index] ? `tone-${row.tones[index]}` : ""} key={index}>{row.label === "Datasheet and supplier" && value !== "No verified source links" ? value.split(" · ").map((url) => <a key={url} href={url} target="_blank" rel="noreferrer">{url.includes("datasheet") ? "Datasheet PDF" : "Supplier page"}</a>) : value}</td>)}</tr>)}</tbody>
              </table>
            </div>
            <div className="cv-qualification-approval-buttons">
              {comparisons.map((pair, index) => <button type="button" key={pair.candidate.mpn} className={`cv-button ${selectedForApproval.toLowerCase() === pair.candidate.mpn.toLowerCase() ? "cv-qualification-primary" : "cv-qualification-secondary"}`} onClick={() => { setSelectedForApproval(pair.candidate.mpn); setApproveBackups(false); setChecks([]); setRationale(generatedRationale(pair, quantity, originalMpn)); }} disabled={Boolean(savedDecision) || saving}>
                {selectedForApproval.toLowerCase() === pair.candidate.mpn.toLowerCase() ? "Selected for approval" : `Select This Part for Approval · Candidate ${index + 1}`}
              </button>)}
            </div>
          </section>
          {selectedPair ? (
            <form className="cv-qualification-signoff" onSubmit={saveDecision}>
              <div className="cv-qualification-step-head">
                <span className="cv-qualification-step-number">3</span>
                <div><h3>Engineering sign-off & evidence log</h3><p>Approval selected: {selectedForApproval}. The EDR stores the signed comparison snapshot and your verification.</p></div>
              </div>
              <div className="cv-qualification-checks"><strong>Verify before approval</strong>{VERIFY_CHECKS.map(([key, label]) => <label key={key}><input type="checkbox" checked={checks.includes(key)} onChange={(event) => setChecks((current) => event.target.checked ? [...current, key] : current.filter((item) => item !== key))} disabled={Boolean(savedDecision) || saving} />{label}</label>)}</div>
              {comparisons.length > 1 ? <div className="cv-qualification-checks">
                <label><input type="checkbox" checked={approveBackups} onChange={(event) => setApproveBackups(event.target.checked)} disabled={Boolean(savedDecision) || saving} />
                  I have verified all compared alternatives and approve the others as AVL backups for this source part.
                </label>
              </div> : null}
              <label className="cv-qualification-field"><span>Post-decision risk</span><select value={residualRisk} onChange={event => setResidualRisk(event.target.value)} disabled={Boolean(savedDecision) || saving}>
                <option value="unknown">Not specified</option><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
              </select></label>
              <label className="cv-qualification-field"><span>Verification evidence <em>Required</em></span><textarea value={evidence} onChange={(event) => setEvidence(event.target.value)} disabled={Boolean(savedDecision) || saving} placeholder="Bench test notes, datasheet section, PLM ECO link, or other evidence reference" maxLength={2000} required /></label>
              <label className="cv-qualification-field"><span>Rationale <em>Editable</em></span><textarea value={rationale} onChange={(event) => setRationale(event.target.value)} disabled={Boolean(savedDecision) || saving} maxLength={3000} required /></label>
              <p className="cv-qualification-update-note">Saving logs the signed EDR against this report. Apply one or more approved alternates together in the revision editor; the source report remains unchanged.</p>
              {savedDecision ? (
                <div className="cv-qualification-saved" role="status" aria-live="polite">
                  <strong>✓ Decision logged: Approved {selectedForApproval} for {originalMpn}</strong>
                  <p>The decision is now visible on the report and ready to apply in a new revision.</p>
                  <div>
                    {hasNextUnresolvedPart && onNextUnresolvedPart ? <button type="button" className="cv-button cv-qualification-primary" onClick={onNextUnresolvedPart}>Next Unresolved Part →</button> : null}
                    {onOpenRevision ? <button type="button" className="cv-button cv-qualification-secondary" onClick={() => onOpenRevision()}>Create New Revision / Apply Approvals</button> : null}
                    {onClose ? <button type="button" className="cv-link-button" onClick={onClose}>{hasNextUnresolvedPart === undefined ? "Return to revision" : hasNextUnresolvedPart ? "Close review" : "All flagged parts reviewed · Done"}</button> : null}
                  </div>
                </div>
              ) : (
                <div className="cv-qualification-savebar"><span>Saving records an immutable Engineering Decision Record.</span><button type="submit" className="cv-button cv-qualification-primary" disabled={saving || checks.length < 4 || !evidence.trim()}>{saving ? "Saving EDR…" : "Save Engineering Decision"}</button></div>
              )}
            </form>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
