"""Curated, link-first guidance for navigating Cadivor workflows.

This guide is intentionally deterministic: navigation questions do not need a
saved BOM, do not call the supplier APIs, and do not consume Ask Cadivor AI
credits. BOM analysis questions continue through the evidence-grounded answer
path in ``migration_tools``.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlencode


_DIRECT_NAVIGATION_CUES = re.compile(
    r"\b(where\s+(?:do\s+i\s+go|can\s+i\s+go|should\s+i\s+go|should\s+i\s+start|to\s+start)|"
    r"which\s+(?:page|tool|section|workspace)\b|how\s+do\s+i\s+(?:get\s+to|navigate))\b",
    re.IGNORECASE,
)
_WORKFLOW_CUES = re.compile(
    r"\b(?:what\s+(?:are\s+)?(?:the\s+)?steps?|step\s+by\s+step|steps?\s+by\s+steps?|"
    r"how\s+(?:do\s+i|can\s+i|should\s+i|to)\s+(?:start|use|find|open|create|set\s+up|update|make|record|export|compare|monitor|ask|review|log|integrate|connect|configure|generate|view|manage|upload|download))\b",
    re.IGNORECASE,
)
_DETAIL_REQUEST_CUES = re.compile(
    r"\b(?:step[\s-]*by[\s-]*step|steps?\s+by\s+steps?|walk\s+me\s+through|more\s+detail|"
    r"explain(?:ation)?|how\s+(?:does|do|can)\s+.+?\s+(?:work|calculate|estimate|use|show)|how\s+it\s+works|"
    r"what\s+(?:does|do)\s+.+?\s+(?:do|show|calculate|use))\b",
    re.IGNORECASE,
)


def is_navigation_question(
    question: str, history: list[dict[str, str]] | None = None
) -> bool:
    """Return true for product-navigation or workflow questions."""
    clean_question = str(question or "").strip()
    if _DIRECT_NAVIGATION_CUES.search(clean_question):
        return True
    if not (_WORKFLOW_CUES.search(clean_question) or _DETAIL_REQUEST_CUES.search(clean_question)):
        return False
    topic = _choose_topic(clean_question)
    if topic == "overview":
        topic = _history_topic(history)
    if topic == "overview":
        return False
    if topic == "bom":
        return bool(re.search(r"\b(upload|revision|new analysis|create a bom|bom analyzer)\b", clean_question, re.IGNORECASE))
    return True


def _history_topic(history: list[dict[str, str]] | None) -> str:
    """Resolve follow-ups from the latest topical user message, never assistant prose."""
    if not history:
        return "overview"
    for item in reversed(history[-12:]):
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "").strip().lower() != "user":
            continue
        prior_question = str(item.get("content") or item.get("text") or "").strip()
        topic = _choose_topic(prior_question)
        if topic != "overview":
            return topic
    return "overview"


def _part_value(part: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = part.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _choose_topic(text: str) -> str:
    value = text.lower()
    if re.search(r"\b(alternate|alternative|replacement|substitute|cross.?reference|swap)\w*\b", value):
        return "replacement"
    if re.search(r"\b(monitor|monitoring|alert|blacklist|scheduled check)\w*\b", value):
        return "monitoring"
    if re.search(r"\b(engineering decision|decision record|sign.?off|approve|rationale)\w*\b", value):
        return "decisions"
    if re.search(r"\b(datasheet|pdf question|ask about a datasheet)\w*\b", value):
        return "datasheet"
    if re.search(r"\b(compare parts|comparison|compare component)\w*\b", value):
        return "compare"
    if re.search(r"\b(procurement|sourcing|supplier stock|quantity break|unit price)\w*\b", value):
        return "procurement"
    if re.search(r"\b(portfolio|across (?:my|the) boms|multiple boms)\b", value):
        return "portfolio"
    if re.search(r"\b(component impact|where.?used|design impact)\w*\b", value):
        return "impact"
    if re.search(r"\b(plan|billing|subscription|account settings|workspace settings)\w*\b", value):
        return "settings"
    if re.search(r"\b(supply risk|scenario|lead time scenario)\w*\b", value):
        return "supply"
    if re.search(r"\b(cost|pricing|cost optimization|save money)\w*\b", value):
        return "cost"
    if re.search(r"\b(api|api key|integration|webhook|sdk)\w*\b", value):
        return "api"
    if re.search(r"\b(report|export|pdf|xlsx|spreadsheet|compliance audit)\w*\b", value):
        return "reports"
    if re.search(r"\b(revision|upload|new bom|new analysis|create (?:a )?(?:new )?analysis|start (?:a )?new analysis|create a bom|analy[sz]e a bom|bom analyzer|bom analysis)\w*\b", value):
        return "bom"
    if re.search(r"\b(used in (?:a |the )?design|find .*designs|saved designs|where[- ]used)\b", value):
        return "impact"
    return "overview"


def _action(label: str, href: str) -> dict[str, str]:
    return {"label": label, "href": href}


def build_product_guide_answer(
    *,
    question: str,
    history: list[dict[str, str]] | None = None,
    report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a concise product answer with direct workspace links."""
    clean_question = str(question or "").strip()
    topic = _choose_topic(clean_question)
    if topic == "overview":
        topic = _history_topic(history)
        if topic == "overview" and _DETAIL_REQUEST_CUES.search(clean_question):
            topic = "clarify"
    # Derive the route identifier only from a workspace-authorized report.
    report_id = str((report or {}).get("id") or "").strip()
    actions: list[dict[str, str]] = []

    if topic == "replacement":
        priority_part: dict[str, Any] | None = None
        if report:
            for part in report.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                risk = _part_value(part, "Risk Level", "risk_level", "risk_status").lower()
                if any(token in risk for token in ("high", "critical", "medium", "verification", "unassessed")):
                    priority_part = part
                    break
        replacement_query: dict[str, str] = {}
        if priority_part:
            mpn = _part_value(priority_part, "MPN", "mpn", "Part Number", "manufacturer_part_number")
            manufacturer = _part_value(priority_part, "Manufacturer", "manufacturer")
            if mpn:
                replacement_query["mpn"] = mpn
            if manufacturer:
                replacement_query["manufacturer"] = manufacturer
            if report_id:
                replacement_query["analysis_id"] = report_id
        replacement_href = "/find-replacement"
        if replacement_query:
            replacement_href += "?" + urlencode(replacement_query)
        if report_id:
            actions.append(_action("Open the saved BOM report", f"/reports/{quote(report_id, safe='')}"))
        decision_href = "/engineering-decisions"
        if report_id:
            decision_href += "?" + urlencode({"analysis_id": report_id})
        actions.extend(
            [
                _action("Find a replacement", replacement_href),
                _action("Record an engineering decision", decision_href),
                _action("Create the next BOM revision", "/bom-analyzer"),
            ]
        )
        part_name = (
            _part_value(priority_part, "MPN", "mpn", "Part Number", "manufacturer_part_number")
            if priority_part
            else "the flagged part"
        )
        answer = (
            f"For {part_name}, start in Find a replacement to review candidate parts and their available supplier evidence. "
            "Compare manufacturer identity, package, electrical limits, pin compatibility, lifecycle, and datasheets before choosing an alternate. "
            "Then record the rationale in Engineering Decisions. To apply the change, update your source BOM and upload it in BOM Analyzer as a new revision; Cadivor keeps the earlier revision for traceability. "
            "Ask Cadivor can explain the workflow, but it does not approve or insert a replacement into the saved BOM for you."
        )
    else:
        guide = {
            "monitoring": (
                "Open Monitoring to add selected parts, review scheduled supplier checks, and manage alert preferences. "
                "Monitoring uses the saved analysis as its baseline and only runs for parts and workspaces that are opted in.",
                [_action("Open Monitoring", "/monitoring")],
            ),
            "decisions": (
                "Open Engineering Decisions to review decision records, assign an owner, and keep the rationale tied to the BOM evidence. "
                "Use the selected report link when you want to review the source findings first.",
                [_action("Open Engineering Decisions", "/engineering-decisions" + ("?" + urlencode({"analysis_id": report_id}) if report_id else ""))],
            ),
            "datasheet": (
                "Open Datasheet Q&A to ask questions about a component document and inspect the answer against the uploaded datasheet context.",
                [_action("Open Datasheet Q&A", "/datasheet-qa")],
            ),
            "compare": (
                "Open Compare Parts to inspect component candidates side by side. Similarity alone does not establish interchangeability; verify electrical, package, lifecycle, and design requirements.",
                [_action("Open Compare Parts", "/compare-parts")],
            ),
            "procurement": (
                "Open Procurement Advisor to review sourcing evidence, distributor coverage, stock, and available pricing for BOM components.",
                [_action("Open Procurement Advisor", "/procurement")],
            ),
            "portfolio": (
                "Open Portfolio Intelligence to review signals across saved BOMs and identify shared component exposure.",
                [_action("Open Portfolio Intelligence", "/portfolio-intelligence")],
            ),
            "impact": (
                "Open Component Impact to find saved designs that include a component and review which BOMs may need follow-up.",
                [_action("Open Component Impact", "/design-impact")],
            ),
            "cost": (
                "Open Cost Optimization to review potential cost opportunities using the available BOM and supplier data. Treat suggested savings as candidates for verification against your design requirements.",
                [_action("Open Cost Optimization", "/cost-optimization")],
            ),
            "supply": (
                "Open Supply Risk Scenario to explore how supply or lead-time assumptions could affect the selected BOM.",
                [_action("Open Supply Risk Scenario", "/supply-risk")],
            ),
            "api": (
                "Open APIs to find API setup information and integration resources for connecting Cadivor to your workflow.",
                [_action("Open APIs", "/apis")],
            ),
            "reports": (
                "Open Reports to find saved analyses and generate a report from a selected BOM revision.",
                [_action("Open Reports", "/reports")],
            ),
            "bom": (
                "Open BOM Analyzer to upload a CSV or XLSX, review column validation, and create or upload a saved BOM revision.",
                [_action("Open BOM Analyzer", "/bom-analyzer")],
            ),
            "settings": (
                "Open Settings to manage workspace and account preferences.",
                [_action("Open Settings", "/settings")],
            ),
            "clarify": (
                "I can walk you through a Cadivor workflow. Which one do you mean? For example, I can explain how Cost Optimization estimates savings, how to find and check a replacement, or how to set up Monitoring.",
                [
                    _action("Cost Optimization", "/cost-optimization"),
                    _action("Find a replacement", "/find-replacement"),
                    _action("Monitoring", "/monitoring"),
                ],
            ),
            "overview": (
                "I can guide you to the right Cadivor workspace. Ask where to upload or revise a BOM, review a report, find a replacement, compare parts, set up monitoring, log a decision, or connect the API.",
                [
                    _action("BOM Analyzer", "/bom-analyzer"),
                    _action("Reports", "/reports"),
                    _action("Find a replacement", "/find-replacement"),
                    _action("Monitoring", "/monitoring"),
                    _action("Engineering Decisions", "/engineering-decisions"),
                ],
            ),
        }
        answer, actions = guide[topic]
        if topic == "cost" and (
            _DETAIL_REQUEST_CUES.search(clean_question)
            or _WORKFLOW_CUES.search(clean_question)
        ):
            answer = (
                "Cost Optimization estimates a BOM's priced cost and highlights possible savings from saved pricing. "
                "Use it like this:\n\n"
                "1. Start with a saved BOM analysis. If prices are missing, import a price sheet or record a supplier quote in Procurement Advisor.\n"
                "2. Set the build quantity and select Recalculate. Changing quantity alone does not fetch prices; it recalculates order quantities and applies any saved price tiers.\n"
                "3. Review the priced subtotal, price coverage, largest cost drivers, missing prices, and savings opportunities. Totals are partial when a BOM line has no applicable saved price.\n"
                "4. Check each opportunity's current and suggested supplier, price evidence, dates, and estimated net savings. For a price break, the estimate subtracts the cost of extra units needed to reach that break.\n"
                "5. Open Review quote and verify the part identity, supplier, price, availability, minimum order quantity, design fit, freight, and taxes before acting.\n"
                "6. You can record a pending sourcing decision with a reviewer and rationale. Cadivor does not edit the source BOM automatically; make the change in your BOM and upload the next revision if you approve it.\n\n"
                "Saved prices are point-in-time records, not guaranteed live quotes or guaranteed savings."
            )
        if report_id and topic in {"monitoring", "decisions", "reports"}:
            actions.insert(0, _action("Return to this saved BOM", f"/reports/{quote(report_id, safe='')}"))

    return {
        "ok": True,
        "status": "completed",
        "mode": "product-guide",
        "source": "cadivor_guide",
        "analysis_id": report_id or None,
        "question": clean_question,
        "answer": answer,
        "grounded": False,
        "actions": actions,
        "ai_usage": None,
        "gap": None,
    }
